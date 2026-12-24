"""Shared room protocol validation for the relay and local-only rooms."""
from __future__ import annotations

import secrets

from fastapi import HTTPException


TERMINAL = {"done", "stopped", "failed", "expired"}


def uid(prefix: str) -> str:
    return prefix + "_" + secrets.token_hex(12)


def require(ok, detail: str, status=400):
    if not ok:
        raise HTTPException(status, detail)


def field(value, limit, label="内容"):
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit and "\0" not in value,
            f"{label}需为 1–{limit} 字符")
    return value.strip()
