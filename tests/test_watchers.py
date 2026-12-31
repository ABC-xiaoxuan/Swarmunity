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
