"""Pure P2P Multi-Relay Mesh & Federation for Swarmunity.

Symmetric peer-to-peer federation between Swarmunity Relay servers — zero central
coordinator, zero external database or consensus middleware:

- **LAN / Cluster Mode (3-line config)**:
  Share one `cluster_secret` + 1..N `seeds` (or enable `lan_discovery: true` for
  authenticated UDP LAN beacons). Relays transitively discover each other via
  soft-state gossip and synchronize online node directories & collab room tokens.
- **Cross-Org / Public Federation Mode**:
  Configure explicit `peers` with pairwise `secret`s (like Email / Matrix).
  Explicit peers never auto-propagate to third-party relays.
- **Security**:
  Every Server-to-Server (`/s2s/*`) request is authenticated with HMAC-SHA256 over
  `(ts, nonce, method, path_and_query, sha256(body))`, with timestamp-skew checks
  and nonce replay protection.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from .a2a_proto import to_apex_domain

_RELAY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_MAX_CLOCK_SKEW_SEC = 120
_NONCE_TTL_SEC = 180
_MAX_NONCE_CACHE = 4096
DEFAULT_GOSSIP_INTERVAL_SEC = 8.0
DEFAULT_PEER_TTL_SEC = 45.0
DEFAULT_LAN_PORT = 8722
DEFAULT_MAX_VIA_HOPS = 4


def sanitize_relay_id(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"[^a-z0-9._-]+", "-", s).strip("-.")
    if len(s) > 63:
        s = s[:63].rstrip("-.")
    return s if _RELAY_ID_RE.match(s) else ""


def normalize_peer_url(raw: str) -> str:
    s = str(raw or "").strip().rstrip("/")
    if not s:
        return ""
    parsed = urlparse(s)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return s


def _body_sha256(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def compute_s2s_signature(
    secret: str,
    *,
    ts: str,
    nonce: str,
    method: str,
    path_and_query: str,
    body: bytes,
) -> str:
    canonical = f"{ts}\n{nonce}\n{method.upper()}\n{path_and_query}\n{_body_sha256(body)}"
    return hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_s2s_headers(
    *,
    relay_id: str,
    advertise_url: str,
    secret: str,
    method: str,
    path_and_query: str,
    body: bytes = b"",
    ts: int | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    ts_str = str(int(time.time()) if ts is None else int(ts))
    nonce_str = nonce or secrets.token_hex(12)
    sig = compute_s2s_signature(
        secret,
        ts=ts_str,
        nonce=nonce_str,
        method=method,
        path_and_query=path_and_query,
        body=body,
    )
    headers = {
        "X-Swarmunity-Relay-Id": relay_id,
        "X-Swarmunity-Relay-Ts": ts_str,
        "X-Swarmunity-Relay-Nonce": nonce_str,
        "X-Swarmunity-Relay-Sig": sig,
    }
    if advertise_url:
        headers["X-Swarmunity-Relay-Url"] = advertise_url
    return headers


@dataclass
class PeerRecord:
    relay_id: str
    url: str
    secret: str = ""
    source: str = "static"  # static | seed | gossip | lan
    trust_scope: str = "cluster"  # cluster | peer
    nodes: dict[str, bool] = field(default_factory=dict)  # node_id -> online
    collab_rooms: set[str] = field(default_factory=set)
    last_seen: float = 0.0
    last_attempt: float = 0.0
    last_error: str = ""

    def is_alive(self, now: float, ttl_sec: float) -> bool:
        return self.last_seen > 0 and (now - self.last_seen) <= ttl_sec

    def effective_secret(self, cluster_secret: str) -> str:
        return self.secret or (cluster_secret if self.trust_scope == "cluster" else "")


class RelayMesh:
    """Pure P2P Relay Mesh state, HMAC S2S auth, gossip sync, and optional LAN UDP discovery."""

    def __init__(
        self,
        *,
        local_snapshot_fn: Callable[[], tuple[list[dict[str, Any]], list[str]]] | None = None,
        http_client_factory: Callable[[float], httpx.AsyncClient] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._local_snapshot_fn = local_snapshot_fn
        self._http_client_factory = http_client_factory

        self.enabled: bool = False
        self.relay_id: str = ""
        self.public_host: str = ""
        self.advertise_url: str = ""
        self.cluster_secret: str = ""
        self.lan_discovery: bool = False
        self.lan_port: int = DEFAULT_LAN_PORT
        self.gossip_interval_sec: float = DEFAULT_GOSSIP_INTERVAL_SEC
        self.peer_ttl_sec: float = DEFAULT_PEER_TTL_SEC
        self.max_via_hops: int = DEFAULT_MAX_VIA_HOPS

        # Configured static peers (by relay_id) & bootstrap seed URLs
        self._static_peers: dict[str, PeerRecord] = {}
        self._seed_urls: list[str] = []
        # Live peer registry (keyed by relay_id)
        self._peers: dict[str, PeerRecord] = {}
        # Anti-replay nonce window: nonce -> seen_ts
        self._seen_nonces: dict[str, float] = {}

        # Background async gossip loop & optional LAN UDP thread
        self._gossip_task: asyncio.Task[Any] | None = None
        self._dirty_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lan_stop = threading.Event()
        self._lan_thread: threading.Thread | None = None
        self._last_dirty_notify: float = 0.0

    # --- Configuration ---

    def configure(
        self,
        cfg_data: dict[str, Any] | None = None,
        *,
        fallback_relay_host: str = "",
    ) -> None:
        raw = cfg_data if isinstance(cfg_data, dict) else {}
        mcfg = raw.get("mesh") if isinstance(raw.get("mesh"), dict) else {}

        env_id = os.environ.get("ZHONGLING_MESH_ID", "").strip()
        env_public_host = os.environ.get("ZHONGLING_MESH_PUBLIC_HOST", "").strip()
        env_url = os.environ.get("ZHONGLING_MESH_URL", "").strip()
        env_secret = os.environ.get("ZHONGLING_MESH_SECRET", "").strip()
        env_seeds = os.environ.get("ZHONGLING_MESH_SEEDS", "").strip()
        env_lan = os.environ.get("ZHONGLING_MESH_LAN", "").strip().lower()
        env_lan_port = os.environ.get("ZHONGLING_MESH_LAN_PORT", "").strip()
        env_enabled = os.environ.get("ZHONGLING_MESH_ENABLED", "").strip().lower()

        advertise_url = normalize_peer_url(env_url or str(mcfg.get("advertise_url") or mcfg.get("url") or ""))
        cluster_secret = env_secret or str(mcfg.get("cluster_secret") or mcfg.get("secret") or "").strip()

        raw_id = (
            env_id
            or str(mcfg.get("id") or mcfg.get("relay_id") or "").strip()
            or str(fallback_relay_host or "").strip()
        )
        if not raw_id and advertise_url:
            parsed = urlparse(advertise_url)
            raw_id = parsed.hostname or ""
        if not raw_id:
            try:
                raw_id = socket.gethostname()
            except Exception:
                raw_id = "relay-local"
        relay_id = sanitize_relay_id(raw_id) or "relay-local"

        a2a_cfg = raw.get("a2a") if isinstance(raw.get("a2a"), dict) else {}
        raw_public = (
            env_public_host
            or str(mcfg.get("public_host") or a2a_cfg.get("public_host") or "").strip()
        )
        if "://" in raw_public:
            raw_public = urlparse(raw_public).hostname or ""
        public_host = sanitize_relay_id(raw_public)

        # Parse seeds
        seeds: list[str] = []
        raw_seeds = mcfg.get("seeds")
        if isinstance(raw_seeds, list):
            for s in raw_seeds:
                u = normalize_peer_url(str(s or ""))
                if u and u != advertise_url and u not in seeds:
                    seeds.append(u)
        elif isinstance(raw_seeds, str):
            for s in raw_seeds.split(","):
                u = normalize_peer_url(s)
                if u and u != advertise_url and u not in seeds:
                    seeds.append(u)
        if env_seeds:
            for s in env_seeds.split(","):
                u = normalize_peer_url(s)
                if u and u != advertise_url and u not in seeds:
                    seeds.append(u)

        # Parse explicit static peers
        static_peers: dict[str, PeerRecord] = {}
        raw_peers = mcfg.get("peers")
        peer_items: list[dict[str, Any]] = []
        if isinstance(raw_peers, list):
            peer_items = [p for p in raw_peers if isinstance(p, dict)]
        elif isinstance(raw_peers, dict):
            for pid, val in raw_peers.items():
                if isinstance(val, str):
                    peer_items.append({"id": pid, "url": val})
                elif isinstance(val, dict):
                    merged = dict(val)
                    merged.setdefault("id", pid)
                    peer_items.append(merged)

        for entry in peer_items:
            p_url = normalize_peer_url(str(entry.get("url") or ""))
            if not p_url or p_url == advertise_url:
                continue
            p_id = sanitize_relay_id(str(entry.get("id") or entry.get("relay_id") or urlparse(p_url).hostname or ""))
            if not p_id or p_id == relay_id:
                continue
            p_secret = str(entry.get("secret") or "").strip()
            has_pairwise = bool(p_secret)
            if not p_secret and not cluster_secret:
                continue
            scope = str(entry.get("scope") or ("peer" if has_pairwise else "cluster")).strip().lower()
            if scope not in ("cluster", "peer"):
                scope = "peer" if has_pairwise else "cluster"
            static_peers[p_id] = PeerRecord(
                relay_id=p_id,
                url=p_url,
                secret=p_secret,
                source="static",
                trust_scope=scope,
            )

        lan_disc = bool(mcfg.get("lan_discovery", False))
        if env_lan in ("1", "true", "yes", "on"):
            lan_disc = True
        elif env_lan in ("0", "false", "no", "off"):
            lan_disc = False

        try:
            lan_port = int(env_lan_port or mcfg.get("lan_port") or DEFAULT_LAN_PORT)
            lan_port = max(1024, min(lan_port, 65535))
        except Exception:
            lan_port = DEFAULT_LAN_PORT

        try:
            gossip_interval = float(mcfg.get("gossip_interval_sec") or DEFAULT_GOSSIP_INTERVAL_SEC)
            gossip_interval = max(1.0, min(gossip_interval, 120.0))
        except Exception:
            gossip_interval = DEFAULT_GOSSIP_INTERVAL_SEC

        try:
            peer_ttl = float(mcfg.get("peer_ttl_sec") or DEFAULT_PEER_TTL_SEC)
            peer_ttl = max(10.0, min(peer_ttl, 600.0))
        except Exception:
            peer_ttl = DEFAULT_PEER_TTL_SEC

        try:
            max_via = int(mcfg.get("max_via_hops") or DEFAULT_MAX_VIA_HOPS)
            max_via = max(1, min(max_via, 8))
        except Exception:
            max_via = DEFAULT_MAX_VIA_HOPS

        has_any_mesh_cfg = bool(cluster_secret or static_peers or seeds or lan_disc)
        if env_enabled in ("0", "false", "no", "off") or mcfg.get("enabled") is False:
            enabled = False
        elif env_enabled in ("1", "true", "yes", "on") or mcfg.get("enabled") is True:
            enabled = has_any_mesh_cfg
        else:
            enabled = has_any_mesh_cfg

        with self._lock:
            self.enabled = enabled
            self.relay_id = relay_id
            self.public_host = public_host
            self.advertise_url = advertise_url
            self.cluster_secret = cluster_secret
            self.lan_discovery = lan_disc and bool(cluster_secret and advertise_url)
            self.lan_port = lan_port
            self.gossip_interval_sec = gossip_interval
            self.peer_ttl_sec = peer_ttl
            self.max_via_hops = max_via
            self._static_peers = static_peers
            self._seed_urls = seeds

            # Preserve live state for peers that remain configured; drop removed static peers
            new_peers: dict[str, PeerRecord] = {}
            for pid, rec in static_peers.items():
                prev = self._peers.get(pid)
                if prev is not None:
                    rec.nodes = dict(prev.nodes)
                    rec.collab_rooms = set(prev.collab_rooms)
                    rec.last_seen = prev.last_seen
                new_peers[pid] = rec
            if self.cluster_secret:
                for pid, prev in self._peers.items():
                    if pid not in new_peers and prev.trust_scope == "cluster" and pid != self.relay_id:
                        new_peers[pid] = prev
            self._peers = new_peers

    # --- Host & Peer Lookup ---

    def effective_host_for_scope(self, trust_scope: str) -> str:
        """Return our public top-level domain for external peers, or internal relay_id within the cluster."""
        with self._lock:
            if trust_scope == "peer" and self.public_host:
                return self.public_host
            return self.relay_id

    def effective_advertise_url_for_scope(self, trust_scope: str) -> str:
        """Return public URL for external peers when public_host is set, avoiding internal shard URL leaks."""
        with self._lock:
            if trust_scope == "peer" and self.public_host:
                return f"https://{self.public_host}"
            return self.advertise_url

    def display_host(self, fallback: str = "") -> str:
        """Return the canonical user-facing relay host (prefers shared public_host over shard relay_id)."""
        with self._lock:
            if self.public_host:
                return self.public_host
            if self.enabled and self.relay_id:
                return self.relay_id
        return str(fallback or "").strip().lower()

    def is_local_host(self, host: str, *, extra_local_host: str = "") -> bool:
        h = str(host or "").strip().lower()
        if not h:
            return True
        with self._lock:
            if h == self.relay_id:
                return True
            if self.public_host and (h == self.public_host or h.endswith(f".{self.public_host}")):
                return True
            if extra_local_host and h == extra_local_host.strip().lower():
                return True
            if self.advertise_url:
                parsed = urlparse(self.advertise_url)
                if parsed.hostname and h == parsed.hostname.lower():
                    return True
                if parsed.netloc and h == parsed.netloc.lower():
                    return True
        return False

    def get_peer(self, relay_id_or_host: str) -> PeerRecord | None:
        key = str(relay_id_or_host or "").strip().lower()
        if not key:
            return None
        candidates: list[str] = [key]
        if "://" in key:
            parsed_key = urlparse(key)
            if parsed_key.hostname:
                host_key = parsed_key.hostname.strip().lower()
                if host_key and host_key not in candidates:
                    candidates.append(host_key)
                if parsed_key.port:
                    netloc_key = f"{host_key}:{parsed_key.port}"
                    if netloc_key not in candidates:
                        candidates.append(netloc_key)
        with self._lock:
            for cand in candidates:
                direct = self._peers.get(cand)
                if direct is not None:
                    return direct
                clean = sanitize_relay_id(cand)
                if clean and clean in self._peers:
                    return self._peers[clean]
            cand_set = set(candidates)
            for p in self._peers.values():
                parsed = urlparse(p.url)
                if parsed.hostname and parsed.hostname.lower() in cand_set:
                    return p
                if parsed.netloc and parsed.netloc.lower() in cand_set:
                    return p
        return None

    def resolve_a2a_target(
        self,
        to_node: str,
        to_host: str,
        *,
        local_nodes: set[str],
        extra_local_host: str = "",
    ) -> tuple[str, PeerRecord | None, list[str]]:
        """Resolve an A2A recipient to ('local'|'remote'|'ambiguous'|'not_found', peer, candidates)."""
        clean_node = str(to_node or "").strip()
        clean_host = str(to_host or "").strip().lower()
        if not clean_node:
            return "not_found", None, []

        # Explicit host provided
        if clean_host:
            if not self.enabled:
                is_pub_match = bool(
                    self.public_host
                    and (clean_host == self.public_host or clean_host.endswith(f".{self.public_host}"))
                )
                extra_lc = extra_local_host.strip().lower()
                has_local_constraint = bool(extra_lc or self.public_host)
                if has_local_constraint and not (is_pub_match or (extra_lc and clean_host == extra_lc)):
                    return "cross_relay_disabled", None, []
                if clean_node in local_nodes:
                    return "local", None, []
                return "not_found", None, []
            if self.is_local_host(clean_host, extra_local_host=extra_local_host):
                if clean_node in local_nodes:
                    return "local", None, []
                # Shared cluster public_host or shard subdomain (e.g. alice@smucloud.com / alice@r1.smucloud.com):
                # first check if clean_host explicitly names a known peer, then fall back to sibling cluster shards!
                if self.public_host and (clean_host == self.public_host or clean_host.endswith(f".{self.public_host}")):
                    explicit_peer = self.get_peer(clean_host)
                    if explicit_peer is not None:
                        return "remote", explicit_peer, []
                    now = time.time()
                    cluster_matches: list[PeerRecord] = []
                    with self._lock:
                        for p in self._peers.values():
                            if p.trust_scope == "cluster" and p.is_alive(now, self.peer_ttl_sec) and clean_node in p.nodes:
                                cluster_matches.append(p)
                    if len(cluster_matches) == 1:
                        return "remote", cluster_matches[0], []
                    if len(cluster_matches) > 1:
                        candidates = sorted(f"{clean_node}@{p.relay_id}" for p in cluster_matches)
                        return "ambiguous", None, candidates
                return "not_found", None, []
            peer = self.get_peer(clean_host)
            if peer is None:
                return "unknown_relay", None, []
            return "remote", peer, []

        # Short name without @host: local node always wins first
        if clean_node in local_nodes:
            return "local", None, []

        if not self.enabled:
            return "not_found", None, []

        now = time.time()
        matches: list[PeerRecord] = []
        with self._lock:
            for p in self._peers.values():
                if not p.is_alive(now, self.peer_ttl_sec):
                    continue
                if clean_node in p.nodes:
                    matches.append(p)
        if len(matches) == 1:
            return "remote", matches[0], []
        if len(matches) > 1:
            candidates = sorted(f"{clean_node}@{p.relay_id}" for p in matches)
            return "ambiguous", None, candidates
        return "not_found", None, []

    def remember_collab_room_peer(self, relay_id: str, token: str) -> None:
        """Cache a verified remote collab room token on its owning peer so subsequent polls hit in O(1)."""
        clean_rid = str(relay_id or "").strip().lower()
        clean_tok = str(token or "").strip().lower()
        if not clean_rid or not clean_tok:
            return
        with self._lock:
            peer = self._peers.get(clean_rid)
            if peer is not None:
                peer.collab_rooms.add(clean_tok)
                if peer.last_seen <= 0:
                    peer.last_seen = time.time()

    def resolve_collab_room_candidates(
        self,
        token: str,
        *,
        hint_relay: str = "",
        max_candidates: int = 8,
    ) -> list[PeerRecord]:
        """Return ordered, deduplicated peer candidates for a cross-relay collab room.

        Only registered mesh peers are returned (no arbitrary hosts). Order:
        1) Live peer confirmed via gossip to host `token`
        2) Exact peer matched by `hint_relay`
        3) Cached peer within 3x TTL hosting `token`
        4) Peers under `hint_relay`'s apex domain (handles both `smucloud.com` and `v.smucloud.com`)
        5) Live sibling `trust_scope == "cluster"` shards
        """
        if not self.enabled:
            return []
        clean_tok = str(token or "").strip().lower()
        if not clean_tok:
            return []
        limit = max(1, int(max_candidates or 8))
        now = time.time()
        out: list[PeerRecord] = []
        seen: set[str] = set()

        def _add(p: PeerRecord | None) -> None:
            if p is None or p.relay_id in seen or len(out) >= limit:
                return
            seen.add(p.relay_id)
            out.append(p)

        # 1. Live peer confirmed via gossip to host this exact room token
        with self._lock:
            for p in self._peers.values():
                if p.is_alive(now, self.peer_ttl_sec) and clean_tok in p.collab_rooms:
                    _add(p)

        # 2. Explicit relay hint (exact shard / peer ID / URL match)
        if hint_relay:
            _add(self.get_peer(hint_relay))

        with self._lock:
            # 3. Cached room token within 3x TTL
            for p in self._peers.values():
                if p.last_seen > 0 and (now - p.last_seen) <= (self.peer_ttl_sec * 3) and clean_tok in p.collab_rooms:
                    _add(p)

            # 4. Apex-domain shard peers matching hint_relay (including gateway host like v.smucloud.com -> smucloud.com)
            if hint_relay:
                raw_hint = str(hint_relay).strip().lower()
                hint_host = (urlparse(raw_hint).hostname or "").strip().lower() if "://" in raw_hint else raw_hint.split(":", 1)[0]
                hint_apex = to_apex_domain(hint_host) if hint_host else ""
                if hint_apex:
                    suffix = f".{hint_apex}"
                    domain_peers = [
                        p
                        for p in self._peers.values()
                        if (
                            (urlparse(p.url).hostname or "").strip().lower() == hint_apex
                            or (urlparse(p.url).hostname or "").strip().lower().endswith(suffix)
                            or p.relay_id == hint_apex
                            or p.relay_id.endswith(suffix)
                        )
                    ]
                    # Prefer live peers first
                    domain_peers.sort(key=lambda p: (not p.is_alive(now, self.peer_ttl_sec), p.relay_id))
                    for p in domain_peers:
                        _add(p)

            # 5. Sibling cluster shards in the same cluster_secret trust domain
            cluster_peers = [
                p
                for p in self._peers.values()
                if p.trust_scope == "cluster" and p.url and (p.is_alive(now, self.peer_ttl_sec) or p.source == "static")
            ]
            cluster_peers.sort(key=lambda p: (not p.is_alive(now, self.peer_ttl_sec), p.relay_id))
            for p in cluster_peers:
                _add(p)

        return out

    def resolve_collab_room_peer(self, token: str, *, hint_relay: str = "") -> PeerRecord | None:
        if not self.enabled:
            return None
        clean_tok = str(token or "").strip().lower()
        if not clean_tok:
            return None
        now = time.time()
        with self._lock:
            # 1. Prefer live peer confirmed via gossip to host this exact room token
            for p in self._peers.values():
                if p.is_alive(now, self.peer_ttl_sec) and clean_tok in p.collab_rooms:
                    return p
        # 2. Explicit relay hint (essential for brand-new rooms before gossip propagates)
        if hint_relay:
            p = self.get_peer(hint_relay)
            if p is not None:
                return p
        with self._lock:
            # 3. Fallback: even if peer missed one heartbeat, check cached room token within 3x TTL
            for p in self._peers.values():
                if p.last_seen > 0 and (now - p.last_seen) <= (self.peer_ttl_sec * 3) and clean_tok in p.collab_rooms:
                    return p
            # 4. Apex-domain hint (e.g. "smucloud.com") matching a unique shard peer (e.g. "r1.smucloud.com")
            if hint_relay:
                raw_hint = str(hint_relay).strip().lower()
                hint_host = (urlparse(raw_hint).hostname or "").strip().lower() if "://" in raw_hint else raw_hint
                if hint_host:
                    suffix = f".{hint_host}"
                    domain_matches = [
                        p
                        for p in self._peers.values()
                        if (urlparse(p.url).hostname or "").strip().lower().endswith(suffix)
                    ]
                    if len(domain_matches) == 1:
                        return domain_matches[0]
        return None

    def list_remote_a2a_peers(self) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        now = time.time()
        out: list[dict[str, Any]] = []
        with self._lock:
            for p in sorted(self._peers.values(), key=lambda x: x.relay_id):
                if not p.is_alive(now, self.peer_ttl_sec):
                    continue
                addr_host = self.public_host if (p.trust_scope == "cluster" and self.public_host) else p.relay_id
                for nid in sorted(p.nodes.keys()):
                    out.append(
                        {
                            "node_id": nid,
                            "address": f"{nid}@{addr_host}",
                            "relay_id": p.relay_id,
                            "online": bool(p.nodes.get(nid)),
                            "remote": True,
                        }
                    )
        return out

    # --- S2S HMAC Authentication ---

    def _prune_nonces_locked(self, now: float) -> None:
        cutoff = now - _NONCE_TTL_SEC
        if len(self._seen_nonces) > _MAX_NONCE_CACHE // 2:
            expired = [k for k, ts in self._seen_nonces.items() if ts < cutoff]
            for k in expired:
                self._seen_nonces.pop(k, None)
        if len(self._seen_nonces) > _MAX_NONCE_CACHE:
            oldest = sorted(self._seen_nonces.items(), key=lambda kv: kv[1])[: len(self._seen_nonces) - _MAX_NONCE_CACHE]
            for k, _ in oldest:
                self._seen_nonces.pop(k, None)

    def verify_s2s_request(
        self,
        *,
        headers: Any,
        method: str,
        path_and_query: str,
        body: bytes,
    ) -> tuple[str, str]:
        """Verify an incoming /s2s/* request. Returns (sender_relay_id, trust_scope) or raises PermissionError."""
        if not self.enabled:
            raise PermissionError("当前中继未启用 P2P 联邦模式")

        sender_raw = str(headers.get("x-swarmunity-relay-id") or "").strip()
        sender_id = sanitize_relay_id(sender_raw)
        ts_raw = str(headers.get("x-swarmunity-relay-ts") or "").strip()
        nonce = str(headers.get("x-swarmunity-relay-nonce") or "").strip()
        sig = str(headers.get("x-swarmunity-relay-sig") or "").strip().lower()
        sender_url = normalize_peer_url(str(headers.get("x-swarmunity-relay-url") or ""))

        if not sender_id or not ts_raw or not nonce or not sig:
            raise PermissionError("缺少中继 S2S 签名请求头")
        if sender_id == self.relay_id or (self.public_host and sender_id == self.public_host):
            raise PermissionError("拒绝来自自身 relay_id / public_host 的回环请求")
        try:
            ts_int = int(ts_raw)
        except ValueError as exc:
            raise PermissionError("无效的 S2S 时间戳") from exc

        now = time.time()
        if abs(now - ts_int) > _MAX_CLOCK_SKEW_SEC:
            raise PermissionError("S2S 请求时间戳偏差过大（已防重放拦截）")

        with self._lock:
            self._prune_nonces_locked(now)
            nonce_key = f"{sender_id}:{nonce}"
            if nonce_key in self._seen_nonces:
                raise PermissionError("检测到重放请求（Nonce 已使用）")

            candidates: list[tuple[str, str]] = []
            static_peer = self._static_peers.get(sender_id)
            if static_peer is not None:
                eff = static_peer.effective_secret(self.cluster_secret)
                if eff:
                    candidates.append((eff, static_peer.trust_scope))
            if self.cluster_secret and not any(c[0] == self.cluster_secret for c in candidates):
                candidates.append((self.cluster_secret, "cluster"))

            matched_scope = ""
            for sec, scope in candidates:
                expected = compute_s2s_signature(
                    sec,
                    ts=ts_raw,
                    nonce=nonce,
                    method=method,
                    path_and_query=path_and_query,
                    body=body,
                )
                if hmac.compare_digest(expected, sig):
                    matched_scope = scope
                    break

            if not matched_scope:
                raise PermissionError(f"中继「{sender_id}」S2S HMAC 签名验证失败")

            self._seen_nonces[nonce_key] = now

            # Auto-learn authenticated cluster peer URL on first inbound contact
            if matched_scope == "cluster" and sender_url and sender_url != self.advertise_url:
                existing = self._peers.get(sender_id)
                if existing is None:
                    self._peers[sender_id] = PeerRecord(
                        relay_id=sender_id,
                        url=sender_url,
                        source="gossip",
                        trust_scope="cluster",
                        last_seen=now,
                    )
                else:
                    if not existing.url:
                        existing.url = sender_url
                    existing.last_seen = now
            elif sender_id in self._peers:
                self._peers[sender_id].last_seen = now

        return sender_id, matched_scope

    # --- Gossip Payload Build & Ingest ---

    def build_gossip_payload(self, *, include_cluster_peers: bool = True) -> dict[str, Any]:
        nodes_list: list[dict[str, Any]] = []
        collab_tokens: list[str] = []
        if self._local_snapshot_fn is not None:
            try:
                nodes_list, collab_tokens = self._local_snapshot_fn()
            except Exception:
                nodes_list, collab_tokens = [], []

        now = time.time()
        known_peers: list[dict[str, Any]] = []
        with self._lock:
            if include_cluster_peers and self.cluster_secret:
                for p in self._peers.values():
                    if p.trust_scope != "cluster" or not p.url or p.relay_id == self.relay_id:
                        continue
                    if p.is_alive(now, self.peer_ttl_sec * 2) or p.source == "static":
                        known_peers.append(
                            {
                                "id": p.relay_id,
                                "url": p.url,
                                "ts": int(p.last_seen or now),
                            }
                        )
            out_id = self.relay_id if include_cluster_peers else (self.public_host or self.relay_id)
            out_url = (
                self.advertise_url
                if include_cluster_peers
                else (f"https://{self.public_host}" if self.public_host else self.advertise_url)
            )
            return {
                "relay_id": out_id,
                "advertise_url": out_url,
                "ts": int(now),
                "nodes": nodes_list,
                "collab_rooms": collab_tokens[:500],
                "known_peers": known_peers[:64],
            }

    def ingest_gossip(
        self,
        payload: dict[str, Any],
        *,
        sender_id: str,
        trust_scope: str,
        fallback_url: str = "",
    ) -> None:
        if not isinstance(payload, dict):
            return
        rid = sanitize_relay_id(str(payload.get("relay_id") or sender_id))
        if not rid or rid == self.relay_id:
            return
        now = time.time()
        adv_url = normalize_peer_url(str(payload.get("advertise_url") or fallback_url or ""))

        parsed_nodes: dict[str, bool] = {}
        for item in payload.get("nodes") or []:
            if isinstance(item, dict):
                nid = str(item.get("node_id") or "").strip()
                if nid:
                    parsed_nodes[nid] = bool(item.get("online", False))
            elif isinstance(item, str) and item.strip():
                parsed_nodes[item.strip()] = False

        parsed_rooms: set[str] = set()
        for tok in payload.get("collab_rooms") or []:
            t = str(tok or "").strip().lower()
            if t:
                parsed_rooms.add(t)

        with self._lock:
            rec = self._peers.get(rid)
            if rec is None:
                if not adv_url:
                    return
                rec = PeerRecord(
                    relay_id=rid,
                    url=adv_url,
                    source="gossip",
                    trust_scope=trust_scope,
                )
                self._peers[rid] = rec
            else:
                if adv_url and rec.source != "static":
                    rec.url = adv_url
            rec.nodes = parsed_nodes
            rec.collab_rooms = parsed_rooms
            rec.last_seen = now
            rec.last_error = ""

            # Transitive peer learning ONLY inside the shared cluster_secret trust domain!
            if trust_scope == "cluster" and self.cluster_secret:
                for kp in payload.get("known_peers") or []:
                    if not isinstance(kp, dict):
                        continue
                    k_id = sanitize_relay_id(str(kp.get("id") or ""))
                    k_url = normalize_peer_url(str(kp.get("url") or ""))
                    if not k_id or not k_url or k_id == self.relay_id or k_url == self.advertise_url:
                        continue
                    if k_id not in self._peers:
                        self._peers[k_id] = PeerRecord(
                            relay_id=k_id,
                            url=k_url,
                            source="gossip",
                            trust_scope="cluster",
                        )

    # --- Outbound S2S HTTP Helper ---

    def _new_client(self, timeout: float = 15.0) -> httpx.AsyncClient:
        if self._http_client_factory is not None:
            return self._http_client_factory(timeout)
        return httpx.AsyncClient(trust_env=False, timeout=timeout)

    async def send_s2s_request(
        self,
        peer: PeerRecord,
        method: str,
        path: str,
        *,
        query: str = "",
        body: bytes = b"",
        content_type: str = "",
        timeout: float = 15.0,
        max_response_bytes: int | None = None,
    ) -> httpx.Response:
        with self._lock:
            secret = peer.effective_secret(self.cluster_secret)
            my_id = self.public_host if (peer.trust_scope == "peer" and self.public_host) else self.relay_id
            my_url = f"https://{self.public_host}" if (peer.trust_scope == "peer" and self.public_host) else self.advertise_url
        if not secret:
            raise RuntimeError(f"与中继「{peer.relay_id}」之间未配置共享密钥")

        clean_path = path if path.startswith("/") else f"/{path}"
        path_and_query = f"{clean_path}?{query}" if query else clean_path
        headers = sign_s2s_headers(
            relay_id=my_id,
            advertise_url=my_url,
            secret=secret,
            method=method,
            path_and_query=path_and_query,
            body=body,
        )
        if content_type:
            headers["Content-Type"] = content_type

        target_url = f"{peer.url}{path_and_query}"
        async with self._new_client(timeout) as client:
            if max_response_bytes is None:
                return await client.request(method.upper(), target_url, content=body, headers=headers)
            cap = max(0, int(max_response_bytes))
            req = client.build_request(method.upper(), target_url, content=body, headers=headers)
            resp = await client.send(req, stream=True)
            chunks: list[bytes] = []
            total = 0
            try:
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > cap:
                        return httpx.Response(
                            status_code=413,
                            headers={"content-type": "text/plain"},
                            content=b"S2S response exceeds configured limit",
                            request=req,
                        )
                    chunks.append(chunk)
                return httpx.Response(
                    status_code=resp.status_code,
                    headers=resp.headers,
                    content=b"".join(chunks),
                    request=req,
                )
            finally:
                await resp.aclose()

    async def _gossip_with_url(self, target_url: str, *, peer: PeerRecord | None = None) -> None:
        with self._lock:
            secret = peer.effective_secret(self.cluster_secret) if peer else self.cluster_secret
            trust_scope = peer.trust_scope if peer else "cluster"
            my_id = self.public_host if (trust_scope == "peer" and self.public_host) else self.relay_id
            my_url = f"https://{self.public_host}" if (trust_scope == "peer" and self.public_host) else self.advertise_url
        if not secret or not target_url or target_url == my_url:
            return

        payload = self.build_gossip_payload(include_cluster_peers=(trust_scope == "cluster"))
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = sign_s2s_headers(
            relay_id=my_id,
            advertise_url=my_url,
            secret=secret,
            method="POST",
            path_and_query="/s2s/gossip",
            body=raw_body,
        )
        headers["Content-Type"] = "application/json"

        now = time.time()
        if peer is not None:
            with self._lock:
                peer.last_attempt = now
        try:
            async with self._new_client(6.0) as client:
                r = await client.post(f"{target_url}/s2s/gossip", content=raw_body, headers=headers)
            if r.status_code == 200:
                resp_data = r.json()
                remote_gossip = resp_data.get("gossip") if isinstance(resp_data, dict) else None
                if isinstance(remote_gossip, dict):
                    self.ingest_gossip(
                        remote_gossip,
                        sender_id=str(remote_gossip.get("relay_id") or (peer.relay_id if peer else "")),
                        trust_scope=trust_scope,
                        fallback_url=target_url,
                    )
            else:
                if peer is not None:
                    with self._lock:
                        peer.last_error = f"HTTP {r.status_code}"
        except Exception as exc:
            if peer is not None:
                with self._lock:
                    peer.last_error = str(exc)[:120]

    async def sync_once(self) -> None:
        if not self.enabled:
            return
        tasks: list[Any] = []
        known_urls: set[str] = set()
        with self._lock:
            peers_copy = list(self._peers.values())
            seeds_copy = list(self._seed_urls)
            has_cluster = bool(self.cluster_secret)

        for p in peers_copy:
            if p.url:
                known_urls.add(p.url)
                tasks.append(self._gossip_with_url(p.url, peer=p))
        if has_cluster:
            for s_url in seeds_copy:
                if s_url and s_url not in known_urls:
                    tasks.append(self._gossip_with_url(s_url, peer=None))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # --- Optional LAN UDP Auto-Discovery ---

    def _build_lan_beacon(self) -> bytes:
        ts = int(time.time())
        body = f"{self.relay_id}\n{self.advertise_url}\n{ts}"
        sig = hmac.new(self.cluster_secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
        return json.dumps(
            {
                "proto": "swarmunity-mesh-lan/1",
                "relay_id": self.relay_id,
                "advertise_url": self.advertise_url,
                "ts": ts,
                "sig": sig,
            },
            ensure_ascii=False,
        ).encode("utf-8")

    def ingest_lan_beacon(self, raw: bytes) -> bool:
        """Verify and ingest a LAN UDP beacon packet. Returns True if a new/updated peer was accepted."""
        if not self.enabled or not self.cluster_secret:
            return False
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            return False
        if not isinstance(obj, dict) or obj.get("proto") != "swarmunity-mesh-lan/1":
            return False
        rid = sanitize_relay_id(str(obj.get("relay_id") or ""))
        adv_url = normalize_peer_url(str(obj.get("advertise_url") or ""))
        sig = str(obj.get("sig") or "").strip().lower()
        try:
            ts = int(obj.get("ts") or 0)
        except Exception:
            return False
        if not rid or rid == self.relay_id or not adv_url or adv_url == self.advertise_url or not sig:
            return False
        if abs(time.time() - ts) > _MAX_CLOCK_SKEW_SEC:
            return False

        body = f"{rid}\n{adv_url}\n{ts}"
        expected = hmac.new(self.cluster_secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return False

        is_new = False
        with self._lock:
            existing = self._peers.get(rid)
            if existing is None:
                self._peers[rid] = PeerRecord(
                    relay_id=rid,
                    url=adv_url,
                    source="lan",
                    trust_scope="cluster",
                )
                is_new = True
            elif existing.source == "lan" and existing.url != adv_url:
                existing.url = adv_url
                is_new = True
        if is_new:
            self.notify_dirty()
        return True

    def _lan_udp_loop(self) -> None:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except Exception:
                pass
            sock.bind(("", self.lan_port))
            sock.settimeout(1.0)
        except Exception:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            return

        last_bcast = 0.0
        try:
            while not self._lan_stop.is_set():
                now = time.time()
                if now - last_bcast >= max(5.0, self.gossip_interval_sec):
                    last_bcast = now
                    try:
                        pkt = self._build_lan_beacon()
                        sock.sendto(pkt, ("255.255.255.255", self.lan_port))
                    except Exception:
                        pass
                try:
                    data, _addr = sock.recvfrom(4096)
                    if data:
                        self.ingest_lan_beacon(data)
                except socket.timeout:
                    continue
                except Exception:
                    continue
        finally:
            try:
                sock.close()
            except Exception:
                pass

    # --- Lifecycle & Status ---

    def notify_dirty(self) -> None:
        """Request an immediate (debounced) gossip push after local node/room changes."""
        if not self.enabled:
            return
        now = time.time()
        with self._lock:
            if now - self._last_dirty_notify < 0.5:
                return
            self._last_dirty_notify = now
            loop = self._loop
            evt = self._dirty_event
        if loop is not None and evt is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(evt.set)
            except Exception:
                pass

    async def _gossip_loop(self) -> None:
        assert self._dirty_event is not None
        # Initial quick bootstrap sync
        try:
            await self.sync_once()
        except Exception:
            pass
        while True:
            try:
                await asyncio.wait_for(self._dirty_event.wait(), timeout=self.gossip_interval_sec)
                self._dirty_event.clear()
                # Small coalesce window so rapid bursts (e.g. startup tunnel connects) batch cleanly
                await asyncio.sleep(0.25)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                break
            try:
                await self.sync_once()
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    async def start(self) -> None:
        if not self.enabled:
            return
        self._loop = asyncio.get_running_loop()
        self._dirty_event = asyncio.Event()
        if self._gossip_task is None or self._gossip_task.done():
            self._gossip_task = asyncio.create_task(self._gossip_loop())
        if self.lan_discovery and (self._lan_thread is None or not self._lan_thread.is_alive()):
            self._lan_stop.clear()
            self._lan_thread = threading.Thread(
                target=self._lan_udp_loop,
                name="swarmunity-relay-lan-discovery",
                daemon=True,
            )
            self._lan_thread.start()

    async def stop(self) -> None:
        self._lan_stop.set()
        if self._gossip_task is not None and not self._gossip_task.done():
            self._gossip_task.cancel()
            try:
                await self._gossip_task
            except BaseException:
                pass
        self._gossip_task = None
        if self._lan_thread is not None and self._lan_thread.is_alive():
            self._lan_thread.join(timeout=2.0)
        self._lan_thread = None

    def get_status(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            peers_out: list[dict[str, Any]] = []
            online_cnt = 0
            for p in sorted(self._peers.values(), key=lambda x: x.relay_id):
                alive = p.is_alive(now, self.peer_ttl_sec)
                if alive:
                    online_cnt += 1
                peers_out.append(
                    {
                        "relay_id": p.relay_id,
                        "url": p.url,
                        "source": p.source,
                        "trust_scope": p.trust_scope,
                        "online": alive,
                        "last_seen_ago_sec": round(now - p.last_seen, 1) if p.last_seen > 0 else None,
                        "nodes_count": len(p.nodes),
                        "online_nodes_count": sum(1 for v in p.nodes.values() if v),
                        "collab_rooms_count": len(p.collab_rooms),
                        "last_error": p.last_error,
                    }
                )
            return {
                "enabled": self.enabled,
                "relay_id": self.relay_id,
                "public_host": self.public_host,
                "advertise_url": self.advertise_url,
                "cluster_mode": bool(self.cluster_secret),
                "lan_discovery": self.lan_discovery,
                "lan_port": self.lan_port if self.lan_discovery else None,
                "gossip_interval_sec": self.gossip_interval_sec,
                "peer_ttl_sec": self.peer_ttl_sec,
                "peers_online": online_cnt,
                "peers_total": len(peers_out),
                "peers": peers_out,
            }
