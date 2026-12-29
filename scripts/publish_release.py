"""One-click OTA Release Publisher for Zhongling (钟灵).

Packs the current tested `zhongling/`, `web/`, `run.py`, and `requirements.txt`
into a verified `.tar.gz` release bundle (NEVER including `data/`, `relay.json`,
or secrets), writes local `release_info.json`, and atomically publishes
`latest.tar.gz` + `manifest.json` to the public VPS Relay (`/opt/zhongling/releases/`).

Usage:
    python scripts/publish_release.py --notes "本次更新说明"
    python scripts/publish_release.py --build --notes "重新构建前端并发布"
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parent.parent


def _load_publish_config() -> dict:
    p = ROOT / "publish.local.json"
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _default_version() -> str:
    return datetime.now().strftime("%Y.%m.%d-%H%M")


def _build_frontend() -> None:
    dist_dir = ROOT / "web" / "dist"
    if dist_dir.exists():
        shutil.rmtree(dist_dir)
    npm = "npm.cmd" if os.name == "nt" else "npm"
    print("  🔨 正在编译前端静态包 (npm run build)...")
    res = subprocess.run([npm, "run", "build"], cwd=str(ROOT / "frontend"))
    if res.returncode != 0:
        raise RuntimeError(f"npm run build 失败 (rc={res.returncode})")


def _compile_check() -> None:
    py_files = [str(p) for p in sorted((ROOT / "zhongling").rglob("*.py")) if "__pycache__" not in p.parts]
    py_files.append(str(ROOT / "run.py"))
    res = subprocess.run([sys.executable, "-m", "py_compile", *py_files], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Python 语法预检失败:\n{res.stderr or res.stdout}")


def _pack_bundle(version: str, notes: str) -> tuple[bytes, dict]:
    if not (ROOT / "web" / "index.html").is_file() or not (ROOT / "web" / "dist").is_dir():
        raise RuntimeError("缺少 web/index.html 或 web/dist/，请加 --build 先编译前端")

    published_at = _utc_now_iso()
    buf = io.BytesIO()
    file_count = 0

    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        def _add_file(src: Path, arcname: str) -> None:
            nonlocal file_count
            info = tarfile.TarInfo(name=arcname)
            raw = src.read_bytes()
            info.size = len(raw)
            info.mtime = int(src.stat().st_mtime)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(raw))
            file_count += 1

        # 1. zhongling/*.py
        for p in sorted((ROOT / "zhongling").rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            _add_file(p, p.relative_to(ROOT).as_posix())

        # 2. web/* (index.html, dist/*, login.html, styles.css, assets/*)
        for p in sorted((ROOT / "web").rglob("*")):
            if not p.is_file():
                continue
            _add_file(p, p.relative_to(ROOT).as_posix())

        # 3. run.py + requirements.txt
        for fname in ("run.py", "requirements.txt"):
            p = ROOT / fname
            if p.is_file():
                _add_file(p, fname)

    tar_bytes = buf.getvalue()
    sha256 = hashlib.sha256(tar_bytes).hexdigest()
    manifest = {
        "version": version,
        "sha256": sha256,
        "size": len(tar_bytes),
        "file_count": file_count,
        "published_at": published_at,
        "notes": notes,
    }
    return tar_bytes, manifest


def _build_ssh_opts(
    *,
    ssh_key: str = "",
    known_hosts: str = "",
    proxy_jump: str = "",
    proxy_key: str = "",
    strict_host_key: str = "accept-new",
) -> list[str]:
    ssh_opts = ["-o", f"StrictHostKeyChecking={strict_host_key or 'accept-new'}", "-o", "ConnectTimeout=12"]
    if known_hosts:
        kh = Path(os.path.expandvars(os.path.expanduser(known_hosts)))
        if kh.is_file():
            ssh_opts = ["-o", f"UserKnownHostsFile={kh}", *ssh_opts]
    resolved_key = ""
    if ssh_key:
        key = Path(os.path.expandvars(os.path.expanduser(ssh_key)))
        if key.is_file():
            resolved_key = str(key)
            ssh_opts = ["-i", resolved_key, "-o", "IdentitiesOnly=yes", *ssh_opts]
    if proxy_jump:
        pk = proxy_key or ssh_key
        pk_flag = ""
        if pk:
            pk_path = Path(os.path.expandvars(os.path.expanduser(pk)))
            if pk_path.is_file():
                pk_flag = f'-i "{pk_path}" -o IdentitiesOnly=yes '
        proxy_cmd = f'ssh {pk_flag}-o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -W %h:%p {proxy_jump}'
        ssh_opts = [*ssh_opts, "-o", f"ProxyCommand={proxy_cmd}"]
    return ssh_opts


def _upload_to_vps(
    tar_bytes: bytes,
    manifest: dict,
    host: str,
    user: str,
    port: int,
    releases_dir: str,
    ssh_key: str,
    known_hosts: str,
    also_sync_relay: bool,
    *,
    name: str = "",
    proxy_jump: str = "",
    proxy_key: str = "",
    strict_host_key: str = "accept-new",
) -> None:
    if not host or not user:
        raise RuntimeError("请先配置 publish.local.json（参考 publish.example.json）或传入 --host / --user")
    label = f"{name} ({host})" if name else host
    ssh_opts = _build_ssh_opts(
        ssh_key=ssh_key,
        known_hosts=known_hosts,
        proxy_jump=proxy_jump,
        proxy_key=proxy_key,
        strict_host_key=strict_host_key,
    )

    with tempfile.TemporaryDirectory(prefix="zl-publish-") as td:
        td_path = Path(td)
        tar_path = td_path / "latest.tar.gz"
        man_path = td_path / "manifest.json"
        tar_path.write_bytes(tar_bytes)
        man_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        print(f"  📤 正在上传代码包 ({len(tar_bytes) / 1024:.1f} KB, sha256={manifest['sha256'][:12]}) 到 {label}...")
        r1 = subprocess.run(
            ["scp", *ssh_opts, "-P", str(port), str(tar_path), str(man_path), f"{user}@{host}:/tmp/"],
            capture_output=True,
            text=True,
        )
        if r1.returncode != 0:
            raise RuntimeError(f"[{label}] scp 上传失败：{r1.stderr or r1.stdout}")

        extra_relay_cmd = ""
        if also_sync_relay:
            # Keep the relay, its room ledger, login/admin/collab pages in sync.
            relay_files = (
                "zhongling/chatgroup_common.py",
                "zhongling/chatgroup_media.py",
                "zhongling/chatgroup_policy.py",
                "zhongling/chatgroup_patrol.py",
                "zhongling/chatgroup_projects.py",
                "zhongling/chatgroup.py",
                "web/login.html",
                "web/collab_room.html",
                "web/relay_admin.html",
                "zhongling/relay.py",
            )
            r2 = subprocess.run(
                ["scp", *ssh_opts, "-P", str(port), *(str(ROOT / p) for p in relay_files), f"{user}@{host}:/tmp/"],
                capture_output=True,
                text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if r2.returncode != 0:
                raise RuntimeError(f"[{label}] scp 中继文件失败：{r2.stderr or r2.stdout}")
            for rel in relay_files:
                fname = Path(rel).name
                extra_relay_cmd += (
                    f"sudo install -m 644 /tmp/{fname} /opt/zhongling/{rel}\n"
                    f"if id zhongling >/dev/null 2>&1; then sudo chown zhongling:zhongling /opt/zhongling/{rel}; fi\n"
                    f"rm -f /tmp/{fname}\n"
                )
            extra_relay_cmd += "sudo systemctl restart zhongling-relay\n"

        remote_bash = f"""set -e
sudo mkdir -p {releases_dir}
sudo chmod 755 {releases_dir}
sudo mv /tmp/latest.tar.gz {releases_dir}/latest.tar.gz.new
sudo mv /tmp/manifest.json {releases_dir}/manifest.json.new
sudo chown root:root {releases_dir}/latest.tar.gz.new {releases_dir}/manifest.json.new
sudo chmod 644 {releases_dir}/latest.tar.gz.new {releases_dir}/manifest.json.new
sudo mv {releases_dir}/latest.tar.gz.new {releases_dir}/latest.tar.gz
sudo mv {releases_dir}/manifest.json.new {releases_dir}/manifest.json
{extra_relay_cmd}
ls -lh {releases_dir}/
"""
        r3 = subprocess.run(
            ["ssh", *ssh_opts, "-p", str(port), f"{user}@{host}", "tr -d '\\r' | bash -s"],
            input=remote_bash,
            text=True,
            capture_output=True,
        )
        if r3.returncode != 0:
            raise RuntimeError(f"[{label}] 远端发布落盘失败：{r3.stderr or r3.stdout}")
        print(r3.stdout.strip())


def _resolve_targets(cfg: dict, args: argparse.Namespace) -> list[dict]:
    """Resolve one or more relay upload targets from CLI flags or publish.local.json `targets`."""
    if args.host:
        return [
            {
                "name": "cli",
                "host": args.host,
                "user": args.user,
                "port": args.port,
                "ssh_key": args.ssh_key,
                "known_hosts": args.known_hosts,
                "releases_dir": args.releases_dir,
                "proxy_jump": args.proxy_jump,
                "proxy_key": args.proxy_key,
                "strict_host_key": "accept-new",
            }
        ]
    raw_targets = cfg.get("targets")
    if isinstance(raw_targets, list) and raw_targets:
        out: list[dict] = []
        only = {x.strip().lower() for x in (args.target or []) if x.strip()}
        for idx, t in enumerate(raw_targets):
            if not isinstance(t, dict) or not t.get("host"):
                continue
            tname = str(t.get("name") or f"target-{idx + 1}").strip()
            if only and tname.lower() not in only:
                continue
            out.append(
                {
                    "name": tname,
                    "host": str(t.get("host") or "").strip(),
                    "user": str(t.get("user") or cfg.get("vps_user") or "root").strip(),
                    "port": int(t.get("port") or cfg.get("vps_port") or 22),
                    "ssh_key": str(t.get("ssh_key") or cfg.get("ssh_key") or "").strip(),
                    "known_hosts": str(t.get("known_hosts") or "").strip(),
                    "releases_dir": str(t.get("releases_dir") or cfg.get("releases_dir") or "/opt/zhongling/releases").strip(),
                    "proxy_jump": str(t.get("proxy_jump") or "").strip(),
                    "proxy_key": str(t.get("proxy_key") or "").strip(),
                    "strict_host_key": str(t.get("strict_host_key") or "accept-new").strip(),
                }
            )
        if not out:
            raise RuntimeError("publish.local.json 的 targets 未匹配到任何发布目标")
        return out
    return [
        {
            "name": "default",
            "host": os.environ.get("SWARMUNITY_VPS_HOST") or str(cfg.get("vps_host") or ""),
            "user": args.user,
            "port": args.port,
            "ssh_key": args.ssh_key,
            "known_hosts": args.known_hosts,
            "releases_dir": args.releases_dir,
            "proxy_jump": args.proxy_jump,
            "proxy_key": args.proxy_key,
            "strict_host_key": "yes" if args.known_hosts else "accept-new",
        }
    ]


def main() -> None:
    cfg = _load_publish_config()
    parser = argparse.ArgumentParser(description="打包并发布 Swarmunity 公网 OTA 代码包到 VPS 中继（支持多中继同步）")
    parser.add_argument("--version", default="", help="版本号（默认 YYYY.MM.DD-HHMM）")
    parser.add_argument("--notes", default="", help="本次更新简述")
    parser.add_argument("--build", action="store_true", help="发布前先执行 npm run build")
    parser.add_argument("--sync-relay", action="store_true", help="顺带同步中继、群聊模块和登录页并重启中继")
    parser.add_argument("--target", action="append", default=[], help="仅发布到 publish.local.json 中指定名称的目标（可重复）")
    parser.add_argument("--host", default="", help="显式指定单台目标主机（覆盖 targets）")
    parser.add_argument("--user", default=os.environ.get("SWARMUNITY_VPS_USER") or cfg.get("vps_user", "root"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SWARMUNITY_VPS_PORT") or cfg.get("vps_port") or 22))
    parser.add_argument("--ssh-key", default=os.environ.get("SWARMUNITY_SSH_KEY") or cfg.get("ssh_key", ""))
    parser.add_argument("--known-hosts", default=os.environ.get("SWARMUNITY_KNOWN_HOSTS") or cfg.get("known_hosts", ""))
    parser.add_argument("--proxy-jump", default=os.environ.get("SWARMUNITY_PROXY_JUMP") or "")
    parser.add_argument("--proxy-key", default=os.environ.get("SWARMUNITY_PROXY_KEY") or "")
    parser.add_argument("--releases-dir", default=os.environ.get("SWARMUNITY_RELEASES_DIR") or cfg.get("releases_dir", "/opt/zhongling/releases"))
    args = parser.parse_args()

    targets = _resolve_targets(cfg, args)

    if args.build:
        _build_frontend()

    print("  🔍 正在执行 Python 语法预检...")
    _compile_check()

    ver = args.version.strip() or _default_version()
    tar_bytes, manifest = _pack_bundle(ver, args.notes.strip())
    for t in targets:
        _upload_to_vps(
            tar_bytes,
            manifest,
            host=t["host"],
            user=t["user"],
            port=t["port"],
            releases_dir=t["releases_dir"],
            ssh_key=t["ssh_key"],
            known_hosts=t["known_hosts"],
            also_sync_relay=args.sync_relay,
            name=t["name"],
            proxy_jump=t["proxy_jump"],
            proxy_key=t["proxy_key"],
            strict_host_key=t["strict_host_key"],
        )

    # Record local release_info.json so this node knows it matches the published build
    local_info = {
        "version": manifest["version"],
        "bundle_sha256": manifest["sha256"],
        "published_at": manifest["published_at"],
        "notes": manifest["notes"],
        "installed_at": _utc_now_iso(),
    }
    (ROOT / "release_info.json").write_text(
        json.dumps(local_info, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    target_names = ", ".join(t["name"] for t in targets)
    print(f"  ✅ 发布完成（{target_names}）！版本 {manifest['version']} ({manifest['file_count']} 个文件, {manifest['size'] / 1024:.1f} KB)")
    print("  📡 开启 auto_update 的远端节点将在空闲时自动拉取更新，也可在设置里一键更新。")


if __name__ == "__main__":
    main()
