"""Shared Sarvam AI HTTP client helpers with connection pooling."""

from __future__ import annotations

import os
from typing import Any

import httpx

_SHARED_CLIENT: httpx.AsyncClient | None = None


def get_shared_http_client() -> httpx.AsyncClient:
    """Return a reusable AsyncClient so TLS/HTTP2 connections stay open across Sarvam calls."""
    global _SHARED_CLIENT
    if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
        _SHARED_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(35.0, connect=10.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _SHARED_CLIENT


async def close_shared_http_client() -> None:
    """Close the shared AsyncClient cleanly on app shutdown."""
    global _SHARED_CLIENT
    if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
        await _SHARED_CLIENT.aclose()
    _SHARED_CLIENT = None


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
