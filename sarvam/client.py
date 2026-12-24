"""Shared Sarvam AI HTTP client helpers."""

from __future__ import annotations

import os
from typing import Any

import httpx


class SarvamAPIError(Exception):
    """Raised when a Sarvam API call fails or configuration is missing."""

    def __init__(self, message: str, status_code: int = 502, detail: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.detail = detail


def get_sarvam_base_url() -> str:
    return os.getenv("SARVAM_BASE_URL", "https://api.sarvam.ai").strip().rstrip("/")


def get_sarvam_api_key() -> str:
    api_key = os.getenv("SARVAM_API_KEY", "").strip()
    if not api_key:
        raise SarvamAPIError(
            "Sarvam API key is not configured. Set SARVAM_API_KEY in .env.",
            status_code=503,
        )
    return api_key


def get_sarvam_headers(json_content: bool = True) -> dict[str, str]:
    headers = {"api-subscription-key": get_sarvam_api_key()}
    if json_content:
        headers["Content-Type"] = "application/json"
    return headers


def raise_for_sarvam_response(resp: httpx.Response, context: str) -> None:
    if resp.status_code < 400:
        return
    try:
        detail = resp.json()
    except ValueError:
        detail = resp.text
    raise SarvamAPIError(
        f"Sarvam {context} failed with HTTP {resp.status_code}",
        status_code=resp.status_code,
        detail=detail,
    )
