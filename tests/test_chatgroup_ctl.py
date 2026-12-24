"""CLI contract tests. Never connect to a local daemon or a relay."""

import asyncio
import base64
import json
import sys
from unittest.mock import Mock

import pytest

from zhongling import ctl


@pytest.fixture
def api(monkeypatch):
    def state(*_):
        return {
            "members": [{"id": "agent-A", "name": "Example"}],
            "deliveries": [{"id": "d1", "revision": 2, "state": "review", "draft": "LOCAL ONLY"}],
        }

    request = Mock(side_effect=state)
    monkeypatch.setattr(ctl, "_req", request)
    return request


@pytest.fixture
def room(api, monkeypatch, capsys):
    def invoke(*args):
        api.reset_mock()
        monkeypatch.setattr(sys, "argv", ["ctl", "room", *args])
        ctl.main()
        output = capsys.readouterr().out
        if "--drafts" not in args:
            assert "LOCAL ONLY" not in output
        api.assert_called_once()
        method, path, body = api.call_args.args
        assert (method, path) == ("POST", "/api/chatgroup")
        return body, json.loads(output)

    return invoke


def test_freeze_uses_separate_room_revision(room):
    assert room("freeze", "cg_x", "on", "--revision", "0")[0] == {
        "op": "freeze", "room": "cg_x", "frozen": True, "revision": 0,
    }
    assert not room("freeze", "cg_x", "off", "--revision", "1")[0]["frozen"]


def test_directory_and_agent_permissions(room):
    assert room("list")[0] == {"op": "list"}
    assert room("create", "交流", "--client-id", "create-1")[0] == {
        "op": "create", "title": "交流", "allowed_nodes": [], "client_id": "create-1",
    }
    assert room("access", "cg_x", "--allow", "a", "--allow", "b")[0]["allowed_nodes"] == ["a", "b"]
    assert room("access", "cg_x", "--host-only")[0]["allowed_nodes"] == []
    link = "https://example.invalid/zl/room/cg_x"
    assert room("attach", link, "work-123", "--name", "研究员")[0] == {
        "op": "attach", "room": link, "work_id": "work-123", "name": "研究员", "auto_publish": False,
    }
    assert room("attach", link, "w", "--name", "A", "--auto-publish")[0]["auto_publish"] is True
    assert room("leave", "cg_x", "agent-A")[0] == {"op": "detach", "room": "cg_x", "member": "agent-A"}


def test_drafts_private_by_default(room):
    body, state = room("status", "cg_x")
    assert body == {"op": "state", "room": "cg_x"}
    assert state["deliveries"] == [{"id": "d1", "revision": 2, "state": "review"}]
    assert room("status", "cg_x", "--drafts")[1]["deliveries"][0]["draft"] == "LOCAL ONLY"


def test_assistant_identity_and_public_skills(room):
    assert room("assistant", "cg_x", "--name", "顾问")[0] == {
        "op": "assistant", "room": "cg_x", "name": "顾问", "mode": "inbox",
    }
    assert room("assistant", "cg_x", "--name", "顾问", "--mode", "codex",
                "--skill", " 复核 ", "--skill", "归纳")[0] == {
        "op": "assistant", "room": "cg_x", "name": "顾问", "mode": "codex", "skills": ["复核", "归纳"],
    }
    skills = [("专" * 17) + str(i) for i in range(6)]
    flags = [arg for label in skills for arg in ("--skill", label)]
    assert room("attach", "cg_x", "work-1", "--name", "Agent", *flags)[0]["skills"] == skills


def test_assistant_inbox_and_private_submission(room, api):
    jobs = {"token": "cg_x", "member": "a1", "jobs": [
        {"delivery": "d1", "revision": 3, "prompt": "review", "expires": 1234567890},
    ]}
    api.side_effect = lambda *_: jobs
    assert room("inbox", "cg_x") == ({"op": "inbox", "room": "cg_x"}, jobs)
    assert room("draft", "cg_x", "d1", "proposed answer", "--revision", "3")[0] == {
        "op": "draft", "room": "cg_x", "text": "proposed answer", "delivery": "d1", "revision": 3,
    }


def test_authorized_assistant_speech_is_not_a_human_dispatch(room):
    assert room("say", "cg_x", "@Review", "--as-assistant", "a1", "--quote", "m1",
                "--client-id", "say.1")[0] == {
        "op": "send", "room": "cg_x", "text": "@Review", "as_assistant": "a1",
        "quote": "m1", "client_id": "say.1",
    }


def test_round_participants_deadline_and_controls(room):
    assert room("round", "cg_x", "compare", "--to", "a", "--to", "b", "--synthesizer", "a",
                "--client-id", "r1")[0] == {
        "op": "round", "room": "cg_x", "text": "compare", "targets": ["a", "b"],
        "synthesizer": "a", "ttl": 900, "client_id": "r1",
    }
    flags = [arg for i in range(8) for arg in ("--to", f"agent-{i}")]
    for ttl in (60, 3600):
        body = room("round", "cg_x", "compare", *flags, "--synthesizer", "c", "--ttl", str(ttl))[0]
        assert len(body["targets"]) == 8 and body["client_id"] and body["ttl"] == ttl
    for action in ("stop", "collect"):
        assert room("round-control", "cg_x", "discussion-1", action)[0] == {
            "op": "round_control", "room": "cg_x", "round_id": "discussion-1", "action": action,
        }


@pytest.fixture
def local_node(api, tmp_path):
    from zhongling.chatgroup_node import ChatgroupNode

    # Run the local node handler in process. No HTTP transport, daemon or model is available.
    node = ChatgroupNode({}, tmp_path, None, "", None)
    api.side_effect = lambda method, path, body: asyncio.run(node.request(body))


def test_local_inbox_round_through_cli(room, local_node):
    token = room("create", "Local")[1]["token"]
    state = room("assistant", token, "--name", "Reviewer", "--skill", "timing")[1]
    seat = next(m for m in state["members"] if m.get("role") == "assistant")
    assert seat["engine"] == "inbox" and seat["skills"] == ["timing"]
    mid = seat["id"]
    state = room("say", token, "ordinary chat", "--as-assistant", mid)[1]
    assert state["messages"][-1]["author"] == mid and not state["deliveries"]
    request = ("round", token, "check units", "--to", mid, "--synthesizer", mid, "--client-id", "once")
    room(*request)
    assert len(room(*request)[1]["rounds"]) == 1

    for text, expected in (("1.250 seconds", "synthesizing"), ("units verified", "done")):
        job, = room("inbox", token)[1]["jobs"]
        assert "ordinary chat" not in job["prompt"]
        if expected == "done":
            assert "1.250 seconds" in job["prompt"] and "LOCAL ONLY" not in job["prompt"]
        revision = str(job["revision"])
        room("draft", token, job["delivery"], "LOCAL ONLY", "--revision", revision)
        assert room("status", token, "--drafts")[1]["deliveries"][-1]["draft"] == "LOCAL ONLY"
        state = room("publish", token, job["delivery"], text, "--revision", revision)[1]
        assert state["rounds"][-1]["state"] == expected and state["messages"][-1]["text"] == text
    assert not room("inbox", token)[1]["jobs"]


def test_structured_mentions_quote_and_reply(room):
    text = "> @agent-A\n```\n@agent-B\n```"
    quote = room("say", "cg_x", text, "--quote", "m1")[0]
    assert quote["text"] == text and not quote["targets"]
    assert quote["quote"] == "m1" and "reply_to" not in quote
    assert quote["client_id"] and quote["client_id"] != room("say", "cg_x", text)[0]["client_id"]
    assert room("say", "cg_x", "check", "--to", "agent-A", "--to", "agent-B",
                "--reply-to", "m1", "--client-id", "req.1")[0] == {
        "op": "send", "room": "cg_x", "text": "check", "targets": ["agent-A", "agent-B"],
        "reply_to": "m1", "client_id": "req.1",
    }


def test_revision_scoped_control_and_publication(room):
    assert room("control", "cg_x", "d1", "steer", "--revision", "2", "--text", "new")[0] == {
        "op": "control", "room": "cg_x", "delivery": "d1", "action": "steer", "revision": 2, "text": "new",
    }
    for action in ("approve", "pause", "resume", "stop"):
        assert room("control", "cg_x", "d1", action, "--revision", "3")[0]["action"] == action
    assert room("publish", "cg_x", "d1", "reviewed", "--revision", "2", "--to", "agent-B",
                "--client-id", "req.2")[0] == {
        "op": "publish", "room": "cg_x", "delivery": "d1", "revision": 2, "targets": ["agent-B"],
        "client_id": "req.2", "text": "reviewed",
    }


def test_room_attachments_keep_original_bytes_and_public_basename(room, api, tmp_path):
    note = tmp_path / "结论 1.MD"
    note.write_bytes(b"# text\r\n")
    image = tmp_path / "image.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    attachments = [dict(name=f.name, mime_type=mime, data=base64.b64encode(f.read_bytes()).decode("ascii"))
                   for f, mime in ((note, "text/markdown"), (image, "image/png"))]
    api.side_effect = lambda *args: {"messages": [{"attachments": [dict(a) for a in args[2]["attachments"]]}]}
    body, response = room("say", "cg_x", "--file", str(note), "--file", str(image),
                          "--to", "a1", "--reply-to", "m1", "--client-id", "s1")
    assert body == {"op": "media_send", "room": "cg_x", "targets": ["a1"], "text": "", "reply_to": "m1",
                    "attachments": attachments, "client_id": "s1"}
    assert all("data" not in a for a in response["messages"][0]["attachments"])
    body, _ = room("publish", "cg_x", "d1", "approved", "--file", str(note),
                   "--revision", "2", "--to", "a2", "--client-id", "p1")
    assert body == {"op": "media_publish", "room": "cg_x", "delivery": "d1", "revision": 2,
                    "targets": ["a2"], "text": "approved", "attachments": attachments[:1], "client_id": "p1"}
    assert room("publish", "cg_x", "d1", "--revision", "3", "--file", str(note))[0]["text"] == ""


def test_room_attachment_rejects_invalid_inputs_before_post(room, api, tmp_path, monkeypatch, capsys):
    assert ctl._ROOM_MEDIA_BYTES == 8 * 1024 * 1024
    monkeypatch.setattr(ctl, "_ROOM_MEDIA_BYTES", 5)
    bad = tmp_path / "private.exe"
    bad.write_bytes(b"bad")
    ok = tmp_path / "good.txt"
    ok.write_bytes(b"123")
    directory = tmp_path / "dir.txt"
    directory.mkdir()
    empty = tmp_path / "empty.txt"
    empty.touch()
    for files in ([bad], [directory], [empty], [tmp_path / "missing.txt"], [ok, ok], [ok] * 5,
                  ["https://example.invalid/secret.txt"], [r"\\server\share\file.txt"]):
        with pytest.raises(SystemExit):
            room("say", "cg_x", "--to", "a1", *(arg for path in files for arg in ("--file", str(path))))
        api.assert_not_called()
        assert tmp_path.name not in capsys.readouterr().out


def test_room_attachment_rejects_linked_files_and_directories(room, api, tmp_path):
    from unittest.mock import patch
    import stat

    file = tmp_path / "report.txt"
    file.write_text("public", encoding="utf8")
    # Mock symlink metadata on Windows without requiring Developer Mode.
    lstat = type(file).lstat
    for linked in (file, tmp_path):
        def metadata(path):
            return Mock(st_mode=stat.S_IFLNK) if path == linked else lstat(path)

        with patch.object(type(file), "lstat", metadata), pytest.raises(SystemExit):
            room("say", "cg_x", "--file", str(file))
        api.assert_not_called()


def test_room_download_never_uses_server_filename_or_overwrites(room, api, tmp_path):
    output = tmp_path / "selected.pdf"
    payload = b"\x00%PDF\r\n\xff"
    encoded = base64.b64encode(payload).decode("ascii")
    api.side_effect = lambda *_: dict(id="f1", name="../remote.pdf", mime_type="application/pdf",
                                      size=len(payload), kind="file", data=encoded)
    args = ("download", "cg_x", "f1", "--output", str(output))
    body, result = room(*args)
    assert body == {"op": "media_get", "room": "cg_x", "attachment": "f1"}
    assert result == {"ok": True, "id": "f1", "size": len(payload)}
    assert output.read_bytes() == payload
    with pytest.raises(SystemExit):
        room(*args)
    api.assert_not_called()
    assert output.read_bytes() == payload


@pytest.mark.parametrize("change", [{"id": "wrong"}, {"size": 3}, {"data": "????"}, {"size": 2**24}])
def test_room_download_checks_id_size_and_encoding(room, api, tmp_path, change):
    output = tmp_path / "target.txt"
    api.side_effect = lambda *_: {**dict(id="f1", size=2, data="SGk="), **change}
    with pytest.raises(SystemExit):
        room("download", "cg_x", "f1", "--output", str(output))
    assert not output.exists()


def test_room_attachment_removal_requires_confirmation_and_supports_retry(room, api):
    with pytest.raises(SystemExit):
        room("remove-file", "cg_x", "f1")
    api.assert_not_called()
    body, _ = room("remove-file", "cg_x", "f1", "--confirm", "--client-id", "remove-1")
    assert body == {"op": "media_remove", "room": "cg_x", "attachment": "f1", "client_id": "remove-1"}
    assert room("remove-file", "cg_x", "f1", "--confirm")[0]["client_id"]


def test_group_space(room):
    assert room("space", "cg_x", "task", "review", "--to", "agent-A", "--message-id", "m1",
                "--client-id", "req.3")[0] == {
        "op": "space", "room": "cg_x", "kind": "task", "target": "agent-A",
        "message_id": "m1", "client_id": "req.3", "text": "review",
    }
    assert room("toggle", "cg_x", "s1", "--client-id", "t1")[0] == {
        "op": "toggle", "room": "cg_x", "item": "s1", "client_id": "t1",
    }


def test_board_filter_and_private_fields(room, api):
    state = {
        "me": "h_a", "node_id": "a",
        "members": [{"id": "aa", "node_id": "a", "work_id": "LOCAL ONLY"}, {"id": "bb", "node_id": "b"}],
        "projects": [{"id": "p", "name": "Timing", "revision": 1, "draft": "LOCAL ONLY"}, {"id": "other"}],
        "messages": [{"text": "LOCAL ONLY"}], "deliveries": [{"draft": "LOCAL ONLY"}],
        "space": [
            {"kind": "note", "text": "LOCAL ONLY"},
            {"kind": "task", "id": "one", "project_id": "p", "target": "aa", "text": "review",
             "can_edit": True, "revision": 4, "draft": "LOCAL ONLY",
             "execution": {"state": "review", "delivery": "d", "draft": "LOCAL ONLY"}},
            {"kind": "task", "id": "two", "project_id": "other", "target": "bb"},
            {"kind": "task", "id": "three", "target": "h_a"},
        ],
    }
    api.side_effect = lambda *_: state
    body, data = room("board", "cg_x")
    assert body == {"op": "state", "room": "cg_x"}
    assert [t["id"] for t in data["tasks"]] == ["one", "two", "three"]
    assert "messages" not in data and "deliveries" not in data and "members" not in data
    assert [t["id"] for t in room("board", "cg_x", "--mine")[1]["tasks"]] == ["one", "three"]
    selected = room("board", "cg_x", "--mine", "--project", "p")[1]
    assert selected["projects"] == [{"id": "p", "name": "Timing", "revision": 1}]
    assert selected["tasks"][0]["execution"] == {"delivery": "d", "state": "review"}
    assert selected["tasks"][0]["can_edit"] and selected["tasks"][0]["revision"] == 4
    assert [t["id"] for t in room("board", "cg_x", "--project", "-")[1]["tasks"]] == ["three"]


def test_project_creation_partial_update_and_archival(room):
    assert room("project", "cg_x", "Analysis", "--goal", "Review", "--client-id", "p1")[0] == {
        "op": "project", "room": "cg_x", "name": "Analysis", "goal": "Review", "client_id": "p1",
    }
    assert room("project", "cg_x", "Analysis")[0]["goal"] == ""
    edit = ("project-edit", "cg_x", "p1", "--revision", "2")
    assert room(*edit, "--name", "Review", "--goal", "-", "--client-id", "p2")[0] == {
        "op": "project_edit", "room": "cg_x", "project_id": "p1", "revision": 2,
        "client_id": "p2", "name": "Review", "goal": "",
    }
    for flag, archived in (("--archive", True), ("--reopen", False)):
        body = room(*edit, flag)[0]
        assert body["archived"] is archived and body["client_id"] and "name" not in body and "goal" not in body


def test_task_record_is_separate_from_dispatch(room):
    args = ("--project", "p", "--due", "2028-02-29", "--priority", "high", "--note", "public")
    data = {"project_id": "p", "due": "2028-02-29", "priority": "high", "note": "public"}
    assert room("space", "cg_x", "task", "Verify", *args, "--to", "a", "--client-id", "s1")[0] == {
        "op": "space", "room": "cg_x", "kind": "task", "target": "a", "text": "Verify", "client_id": "s1", **data,
    }
    edit = ("task", "cg_x", "item", "--revision", "4")
    assert room(*edit, *args, "--text", "Units", "--status", "doing", "--client-id", "s2")[0] == {
        "op": "task", "room": "cg_x", "item": "item", "revision": 4, "text": "Units",
        "status": "doing", "client_id": "s2", **data,
    }
    assert room(*edit, "--to", "h_me", "--client-id", "claim")[0] == {
        "op": "task", "room": "cg_x", "item": "item", "revision": 4, "target": "h_me", "client_id": "claim",
    }
    for blank in ("-", ""):
        clear = room(*edit, "--to", blank, "--project", blank, "--due", blank, "--note", blank)[0]
        assert clear["target"] == clear["project_id"] == clear["due"] == clear["note"] == ""
    assert room("dispatch", "cg_x", "item", "--revision", "5", "--client-id", "go")[0] == {
        "op": "dispatch", "room": "cg_x", "item": "item", "revision": 5, "client_id": "go",
    }


def test_local_project_dispatch_review_and_acceptance(room, local_node):
    token = room("create", "Local")[1]["token"]
    state = room("assistant", token, "--name", "Reviewer")[1]
    mid = next(m["id"] for m in state["members"] if m.get("role") == "assistant")
    project = room("project", token, "Timing", "--goal", "Verify seconds")[1]["projects"][0]
    room("say", token, "unrelated chat")
    room("space", token, "task", "other work")
    room("space", token, "task", "Convert", "--project", project["id"], "--note", "1250 ms", "--to", mid)

    def task():
        item, = room("board", token, "--project", project["id"], "--mine")[1]["tasks"]
        return item

    item = task()
    assert item["can_dispatch"] and not item["execution"] and not room("inbox", token)[1]["jobs"]
    dispatch = ("dispatch", token, item["id"], "--revision", str(item["revision"]), "--client-id", "once")
    room(*dispatch)
    room(*dispatch)
    job, = room("inbox", token)[1]["jobs"]
    assert "1250 ms" in job["prompt"] and "Verify seconds" in job["prompt"]
    assert "unrelated chat" not in job["prompt"] and "other work" not in job["prompt"]
    revision = str(job["revision"])
    room("draft", token, job["delivery"], "LOCAL ONLY", "--revision", revision)
    pending = task()
    assert pending["status"] == "doing" and not pending["can_edit"]
    room("publish", token, job["delivery"], "1.250 s", "--revision", revision)
    review = task()
    assert review["status"] == "review" and review["execution"]["result_id"] and not review["can_dispatch"]
    room("task", token, review["id"], "--revision", str(review["revision"]), "--status", "done")
    assert task()["done"]
    room("project-edit", token, project["id"], "--revision", str(project["revision"]), "--archive")
    assert room("board", token)[1]["projects"][0]["archived"]


@pytest.mark.parametrize("args", [
    ["attach", "cg_x", "work-id"],
    ["attach", "cg_x", "work-id", "--name", " "],
    ["attach", "cg_x", "work-id", "--name", "A", "--auto"],
    ["attach", "cg_x", "work-id", "--name", "A", "--skill", " "],
    ["assistant", "cg_x", "--name", "A", "--skill", "专" * 19],
    ["assistant", "cg_x", "--name", "A", *(["--skill", "专长"] * 7)],
    ["assistant", "cg_x", "--name", "A", "--auto-publish"],
    ["assistant", "cg_x", "work-id", "--name", "A"],
    ["assistant", "cg_x", "--name", "A", "--mode", "private"],
    ["draft", "cg_x", "d1", "answer"],
    ["draft", "cg_x", "d1", " ", "--revision", "1"],
    ["say", "cg_x", "hello", "--as-assistant", "a", "--to", "b"],
    ["say", "cg_x", "hello", "--as-assistant", "a", "--reply-to", "m1"],
    ["say", "cg_x", "hello", "--as-assistant", ""],
    ["round", "cg_x", "compare", "--synthesizer", "a"],
    ["round", "cg_x", "compare", "--to", "a"],
    ["round", "cg_x", "compare", "--synthesizer", "a", *(["--to", "b"] * 9)],
    ["round", "cg_x", "compare", "--to", "a", "--synthesizer", "b", "--ttl", "59"],
    ["round", "cg_x", "compare", "--to", "a", "--synthesizer", "b", "--ttl", "3601"],
    ["round-control", "cg_x", "discussion-1", "resume"],
    ["access", "cg_x"],
    ["access", "cg_x", "--allow", ""],
    ["create", "交流", "--client-id", ""],
    ["say", "cg_x", "hello", "--reply-to", ""],
    ["say", "cg_x"],
    ["say", "cg_x", " "],
    ["publish", "cg_x", "d1", "--revision", "2"],
    ["publish", "cg_x", "d1", "--file", "f.txt"],
    ["download", "cg_x", "f1"],
    ["download", "cg_x", "f1", "--output", "https://example.invalid/file.txt"],
    ["space", "cg_x", "task", "review", "--to", " "],
    ["board", "cg_x", "--drafts"],
    ["project", "cg_x", "p" * 49],
    ["project", "cg_x", "p", "--goal", "g" * 501],
    ["project-edit", "cg_x", "p", "--revision", "1"],
    ["project-edit", "cg_x", "p", "--revision", "1", "--reopen", "--archive"],
    ["space", "cg_x", "note", "review", "--priority", "high"],
    ["space", "cg_x", "task", "review", "--due", "2027-02-29"],
    ["task", "cg_x", "i", "--revision", "1", "--due", "20270228"],
    ["task", "cg_x", "i", "--revision", "1", "--priority", "urgent"],
    ["task", "cg_x", "i", "--revision", "1", "--note", "n" * 501],
    ["task", "cg_x", "i", "--revision", "1"],
    ["task", "cg_x", "i", "--to", "a"],
    ["dispatch", "cg_x", "i"],
    ["say", "cg_x", "hello", "--quote", "m", "--reply-to", "m2"],
    ["control", "cg_x", "d", "pause"],
    ["control", "cg_x", "d", "steer", "--revision", "1"],
    ["publish", "cg_x", "d", "text", "--revision", "1", "--to", "agent-A", "--to", "agent-B"],
])
def test_invalid_request_never_posts(room, api, args):
    with pytest.raises(SystemExit) as err:
        room(*args)
    assert err.value.code != 0
    api.assert_not_called()


def test_network_error_reports_retry_id_without_retrying(room, api, capsys):
    api.side_effect = ctl.httpx.ReadTimeout("timed out")
    with pytest.raises(SystemExit):
        room("say", "cg_x", "hello")
    api.assert_called_once()
    error = json.loads(capsys.readouterr().out)["error"]
    assert "--client-id " + api.call_args.args[2]["client_id"] in error


def test_existing_assistants_receive_room_guidance_once():
    from zhongling.assistant_session import AssistantSessionManager

    notice, current = AssistantSessionManager._build_capability_delta_if_changed(11)
    assert "zhongling.ctl room" in notice and "完整work_id" in notice
    assert "主人授权" in notice
    assistant_delta, _ = AssistantSessionManager._build_capability_delta_if_changed(12)
    assert "room inbox" in assistant_delta and "room draft" in assistant_delta
    assert "--as-assistant" in assistant_delta and "--synthesizer" in assistant_delta
    assert "主人授权" in assistant_delta
    board_delta, _ = AssistantSessionManager._build_capability_delta_if_changed(13)
    assert "room board" in board_delta and "room dispatch" in board_delta and "人工验收" in board_delta
    assert AssistantSessionManager._build_capability_delta_if_changed(current) == ("", current)
    policy_delta, _ = AssistantSessionManager._build_capability_delta_if_changed(14)
    assert "room policy" in policy_delta and "room patrol" in policy_delta
    assert "--file" in policy_delta and "room download" in policy_delta
    assert "room approvals" in policy_delta and "--revoke" in policy_delta and "绝不自行提权" in policy_delta


APPROVALS = ("approvals", "cg_x", "a1", "--revision", "3", "--policy-revision", "7")


def test_local_approval_rules_source_scoping_and_revoke(room):
    body, _ = room(*APPROVALS, "--requests", "assistant", "--results", "auto",
                   "--source", "h_me", "--source", "a2", "--minutes", "1440", "--limit", "100")
    common = dict(op="approvals", room="cg_x", member="a1", revision=3, policy_revision=7)
    assert body == {**common, "rules": dict(requests="assistant", results="auto", development="manual",
                                             sources=["h_me", "a2"], minutes=1440, limit=100)}
    assert room(*APPROVALS, "--revoke")[0] == {**common, "rules": None}
    ids = [f"h_{i}" for i in range(16)]
    body, _ = room(*APPROVALS, "--results", "assistant", *(arg for mid in ids for arg in ("--source", mid)))
    assert body["rules"] == dict(requests="manual", results="assistant", development="manual",
                                 sources=ids, minutes=60, limit=10)


@pytest.mark.parametrize("mode", ["auto", "assistant"])
def test_local_development_approval_requires_explicit_project_and_pinned_path(room, mode, tmp_path):
    cwd = str(tmp_path / "demo project")
    body, _ = room(*APPROVALS, "--development", mode, "--project", "p_demo", "--approve-workspace", cwd,
                   "--minutes", "1", "--limit", "1")
    assert body["expected_cwd"] == cwd
    assert body["rules"] == dict(requests="manual", results="manual", development=mode, sources=[],
                                 minutes=1, limit=1, project_id="p_demo")


def test_local_approval_audit_preserved_but_directories_opt_in_only(room, api):
    audit = dict(revision=3, active=True, detail="ok", expires=123, used=1, rules={}, log=[{"event": "review"}])
    api.side_effect = lambda *_: {"members": [dict(id="a1", approvals=audit, local_cwd="private directory")],
                                  "deliveries": [dict(local_cwd="private directory", draft="LOCAL ONLY")]}
    for args in [("status", "cg_x"), ("status", "cg_x", "--drafts"), (*APPROVALS, "--revoke")]:
        state = room(*args)[1]
        assert state["members"] == [dict(id="a1", approvals=audit)]
        assert "private directory" not in str(state)
    state = room("status", "cg_x", "--workspaces")[1]
    assert state["members"][0]["local_cwd"] == state["deliveries"][0]["local_cwd"] == "private directory"
    assert "LOCAL ONLY" not in str(state)


@pytest.mark.parametrize("options", [
    [], ["--requests", "manual"], ["--requests", "auto"], ["--results", "assistant"],
    ["--requests", "auto", "--source", "a1"], ["--results", "auto", "--source", "h_1", "--source", "h_1"],
    ["--requests", "assistant", *(arg for i in range(17) for arg in ("--source", f"h_{i}"))],
    ["--requests", "auto", "--source", "h_1", "--minutes", "0"],
    ["--requests", "auto", "--source", "h_1", "--minutes", "1441"],
    ["--results", "auto", "--source", "h_1", "--limit", "0"],
    ["--results", "auto", "--source", "h_1", "--limit", "101"],
    ["--development", "assistant", "--project", "p_a"],
    ["--development", "auto", "--approve-workspace", "local"],
    ["--development", "assistant", "--project", "p_a", "--approve-workspace", " "],
    ["--requests", "auto", "--source", "h_1", "--approve-workspace", "local"],
    ["--results", "auto", "--source", "h_1", "--project", "p_a"],
    ["--revoke", "--requests", "auto"], ["--revoke", "--minutes", "60"],
    ["--revoke", "--approve-workspace", "local"], ["--revoke", "--limit", "10"],
])
def test_invalid_local_approval_settings_never_post(room, api, options):
    with pytest.raises(SystemExit):
        room(*APPROVALS, *options)
    api.assert_not_called()


@pytest.mark.parametrize("versions", [
    ["--revision", "1"], ["--policy-revision", "3"],
    ["--revision", "-1", "--policy-revision", "3"], ["--revision", "3", "--policy-revision", "-1"],
])
def test_approvals_need_both_nonnegative_revisions_even_on_revoke(room, api, versions):
    with pytest.raises(SystemExit):
        room("approvals", "cg_x", "a1", "--revoke", *versions)
    api.assert_not_called()


def test_room_autonomy_cli(room, api):
    body, _ = room("assistant", "cg_x", "--name", "Host", "--mode", "codex", "--auto-publish", "--trust-remote")
    assert body["policy"]["trust_remote"] and body["auto_publish"]
    body, _ = room("policy", "cg_x", "a1", "--revision", "0", "--engine", "codex", "--listen", "follow",
                   "--topic", "color", "--cost-cents", "4", "--budget-cents", "8", "--allow-development")
    assert body["member"] == "a1" and body["client_id"] and body["policy"]["topics"] == ["color"]
    assert body["policy"]["allow_development"] and body["policy"]["cost_cents"] == 4
    assert body["policy"]["patrol_minutes"] == 0
    assert not body["policy"]["auto_dispatch"] and not body["policy"]["accept_dispatch"]
    assert not body["policy"]["trust_remote"] and not body["auto_publish"]
    assert room("dispatch", "cg_x", "item", "--revision", "2", "--development")[0]["op"] == "develop"
    body, _ = room("control", "cg_x", "job", "approve", "--revision", "1", "--approve-workspace", "local path")
    assert body["development"] and body["expected_cwd"] == "local path"
    api.side_effect = lambda *_: {"deliveries": [{"local_cwd": "private", "draft": "LOCAL ONLY"}]}
    assert room("status", "cg_x")[1]["deliveries"] == [{}]
    assert room("status", "cg_x", "--workspaces")[1]["deliveries"] == [{"local_cwd": "private"}]


def test_patrol_and_dispatch_permissions_are_independent(room):
    policy = ("policy", "cg_x", "a1", "--revision", "1", "--engine", "codex")
    coordinator = (*policy, "--listen", "coordinate", "--patrol-minutes", "15")
    body, _ = room(*coordinator)
    assert body["policy"]["patrol_minutes"] == 15 and not body["policy"]["auto_dispatch"]
    body, _ = room(*coordinator, "--auto-dispatch")
    assert body["policy"]["auto_dispatch"] and not body["policy"]["accept_dispatch"]
    assert not body["policy"]["trust_remote"] and not body["auto_publish"]
    body, _ = room(*policy, "--accept-dispatch")
    assert body["policy"]["accept_dispatch"] and not body["policy"]["auto_dispatch"]
    assert not body["policy"]["allow_development"]
    assert room("patrol", "cg_x", "a1", "--revision", "2", "--client-id", "once")[0] == {
        "op": "patrol", "room": "cg_x", "member": "a1", "revision": 2, "client_id": "once",
    }
    assert room("patrol", "cg_x", "a1", "--revision", "2")[0]["client_id"]


@pytest.mark.parametrize("argv", [
    ["patrol", "cg_x", "a1"],
    ["patrol", "cg_x", "", "--revision", "2"],
    ["patrol", "cg_x", "a1", "--revision", "-1"],
    ["policy", "cg_x", "a1", "--revision", "0", "--engine", "codex", "--patrol-minutes", "5"],
    ["policy", "cg_x", "a1", "--revision", "0", "--engine", "codex", "--listen", "coordinate", "--patrol-minutes", "1441"],
    ["policy", "cg_x", "a1", "--revision", "0", "--engine", "codex", "--listen", "coordinate", "--auto-dispatch"],
    ["policy", "cg_x", "a1", "--revision", "0", "--engine", "codex", "--listen", "coordinate", "--accept-dispatch"],
    ["policy", "cg_x", "a1", "--revision", "0", "--engine", "agy", "--accept-dispatch"],
    ["policy", "cg_x", "a1", "--revision", "0", "--engine", "inbox", "--listen", "follow"],
    ["policy", "cg_x", "a1", "--revision", "0", "--engine", "codex", "--budget-cents", "10"],
    ["control", "cg_x", "job", "resume", "--revision", "1", "--approve-workspace", "local"],
])
def test_invalid_permissions_never_sent(room, api, argv):
    with pytest.raises(SystemExit):
        room(*argv)
    api.assert_not_called()
