"""Sarvam 105B Chat Completions & Language Identification connectors."""

from __future__ import annotations

from typing import Any

import httpx

from .client import get_sarvam_base_url, get_sarvam_headers, raise_for_sarvam_response


async def chat_completion(
    messages: list[dict[str, str]],
    model: str = "sarvam-105b",
    temperature: float = 0.1,
    max_tokens: int = 600,
) -> str:
    """Call Sarvam 105B (/v2/chat/completions) and return the assistant message content."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=True)
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{base_url}/v2/chat/completions",
            headers=headers,
            json=payload,
        )
    raise_for_sarvam_response(resp, "Chat")
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    return str(msg.get("content") or "").strip()


async def identify_language(text: str) -> dict[str, Any]:
    """Identify the primary language code and script of text via Sarvam LID API."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=True)
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{base_url}/text-lid",
            headers=headers,
            json={"input": text},
        )
    raise_for_sarvam_response(resp, "Language ID")
    return resp.json()
