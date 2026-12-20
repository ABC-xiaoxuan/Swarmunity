"""Zero-VRAM Cloud Voice Engine (TTS + optional Cloud STT) for Zhongling Assistant.

Designed specifically for:
- Zero local GPU / CPU ML footprint (never competes with local rendering workloads)
- Fast sentence-by-sentence streaming TTS (`edge-tts` neural voices by default, plus
  optional OpenAI-compatible TTS endpoint for future voice upgrades)
- Clean spoken-text sanitization (strips Markdown, code blocks, and raw file paths)
- Optional cloud Whisper STT (e.g. Groq Whisper Large v3 Turbo) alongside zero-key
  browser speech recognition and native `agy` audio listening
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

import httpx

from .config import DATA_DIR, ensure_data_dirs


VOICE_CONFIG_FILE = DATA_DIR / "voice_config.json"

# Curated natural conversational voices (tested for warm, low-robotic Chinese prosody)
VOICE_CATALOG: list[dict[str, str]] = [
    {
        "id": "zh-TW-HsiaoYuNeural",
        "name": "晓雨",
        "tag": "松弛自然 · 少播音腔 · 推荐",
        "lang": "zh-TW",
        "default_rate": "+2%",
        "sample": "好呀，路上慢点开，电脑那边我帮你盯着呢。",
    },
    {
        "id": "zh-CN-XiaoyiNeural",
        "name": "晓伊",
        "tag": "灵动口语 · 响应最快",
        "lang": "zh-CN",
        "default_rate": "+2%",
        "sample": "收到啦，那我先记下来，回头直接帮你发过去。",
    },
    {
        "id": "zh-CN-XiaoxiaoNeural",
        "name": "晓晓",
        "tag": "温柔标准",
        "lang": "zh-CN",
        "default_rate": "+2%",
        "sample": "刚帮你看了一眼，渲染还在稳稳跑着，别急呀。",
    },
    {
        "id": "zh-TW-HsiaoChenNeural",
        "name": "晓臻",
        "tag": "柔和治愈",
        "lang": "zh-TW",
        "default_rate": "+2%",
        "sample": "这个思路挺顺的，等会儿停好车我们接着细聊。",
    },
    {
        "id": "en-US-AvaMultilingualNeural",
        "name": "Ava",
        "tag": "中英混读丝滑",
        "lang": "multi",
        "default_rate": "+0%",
        "sample": "好的，agy 和 Codex 那边我都盯好了，放心开车吧。",
    },
    {
        "id": "zh-CN-YunxiNeural",
        "name": "云希",
        "tag": "阳光男声",
        "lang": "zh-CN",
        "default_rate": "+2%",
        "sample": "没问题，后台任务都正常，有什么想法随时说。",
    },
]

_DEFAULT_CONFIG: dict[str, Any] = {
    "tts_provider": "edge",  # "edge" | "openai_compat" | "fish_audio"
    "voice": "zh-TW-HsiaoYuNeural",
    "rate": "+2%",
    "pitch": "+0Hz",
    "voice_model": "",  # empty = auto-pick fastest Helium/Hydrogen Low model in agy
    "input_mode": "tap",  # "tap" | "handsfree" | "sr"
    "beep_enabled": True,
    "stt_provider": "browser",  # "browser" | "openai_compat"
    "stt_api_url": "",
    "stt_api_key": "",
    "stt_model": "whisper-large-v3-turbo",
    "tts_api_url": "",
    "tts_api_key": "",
    "tts_api_model": "tts-1",
    "tts_api_voice": "alloy",
}

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_CODEX_CITE_RE = re.compile(r":codex-file-citation\{[^}]*\}", re.IGNORECASE)
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"(?:file:///|[A-Za-z]:[\\/])[^\s，。！？、；：\"'<>()\[\]]+")
_MD_SYNTAX_RE = re.compile(r"[*_~#>|]+")
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)、])\s+", re.MULTILINE)
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\u2600-\u27BF"
    "\u2300-\u23FF"
    "\uFE0F"
    "]+",
    flags=re.UNICODE,
)


def clean_text_for_tts(raw: str) -> str:
    """Convert assistant Markdown reply into natural, speakable prose."""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = _CODEX_CITE_RE.sub("", s)
    s = _FENCED_CODE_RE.sub("，具体代码我发在屏幕上了。", s)
    s = _MD_LINK_RE.sub(lambda m: m.group(1), s)
    s = _URL_RE.sub("链接在屏幕上", s)
    s = _WIN_PATH_RE.sub("对应文件", s)
    s = _INLINE_CODE_RE.sub(lambda m: m.group(1) if len(m.group(1)) <= 24 and "\\" not in m.group(1) and "/" not in m.group(1) else "对应内容", s)
    s = _BULLET_PREFIX_RE.sub("", s)
    s = _MD_SYNTAX_RE.sub("", s)
    s = _EMOJI_RE.sub("", s)
    # Collapse whitespace & redundant punctuation
    s = re.sub(r"\s*\n+\s*", "。", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"[。，；]{2,}", lambda m: m.group(0)[0], s)
    s = s.strip(" ，。；：,.;:-")
    return s


def pick_fast_voice_model(available_models: list[dict[str, Any]] | None, configured: str = "") -> str:
    """Pick the lowest-latency `agy` model for voice chat (measured: Helium Low 1.49s < Hydrogen Low 2.03s)."""
    if configured and configured.strip():
        return configured.strip()
    ids = [str(m.get("id") or "") for m in (available_models or []) if isinstance(m, dict) and m.get("id")]
    preferred_order = (
        "gemini-helium-low",
        "gemini-4-hydrogen-low",
        "gemini-helium-medium",
        "gemini-4-hydrogen-medium",
        "gemini-4-carbon-low",
        "gemini-4-neon-low",
    )
    for cand in preferred_order:
        if cand in ids:
            return cand
    for mid in ids:
        low = mid.lower()
        if ("helium" in low or "hydrogen" in low) and "low" in low:
            return mid
    for mid in ids:
        low = mid.lower()
        if "gemini" in low and "low" in low:
            return mid
    return ""


class VoiceManager:
    """Persists voice preferences and handles zero-VRAM cloud TTS/STT synthesis."""

    def __init__(self, config_path: Path | None = None) -> None:
        self._path = config_path or VOICE_CONFIG_FILE
        self._lock = threading.RLock()
        self._cfg: dict[str, Any] = dict(_DEFAULT_CONFIG)
        self._cache: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._cache_max = 48
        self._load()

    def _load(self) -> None:
        try:
            if self._path.exists():
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    merged = dict(_DEFAULT_CONFIG)
                    for k in _DEFAULT_CONFIG:
                        if k in raw and raw[k] is not None:
                            merged[k] = raw[k]
                    self._cfg = merged
        except Exception:
            self._cfg = dict(_DEFAULT_CONFIG)

    def _save_locked(self) -> None:
        ensure_data_dirs()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def get_public_config(self) -> dict[str, Any]:
        with self._lock:
            c = dict(self._cfg)
        stt_key = str(c.pop("stt_api_key", "") or "")
        tts_key = str(c.pop("tts_api_key", "") or "")
        c["has_stt_key"] = bool(stt_key.strip())
        c["has_tts_key"] = bool(tts_key.strip())
        c["voices"] = VOICE_CATALOG
        return c

    def get_voice_model_setting(self) -> str:
        with self._lock:
            return str(self._cfg.get("voice_model") or "").strip()

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            for k, v in (patch or {}).items():
                if k not in _DEFAULT_CONFIG or v is None:
                    continue
                if k in ("stt_api_key", "tts_api_key"):
                    # Only overwrite secret when user explicitly supplies non-placeholder text
                    sv = str(v).strip()
                    if sv == "__CLEAR__":
                        self._cfg[k] = ""
                    elif sv:
                        self._cfg[k] = sv
                elif k == "beep_enabled":
                    self._cfg[k] = bool(v)
                else:
                    self._cfg[k] = str(v).strip()
            self._save_locked()
        return self.get_public_config()

    async def synthesize_speech(
        self,
        text: str,
        voice: str | None = None,
        rate: str | None = None,
        pitch: str | None = None,
    ) -> tuple[bytes, str]:
        """Synthesize speakable text into MP3 audio bytes (cached & zero local VRAM)."""
        clean = clean_text_for_tts(text)
        if not clean:
            raise ValueError("没有可朗读的文本内容")
        # Guard single-chunk length for snappy streaming
        if len(clean) > 600:
            clean = clean[:600]

        with self._lock:
            cfg = dict(self._cfg)

        provider = str(cfg.get("tts_provider") or "edge")
        eff_voice = (voice or str(cfg.get("voice") or "zh-CN-XiaoxiaoNeural")).strip()
        eff_rate = (rate or str(cfg.get("rate") or "+6%")).strip()
        eff_pitch = (pitch or str(cfg.get("pitch") or "+0Hz")).strip()

        # Normalize rate format for edge-tts (e.g. "+6%", "-4%", "+0%")
        if not re.match(r"^[+-]\d+%$", eff_rate):
            eff_rate = "+6%"
        if not re.match(r"^[+-]\d+Hz$", eff_pitch):
            eff_pitch = "+0Hz"

        cache_key = hashlib.sha1(
            f"{provider}|{eff_voice}|{eff_rate}|{eff_pitch}|{cfg.get('tts_api_url')}|{cfg.get('tts_api_voice')}|{clean}".encode(
                "utf-8"
            )
        ).hexdigest()

        with self._lock:
            hit = self._cache.get(cache_key)
            if hit is not None:
                self._cache.move_to_end(cache_key)
                return hit

        if provider == "fish_audio" and cfg.get("tts_api_key"):
            audio_bytes, mime = await self._synth_fish_audio(clean, cfg)
        elif provider == "openai_compat" and cfg.get("tts_api_url") and cfg.get("tts_api_key"):
            audio_bytes, mime = await self._synth_openai_compat(clean, cfg)
        else:
            audio_bytes, mime = await self._synth_edge_tts(clean, eff_voice, eff_rate, eff_pitch)

        if not audio_bytes:
            raise RuntimeError("语音合成返回为空")

        with self._lock:
            self._cache[cache_key] = (audio_bytes, mime)
            self._cache.move_to_end(cache_key)
            while len(self._cache) > self._cache_max:
                self._cache.popitem(last=False)

        return audio_bytes, mime

    async def stream_speech_chunks(
        self,
        text: str,
        voice: str | None = None,
        rate: str | None = None,
        pitch: str | None = None,
    ):
        """Async generator yielding MP3 chunks as soon as edge-tts produces them (~0.45s TTFB)."""
        clean = clean_text_for_tts(text)
        if not clean:
            return
        if len(clean) > 600:
            clean = clean[:600]
        with self._lock:
            cfg = dict(self._cfg)
        provider = str(cfg.get("tts_provider") or "edge")
        eff_voice = (voice or str(cfg.get("voice") or "zh-TW-HsiaoYuNeural")).strip()
        eff_rate = (rate or str(cfg.get("rate") or "+2%")).strip()
        eff_pitch = (pitch or str(cfg.get("pitch") or "+0Hz")).strip()
        if not re.match(r"^[+-]\d+%$", eff_rate):
            eff_rate = "+2%"
        if not re.match(r"^[+-]\d+Hz$", eff_pitch):
            eff_pitch = "+0Hz"

        cache_key = hashlib.sha1(
            f"{provider}|{eff_voice}|{eff_rate}|{eff_pitch}|{cfg.get('tts_api_url')}|{cfg.get('tts_api_voice')}|{clean}".encode(
                "utf-8"
            )
        ).hexdigest()
        with self._lock:
            hit = self._cache.get(cache_key)
        if hit is not None:
            yield hit[0]
            return

        if provider != "edge":
            audio_bytes, _ = await self.synthesize_speech(clean, voice=eff_voice, rate=eff_rate, pitch=eff_pitch)
            yield audio_bytes
            return

        import edge_tts  # type: ignore[import-not-found]

        comm = edge_tts.Communicate(text=clean, voice=eff_voice, rate=eff_rate, pitch=eff_pitch)
        parts: list[bytes] = []
        async for ch in comm.stream():
            if ch.get("type") == "audio" and ch.get("data"):
                chunk = ch["data"]
                parts.append(chunk)
                yield chunk
        if parts:
            full = b"".join(parts)
            with self._lock:
                self._cache[cache_key] = (full, "audio/mpeg")
                self._cache.move_to_end(cache_key)
                while len(self._cache) > self._cache_max:
                    self._cache.popitem(last=False)

    async def _synth_fish_audio(self, text: str, cfg: dict[str, Any]) -> tuple[bytes, str]:
        url = str(cfg.get("tts_api_url") or "https://api.fish.audio/v1/tts").strip()
        key = str(cfg.get("tts_api_key") or "").strip()
        ref_id = str(cfg.get("tts_api_voice") or "").strip()
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "model": str(cfg.get("tts_api_model") or "s1").strip() or "s1",
        }
        payload: dict[str, Any] = {"text": text, "format": "mp3", "latency": "balanced"}
        if ref_id:
            payload["reference_id"] = ref_id
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(url, headers=headers, json=payload)
            if r.status_code >= 400:
                raise RuntimeError(f"Fish Audio TTS 失败 ({r.status_code}): {r.text[:180]}")
            return r.content, "audio/mpeg"

    async def _synth_edge_tts(self, text: str, voice: str, rate: str, pitch: str) -> tuple[bytes, str]:
        try:
            import edge_tts  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("后端尚未安装 edge-tts，请运行 pip install edge-tts") from exc

        async def _run_once(v: str) -> bytes:
            comm = edge_tts.Communicate(text=text, voice=v, rate=rate, pitch=pitch)
            parts: list[bytes] = []
            async for ch in comm.stream():
                if ch.get("type") == "audio" and ch.get("data"):
                    parts.append(ch["data"])
            return b"".join(parts)

        try:
            data = await asyncio.wait_for(_run_once(voice), timeout=15.0)
            if data:
                return data, "audio/mpeg"
        except Exception:
            if voice != "zh-CN-XiaoxiaoNeural":
                data = await asyncio.wait_for(_run_once("zh-CN-XiaoxiaoNeural"), timeout=15.0)
                if data:
                    return data, "audio/mpeg"
            raise
        raise RuntimeError("edge-tts 未返回音频数据")

    async def _synth_openai_compat(self, text: str, cfg: dict[str, Any]) -> tuple[bytes, str]:
        url = str(cfg.get("tts_api_url") or "").strip()
        key = str(cfg.get("tts_api_key") or "").strip()
        model = str(cfg.get("tts_api_model") or "tts-1").strip()
        voice = str(cfg.get("tts_api_voice") or "alloy").strip()
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        payload = {"model": model, "voice": voice, "input": text, "response_format": "mp3"}
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(url, headers=headers, json=payload)
            if r.status_code >= 400:
                raise RuntimeError(f"云端 TTS 失败 ({r.status_code}): {r.text[:180]}")
            mime = r.headers.get("content-type", "audio/mpeg").split(";", 1)[0].strip() or "audio/mpeg"
            return r.content, mime

    async def transcribe_audio(self, raw_bytes: bytes, filename: str = "speech.webm", mime_type: str = "audio/webm") -> str:
        """Optional zero-VRAM cloud Whisper STT (e.g. Groq Whisper Large v3 Turbo)."""
        if not raw_bytes:
            return ""
        with self._lock:
            url = str(self._cfg.get("stt_api_url") or "").strip()
            key = str(self._cfg.get("stt_api_key") or "").strip()
            model = str(self._cfg.get("stt_model") or "whisper-large-v3-turbo").strip()
        if not url or not key:
            raise ValueError("尚未配置云端语音识别接口（可在语音设置里填入 Groq / OpenAI Whisper Key，或直接使用浏览器实时识别 / 原声直传）")
        headers = {"Authorization": f"Bearer {key}"}
        files = {"file": (filename or "speech.webm", raw_bytes, mime_type or "audio/webm")}
        data = {"model": model, "language": "zh", "response_format": "json"}
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(url, headers=headers, files=files, data=data)
            if r.status_code >= 400:
                raise RuntimeError(f"云端 STT 失败 ({r.status_code}): {r.text[:180]}")
            res = r.json()
            return str(res.get("text") or "").strip()
