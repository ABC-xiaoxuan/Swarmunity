"""No real assistant, process, credentials or network in these tests."""

import asyncio
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from zhongling import group_assistant as ga


class FakeCodex:
    def __init__(self, argv, **kwargs):
        self.argv, self.options = argv, kwargs
        self.empty = not any(Path(kwargs["cwd"]).iterdir())
        self.output = Path(argv[argv.index("--output-last-message") + 1])
        self.started = threading.Event()
        self.release = threading.Event()
        self.pid = 42
        self.returncode = None
        self.killed = False
        self.stderr = b"PRIVATE tool summary"
        self.timeout = False

    def communicate(self, data, timeout):
        self.input = data
        self.started.set()
        assert self.release.wait(5)
        if self.timeout:
            raise subprocess.TimeoutExpired("codex", timeout)
        if not self.killed:
            self.returncode = self.returncode or 0
            self.output.write_text("仅供本机审核", encoding="utf8")
        return None, self.stderr

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -1
        self.release.set()

    def wait(self, timeout):
        assert self.killed


@pytest.fixture
def fixture(monkeypatch, tmp_path):
    processes = []

    def spawn(*args, **kwargs):
        proc = FakeCodex(*args, **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(ga, "subprocess", SimpleNamespace(
        Popen=spawn, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL,
        TimeoutExpired=subprocess.TimeoutExpired, CREATE_NO_WINDOW=0x08000000,
    ))
    child = Mock()
    monkeypatch.setattr(ga, "psutil", SimpleNamespace(
        Process=lambda pid: SimpleNamespace(children=lambda recursive: [child]),
    ))
    binary = tmp_path / "codex.exe"
    binary.touch()
    monkeypatch.setattr(ga, "resolve_codex_runtime", lambda: (
        str(binary), ["-c", "PRIVATE tool config"], {"NODE_PATH": "PRIVATE"},
    ))
    monkeypatch.setenv("ZHONGLING_TUNNEL_SECRET", "PRIVATE")
    manager = Mock(spec=["get_engine_config"])
    manager.get_engine_config.return_value = dict(
        available_engines={"codex": True}, codex_model="test-model", persona="PRIVATE",
    )
    root = tmp_path / "data"
    seat = ga.GroupAssistant(manager, root)
    return SimpleNamespace(manager=manager, seat=seat, processes=processes, child=child, root=root)


def cmd(op="start", key="first", wid="assistant"):
    return dict(op=op, work_id=wid, turn_key=key, revision=3, prompt="只讨论房间消息 & | > !",
                expected_engine="codex")


def test_known_npm_shim_only_and_no_shell(fixture, tmp_path, monkeypatch):
    f = fixture
    npm = tmp_path / "node & tools"
    shim = npm / "codex.CMD"
    entry = npm / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    entry.parent.mkdir(parents=True)
    shim.touch()
    node = npm / "node.exe"
    node.touch()
    monkeypatch.setattr(ga, "resolve_codex_runtime", lambda: (str(shim), [], {}))
    assert not f.seat.available  # unrecognized wrapper layout
    entry.touch()
    assert ga._executable() == [str(node), str(entry)]
    monkeypatch.setattr(ga, "resolve_codex_runtime", lambda: (str(node), ["unknown-script"], {}))
    assert not f.seat.available
    assert not f.processes


async def started(f, index=0):
    for _ in range(200):
        if len(f.processes) > index and f.processes[index].started.is_set():
            return f.processes[index]
        await asyncio.sleep(0.01)
    pytest.fail("simulation did not receive a prompt")


def test_ephemeral_isolation_exact_result_and_busy(fixture):
    f = fixture

    async def check():
        assert f.seat.available and not f.processes
        assert (await f.seat.turn(cmd("status")))["state"] == "unknown"
        assert (await f.seat.turn(cmd()))["state"] == "running"
        p = await started(f)
        assert p.empty and Path(p.options["cwd"]).parent.parent == f.root
        assert "PRIVATE" not in str((p.options["env"], p.argv, p.input))
        assert "resume" not in p.argv and "--ephemeral" in p.argv and "--skip-git-repo-check" in p.argv
        assert p.argv[p.argv.index("--model") + 1] == "test-model"
        assert p.argv[p.argv.index("--sandbox") + 1] == "read-only"
        assert p.argv[p.argv.index("-a") + 1] == "never"
        assert "shell_tool" in p.argv and "unified_exec" in p.argv and "mcp_servers={}" in p.argv
        assert p.options["creationflags"] == 0x08000000
        assert p.input.decode() == cmd()["prompt"] and p.argv[-1] == "-"
        assert cmd()["prompt"] not in p.argv
        assert (await f.seat.turn(cmd()))["state"] == "running"
        assert (await f.seat.turn(cmd(key="other")))["state"] == "busy"
        assert (await f.seat.turn(cmd("steer")))["state"] == "unsupported"
        p.release.set()
        await f.seat._task
        expected = dict(state="done", revision=3, text="仅供本机审核")
        assert await f.seat.turn(cmd("status")) == await f.seat.turn(cmd()) == expected
        assert len(f.processes) == 1 and not list(f.root.iterdir())
        await f.seat.close()
        assert not f.seat.available
        assert (await f.seat.turn(cmd("status")))["state"] == "unknown"

    asyncio.run(check())


def test_cancel_tracks_only_its_process_and_close_reaps_current(fixture):
    f = fixture

    async def check():
        await f.seat.turn(cmd(key="warmup"))
        await f.seat.turn(cmd("cancel", key="warmup"))
        assert not f.processes
        await f.seat.turn(cmd())
        first = await started(f)
        assert (await f.seat.turn(cmd("cancel", wid="unrelated")))["state"] == "unknown"
        assert not first.killed
        assert (await f.seat.turn(cmd("cancel")))["state"] == "cancelled"
        assert first.killed
        await f.seat.turn(cmd(key="replacement"))
        second = await started(f, 1)
        await f.seat.turn(cmd("cancel"))
        assert not second.killed and (await f.seat.turn(cmd("status")))["state"] == "cancelled"
        await f.seat.close()
        assert second.killed and f.child.kill.call_count == 2 and not list(f.root.iterdir())

    asyncio.run(check())


@pytest.mark.parametrize("error", ["missing", "invalid-model", "incompatible", "timeout"])
def test_unavailable_failure_and_uncertain_outcome(fixture, error):
    f = fixture

    async def check():
        config = f.manager.get_engine_config.return_value
        if error in ("missing", "invalid-model"):
            if error == "missing":
                config["available_engines"]["codex"] = False
            else:
                config["codex_model"] = "invalid & command"
            assert not f.seat.available
            assert (await f.seat.turn(cmd())) == {"state": "failed"}
            assert not f.processes
            return
        await f.seat.turn(cmd())
        proc = await started(f)
        if error == "incompatible":
            proc.returncode = 2
            proc.stderr = b"unexpected argument --ephemeral PRIVATE"
        else:
            proc.timeout = True
        proc.release.set()
        await f.seat._task
        state = "failed" if error == "incompatible" else "unknown"
        assert await f.seat.turn(cmd()) == {"state": state, "revision": 3}
        assert len(f.processes) == 1
        assert f.seat.available == (error == "timeout")
        assert proc.killed == (error == "timeout")
        assert not list(f.root.iterdir())

    asyncio.run(check())
