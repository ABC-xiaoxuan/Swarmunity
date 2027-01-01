"""Unit tests for background watcher preview formatting and trigger notifications."""

from __future__ import annotations

from pathlib import Path
import pytest

from zhongling import watchers as watchers_mod
from zhongling.watchers import WatcherManager, _format_watcher_preview


def test_short_text_preserved_without_ellipsis() -> None:
    zh = "已完成全量回归测试，3721 热重载健康检查通过。"
    en = "All unit tests passed and health check returned 200."
    assert _format_watcher_preview(zh, max_chars=200) == zh
    assert _format_watcher_preview(en, max_chars=200) == en
    assert not _format_watcher_preview(zh, max_chars=200).endswith("…")
    assert not _format_watcher_preview(en, max_chars=200).endswith("…")


def test_multiline_chinese_markdown_repro_truncates_gracefully() -> None:
    # Reproduces the real-world multi-line summary where hard [:160] sliced inside 「同步前逐文件核」.
    raw = (
        "### 本轮收尾汇报\n\n"
        "- 已定位后台盯盘通知硬切 160 字导致半句话与格式损坏的问题，并在 `zhongling/watchers.py` 新增格式化函数。\n"
        "- 已补充完整单元测试并跑通全量回归套件，全部用例通过且零无关文件改动。\n"
        "- 同步前逐文件核对修改范围，确保仅同步目标源码和测试文件，不触碰运行期数据目录与本地配置。\n\n"
        "```bash\n"
        "python -m pytest tests/ -q\n"
        "```\n"
    )
    formatted = _format_watcher_preview(raw, max_chars=130)
    assert "\n" not in formatted
    assert "###" not in formatted
    assert "```" not in formatted
    assert formatted.endswith("…")
    assert len(formatted) <= 130
    assert "同步前逐文件核" not in formatted
    assert formatted.count("`") % 2 == 0
    # Should cut cleanly at the sentence boundary before the third bullet
    assert "全部用例通过且零无关文件改动…" in formatted


def test_markdown_inline_code_bold_and_links_never_leave_unclosed_markers() -> None:
    # 1. Cut right inside an inline code span (no spaces/punctuation near the boundary)
    code_raw = "已完成前置检查接下来马上开始修改`zhongling/watchers.py`以及`tests/test_watchers.py`中的逻辑"
    code_res = _format_watcher_preview(code_raw, max_chars=32)
    assert code_res.endswith("…")
    assert len(code_res) <= 32
    assert code_res.count("`") % 2 == 0

    # 2. Cut inside a bold span and inside a half-closed closing '**' (limit=40 lands between the two '*')
    bold_raw = "已完成**第一阶段修复**紧接着开始处理**后台盯盘通知摘要格式化与边界清理**的全部细节"
    for limit in (24, 28, 30, 35, 40):
        bold_res = _format_watcher_preview(bold_raw, max_chars=limit)
        assert bold_res.endswith("…")
        assert len(bold_res) <= limit
        assert bold_res.count("**") % 2 == 0
        assert bold_res.replace("**", "").count("*") % 2 == 0

    # 3. Markdown links converted cleanly to labels and truncated on clause boundary
    link_raw = (
        "已提交 [PR #20](https://github.com/swfly/Swarmunity/pull/20) 并更新 "
        "[watchers.py](file:///Users/xiaoxuan/Swarmunity/zhongling/watchers.py) 的摘要处理，"
        "同时补充了完整的回归测试与本地热重载验证。"
    )
    link_res = _format_watcher_preview(link_raw, max_chars=36)
    assert link_res == "已提交 PR #20 并更新 watchers.py 的摘要处理…"
    assert len(link_res) <= 36
    assert "https://" not in link_res
    assert "file://" not in link_res
    assert link_res.count("[") == link_res.count("]")

    # 4. Upstream already-truncated link / dangling '[' / short text with stray marker
    broken_link = "详细进度请见 [后台盯盘改造方案文档](https://github.com/swfly/Swarmunity/pull/999"
    broken_res = _format_watcher_preview(broken_link, max_chars=200)
    assert broken_res == "详细进度请见 后台盯盘改造方案文档"

    short_unclosed = "已修复 `zhongling/watchers.py 与 **摘要清理"
    short_res = _format_watcher_preview(short_unclosed, max_chars=200)
    assert short_res.count("`") % 2 == 0
    assert short_res.count("**") % 2 == 0
    assert "zhongling/watchers.py" in short_res

    dangling_bracket = "已完成全部检查随后继续整理[未闭合的标签名称而且这部分非常长一直超出限制"
    bracket_res = _format_watcher_preview(dangling_bracket, max_chars=22)
    assert bracket_res.endswith("…")
    assert len(bracket_res) <= 22
    assert bracket_res.count("[") == bracket_res.count("]")


def test_english_truncates_on_sentence_or_word_boundary() -> None:
    # Sentence boundary preference
    two_sentences = (
        "Updated watcher preview formatting in zhongling/watchers.py. "
        "Now running the full verification suite across all backend modules."
    )
    res_sentence = _format_watcher_preview(two_sentences, max_chars=80)
    assert res_sentence == "Updated watcher preview formatting in zhongling/watchers.py…"
    assert len(res_sentence) <= 80

    # Word boundary fallback (and '.' inside filename must not be treated as sentence end)
    single_sentence = (
        "Updated zhongling/watchers.py and added comprehensive regression coverage "
        "for multi-line markdown notifications"
    )
    res_word = _format_watcher_preview(single_sentence, max_chars=50)
    assert res_word.endswith("…")
    assert len(res_word) <= 50
    assert "zhongling/watchers.py" in res_word
    # Must not split "comprehensive" into "compreh…"
    assert not res_word.endswith("compreh…")
    assert res_word == "Updated zhongling/watchers.py and added…"


def test_unbroken_long_string_and_empty_inputs() -> None:
    assert _format_watcher_preview("") == ""
    assert _format_watcher_preview("   \n\t\n  ") == ""
    assert _format_watcher_preview("```\n```") == ""
    assert _format_watcher_preview("hello", max_chars=0) == ""

    token = "a" * 300
    res = _format_watcher_preview(token, max_chars=200)
    assert len(res) == 200
    assert res.endswith("…")
    assert res[:-1] == "a" * 199

    long_code = "`" + ("x" * 250) + "`"
    res_code = _format_watcher_preview(long_code, max_chars=60)
    assert len(res_code) <= 60
    assert res_code.endswith("…")
    assert res_code.count("`") % 2 == 0


@pytest.mark.parametrize("english", [False, True])
def test_execute_trigger_notification_uses_formatted_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, english: bool
) -> None:
    monkeypatch.setattr(watchers_mod, "is_english", lambda: english)
    notices: list[str] = []
    mgr = WatcherManager(
        daemon_url_fn=lambda: "http://127.0.0.1:3722",
        notify_cb=notices.append,
        store_path=tmp_path / "watchers.json",
        poll_interval_sec=60.0,
    )
    try:
        watcher = {
            "id": "w-test0001",
            "source_work_id": "src-1",
            "source_title": "Demo Session",
            "target_work_id": "",
            "target_title": "",
            "prompt": "",
            "status": "triggering",
        }
        mgr._watchers.append(dict(watcher))
        raw_preview = (
            "### Summary\n\n"
            "- Completed [PR #20](https://example.com/pr/20) with `watchers.py` fixes.\n"
            "- Verified every single regression test cleanly without breaking any existing notification format "
            "or truncating words in the middle of a sentence when the output grows beyond two hundred characters "
            "in total length across multiple paragraphs.\n"
        )
        by_id = {
            "src-1": {
                "work_id": "src-1",
                "state": "waiting_input",
                "last_agent_preview": raw_preview,
            }
        }
        mgr._execute_trigger(watcher, by_id)
    finally:
        mgr.shutdown()

    assert len(notices) == 1
    msg = notices[0]
    expected_prefix = "- Latest summary: " if english else "- 最新收尾摘要："
    summary_lines = [line for line in msg.splitlines() if line.startswith(expected_prefix)]
    assert len(summary_lines) == 1
    summary_body = summary_lines[0][len(expected_prefix) :]
    assert "###" not in summary_body
    assert "https://example.com" not in summary_body
    assert "PR #20" in summary_body
    assert summary_body.endswith("…")
    assert len(summary_body) <= 200
    assert summary_body.count("`") % 2 == 0


def test_notify_assistant_create_persist_and_mutual_exclusion(tmp_path: Path) -> None:
    store = tmp_path / "watchers.json"
    mgr = WatcherManager(
        daemon_url_fn=lambda: "http://127.0.0.1:9",
        notify_cb=lambda _txt: None,
        store_path=store,
        poll_interval_sec=60.0,
    )
    try:
        # Mutual exclusion between target_work_id and notify_assistant
        with pytest.raises(ValueError, match="不能同时指定"):
            mgr.add_watcher(
                source_work_id="src-1",
                target_work_id="tgt-1",
                prompt="go",
                notify_assistant=True,
            )

        # Create assistant-wakeup watcher and verify fields
        w = mgr.add_watcher(
            source_work_id="src-1",
            prompt="复核结果并发站内信汇报",
            note="等跑完自动处理",
            notify_assistant=True,
        )
        assert w["notify_assistant"] is True
        assert w["target_kind"] == "assistant"
        assert w["target_work_id"] == ""
        assert w["prompt"] == "复核结果并发站内信汇报"
        assert w["status"] == "watching"

        # Default silent watcher still works and defaults to notice
        w_silent = mgr.add_watcher(source_work_id="src-2")
        assert w_silent["notify_assistant"] is False
        assert w_silent["target_kind"] == "notice"
    finally:
        mgr.shutdown()

    # Reload from disk preserves notify_assistant and target_kind
    mgr2 = WatcherManager(
        daemon_url_fn=lambda: "http://127.0.0.1:9",
        store_path=store,
        poll_interval_sec=60.0,
    )
    try:
        items = mgr2.list_watchers(include_done=True)
        by_src = {it["source_work_id"]: it for it in items}
        assert by_src["src-1"]["notify_assistant"] is True
        assert by_src["src-1"]["target_kind"] == "assistant"
        assert by_src["src-1"]["prompt"] == "复核结果并发站内信汇报"
        assert by_src["src-2"]["notify_assistant"] is False
        assert by_src["src-2"]["target_kind"] == "notice"
    finally:
        mgr2.shutdown()


def test_notify_assistant_trigger_wakes_once_and_queues_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watchers_mod, "is_english", lambda: False)
    notices: list[str] = []
    wakeups: list[tuple[str, str]] = []

    def fake_assistant_cb(wrapped: str, disp: str) -> dict:
        wakeups.append((wrapped, disp))
        return {"ok": True, "queued": True, "queue_pos": 2}

    mgr = WatcherManager(
        daemon_url_fn=lambda: "http://127.0.0.1:9",
        notify_cb=notices.append,
        assistant_prompt_cb=fake_assistant_cb,
        store_path=tmp_path / "watchers.json",
        poll_interval_sec=60.0,
    )
    try:
        w = mgr.add_watcher(
            source_work_id="src-42",
            prompt="检查测试是否全绿，如果全绿就给对方发站内信",
            notify_assistant=True,
        )
        # Simulate two consecutive idle ticks via _tick_once monkeypatched snapshot
        class _FakeResp:
            status_code = 200

            @staticmethod
            def json() -> dict:
                return {
                    "items": [
                        {
                            "work_id": "src-42",
                            "title": "Build Pipeline",
                            "state": "waiting_input",
                            "last_agent_preview": "全部 42 项单测通过，产物已生成。",
                        }
                    ]
                }

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, path: str):
                assert path == "/api/snapshot"
                return _FakeResp()

        monkeypatch.setattr(watchers_mod.httpx, "Client", _FakeClient)

        # Tick 1: idle_streak becomes 1 (does not fire yet)
        mgr._tick_once()
        assert len(wakeups) == 0
        assert len(notices) == 0

        # Tick 2: idle_streak reaches 2 -> fires once!
        mgr._tick_once()
        assert len(notices) == 1
        assert len(wakeups) == 1
        wrapped, disp = wakeups[0]
        assert "src-42" in wrapped
        assert "waiting_input" in wrapped
        assert "全部 42 项单测通过" in wrapped
        assert "检查测试是否全绿，如果全绿就给对方发站内信" in wrapped
        assert "盯盘唤醒" in disp

        # Watcher is now triggered with queued detail
        done_items = mgr.list_watchers(include_done=True)
        entry = next(x for x in done_items if x["id"] == w["id"])
        assert entry["status"] == "triggered"
        assert "第 2 位" in entry["result_detail"]

        # Tick 3 & 4: must NOT re-trigger (single-shot)
        mgr._tick_once()
        mgr._tick_once()
        assert len(wakeups) == 1
        assert len(notices) == 1
    finally:
        mgr.shutdown()


def test_notify_assistant_default_prompt_and_failure_marks_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watchers_mod, "is_english", lambda: False)
    notices: list[str] = []
    wakeups: list[tuple[str, str]] = []

    # Case 1: empty prompt still wakes assistant with sensible default instruction
    mgr_ok = WatcherManager(
        daemon_url_fn=lambda: "http://127.0.0.1:9",
        notify_cb=notices.append,
        assistant_prompt_cb=lambda w, d: wakeups.append((w, d)) or {"ok": True, "queued": False},
        store_path=tmp_path / "watchers_ok.json",
        poll_interval_sec=60.0,
    )
    try:
        w = mgr_ok.add_watcher(source_work_id="src-default", notify_assistant=True)
        mgr_ok._execute_trigger(w, {"src-default": {"state": "waiting_input", "last_agent_preview": "done"}})
        assert len(wakeups) == 1
        assert "向用户汇报" in wakeups[0][0]
        entry = mgr_ok.list_watchers(include_done=True)[0]
        assert entry["status"] == "triggered"
    finally:
        mgr_ok.shutdown()

    # Case 2: wakeup callback failure marks status=failed and emits failure notice
    fail_notices: list[str] = []

    def boom(_w: str, _d: str) -> None:
        raise RuntimeError("queue full (20)")

    mgr_fail = WatcherManager(
        daemon_url_fn=lambda: "http://127.0.0.1:9",
        notify_cb=fail_notices.append,
        assistant_prompt_cb=boom,
        store_path=tmp_path / "watchers_fail.json",
        poll_interval_sec=60.0,
    )
    try:
        w = mgr_fail.add_watcher(source_work_id="src-err", prompt="继续", notify_assistant=True)
        mgr_fail._execute_trigger(w, {"src-err": {"state": "waiting_input", "last_agent_preview": "ok"}})
        entry = mgr_fail.list_watchers(include_done=True)[0]
        assert entry["status"] == "failed"
        assert "queue full (20)" in entry["result_detail"]
        assert any("唤醒失败" in n for n in fail_notices)
    finally:
        mgr_fail.shutdown()


def test_default_silent_watcher_never_wakes_assistant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watchers_mod, "is_english", lambda: False)
    notices: list[str] = []
    wakeups: list[tuple[str, str]] = []

    mgr = WatcherManager(
        daemon_url_fn=lambda: "http://127.0.0.1:9",
        notify_cb=notices.append,
        assistant_prompt_cb=lambda w, d: wakeups.append((w, d)),
        store_path=tmp_path / "watchers_silent.json",
        poll_interval_sec=60.0,
    )
    try:
        w = mgr.add_watcher(source_work_id="src-quiet")
        mgr._execute_trigger(w, {"src-quiet": {"state": "waiting_input", "last_agent_preview": "finished"}})
        assert len(notices) == 1
        assert len(wakeups) == 0
        entry = mgr.list_watchers(include_done=True)[0]
        assert entry["status"] == "triggered"
        assert entry["target_kind"] == "notice"
    finally:
        mgr.shutdown()


def test_ctl_watch_then_assistant_and_mutual_exclusion(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    import json
    import sys
    from zhongling import ctl

    captured: list[tuple[str, str, dict | None]] = []

    def fake_req(method: str, path: str, body=None, timeout: float = 15.0):
        captured.append((method, path, body))
        if path == "/api/snapshot":
            return {"items": [{"work_id": "w-src-1234", "title": "PaperBuild"}]}
        if path == "/api/watchers" and method == "POST":
            return {
                "ok": True,
                "watcher": {
                    "id": "w-abc",
                    "source_work_id": body["source_work_id"],
                    "notify_assistant": body["notify_assistant"],
                    "target_kind": "assistant" if body["notify_assistant"] else "notice",
                    "prompt": body["prompt"],
                },
            }
        if path.startswith("/api/watchers") and method == "GET":
            return {
                "watchers": [
                    {
                        "id": "w-abc",
                        "source_work_id": "w-src-1234",
                        "notify_assistant": True,
                        "target_work_id": "",
                        "target_title": "assistant",
                    },
                    {
                        "id": "w-def",
                        "source_work_id": "w-src-1234",
                        "notify_assistant": False,
                        "target_work_id": "w-tgt-9999",
                        "target_title": "ReviewSession",
                    },
                ]
            }
        return {"ok": True}

    monkeypatch.setattr(ctl, "_req", fake_req)

    # 1. Valid --then-assistant call
    monkeypatch.setattr(
        sys,
        "argv",
        ["ctl", "watch", "--after", "PaperBuild", "--then-assistant", "--prompt", "跑完立刻汇报"],
    )
    ctl.main()
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    post_call = next(c for c in captured if c[0] == "POST" and c[1] == "/api/watchers")
    assert post_call[2]["source_work_id"] == "w-src-1234"
    assert post_call[2]["notify_assistant"] is True
    assert post_call[2]["target_work_id"] == ""
    assert post_call[2]["prompt"] == "跑完立刻汇报"

    # 2. watchers list shows clear target_kind & target_display
    monkeypatch.setattr(sys, "argv", ["ctl", "watchers"])
    ctl.main()
    listed = json.loads(capsys.readouterr().out)["watchers"]
    assert listed[0]["target_kind"] == "assistant"
    assert listed[0]["target_display"] == "assistant"
    assert listed[1]["target_kind"] == "session"
    assert listed[1]["target_display"] == "ReviewSession"

    # 3. Mutual exclusion between --then-send and --then-assistant fails argparse cleanly
    monkeypatch.setattr(
        sys,
        "argv",
        ["ctl", "watch", "--after", "PaperBuild", "--then-send", "Other", "--then-assistant"],
    )
    with pytest.raises(SystemExit) as excinfo:
        ctl.main()
    assert excinfo.value.code == 2

