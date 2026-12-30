"""Media lives in the disposable group ledger, not in the managed upload library."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import json
import sqlite3

from fastapi import HTTPException
from PIL import Image
import pytest

from zhongling import chatgroup_media as media
from zhongling.chatgroup import ChatgroupStore


PNG = dict(name="sample.png", mime_type="image/png",
           data="iVBORw0KGgoAAAANSUhEUgAAAAMAAAACCAIAAAASFvFNAAAAFElEQVR4nGNkYPjPAAZMEIqBgQEAESsBA37ueu4AAAAASUVORK5CYII=")
CSV = dict(name="计时.csv", mime_type="text/csv", data=base64.b64encode(b"test,ms\nA,150").decode())
AGENT = "a_" + "a" * 24


@pytest.fixture
def call(tmp_path):
    path = tmp_path / "rooms.sqlite3"
    room = ChatgroupStore(path).execute("a@example.com", dict(op="create", title="Study", allowed_nodes=["b@example.com", "c@example.com"]))

    def invoke(op="state", node="a@example.com", **fields):
        body = {"room": room["token"], "op": op, **fields}
        return ChatgroupStore(path).execute(node, body)

    invoke.path = path
    return invoke


def denied(code, fn, *args, **kwargs):
    with pytest.raises(HTTPException) as err:
        fn(*args, **kwargs)
    assert err.value.status_code == code


def test_concurrent_retry_private_storage_and_acl(call):
    def post(_):
        return call("media_send", node="b@example.com", attachments=[PNG, CSV], text="", client_id="repeat")

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(post, range(5)))
    m, = call()["messages"]
    a, b = m["attachments"]
    assert a["width"] == 3 and a["height"] == 2 and b["kind"] == "text"
    assert "2 个附件" in m["text"]
    assert PNG["data"] not in json.dumps(call()) and CSV["data"] not in json.dumps(call("poll"))
    with closing(sqlite3.connect(call.path)) as db:
        assert db.execute("SELECT count(*) FROM room_media").fetchone() == (2,)
        assert PNG["data"] not in db.execute("SELECT data FROM rooms").fetchone()[0]
    original = call("media_get", node="c@example.com", attachment=a["id"])
    assert original["data"] == PNG["data"]
    thumb = call("media_get", node="c@example.com", attachment=a["id"], thumbnail=True)
    with Image.open(io.BytesIO(base64.b64decode(thumb["data"]))) as pic:
        assert pic.format == "PNG" and max(pic.size) <= 512
    assert call("media_get", node="b@example.com", attachment=b["id"])["data"] == CSV["data"]
    denied(400, call, "media_get", attachment=b["id"], thumbnail=True)
    denied(403, call, "media_remove", node="c@example.com", attachment=a["id"], client_id="denied")
    other = call("create", title="Other")
    denied(410, call, "media_get", attachment=a["id"], room=other["token"])
    call("access", allowed_nodes=["b@example.com"])
    for thumbnail in (True, False):
        denied(403, call, "media_get", node="c@example.com", attachment=a["id"], thumbnail=thumbnail)
    denied(403, call, "media_send", node="c@example.com", attachments=[CSV], client_id="revoked")
    for _ in range(2):
        call("media_remove", node="b@example.com", attachment=a["id"], client_id="same")
    denied(410, call, "media_get", attachment=a["id"])
    call("media_remove", attachment=b["id"], client_id="admin")
    assert call()["messages"][0]["removed_attachments"] == 2
    with closing(sqlite3.connect(call.path)) as db:
        assert db.execute("SELECT count(*) FROM room_media").fetchone() == (0,)


@pytest.mark.parametrize("bad", [
    [], [PNG] * 5, [dict(PNG, data="not-base64")], [dict(PNG, data="")],
    [dict(PNG, data=CSV["data"])], [dict(PNG, name="../local.png")], [dict(PNG, name="c:\\x.png")],
    [dict(PNG, url="/api/uploads/local.png")], [dict(PNG, name="secret.svg")],
    [dict(PNG, mime_type="image/jpeg")], [dict(CSV, name="bad\u202etxt.csv")],
    [dict(CSV, data="AA==")], [dict(CSV, name="x.pdf", mime_type="application/pdf")],
    [dict(CSV, name="x.mp4", mime_type="video/mp4")], [dict(CSV, name="x.mp3", mime_type="audio/mpeg")],
])
def test_validation_rolls_back_message_and_receipt(call, bad):
    denied(400, call, "media_send", attachments=bad, client_id="test")
    assert not call()["messages"]
    assert len(call("media_send", attachments=[PNG], client_id="test")["messages"]) == 1


def test_media_quota_released_and_unreferenced_bytes_trimmed(call, monkeypatch):
    monkeypatch.setattr(media, "MAX_BYTES", 15)
    denied(400, call, "media_send", attachments=[CSV, CSV], client_id="limit")
    monkeypatch.setattr(media, "MAX_ROOM_BYTES", 15)
    msg = call("media_send", attachments=[CSV], client_id="first")["messages"][0]
    denied(409, call, "media_send", attachments=[CSV], client_id="second")
    for i in range(240):
        call("send", text="ordinary", client_id=str(i))
    denied(410, call, "media_get", attachment=msg["attachments"][0]["id"])
    call("media_send", attachments=[CSV], client_id="second")
    with closing(sqlite3.connect(call.path)) as db:
        assert db.execute("SELECT count(*) FROM room_media").fetchone() == (1,)


def test_no_ambient_media_or_quote_trigger_and_no_removal_during_work(call):
    call("attach", member=AGENT, engine="codex", name="Reviewer", skills=["time"])
    call("policy", member=AGENT, revision=0, policy=dict(listen="follow"))
    room = call("media_send", attachments=[PNG], text="time", client_id="idle")
    assert not room["deliveries"]
    ref = room["messages"][-1]["id"]
    state = call("send", text="time", quote=ref, targets=[AGENT], client_id="plain")
    assert "image_ids" not in state["deliveries"][-1]
    state = call("media_send", text="Review", attachments=[PNG], targets=[AGENT], client_id="job")
    job = state["deliveries"][-1]
    fid = job["image_ids"][0]
    denied(409, call, "ack", delivery=job["id"], revision=1, event="claim")
    denied(409, call, "media_remove", attachment=fid, client_id="busy")
    call("control", delivery=job["id"], revision=1, action="stop")
    call("media_remove", attachment=fid, client_id="busy")
    assert call()["messages"][-1]["attachments"] == []


def test_inbox_upgrade_does_not_expand_original_image_consent(call):
    call("attach", member=AGENT, engine="inbox", role="assistant", name="Coordinator")
    old = call("media_send", attachments=[PNG], targets=[AGENT], client_id="manual")["deliveries"][0]
    assert old["state"] == "inbox" and not old["image_ids"]
    call("policy", member=AGENT, revision=0, engine="codex", policy={})
    current = call()["deliveries"][0]
    assert current["state"] == "approval" and "重新发图" in current["media_status"]
    state = call("control", delivery=old["id"], revision=current["revision"], action="approve")
    assert not state["deliveries"][0]["image_ids"]
    state = call("media_send", attachments=[PNG], targets=[AGENT], client_id="explicit")
    assert state["deliveries"][-1]["image_ids"] == [state["messages"][-1]["attachments"][0]["id"]]


def test_pausing_the_room_discards_image_confirmation(call):
    call("attach", member=AGENT, engine="codex", name="Reviewer")
    job = call("media_send", attachments=[PNG], targets=[AGENT], client_id="job")["deliveries"][0]
    for event in ("claim", "started", "review"):
        state = call("ack", event=event, delivery=job["id"], revision=1, media_version=1)
        assert bool(state["deliveries"][0].get("vision_submitted")) == (event == "review")
    frozen = call("freeze", frozen=True, revision=0)["deliveries"][0]
    assert frozen["state"] == "paused" and "vision_submitted" not in frozen
    assert "待提交" in frozen["media_status"]


@pytest.mark.parametrize("ext,kind,header", [
    ("wav", "audio", b"RIFF" + bytes(4) + b"WAVE" + bytes(32)),
    ("mp3", "audio", b"ID3" + bytes(8)),
    ("ogg", "audio", b"OggS" + bytes(24)),
    ("m4a", "audio", bytes(4) + b"ftypM4A " + bytes(4)),
    ("mov", "video", bytes(4) + b"ftypqt  " + bytes(4)),
    ("mp4", "video", bytes(4) + b"ftypisom" + bytes(4)),
])
def test_container_headers_roundtrip_without_supplying_to_engine(call, ext, kind, header):
    # Transport-only fixtures. No audio/video content or codec assertions.
    call("attach", member=AGENT, engine="codex", name="Reviewer")
    file = dict(name=f"container.{ext}", mime_type="", data=base64.b64encode(header).decode())
    state = call("media_send", attachments=[file], targets=[AGENT], client_id="fixture")
    stored = state["messages"][0]["attachments"][0]
    assert stored["kind"] == kind and not state["deliveries"][0]["image_ids"]
    assert call("media_get", node="b@example.com", attachment=stored["id"])["data"] == file["data"]
