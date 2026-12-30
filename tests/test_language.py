from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import zhongling.lang as lang_mod
from zhongling.assistant_session import AssistantSessionManager, _friendly_tool_status
from zhongling.collab import CollabManager
from zhongling.handoff import build_handoff_doc_prompt, build_successor_prompt
from zhongling.persona import PersonaManager


def test_lang_config_auto_follows_browser_then_os_and_explicit_overrides(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "language_config.json"
    monkeypatch.setattr(lang_mod, "LANG_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(lang_mod, "_cached_cfg", None)
    monkeypatch.setattr(lang_mod, "_cached_mtime", -1.0)
    monkeypatch.setattr(lang_mod, "detect_os_lang", lambda: "en")

    # Default auto with no browser_lang -> follows OS lang ("en")
    st0 = lang_mod.get_language_config(cfg_file)
    assert st0["mode"] == "auto"
    assert st0["os_lang"] == "en"
    assert st0["effective_lang"] == "en"
    assert lang_mod.is_english(cfg_file) is True

    # Auto mode with Chinese browser on English Linux VPS -> resolves to "zh"
    st1 = lang_mod.update_language_config(mode="auto", browser_lang="zh-CN", config_file=cfg_file)
    assert st1["mode"] == "auto"
    assert st1["browser_lang"] == "zh"
    assert st1["effective_lang"] == "zh"
    assert lang_mod.is_english(cfg_file) is False

    # Explicit override to "en" wins over Chinese browser_lang
    st2 = lang_mod.update_language_config(mode="en", config_file=cfg_file)
    assert st2["mode"] == "en"
    assert st2["effective_lang"] == "en"
    assert lang_mod.is_english(cfg_file) is True

    # Switching back to "auto" restores browser_lang ("zh")
    st3 = lang_mod.update_language_config(mode="auto", config_file=cfg_file)
    assert st3["mode"] == "auto"
    assert st3["effective_lang"] == "zh"


def test_bilingual_prompts_switch_with_effective_lang(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "language_config.json"
    monkeypatch.setattr(lang_mod, "LANG_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(lang_mod, "_cached_cfg", None)
    monkeypatch.setattr(lang_mod, "_cached_mtime", -1.0)

    # Test English mode
    lang_mod.update_language_config(mode="en", config_file=cfg_file)

    pm = PersonaManager.__new__(PersonaManager)
    pm._lock = __import__("threading").RLock()
    pm._persona = {
        "enabled": True,
        "version": 1,
        "summary": "Calm and sharp",
        "address_user": "Direct",
        "tone_rules": ["Concise"],
        "catchphrases": [],
        "avoid_rules": ["No filler"],
        "sample_dialogues": [],
    }
    p_en = pm.build_persona_prompt()
    assert "[Assistant Speaking Style" in p_en
    assert "respond in natural English" in p_en

    assert "Checking live session status" in _friendly_tool_status("python -m zhongling.ctl status")

    h_doc_en = build_handoff_doc_prompt(tmp_path / "h.md", title="Demo", project="Proj")
    assert "[Swarmunity Standard Session Handoff]" in h_doc_en
    h_succ_en = build_successor_prompt(tmp_path / "h.md", old_title="Demo")
    assert "fresh successor session" in h_succ_en

    cm = CollabManager(state_file=tmp_path / "collab.json")
    cm.set_mode("w1", mode="collab", host_name="Alice", allowed_nodes=["bob@example.com"], sync_relay=False)
    prompt_en, _ = cm.prepare_outbound_prompt("w1", "let's ship", is_host=False)
    assert "This session has switched to [Collaborative Session]" in prompt_en
    assert "Collaborator: let's ship" in prompt_en

    # Test Chinese mode
    lang_mod.update_language_config(mode="zh", config_file=cfg_file)
    p_zh = pm.build_persona_prompt()
    assert "【助理说话风格设定" in p_zh
    assert "正在查后台实时状态" in _friendly_tool_status("python -m zhongling.ctl status")

    h_doc_zh = build_handoff_doc_prompt(tmp_path / "h.md", title="Demo", project="Proj")
    assert "[Swarmunity 标准会话交接（Handoff）]" in h_doc_zh

    cm2 = CollabManager(state_file=tmp_path / "collab2.json")
    cm2.set_mode("w2", mode="collab", host_name="Alice", allowed_nodes=["bob@example.com"], sync_relay=False)
    prompt_zh, _ = cm2.prepare_outbound_prompt("w2", "开工", is_host=False)
    assert "本会话已转换为「协作 Session」" in prompt_zh
    assert "协作者：开工" in prompt_zh


def test_assistant_bootstrap_and_language_switch_notice(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "language_config.json"
    monkeypatch.setattr(lang_mod, "LANG_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(lang_mod, "_cached_cfg", None)
    monkeypatch.setattr(lang_mod, "_cached_mtime", -1.0)

    mgr = AssistantSessionManager.__new__(AssistantSessionManager)
    mgr._lock = __import__("threading").RLock()
    mgr._persona_mgr = None
    mgr._plugin_mgr = None
    mgr._brand_mgr = None
    mgr._messages = []
    mgr._pending_context_events = []
    mgr._staged_plugins_fp = ""

    lang_mod.update_language_config(mode="en", config_file=cfg_file)
    boot_en, _ = mgr._build_bootstrap_prefix()
    assert "Default response language: natural, concise English" in boot_en
    voice_en, _ = mgr._build_voice_bootstrap_prefix()
    assert "Speak naturally like a real phone call in English" in voice_en

    lang_mod.update_language_config(mode="zh", config_file=cfg_file)
    boot_zh, _ = mgr._build_bootstrap_prefix()
    assert "用户的常驻个人聊天搭档兼多 Agent 指挥助理" in boot_zh
    voice_zh, _ = mgr._build_voice_bootstrap_prefix()
    assert "回复必须像真人打电话" in voice_zh

    # Language switch queues a single deduplicated notice
    mgr.notify_language_changed("en")
    mgr.notify_language_changed("zh")
    assert len(mgr._pending_context_events) == 1
    assert "[SYSTEM_LANGUAGE_SWITCH]" in mgr._pending_context_events[0]
    assert "简体中文" in mgr._pending_context_events[0]
