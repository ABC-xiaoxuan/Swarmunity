"""Collaborative Session Manager (3721-side) for Swarmunity.

Every managed session operates in one of two modes:
  - `solo`   (普通 / 单独 Session): default private session, zero overhead.
  - `collab` (协作 Session): shareable single-session room via public Relay,
             every user message is prefixed with `<speaker>：`.

Whenever a session switches mode (`solo <-> collab`), a concise mode-transition
record is appended at the end of the session context (both displayed in the UI
timeline and injected once into the next LLM prompt so the agent knows the new
mode without wasting an extra turn).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .config import BASE_DIR, DATA_DIR
from .lang import is_english

COLLAB_STATE_FILE = DATA_DIR / "collab_sessions.json"

MODE_TO_COLLAB_TITLE = "🔀 已转换为协作 Session"
MODE_TO_COLLAB_DESC = (
    "当前会话已切换为多人协作模式，多位协作者可共同参与对话；后续每条用户发言将自动附带「发言人：」署名，请结合各位协作者的意见协同推进。"
)
MODE_TO_SOLO_TITLE = "👤 已转换为普通 Session"
MODE_TO_SOLO_DESC = (
    "已结束多人协作（原共享链接已立即失效），恢复为单人普通会话；后续发言不再附带协作署名。"
)

_LLM_TRANSITION_START = "[Swarmunity 模式切换通知]"
_LLM_TRANSITION_END = "[/Swarmunity 模式切换通知]"
_LLM_TRANSITION_RE = re.compile(
    r"^\[Swarmunity 模式切换通知\][\s\S]*?\[/Swarmunity 模式切换通知\]\s*",
    re.MULTILINE,
)
_SPEAKER_PREFIX_RE = re.compile(r"^([^：\n]{1,32})：([\s\S]*)$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _transition_preambles(transition: dict[str, Any]) -> tuple[str, str]:
    detail = transition.get("detail") or ""
    zh_mode = "协作 Session" if transition.get("to_mode") == "collab" else "普通 Session"
    en_mode = "Collaborative Session" if transition.get("to_mode") == "collab" else "Solo Session"
    zh = (
        f"{_LLM_TRANSITION_START}\n"
        f"本会话已转换为「{zh_mode}」。\n"
        f"模式说明：{detail}\n"
        f"{_LLM_TRANSITION_END}\n\n"
    )
    en = (
        f"{_LLM_TRANSITION_START}\n"
        f"This session has switched to [{en_mode}].\n"
        f"Note: {detail}\n"
        f"{_LLM_TRANSITION_END}\n\n"
    )
    return zh, en


def _confirmed_replay_boundary(transition: dict[str, Any], messages: list[dict[str, Any]]) -> bool:
    # Replayed Codex turns can have new IDs. Never trust a saved position alone.
    count = transition.get("after_msg_count")
    if type(count) is not int or not 0 < count < len(messages) or not transition.get("injected_into_llm"):
        return False
    first = messages[count]
    first_text = str(first.get("text") or "")
    if first.get("role") != "user" or not any(first_text.startswith(p) for p in _transition_preambles(transition)):
        return False
    try:
        switch = datetime.fromisoformat(transition["ts"].replace("Z", "+00:00"))
        if switch.tzinfo is None:
            return False
        for index, msg in enumerate(messages):
            timestamp = datetime.fromisoformat(msg["created_at"].replace("Z", "+00:00"))
            if timestamp == switch or (timestamp < switch) != (index < count):
                return False
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    return True


def strip_llm_transition_preamble(text: str) -> str:
    """Strip internal mode-switch LLM preamble from user bubble display (rendered via divider card instead)."""
    raw = str(text or "")
    if _LLM_TRANSITION_START not in raw:
        return raw
    return _LLM_TRANSITION_RE.sub("", raw).strip()


def _load_local_relay_config(relay_cfg_path: Path | None = None) -> dict[str, str]:
    p = relay_cfg_path or (BASE_DIR / "relay.json")
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        return {
            "relay_url": str(raw.get("relay_url") or "").strip().rstrip("/"),
            "node_id": str(raw.get("node_id") or "").strip(),
            "tunnel_secret": str(raw.get("tunnel_secret") or "").strip(),
        }
    except Exception:
        return {}


class CollabManager:
    """Manages solo/collab session modes, mode-transition markers, speaker prefixes, and Relay room sync."""

    def __init__(
        self,
        *,
        state_file: Path | None = None,
        relay_cfg_path: Path | None = None,
    ) -> None:
        self._state_file = state_file or COLLAB_STATE_FILE
        self._relay_cfg_path = relay_cfg_path
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._joined_cache: list[dict[str, Any]] = []
        self._joined_cache_ts: float = 0.0
        self._load()

    def _load(self) -> None:
        with self._lock:
            self._sessions = {}
            if not self._state_file.is_file():
                return
            try:
                raw = json.loads(self._state_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    sess = raw.get("sessions")
                    if isinstance(sess, dict):
                        self._sessions = {str(k): v for k, v in sess.items() if isinstance(v, dict)}
            except Exception:
                self._sessions = {}

    def _save_locked(self) -> None:
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_file.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"sessions": self._sessions, "updated_at": _utc_now_iso()}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, self._state_file)

    def _default_host_name(self) -> str:
        rc = _load_local_relay_config(self._relay_cfg_path)
        return rc.get("node_id") or "房主"

    def _public_record(self, work_id: str, rec: dict[str, Any] | None) -> dict[str, Any]:
        if not rec:
            return {
                "work_id": work_id,
                "mode": "solo",
                "room_token": "",
                "share_url": "",
                "host_name": self._default_host_name(),
                "allowed_nodes": [],
                "relay_synced": False,
                "relay_error": "",
                "transitions_count": 0,
            }
        return {
            "work_id": work_id,
            "mode": str(rec.get("mode") or "solo"),
            "room_token": str(rec.get("room_token") or ""),
            "share_url": str(rec.get("share_url") or ""),
            "host_name": str(rec.get("host_name") or self._default_host_name()),
            "allowed_nodes": list(rec.get("allowed_nodes") or []),
            "relay_synced": bool(rec.get("relay_synced", False)),
            "relay_error": str(rec.get("relay_error") or ""),
            "transitions_count": len(rec.get("transitions") or []),
        }

    def guest_messages(self, work_id, messages, *, complete_history=False):
        with self._lock:
            rec = self._sessions.get(work_id) or {}
            transitions = rec.get("transitions") or []
            if rec.get("mode") != "collab" or not rec.get("relay_synced") or not rec.get("allowed_nodes") or not transitions:
                return []
            latest = transitions[-1]
            if latest.get("to_mode") != "collab":
                return []
            anchor = latest.get("after_msg_id")
            if anchor:
                matches = sum(m.get("id") == anchor for m in messages)
                if matches > 1 or (not matches and not (complete_history and _confirmed_replay_boundary(latest, messages))):
                    return []
            elif latest.get("after_msg_count"):
                return []
            visible = self.inject_transitions_into_messages(work_id, messages)
            boundary = next(
                (i for i, m in enumerate(visible) if m.get("role") == "mode_switch" and m.get("id") == latest["id"]),
                None,
            )
            if boundary is None:
                return []
            return [
                {k: m[k] for k in ("id", "role", "text", "speaker", "created_at", "streaming") if k in m}
                for m in visible[boundary + 1 :]
                if m.get("role") in ("user", "assistant")
            ]

    def get_session(self, work_id: str) -> dict[str, Any]:
        wid = str(work_id or "").strip()
        with self._lock:
            return self._public_record(wid, self._sessions.get(wid))

    def is_collab(self, work_id: str) -> bool:
        wid = str(work_id or "").strip()
        with self._lock:
            rec = self._sessions.get(wid)
            return bool(rec and rec.get("mode") == "collab")

    def list_collab_map(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                wid: self._public_record(wid, rec)
                for wid, rec in self._sessions.items()
                if rec.get("mode") == "collab"
            }

    def fetch_joined_rooms(self, *, force: bool = False) -> list[dict[str, Any]]:
        """Fetch external collab rooms this node has joined from the configured public Relay."""
        import time as _time

        now = _time.monotonic()
        with self._lock:
            if not force and self._joined_cache_ts > 0 and (now - self._joined_cache_ts) < 8.0:
                return [dict(x) for x in self._joined_cache]

        rc = _load_local_relay_config(self._relay_cfg_path)
        relay_url = rc.get("relay_url") or ""
        node_id = rc.get("node_id") or ""
        secret = rc.get("tunnel_secret") or ""
        if not relay_url or not node_id or not secret:
            return []

        try:
            with httpx.Client(trust_env=False, timeout=5.0) as client:
                r = client.get(
                    f"{relay_url}/api/relay-collab/joined",
                    headers={
                        "X-Zhongling-Node-Id": node_id,
                        "X-Zhongling-Tunnel-Secret": secret,
                    },
                )
            if r.status_code != 200:
                return [dict(x) for x in self._joined_cache]
            raw_rooms = r.json().get("rooms") or []
            out: list[dict[str, Any]] = []
            for it in raw_rooms:
                if not isinstance(it, dict) or not it.get("token"):
                    continue
                tok = str(it["token"])
                out.append({**it, "share_url": f"{relay_url}/room/{tok}"})
            with self._lock:
                self._joined_cache = out
                self._joined_cache_ts = _time.monotonic()
            return [dict(x) for x in out]
        except Exception:
            with self._lock:
                return [dict(x) for x in self._joined_cache]

    def remove_joined_room(self, token: str) -> bool:
        clean_tok = str(token or "").strip().lower()
        rc = _load_local_relay_config(self._relay_cfg_path)
        relay_url = rc.get("relay_url") or ""
        node_id = rc.get("node_id") or ""
        secret = rc.get("tunnel_secret") or ""
        with self._lock:
            self._joined_cache = [x for x in self._joined_cache if str(x.get("token") or "") != clean_tok]
            self._joined_cache_ts = 0.0
        if not relay_url or not node_id or not secret or not clean_tok:
            return False
        try:
            with httpx.Client(trust_env=False, timeout=6.0) as client:
                r = client.delete(
                    f"{relay_url}/api/relay-collab/joined/{clean_tok}",
                    headers={
                        "X-Zhongling-Node-Id": node_id,
                        "X-Zhongling-Tunnel-Secret": secret,
                    },
                )
            return r.status_code < 400
        except Exception:
            return False

    def fetch_external_room_state(self, token: str, limit: int = 120) -> tuple[int, dict[str, Any]]:
        clean_tok = str(token or "").strip().lower()
        rc = _load_local_relay_config(self._relay_cfg_path)
        relay_url = rc.get("relay_url") or ""
        node_id = rc.get("node_id") or ""
        secret = rc.get("tunnel_secret") or ""
        if not relay_url or not node_id or not secret:
            return 503, {"detail": "未配置 relay.json，无法在本地读取外部协作房间"}
        try:
            with httpx.Client(trust_env=False, timeout=20.0) as client:
                r = client.get(
                    f"{relay_url}/api/room/{clean_tok}/state",
                    params={"limit": max(10, min(int(limit or 120), 200))},
                    headers={
                        "X-Zhongling-Node-Id": node_id,
                        "X-Zhongling-Tunnel-Secret": secret,
                    },
                )
            try:
                data = r.json()
            except Exception:
                data = {"detail": r.text[:200] or f"HTTP {r.status_code}"}
            return r.status_code, data if isinstance(data, dict) else {"detail": str(data)[:200]}
        except Exception as exc:
            return 503, {"detail": f"连接中继失败：{exc}"}

    def send_external_room_message(self, token: str, prompt: str, sender: str = "") -> tuple[int, dict[str, Any]]:
        clean_tok = str(token or "").strip().lower()
        rc = _load_local_relay_config(self._relay_cfg_path)
        relay_url = rc.get("relay_url") or ""
        node_id = rc.get("node_id") or ""
        secret = rc.get("tunnel_secret") or ""
        if not relay_url or not node_id or not secret:
            return 503, {"detail": "未配置 relay.json，无法在本地发送到外部协作房间"}
        try:
            with httpx.Client(trust_env=False, timeout=30.0) as client:
                r = client.post(
                    f"{relay_url}/api/room/{clean_tok}/send",
                    headers={
                        "X-Zhongling-Node-Id": node_id,
                        "X-Zhongling-Tunnel-Secret": secret,
                    },
                    json={"prompt": prompt, "sender": sender or node_id},
                )
            try:
                data = r.json()
            except Exception:
                data = {"detail": r.text[:200] or f"HTTP {r.status_code}"}
            return r.status_code, data if isinstance(data, dict) else {"detail": str(data)[:200]}
        except Exception as exc:
            return 503, {"detail": f"连接中继失败：{exc}"}

    def _sync_relay_room(
        self,
        *,
        action: str,
        token: str,
        work_id: str = "",
        title: str = "",
        allowed_nodes: list[str] | None = None,
    ) -> tuple[bool, str, str]:
        """Register or revoke a room on the configured public Relay (best-effort, non-fatal if offline)."""
        rc = _load_local_relay_config(self._relay_cfg_path)
        relay_url = rc.get("relay_url") or ""
        node_id = rc.get("node_id") or ""
        secret = rc.get("tunnel_secret") or ""
        if not relay_url or not node_id or not secret:
            return False, "", "未配置 relay.json（仅本地协作模式已生效，配好中继后可生成外网协作链接）"

        headers = {
            "X-Zhongling-Node-Id": node_id,
            "X-Zhongling-Tunnel-Secret": secret,
        }
        try:
            with httpx.Client(trust_env=False, timeout=10.0) as client:
                if action == "upsert":
                    r = client.post(
                        f"{relay_url}/api/relay-collab/rooms",
                        headers=headers,
                        json={
                            "token": token,
                            "work_id": work_id,
                            "title": title,
                            "allowed_nodes": allowed_nodes or [],
                        },
                    )
                    if r.status_code >= 400:
                        return False, "", f"同步中继房间失败 (HTTP {r.status_code}): {r.text[:160]}"
                    return True, f"{relay_url}/room/{token}", ""
                if action == "delete" and token:
                    r = client.delete(
                        f"{relay_url}/api/relay-collab/rooms/{token}",
                        headers=headers,
                    )
                    if r.status_code >= 400 and r.status_code != 404:
                        return False, "", f"撤销中继房间失败 (HTTP {r.status_code})"
                    return True, "", ""
        except Exception as exc:
            return False, "", f"连接中继同步房间失败：{exc}"
        return False, "", ""

    def set_mode(
        self,
        work_id: str,
        *,
        mode: str,
        title: str = "",
        host_name: str = "",
        allowed_nodes: list[str] | None = None,
        after_msg_id: str = "",
        after_msg_count: int = 0,
        sync_relay: bool = True,
    ) -> dict[str, Any]:
        wid = str(work_id or "").strip()
        if not wid:
            raise ValueError("缺少 work_id")
        target_mode = str(mode or "").strip().lower()
        if target_mode not in ("solo", "collab"):
            raise ValueError("会话模式仅支持 solo（普通）或 collab（协作）")

        clean_allowed = [
            str(x).strip()
            for x in (allowed_nodes if allowed_nodes is not None else [])
            if str(x).strip()
        ]

        old_token_to_revoke = ""
        token_to_upsert = ""
        effective_allowed: list[str] = []

        with self._lock:
            rec = self._sessions.get(wid)
            if rec is None:
                rec = {
                    "work_id": wid,
                    "mode": "solo",
                    "room_token": "",
                    "share_url": "",
                    "host_name": self._default_host_name(),
                    "allowed_nodes": [],
                    "relay_synced": False,
                    "relay_error": "",
                    "transitions": [],
                    "updated_at": _utc_now_iso(),
                }
                self._sessions[wid] = rec

            prev_mode = str(rec.get("mode") or "solo")
            if host_name.strip():
                rec["host_name"] = host_name.strip()[:40]
            if allowed_nodes is not None:
                rec["allowed_nodes"] = clean_allowed
            effective_allowed = list(rec.get("allowed_nodes") or [])

            if target_mode != prev_mode:
                tr_id = f"tr_{secrets.token_hex(6)}"
                if target_mode == "collab":
                    rec["mode"] = "collab"
                    rec["room_token"] = f"rm_{secrets.token_hex(8)}"
                    token_to_upsert = rec["room_token"]
                    tr = {
                        "id": tr_id,
                        "to_mode": "collab",
                        "title": MODE_TO_COLLAB_TITLE,
                        "detail": MODE_TO_COLLAB_DESC,
                        "after_msg_id": str(after_msg_id or ""),
                        "after_msg_count": max(0, int(after_msg_count or 0)),
                        "ts": _utc_now_iso(),
                        "injected_into_llm": False,
                    }
                else:
                    old_token_to_revoke = str(rec.get("room_token") or "")
                    rec["mode"] = "solo"
                    rec["room_token"] = ""
                    rec["share_url"] = ""
                    rec["relay_synced"] = False
                    rec["relay_error"] = ""
                    tr = {
                        "id": tr_id,
                        "to_mode": "solo",
                        "title": MODE_TO_SOLO_TITLE,
                        "detail": MODE_TO_SOLO_DESC,
                        "after_msg_id": str(after_msg_id or ""),
                        "after_msg_count": max(0, int(after_msg_count or 0)),
                        "ts": _utc_now_iso(),
                        "injected_into_llm": False,
                    }
                transitions = list(rec.get("transitions") or [])
                transitions.append(tr)
                rec["transitions"] = transitions[-40:]
            elif target_mode == "collab":
                if not rec.get("room_token"):
                    rec["room_token"] = f"rm_{secrets.token_hex(8)}"
                token_to_upsert = str(rec["room_token"])

            rec["updated_at"] = _utc_now_iso()
            self._save_locked()

        # Perform network sync outside the lock
        if sync_relay:
            if token_to_upsert:
                ok, share_url, err = self._sync_relay_room(
                    action="upsert",
                    token=token_to_upsert,
                    work_id=wid,
                    title=title,
                    allowed_nodes=effective_allowed,
                )
                with self._lock:
                    cur = self._sessions.get(wid)
                    if cur and cur.get("room_token") == token_to_upsert:
                        cur["relay_synced"] = ok
                        cur["share_url"] = share_url
                        cur["relay_error"] = err
                        self._save_locked()
            elif old_token_to_revoke:
                self._sync_relay_room(action="delete", token=old_token_to_revoke)

        return self.get_session(wid)

    def prepare_outbound_prompt(
        self,
        work_id: str,
        raw_prompt: str,
        *,
        sender_name: str = "",
        is_host: bool = True,
    ) -> tuple[str, list[str]]:
        """Format outbound prompt with speaker prefix (in collab mode) and any pending mode-transition preamble.

        Returns `(formatted_prompt, pending_transition_ids_to_mark_injected)`.
        """
        wid = str(work_id or "").strip()
        text = str(raw_prompt or "").strip()
        with self._lock:
            rec = self._sessions.get(wid)
            if rec is None:
                return text, []

            mode = str(rec.get("mode") or "solo")
            pending_trs = [
                t for t in (rec.get("transitions") or []) if isinstance(t, dict) and not t.get("injected_into_llm")
            ]
            pending_ids = [str(t.get("id") or "") for t in pending_trs if t.get("id")]

            en = is_english()
            if mode == "collab" and text:
                speaker = sender_name.strip() or (
                    str(rec.get("host_name") or self._default_host_name())
                    if is_host
                    else ("Collaborator" if en else "协作者")
                )
                if not (text.startswith(f"{speaker}：") or text.startswith(f"{speaker}:")):
                    text = f"{speaker}: {text}" if en else f"{speaker}：{text}"

            if not pending_trs:
                return text, []

            # Use the latest un-injected transition so back-to-back toggles stay concise
            latest = pending_trs[-1]
            if en:
                mode_name = "Collaborative Session" if latest.get("to_mode") == "collab" else "Solo Session"
                preamble = (
                    f"{_LLM_TRANSITION_START}\n"
                    f"This session has switched to [{mode_name}].\n"
                    f"Note: {latest.get('detail') or ''}\n"
                    f"{_LLM_TRANSITION_END}\n\n"
                )
            else:
                mode_name = "协作 Session" if latest.get("to_mode") == "collab" else "普通 Session"
                preamble = (
                    f"{_LLM_TRANSITION_START}\n"
                    f"本会话已转换为「{mode_name}」。\n"
                    f"模式说明：{latest.get('detail') or ''}\n"
                    f"{_LLM_TRANSITION_END}\n\n"
                )
            return f"{preamble}{text}" if text else preamble.strip(), pending_ids

    def mark_transitions_injected(self, work_id: str, transition_ids: list[str]) -> None:
        if not transition_ids:
            return
        id_set = set(transition_ids)
        wid = str(work_id or "").strip()
        with self._lock:
            rec = self._sessions.get(wid)
            if not rec:
                return
            changed = False
            for t in rec.get("transitions") or []:
                if isinstance(t, dict) and str(t.get("id") or "") in id_set and not t.get("injected_into_llm"):
                    t["injected_into_llm"] = True
                    changed = True
            if changed:
                self._save_locked()

    def inject_transitions_into_messages(
        self,
        work_id: str,
        messages: list[dict[str, Any]],
        *,
        total_messages: int | None = None,
    ) -> list[dict[str, Any]]:
        """Splice mode-switch divider records into the message timeline and clean LLM preambles from user bubbles.

        When `messages` is a paginated tail slice (`limit < total_messages`), transitions that happened
        before the slice window are NOT teleported into or appended to the tail — instead they only
        determine the initial `in_collab` state at the start of the visible window so speaker headers
        stay accurate.
        """
        wid = str(work_id or "").strip()
        with self._lock:
            rec = self._sessions.get(wid)
            transitions = [dict(t) for t in (rec.get("transitions") or [])] if rec else []

        cleaned: list[dict[str, Any]] = []
        for m in messages or []:
            if isinstance(m, dict) and m.get("role") == "user" and _LLM_TRANSITION_START in str(m.get("text") or ""):
                m_copy = dict(m)
                m_copy["text"] = strip_llm_transition_preamble(str(m.get("text") or ""))
                cleaned.append(m_copy)
            else:
                cleaned.append(m)

        if not transitions:
            return cleaned

        n = len(cleaned)
        offset = max(0, int(total_messages) - n) if (total_messages is not None and int(total_messages) > n) else 0
        first_msg_ts = str(cleaned[0].get("created_at") or "") if (n > 0 and isinstance(cleaned[0], dict)) else ""

        # Place each transition immediately after its anchor message id, or fallback by global count / tail
        by_anchor_id: dict[str, list[dict[str, Any]]] = {}
        unanchored: list[tuple[int, dict[str, Any]]] = []
        known_ids = {str(m.get("id") or "") for m in cleaned if isinstance(m, dict) and m.get("id")}
        initial_in_collab = False

        for tr in transitions:
            aid = str(tr.get("after_msg_id") or "")
            to_mode = str(tr.get("to_mode") or "solo")
            tr_ts = str(tr.get("ts") or "")
            card = {
                "id": str(tr.get("id") or ""),
                "role": "mode_switch",
                "to_mode": to_mode,
                "title": str(tr.get("title") or ""),
                "detail": str(tr.get("detail") or ""),
                "text": f"{tr.get('title') or ''} — {tr.get('detail') or ''}".strip(" —"),
                "ts": tr_ts,
            }
            if aid and aid in known_ids:
                by_anchor_id.setdefault(aid, []).append(card)
                continue

            cnt = int(tr.get("after_msg_count") or 0)
            # If this is a paginated tail slice and the transition occurred strictly before the window,
            # carry forward its mode into `initial_in_collab` and do NOT render it inside/after this slice.
            if offset > 0 and cnt < offset:
                initial_in_collab = to_mode == "collab"
                continue
            # Extra safeguard when `total_messages` wasn't passed: if an unanchored transition's timestamp
            # is strictly older than the first visible message, treat it as pre-window too.
            if offset == 0 and total_messages is None and first_msg_ts and tr_ts and tr_ts < first_msg_ts and cnt > 0:
                initial_in_collab = to_mode == "collab"
                continue

            rel_idx = cnt - offset
            unanchored.append((rel_idx, card))

        out: list[dict[str, Any]] = []
        unanchored_by_idx: dict[int, list[dict[str, Any]]] = {}
        tail_cards: list[dict[str, Any]] = []
        for rel_idx, card in unanchored:
            if 0 <= rel_idx <= n:
                unanchored_by_idx.setdefault(rel_idx, []).append(card)
            else:
                tail_cards.append(card)

        if 0 in unanchored_by_idx:
            out.extend(unanchored_by_idx[0])

        for idx, m in enumerate(cleaned, start=1):
            out.append(m)
            mid = str(m.get("id") or "") if isinstance(m, dict) else ""
            if mid and mid in by_anchor_id:
                out.extend(by_anchor_id[mid])
            if idx in unanchored_by_idx:
                out.extend(unanchored_by_idx[idx])

        if tail_cards:
            out.extend(tail_cards)

        # Extract `speaker` header field ONLY for user messages sent while in `collab` mode
        in_collab = initial_in_collab
        final_out: list[dict[str, Any]] = []
        for item in out:
            if not isinstance(item, dict):
                final_out.append(item)
                continue
            if item.get("role") == "mode_switch":
                in_collab = item.get("to_mode") == "collab"
                final_out.append(item)
                continue
            if in_collab and item.get("role") == "user":
                raw_txt = str(item.get("text") or "")
                m = _SPEAKER_PREFIX_RE.match(raw_txt)
                if m:
                    item_copy = dict(item)
                    item_copy["speaker"] = m.group(1).strip()
                    item_copy["text"] = m.group(2).lstrip()
                    final_out.append(item_copy)
                    continue
            final_out.append(item)
        return final_out
