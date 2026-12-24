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
) -> None:
    if not host or not user:
        raise RuntimeError("请先配置 publish.local.json（参考 publish.example.json）或传入 --host / --user")
    ssh_opts = ["-o", "StrictHostKeyChecking=yes"]
    if known_hosts:
        kh = Path(os.path.expandvars(os.path.expanduser(known_hosts)))
        if kh.is_file():
            ssh_opts = ["-o", f"UserKnownHostsFile={kh}", *ssh_opts]
    if ssh_key:
        key = Path(os.path.expandvars(os.path.expanduser(ssh_key)))
        if key.is_file():
            ssh_opts = ["-i", str(key), *ssh_opts]

    with tempfile.TemporaryDirectory(prefix="zl-publish-") as td:
        td_path = Path(td)
        tar_path = td_path / "latest.tar.gz"
        man_path = td_path / "manifest.json"
        tar_path.write_bytes(tar_bytes)
        man_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        print(f"  📤 正在上传代码包 ({len(tar_bytes) / 1024:.1f} KB, sha256={manifest['sha256'][:12]}) 到 {host}...")
        r1 = subprocess.run(
            ["scp", *ssh_opts, "-P", str(port), str(tar_path), str(man_path), f"{user}@{host}:/tmp/"],
            capture_output=True,
            text=True,
        )
        if r1.returncode != 0:
            raise RuntimeError(f"scp 上传失败：{r1.stderr or r1.stdout}")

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
                raise RuntimeError(f"scp 中继文件失败：{r2.stderr or r2.stdout}")
            for rel in relay_files:
                name = Path(rel).name
                extra_relay_cmd += (
                    f"sudo install -m 644 /tmp/{name} /opt/zhongling/{rel}\n"
                    f"if id zhongling >/dev/null 2>&1; then sudo chown zhongling:zhongling /opt/zhongling/{rel}; fi\n"
                    f"rm -f /tmp/{name}\n"
                )
            extra_relay_cmd += "sudo systemctl restart zhongling-relay\n"

        remote_bash = f"""set -e
sudo mkdir -p {releases_dir}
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
            raise RuntimeError(f"远端发布落盘失败：{r3.stderr or r3.stdout}")
        print(r3.stdout.strip())


def main() -> None:
    cfg = _load_publish_config()
    parser = argparse.ArgumentParser(description="打包并发布 Swarmunity 公网 OTA 代码包到 VPS 中继")
    parser.add_argument("--version", default="", help="版本号（默认 YYYY.MM.DD-HHMM）")
    parser.add_argument("--notes", default="", help="本次更新简述")
    parser.add_argument("--build", action="store_true", help="发布前先执行 npm run build")
    parser.add_argument("--sync-relay", action="store_true", help="顺带同步中继、群聊模块和登录页并重启中继")
    parser.add_argument("--host", default=os.environ.get("SWARMUNITY_VPS_HOST") or cfg.get("vps_host", ""))
    parser.add_argument("--user", default=os.environ.get("SWARMUNITY_VPS_USER") or cfg.get("vps_user", ""))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SWARMUNITY_VPS_PORT") or cfg.get("vps_port") or 22))
    parser.add_argument("--ssh-key", default=os.environ.get("SWARMUNITY_SSH_KEY") or cfg.get("ssh_key", ""))
    parser.add_argument("--known-hosts", default=os.environ.get("SWARMUNITY_KNOWN_HOSTS") or cfg.get("known_hosts", ""))
    parser.add_argument("--releases-dir", default=os.environ.get("SWARMUNITY_RELEASES_DIR") or cfg.get("releases_dir", "/opt/zhongling/releases"))
    args = parser.parse_args()

    if args.build:
        _build_frontend()

    print("  🔍 正在执行 Python 语法预检...")
    _compile_check()

    ver = args.version.strip() or _default_version()
    tar_bytes, manifest = _pack_bundle(ver, args.notes.strip())
    _upload_to_vps(
        tar_bytes,
        manifest,
        host=args.host,
        user=args.user,
        port=args.port,
        releases_dir=args.releases_dir,
        ssh_key=args.ssh_key,
        known_hosts=args.known_hosts,
        also_sync_relay=args.sync_relay,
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
    print(f"  ✅ 发布完成！版本 {manifest['version']} ({manifest['file_count']} 个文件, {manifest['size'] / 1024:.1f} KB)")
    print("  📡 开启 auto_update 的远端节点将在空闲时自动拉取更新，也可在设置里一键更新。")


if __name__ == "__main__":
    main()
