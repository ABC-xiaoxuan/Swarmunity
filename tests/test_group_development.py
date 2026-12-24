"""Approved workspace writes use an isolated fake process and temporary files."""

from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from zhongling import codex_backend as cb, group_assistant as ga
from zhongling.group_turns import GroupTurnRequest, GroupTurns, WorkerBusy, local_turn_transport
from zhongling.models import ChatMessage, ManagedRecord


class FakeExec:
    def __init__(self, harness, args, options):
        self.harness, self.args, self.options = harness, args, options
        self.pid, self.returncode = 71, None
        self.output = Path(args[args.index("--output-last-message") + 1])

    def communicate(self, data, timeout):
        self.prompt, self.timeout = data, timeout
        self.harness.during()
        if self.harness.outcome == "timeout":
            raise subprocess.TimeoutExpired("codex", timeout)
        if self.harness.outcome == "error":
            self.returncode = 2
            self.output.write_text("PRIVATE failed command", encoding="utf8")
            return
        if self.returncode is None:
            self.returncode = 0
            (Path(self.options["cwd"]) / "fake-result.txt").write_text("demo", encoding="utf8")
        # Even a late draft from a cancelled process must not reach its replacement.
        self.output.write_text("本机审核草稿", encoding="utf8")

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -1

    def wait(self, timeout):
        assert self.returncode is not None


class Harness:
    def __init__(self, monkeypatch, tmp_path):
        self.cwd = tmp_path / "local project"
        self.cwd.mkdir()
        self.data = tmp_path / "private data"
        self.data.mkdir()
        self.record = ManagedRecord(
            work_id="task", source_type="codex", cwd=str(self.cwd), model="test-model",
            mode="auto", auto_approve=True,
        )
        self.store = Mock()
        self.store.list_managed.return_value = [self.record]
        self.store.get.return_value = self.record
        self.backend = cb.CodexSwarmBackend(self.store)
        self.backend._rpc_call = Mock(side_effect=AssertionError("no private thread RPC"))
        self.worker = self.backend._workers["task"]
        self.worker.messages.append(ChatMessage(id="private", role="assistant", text="PRIVATE history"))
        self.backend_for = lambda wid: self.backend
        self.turns = GroupTurns()
        self.jobs, self.processes = [], []
        self.outcome = "ok"
        self.child, self.during = Mock(), Mock()

        def enqueue(*, target, args, daemon):
            assert daemon
            return SimpleNamespace(start=lambda: self.jobs.append(lambda: target(*args)))

        def spawn(args, **options):
            proc = FakeExec(self, args, options)
            self.processes.append(proc)
            return proc

        monkeypatch.setattr(cb, "BASE_DIR", tmp_path / "service")
        monkeypatch.setattr(cb, "DATA_DIR", self.data)
        monkeypatch.setattr(cb, "threading", SimpleNamespace(Thread=enqueue))
        monkeypatch.setattr(cb, "subprocess", SimpleNamespace(
            Popen=spawn, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL, CREATE_NO_WINDOW=0x08000000,
            TimeoutExpired=subprocess.TimeoutExpired,
        ))
        monkeypatch.setattr(ga, "_executable", lambda: ["fake-codex"])
        monkeypatch.setattr(ga, "psutil", SimpleNamespace(
            Process=lambda pid: SimpleNamespace(children=lambda recursive: [self.child]),
        ))
        monkeypatch.setenv("ZHONGLING_RELAY_SECRET", "PRIVATE")

    def request(self, op="start", **overrides):
        values = dict(op=op, work_id="task", turn_key="attempt", revision=4, prompt="approved edit")
        if op == "start":
            values.update(expected_engine="codex", expected_cwd=str(self.cwd),
                          development=True, development_timeout=120)
        return self.turns.request(self, GroupTurnRequest(**{**values, **overrides}))

    def run(self):
        self.jobs.pop(0)()


@pytest.fixture
def dev(monkeypatch, tmp_path):
    return Harness(monkeypatch, tmp_path)


def test_isolated_project_execution_and_immutable_grant(dev):
    assert dev.request()["state"] == dev.request()["state"] == "running"
    assert len(dev.jobs) == 1
    assert dev.backend.get_worker_state("task").status == "running"
    assert dev.request(turn_key="different") == {"state": "busy"}
    assert dev.request(development=False)["state"] == "failed"
    assert dev.request("steer", prompt="new request", revision=5)["state"] == "unsupported"
    with pytest.raises(WorkerBusy):
        dev.backend.send_prompt("task", "private message")
    dev.run()
    proc, = dev.processes
    assert Path(proc.options["cwd"]) == dev.cwd
    assert (dev.cwd / "fake-result.txt").read_text(encoding="utf8") == "demo"
    assert proc.prompt == b"approved edit" and 0 < proc.timeout <= 120
    assert proc.options["creationflags"] == 0x08000000
    assert proc.options["stdout"] == proc.options["stderr"] == subprocess.DEVNULL
    assert "PRIVATE" not in str((proc.args, proc.options["env"], proc.prompt))
    assert proc.args[proc.args.index("--sandbox") + 1] == "workspace-write"
    assert proc.args[proc.args.index("-a") + 1] == "never"
    assert proc.args[proc.args.index("--model") + 1] == "test-model"
    assert {"exec", "--ephemeral", "mcp_servers={}", "sandbox_workspace_write.writable_roots=[]",
            "sandbox_workspace_write.network_access=false", "sandbox_workspace_write.exclude_slash_tmp=true",
            "sandbox_workspace_write.exclude_tmpdir_env_var=true"} <= set(proc.args)
    assert "resume" not in proc.args and proc.args[-1] == "-"
    assert not list(dev.data.glob("group-dev-*"))
    assert dev.request("status") == dev.request() == dict(state="done", revision=4, text="本机审核草稿")
    assert not dev.jobs
    assert dev.backend.get_worker_state("task").status == "hibernated"
    assert dev.worker.mode == "auto" and dev.worker.auto_approve
    assert [m.text for m in dev.worker.messages] == ["PRIVATE history"]
    dev.backend._rpc_call.assert_not_called()
    dev.store.patch_record.assert_not_called()


def test_reserve_overlapping_projects_even_across_managed_sessions(dev):
    dev.request()
    nested = dev.cwd / "subsystem"
    nested.mkdir()
    other = ManagedRecord(work_id="other", cwd=str(nested), source_type="codex")
    dev.store.get.side_effect = {"task": dev.record, "other": other}.get
    dev.backend._workers["other"] = cb._CodexWorkerRuntime("other", other.cwd, other)
    assert dev.request(work_id="other", expected_cwd=other.cwd) == {"state": "busy"}
    dev.run()
    assert dev.request(work_id="other", expected_cwd=other.cwd)["state"] == "running"
    dev.run()
    assert len(dev.processes) == 2


@pytest.mark.parametrize("case", ["manual", "agy", "missing", "relative", "root", "home", "file",
                                  "read-only", "wrong-path", "no-path", "no-engine", "private"])
def test_reject_unsafe_or_stale_authorizations_before_execution(dev, case, tmp_path, monkeypatch):
    path = str(dev.cwd)
    options = {}
    if case in ("manual", "agy"):
        dev.record.source_type = options["expected_engine"] = case
    elif case == "missing":
        path = str(tmp_path / "missing")
    elif case == "relative":
        path = "."
    elif case == "root":
        path = tmp_path.anchor
    elif case == "home":
        monkeypatch.setattr(Path, "home", lambda: dev.cwd)
    elif case == "file":
        path = str(tmp_path / "file")
        Path(path).touch()
    elif case == "read-only":
        dev.record.mode = "read-only"
    elif case == "wrong-path":
        options["expected_cwd"] = str(tmp_path)
    elif case == "no-path":
        options["expected_cwd"] = ""
    elif case == "no-engine":
        options["expected_engine"] = ""
    elif case == "private":
        path = str(dev.data)
    dev.worker.cwd = dev.record.cwd = path
    options.setdefault("expected_cwd", path)
    assert dev.request(**options)["state"] == "failed"
    assert not dev.jobs and not dev.processes


def test_scope_is_strict_and_cannot_be_added_via_steer(dev):
    for options in (dict(development="true"), dict(development_timeout=0), dict(development_timeout=3601)):
        with pytest.raises(ValidationError):
            dev.request(**options)
    assert dev.request(development=False)["state"] == "running"
    assert dev.request("steer", development=True, revision=5)["state"] == "unsupported"
    assert dev.request()["state"] == "failed"
    assert not dev.processes


def test_recheck_scope_immediately_before_launch(dev, tmp_path):
    dev.request()
    dev.record.cwd = str(tmp_path)
    dev.run()
    assert dev.request("status")["state"] == "failed"
    assert not dev.processes


@pytest.mark.parametrize("key,value", [("mode", "read-only"), ("cwd", "other"), ("user_stage", "paused")])
def test_local_record_change_revokes_running_scope(dev, key, value):
    def change_record():
        assert dev.backend.recheck_development("task")
        assert dev.processes[0].poll() is None
        setattr(dev.record, key, value)
        assert dev.backend.recheck_development("task")
    dev.during = change_record
    dev.request()
    dev.run()
    assert dev.request("status") == {"state": "cancelled", "revision": 4}
    assert dev.processes[0].returncode == -1


def test_workspace_preflight_rejects_overlaps_and_private_paths(dev, tmp_path):
    assert cb.development_workspace(str(dev.cwd), "workspace-write") == dev.cwd
    for root in (cb.BASE_DIR, cb.DATA_DIR):
        child = root / "nested"
        child.mkdir(parents=True)
        for path in (child, root, root.parent):
            with pytest.raises(ValueError, match="Swarmunity") as error:
                cb.development_workspace(str(path), "auto")
            assert str(path) not in str(error.value)
    for path in ("//example/share/sample", r"\\example\share", str(tmp_path / "missing"), "\x00"):
        with pytest.raises(ValueError):
            cb.development_workspace(path, "auto")
    with pytest.raises(ValueError, match="只读"):
        cb.development_workspace(str(dev.cwd), "plan")


def test_internal_transport_rejects_browser_and_remote_calls():
    headers = {"content-type": "application/json; charset=utf-8"}
    assert local_turn_transport("127.0.0.1", headers)
    assert local_turn_transport("::1", headers)
    assert not local_turn_transport("192.0.2.1", headers)
    assert not local_turn_transport("", headers)
    assert not local_turn_transport("127.0.0.1", {})
    for key in ("origin", "sec-fetch-site", "forwarded", "x-forwarded-for"):
        assert not local_turn_transport("127.0.0.1", {**headers, key: "other"})


def test_no_success_ack_or_late_answer_after_failed_interrupt(dev, monkeypatch):
    monkeypatch.setattr(ga, "_terminate", Mock(side_effect=OSError()))
    states = []

    def stop():
        states.append(dev.request("cancel")["state"])
        states.append(dev.request(turn_key="other")["state"])

    dev.during = stop
    dev.request()
    dev.run()
    assert states == ["running", "busy"]
    assert dev.request("status") == {"state": "cancelled", "revision": 4}


@pytest.mark.parametrize("action", ["cancel", "local", "shutdown", "hibernate"])
def test_interrupt_reaps_only_the_isolated_process_and_drops_late_output(dev, action):
    def stop():
        if action == "cancel":
            assert dev.request("cancel")["state"] == "cancelled"
            assert dev.request(turn_key="replacement")["state"] == "running"
            dev.request("cancel")
        elif action == "local":
            assert dev.backend.interrupt("task")
        elif action == "hibernate":
            dev.backend.hibernate_worker("task")
        else:
            dev.backend.shutdown()
    dev.during = stop
    dev.request()
    dev.run()
    assert dev.processes[0].returncode == -1
    dev.child.kill.assert_called_once()
    assert dev.request("status") == {"state": "cancelled", "revision": 4}
    if action == "cancel":
        assert dev.request("status", turn_key="replacement")["state"] == "running"
    assert not (dev.cwd / "fake-result.txt").exists() and not list(dev.data.iterdir())


@pytest.mark.parametrize("outcome, state", [("timeout", "unknown"), ("error", "failed"), ("abort", "cancelled")])
def test_ambiguous_execution_never_replayed(dev, outcome, state):
    dev.outcome = outcome
    dev.request()
    if outcome == "abort":
        dev.request("cancel")
    dev.run()
    assert dev.request() == {"state": state, "revision": 4}
    assert not dev.jobs and not list(dev.data.iterdir())
    if outcome == "abort":
        assert not dev.processes
    elif outcome == "timeout":
        dev.child.kill.assert_called_once()
