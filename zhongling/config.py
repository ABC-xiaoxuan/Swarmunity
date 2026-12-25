"""Configuration and path helpers for Zhongling."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = BASE_DIR / "web"
DATA_DIR = Path(os.environ.get("ZHONGLING_DATA_DIR", str(BASE_DIR / "data")))
MEMORY_DIR = DATA_DIR / "memory"
JOURNAL_PATH = DATA_DIR / "journal.md"
STATE_PATH = DATA_DIR / "state.json"

# Antigravity CLI local data directories
USER_HOME = Path.home()
AGY_HOME = Path(
    os.environ.get(
        "ZHONGLING_AGY_HOME",
        str(USER_HOME / ".gemini" / "antigravity-cli"),
    )
)
AGY_BRAIN_DIR = AGY_HOME / "brain"

# Polling & state machine thresholds (seconds)
SCAN_INTERVAL_SEC = float(os.environ.get("ZHONGLING_SCAN_INTERVAL", "3.0"))
RUNNING_RECENCY_SEC = float(os.environ.get("ZHONGLING_RUNNING_RECENCY", "25.0"))
TOOL_STALL_SEC = float(os.environ.get("ZHONGLING_TOOL_STALL", "45.0"))
ACTIVE_WINDOW_HOURS = float(os.environ.get("ZHONGLING_ACTIVE_WINDOW_HOURS", "36.0"))

DEFAULT_HOST = os.environ.get("ZHONGLING_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("ZHONGLING_PORT", "3721"))
DAEMON_HOST = os.environ.get("ZHONGLING_DAEMON_HOST", "127.0.0.1")
DAEMON_PORT = int(os.environ.get("ZHONGLING_DAEMON_PORT", "3722"))
DAEMON_URL = os.environ.get("ZHONGLING_DAEMON_URL", f"http://{DAEMON_HOST}:{DAEMON_PORT}")
# Empty string = follow local agy settings.json default model (never force fake aliases like "flash")
DEFAULT_AGENTIC_MODEL = os.environ.get("ZHONGLING_MODEL", "")

# Seeded from live `agy acp` session/new response; refreshed dynamically once ACP connects
DEFAULT_AVAILABLE_MODELS: list[dict[str, str]] = [
    {"id": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
    {"id": "gemini-4-neon-xhigh", "name": "Gemini 4 Neon (XHigh)"},
    {"id": "gemini-4-neon-medium", "name": "Gemini 4 Neon (Medium)"},
    {"id": "gemini-4-neon-low", "name": "Gemini 4 Neon (Low)"},
    {"id": "gemini-4-carbon-high", "name": "Gemini 4 Carbon (High)"},
    {"id": "gemini-4-carbon-medium", "name": "Gemini 4 Carbon (Medium)"},
    {"id": "gemini-4-carbon-low", "name": "Gemini 4 Carbon (Low)"},
    {"id": "gemini-4-hydrogen-high", "name": "Gemini 4 Hydrogen (High)"},
    {"id": "gemini-4-hydrogen-xhigh", "name": "Gemini 4 Hydrogen (XHigh)"},
    {"id": "gemini-4-hydrogen-medium", "name": "Gemini 4 Hydrogen (Medium)"},
    {"id": "gemini-4-hydrogen-low", "name": "Gemini 4 Hydrogen (Low)"},
    {"id": "gemini-pro-orchestrator-neon", "name": "Orchestrator (Neon)"},
    {"id": "gemini-pro-orchestrator", "name": "Orchestrator"},
    {"id": "gemini-pro-orchestrator-argon", "name": "Orchestrator (Argon)"},
    {"id": "claude-opus-5-5-high", "name": "Claude Opus 5.5 (High)"},
    {"id": "claude-opus-5-5-medium", "name": "Claude Opus 5.5 (Medium)"},
    {"id": "claude-opus-5-5-low", "name": "Claude Opus 5.5 (Low)"},
    {"id": "claude-sonnet-5-5-high", "name": "Claude Sonnet 5.5 (High)"},
    {"id": "claude-sonnet-5-5-medium", "name": "Claude Sonnet 5.5 (Medium)"},
    {"id": "claude-sonnet-5-5-low", "name": "Claude Sonnet 5.5 (Low)"},
]

DEFAULT_AVAILABLE_MODES: list[dict[str, str]] = [
    {"id": "auto", "name": "Auto"},
    {"id": "accept-edits", "name": "Accept edits"},
    {"id": "plan", "name": "Plan"},
    {"id": "default", "name": "Default"},
]

DEFAULT_AVAILABLE_EFFORTS: list[dict[str, str]] = [
    {"id": "low", "name": "Low"},
    {"id": "medium", "name": "Medium"},
    {"id": "high", "name": "High"},
    {"id": "xhigh", "name": "Extra"},
]


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)


def get_neutral_worker_cwd() -> Path:
    """Return an isolated empty working directory outside BASE_DIR.

    Spawning `agy acp` or `codex app-server` in BASE_DIR causes unrelated
    managed sessions to inherit Swarmunity's own `AGENTS.md` (via process CWD
    or upward repo traversal). Using a neutral temp directory guarantees zero
    cross-repo rule leakage.
    """
    neutral = Path(tempfile.gettempdir()) / "swarmunity_worker_cwd"
    neutral.mkdir(parents=True, exist_ok=True)
    return neutral


IMAGE_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
}


def sniff_image_mime(raw: bytes, fallback: str = "image/png") -> str:
    """Detect real image MIME type from raw file magic bytes instead of trusting filename/header."""
    if raw:
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if raw.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if raw.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif"
        if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            return "image/webp"
        if raw.startswith(b"BM"):
            return "image/bmp"
    norm = (fallback or "image/png").split(";", 1)[0].strip().lower()
    if norm == "image/jpg":
        return "image/jpeg"
    return norm or "image/png"


def image_ext_for_mime(mime: str, default: str = ".png") -> str:
    norm = (mime or "").split(";", 1)[0].strip().lower()
    return IMAGE_MIME_TO_EXT.get(norm, default)
