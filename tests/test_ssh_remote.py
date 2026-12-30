from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from zhongling.codex_backend import CodexSwarmBackend
from zhongling.models import ManagedRecord
from zhongling.ssh_hosts import (
    SshHostsManager,
    build_remote_engine_command,
    list_remote_dirs,
    normalize_ssh_host_entry,
    parse_ssh_config_aliases,
    probe_ssh_host,
)
from zhongling.swarm import OpenCodeSwarmBackend, SwarmManager


class TestSshHostsHelpers(unittest.TestCase):
    def test_normalize_rejects_flag_injection(self) -> None:
        with self.assertRaises(ValueError):
            normalize_ssh_host_entry({"target": "-oProxyCommand=evil"})
        with self.assertRaises(ValueError):
            normalize_ssh_host_entry({"target": "user@host with space"})
        with self.assertRaises(ValueError):
            normalize_ssh_host_entry({"target": "user@host", "port": 99999})

        norm = normalize_ssh_host_entry(
            {"label": "实验室 4090", "target": "swfly@10.0.0.8", "port": 2222, "default_cwd": "/home/swfly/work"}
        )
        self.assertEqual(norm["target"], "swfly@10.0.0.8")
        self.assertEqual(norm["port"], 2222)
        self.assertEqual(norm["default_cwd"], "/home/swfly/work")

    def test_build_remote_engine_command(self) -> None:
        cfg = normalize_ssh_host_entry({"id": "lab", "label": "Lab GPU", "target": "dev@10.0.0.8", "port": 2222})
        cmd_codex = build_remote_engine_command(cfg, "codex")
        self.assertIn("-T", cmd_codex)
        self.assertIn("BatchMode=yes", cmd_codex)
        self.assertIn("-p", cmd_codex)
        self.assertIn("2222", cmd_codex)
        self.assertIn("--", cmd_codex)
        self.assertIn("dev@10.0.0.8", cmd_codex)
        self.assertIn("codex app-server --stdio", cmd_codex[-1])

        cmd_oc = build_remote_engine_command(cfg, "opencode")
        self.assertIn("opencode acp", cmd_oc[-1])

        cmd_agy = build_remote_engine_command(cfg, "agy")
        self.assertIn("agy acp --stdio --process-per-session", cmd_agy[-1])

    def test_parse_ssh_config_aliases(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config"
            cfg_file.write_text(
                """
Host *
    ServerAliveInterval 60

Host lab-4090 gpu-box
    HostName 10.0.0.8
    User swfly
    Port 2222
    IdentityFile ~/.ssh/id_ed25519
""",
                encoding="utf-8",
            )
            aliases = parse_ssh_config_aliases(cfg_file)
            self.assertEqual([a["alias"] for a in aliases], ["lab-4090", "gpu-box"])
            self.assertEqual(aliases[0]["hostname"], "10.0.0.8")
            self.assertEqual(aliases[0]["port"], 2222)

    def test_manager_persistence_and_mtime_reload(self) -> None:
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ssh_hosts.json"
            m1 = SshHostsManager(f)
            m2 = SshHostsManager(f)
            saved = m1.upsert_host({"id": "gpu1", "label": "GPU-1", "target": "dev@gpu1", "default_cwd": "/work"})
            self.assertEqual(saved["id"], "gpu1")
            # Second manager instance automatically reloads via mtime check
            self.assertEqual(m2.get_host("gpu1")["label"], "GPU-1")
            self.assertTrue(m1.delete_host("gpu1"))
            self.assertIsNone(m2.get_host("gpu1"))

    def test_probe_and_list_remote_dirs(self) -> None:
        cfg = normalize_ssh_host_entry({"id": "lab", "target": "dev@lab", "default_cwd": "/home/dev/work"})
        fake_probe = SimpleNamespace(
            returncode=0,
            stdout="__SMU_HOME__=/home/dev\n__SMU_OS__=Linux\n__SMU_BIN_agy__=\n__SMU_BIN_codex__=/usr/local/bin/codex\n__SMU_BIN_opencode__=/home/dev/.opencode/bin/opencode\n__SMU_BIN_kiro-cli__=\n",
            stderr="",
        )
        with patch("zhongling.ssh_hosts.subprocess.run", return_value=fake_probe):
            res = probe_ssh_host(cfg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["home_dir"], "/home/dev")
        self.assertEqual(res["engines"]["codex"], "/usr/local/bin/codex")
        self.assertEqual(res["engines"]["opencode"], "/home/dev/.opencode/bin/opencode")

        fake_dirs = SimpleNamespace(
            returncode=0,
            stdout="__SMU_HOME__=/home/dev\n__SMU_CUR__=/home/dev/work\n__SMU_DIR__=/home/dev/work/repoA\n__SMU_DIR__=/home/dev/work/repoB\n",
            stderr="",
        )
        with patch("zhongling.ssh_hosts.subprocess.run", return_value=fake_dirs):
            dirs = list_remote_dirs(cfg, "/home/dev/work")
        self.assertEqual(dirs["current"], "/home/dev/work")
        self.assertEqual(dirs["parent"], "/home/dev")
        self.assertEqual(dirs["entries"], ["/home/dev/work/repoA", "/home/dev/work/repoB"])

    def test_parse_ssh_media_uri_and_cached_fetch(self) -> None:
        from io import BytesIO
        from zhongling.ssh_hosts import fetch_remote_media_file, parse_ssh_media_uri

        self.assertIsNone(parse_ssh_media_uri(r"G:\clight\render.png"))
        self.assertEqual(
            parse_ssh_media_uri("ssh://wuyou/home/wuyou/lightsampler/oracle_experiments/../overview.png"),
            ("wuyou", "/home/wuyou/lightsampler/overview.png"),
        )
        with self.assertRaises(ValueError):
            parse_ssh_media_uri("ssh://bad host!/home/a.png")

        cfg = normalize_ssh_host_entry({"id": "wuyou", "label": "wuyou", "target": "wuyou@ssh.example.com"})
        png_bytes = b"\x89PNG\r\n\x1a\nfake-png-payload"
        with TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            fake_proc = Mock()
            fake_proc.stdout = BytesIO(png_bytes)
            fake_proc.communicate.return_value = (b"", b"")
            fake_proc.returncode = 0
            with patch("zhongling.ssh_hosts._stat_remote_file", return_value=(len(png_bytes), 123456789)) as m_stat:
                with patch("zhongling.ssh_hosts.subprocess.Popen", return_value=fake_proc) as m_popen:
                    p1 = fetch_remote_media_file(cfg, "/home/wuyou/test/overview.png", cache_dir=cache_dir)
                    self.assertTrue(p1.is_file())
                    self.assertEqual(p1.name, "overview.png")
                    self.assertEqual(p1.read_bytes(), png_bytes)
                    # Second call with same (size, mtime_ns) hits local disk cache without re-running ssh cat!
                    p2 = fetch_remote_media_file(cfg, "/home/wuyou/test/overview.png", cache_dir=cache_dir)
                    self.assertEqual(p1, p2)
                    self.assertEqual(m_popen.call_count, 1)
                    self.assertEqual(m_stat.call_count, 2)


class TestRemoteSshBackendsAndApi(unittest.TestCase):
    def test_remote_swarm_and_codex_skip_local_cwd_and_tag_records(self) -> None:
        class FakeStore:
            def __init__(self) -> None:
                self.records: dict[str, ManagedRecord] = {}

            def list_managed(self):
                return list(self.records.values())

            def register_managed(self, **kwargs):
                rec = ManagedRecord(**kwargs)
                self.records[rec.work_id] = rec
                return rec

            def patch_record(self, work_id, patch):
                rec = self.records[work_id]
                for k, v in patch.items():
                    setattr(rec, k, v)
                return rec

            def get(self, work_id):
                return self.records.get(work_id)

            def log_journal(self, _msg):
                return None

        store = FakeStore()
        host_cfg = normalize_ssh_host_entry({"id": "lab-gpu", "label": "实验室 4090", "target": "swfly@10.0.0.8", "default_cwd": "/home/swfly/src"})

        # Remote OpenCode ACP session with non-existent local Linux path
        oc = OpenCodeSwarmBackend(store, ssh_host_cfg=host_cfg)
        oc.ensure_started = Mock()
        oc._rpc_call = Mock(return_value={"sessionId": "oc-remote-1"})
        oc._notify = Mock()
        rec_oc = oc.create_new_managed("/home/swfly/nonexistent_on_windows", title="远程编译")
        self.assertEqual(rec_oc.ssh_host, "lab-gpu")
        self.assertEqual(rec_oc.ssh_label, "实验室 4090")
        self.assertEqual(rec_oc.cwd, "/home/swfly/nonexistent_on_windows")
        oc.shutdown()

        # Remote Codex session with non-existent local Linux path
        cx = CodexSwarmBackend(store, ssh_host_cfg=host_cfg)
        cx.ensure_started = Mock()
        cx._rpc_call = Mock(return_value={"thread": {"id": "thr-remote-1"}, "model": "gpt-5.3-codex"})
        cx._notify = Mock()
        rec_cx = cx.create_fresh_managed("/home/swfly/cuda_proj", title="")
        self.assertEqual(rec_cx.ssh_host, "lab-gpu")
        self.assertEqual(rec_cx.ssh_label, "实验室 4090")
        self.assertEqual(rec_cx.title, "Codex · cuda_proj")
        cx.shutdown()

        # Local backend must NOT pre-populate remote SSH sessions
        local_sm = SwarmManager(store, engine="opencode")
        self.assertNotIn("oc-remote-1", local_sm._workers)
        local_sm.shutdown()

    def test_ui_server_ssh_hosts_api(self) -> None:
        from zhongling import ssh_hosts, ui_server

        with TemporaryDirectory() as tmp:
            mgr = SshHostsManager(Path(tmp) / "ssh_hosts.json")
            client = TestClient(ui_server.app)
            with patch.object(ssh_hosts, "get_ssh_hosts_manager", return_value=mgr):
                r1 = client.post("/api/ssh/hosts", json={"label": "实验室", "target": "dev@10.0.0.9", "default_cwd": "/work"})
                self.assertEqual(r1.status_code, 200)
                host_id = r1.json()["host"]["id"]

                r2 = client.get("/api/ssh/hosts")
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(len(r2.json()["hosts"]), 1)

                with patch.object(ssh_hosts, "probe_ssh_host", return_value={"ok": True, "os_name": "Linux", "home_dir": "/home/dev", "engines": {"codex": "/usr/bin/codex"}, "error": ""}):
                    r3 = client.post(f"/api/ssh/hosts/{host_id}/test")
                    self.assertEqual(r3.status_code, 200)
                    self.assertTrue(r3.json()["ok"])

                r4 = client.delete(f"/api/ssh/hosts/{host_id}")
                self.assertEqual(r4.status_code, 200)
                self.assertEqual(r4.json()["hosts"], [])

    def test_handoff_preserves_ssh_host_and_inlines_doc_for_remote_session(self) -> None:
        from zhongling.handoff import HANDOFF_END_MARKER, HANDOFF_START_MARKER, build_handoff_doc_prompt

        p = build_handoff_doc_prompt(
            Path("G:/Zhongling/data/handoffs/demo.md"),
            title="远程任务",
            inline_only=True,
        )
        self.assertIn(HANDOFF_START_MARKER, p)
        self.assertIn(HANDOFF_END_MARKER, p)
        self.assertNotIn("G:/Zhongling/data/handoffs/demo.md", p)


if __name__ == "__main__":
    unittest.main()
