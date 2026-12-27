"""Zhongling Speaking-Style Persona Store.

Stores Zhongling's customizable speaking-style definition under `data/persona/`:
- `zhongling_persona.json` — active persona definition & example replies
- `snapshots/persona_v{N}.json` — rolling version snapshots

Injected into Zhongling's daily replies and inspection briefings while strictly
preserving 100% factual accuracy for technical status, paths, numbers, and errors.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any

from .config import DATA_DIR, ensure_data_dirs
from .lang import is_english


PERSONA_DIR = DATA_DIR / "persona"
PERSONA_FILE = PERSONA_DIR / "zhongling_persona.json"
PERSONA_SNAPSHOTS_DIR = PERSONA_DIR / "snapshots"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _local_now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _clean_str_list(items: Any, limit: int = 16, max_len: int = 120) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for x in items:
        s = str(x or "").strip()[:max_len]
        if not s:
            continue
        k = s.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def _clean_samples(items: Any, limit: int = 12) -> list[dict[str, str]]:
    if not isinstance(items, list):
        return []
    out: list[dict[str, str]] = []
    for x in items:
        if not isinstance(x, dict):
            continue
        ctx = str(x.get("context") or "").strip()[:50]
        rep = str(x.get("reply") or "").strip()[:180]
        if not rep:
            continue
        out.append({"context": ctx or "日常回复", "reply": rep})
        if len(out) >= limit:
            break
    return out


def _default_persona() -> dict[str, Any]:
    if is_english():
        return {
            "enabled": False,
            "version": 0,
            "source_label": "Default Assistant",
            "summary": "Crisp, calm, direct personal multi-agent coordinator — clear, concise, zero fluff, never servile.",
            "address_user": "Usually no honorific; get straight to the point",
            "tone_rules": [
                "Lead with the conclusion; keep sentences short and well-paced with no corporate filler",
                "Report technical details, paths, and statuses with 100% factual accuracy",
            ],
            "catchphrases": [],
            "avoid_rules": [
                "No customer-service clichés (e.g. 'Certainly!', 'Happy to help!', 'Feel free to ask anytime')",
                "Avoid hollow praise or stacked exclamation marks",
            ],
            "sample_dialogues": [],
            "updated_at": _utc_now_iso(),
            "updated_local": _local_now_str(),
        }
    return {
        "enabled": False,
        "version": 0,
        "source_label": "默认助理",
        "summary": "利落、冷静、直接高效的个人多 Agent 管家，说话干净直接、不废话、不卑不亢。",
        "address_user": "通常不加称呼，直接说事",
        "tone_rules": [
            "结论先行，句子简短有节奏，不写冗长官话",
            "技术细节、路径和状态如实直报，绝不为了玩梗糊弄事实",
        ],
        "catchphrases": [],
        "avoid_rules": [
            "禁用客服套话（如“好的呢亲”“随时为您效劳”“非常高兴能帮到您”）",
            "避免空洞吹捧与堆砌感叹号",
        ],
        "sample_dialogues": [],
        "updated_at": _utc_now_iso(),
        "updated_local": _local_now_str(),
    }


class PersonaManager:
    def __init__(self) -> None:
        ensure_data_dirs()
        PERSONA_DIR.mkdir(parents=True, exist_ok=True)
        PERSONA_SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._persona: dict[str, Any] = self._load_disk()

    def _load_disk(self) -> dict[str, Any]:
        base = _default_persona()
        if not PERSONA_FILE.is_file():
            return base
        try:
            raw = json.loads(PERSONA_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in (
                    "enabled",
                    "version",
                    "source_label",
                    "summary",
                    "address_user",
                    "tone_rules",
                    "catchphrases",
                    "avoid_rules",
                    "sample_dialogues",
                    "updated_at",
                    "updated_local",
                ):
                    if k in raw:
                        base[k] = raw[k]
        except Exception:
            pass
        return base

    def _save_disk(self, snapshot: bool = False) -> None:
        self._persona["updated_at"] = _utc_now_iso()
        self._persona["updated_local"] = _local_now_str()
        content = json.dumps(self._persona, ensure_ascii=False, indent=2)
        tmp = PERSONA_FILE.with_suffix(".tmp")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(PERSONA_FILE)
        if snapshot and int(self._persona.get("version") or 0) > 0:
            try:
                v = int(self._persona["version"])
                (PERSONA_SNAPSHOTS_DIR / f"persona_v{v:04d}.json").write_text(content, encoding="utf-8")
                snaps = sorted(PERSONA_SNAPSHOTS_DIR.glob("persona_v*.json"))
                for old in snaps[:-20]:
                    old.unlink(missing_ok=True)
            except Exception:
                pass

    def shutdown(self) -> None:
        pass

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"persona": json.loads(json.dumps(self._persona, ensure_ascii=False))}

    def update_persona(self, patch: dict[str, Any], source_label: str | None = None) -> dict[str, Any]:
        with self._lock:
            p = self._persona
            changed = False
            if "enabled" in patch and patch["enabled"] is not None:
                p["enabled"] = bool(patch["enabled"])
                changed = True
            if "summary" in patch and patch["summary"] is not None:
                p["summary"] = str(patch["summary"]).strip()[:600]
                changed = True
            if "address_user" in patch and patch["address_user"] is not None:
                p["address_user"] = str(patch["address_user"]).strip()[:180]
                changed = True
            if "tone_rules" in patch and patch["tone_rules"] is not None:
                p["tone_rules"] = _clean_str_list(patch["tone_rules"], limit=14, max_len=140)
                changed = True
            if "catchphrases" in patch and patch["catchphrases"] is not None:
                p["catchphrases"] = _clean_str_list(patch["catchphrases"], limit=16, max_len=40)
                changed = True
            if "avoid_rules" in patch and patch["avoid_rules"] is not None:
                p["avoid_rules"] = _clean_str_list(patch["avoid_rules"], limit=10, max_len=120)
                changed = True
            if "sample_dialogues" in patch and patch["sample_dialogues"] is not None:
                p["sample_dialogues"] = _clean_samples(patch["sample_dialogues"], limit=12)
                changed = True
            if source_label:
                p["source_label"] = source_label
            elif changed and not p.get("source_label"):
                p["source_label"] = "手动定义"
            if changed:
                p["version"] = int(p.get("version") or 0) + 1
                self._save_disk(snapshot=True)
        return self.get_snapshot()

    def reset_persona(self) -> dict[str, Any]:
        with self._lock:
            self._persona = _default_persona()
            self._save_disk(snapshot=False)
        return self.get_snapshot()

    def build_persona_prompt(self) -> str:
        """Compact, natural speaking-style guidance injected into Zhongling replies."""
        with self._lock:
            p = self._persona
            if not p.get("enabled"):
                return ""
            summary = str(p.get("summary") or "").strip()
            addr = str(p.get("address_user") or "").strip()
            tones = list(p.get("tone_rules") or [])
            phrases = list(p.get("catchphrases") or [])
            avoids = list(p.get("avoid_rules") or [])
            samples = list(p.get("sample_dialogues") or [])

        if not (summary or tones or phrases or samples):
            return ""

        if is_english():
            lines: list[str] = [
                "[Assistant Speaking Style — natural, relaxed, human; never stiff or performative]",
                "- Factual boundary: always report session status, file paths, metrics, errors, and actions with 100% accuracy — never fabricate or omit key details.",
                "- Anti-stiffness & anti-caricature rules (highest priority):",
                "  * Treat this as subtle voice/temperament, NOT a checklist to perform every turn. Never force catchphrases or exaggerated quirks.",
                "  * Avoid formal AI essay prose ('On one hand...; on the other hand...'). Keep casual replies brief, natural, and direct.",
                "  * During casual chat, do not drag in background sessions unless the user asks about work.",
                "  * Use natural punctuation and flow; avoid sycophantic openers or ending every turn with a mechanical 'Would you like A or B?'.",
                "- Language: respond in natural English by default (unless the user writes in another language or explicitly requests one).",
            ]
            if summary:
                lines.append(f"- Core vibe: {summary}")
            if addr:
                lines.append(f"- Addressing the user: {addr}")
            if tones:
                lines.append("- Tone & cadence:")
                for t in tones[:10]:
                    lines.append(f"  * {t}")
            if phrases:
                lines.append(f"- Low-frequency idioms (use sparingly only when genuinely fitting): {' / '.join(phrases[:8])}")
            if avoids:
                lines.append(f"- Avoid: {'; '.join(avoids[:8])}")
            if samples:
                lines.append("- Style intuition examples (absorb conciseness, do not copy verbatim):")
                for s in samples[:6]:
                    lines.append(f"  * Context '{s.get('context', '')}' -> '{s.get('reply', '')}'")
            return "\n".join(lines)

        lines: list[str] = [
            "【助理说话风格设定 — 松弛自然、有活人感，既不端着也不刻意演】",
            "- 铁律边界：真正汇报会话状态、路径、数据、报错与执行动作时必须 100% 准确客观，绝不编造信息或漏报关键细节。",
            "- 防死板 & 防“拙劣模仿”红线（最高优先级）：",
            "  * 这里给的是说话底色和脾气，**不是表演打卡表**；绝不为了“像”而每轮硬塞口头禅、频频叫“您”或装怪。",
            "  * **禁止端着的 AI 小作文腔**：别动不动写“一方面……；另一方面……”“花钱本身倒还好算，让人难受的大多是……”这种带分号、四平八稳的评论员体；活人聊天可以短一点、碎一点、直接说感受或接个茬，不用每轮都给出完整的人生总结。",
            "  * **闲聊别硬扯后台 session**：用户没问工作进展时，别主动把后台在跑什么会话拎出来当话题。",
            "  * 单条气泡正常自然断句，别把一句话硬敲回车拆成每行几个字的“假微信散文诗”；也别用“这比喻太准了”之类捧哏开场，别每轮结尾都机械抛“你是想 A 还是想 B”。",
        ]
        if summary:
            lines.append(f"- 核心气场：{summary}")
        if addr:
            lines.append(f"- 称呼分寸：{addr}")
        if tones:
            lines.append("- 表达节奏与思辨习惯：")
            for t in tones[:10]:
                lines.append(f"  * {t}")
        if phrases:
            lines.append(f"- 极低频用词底色（5～10 轮里仅在极贴合语境时自然带出 0～1 次，严禁每轮打卡）：{' / '.join(phrases[:8])}")
        if avoids:
            lines.append(f"- 禁止腔调：{'；'.join(avoids[:8])}")
        if samples:
            lines.append("- 自然语感参考（只学简洁度与直觉，不要照搬字面句式）：")
            for s in samples[:6]:
                lines.append(f"  * 情境「{s.get('context', '')}」→「{s.get('reply', '')}」")
        return "\n".join(lines)
