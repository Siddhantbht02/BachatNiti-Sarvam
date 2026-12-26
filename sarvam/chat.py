"""Sarvam 105B Chat Completions (streaming + non-streaming) & Language Identification."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from .client import get_sarvam_base_url, get_sarvam_headers, get_shared_http_client, raise_for_sarvam_response


async def chat_completion(
    messages: list[dict[str, str]],
    model: str = "sarvam-105b",
    temperature: float = 0.1,
    max_tokens: int = 800,
) -> str:
    """Call Sarvam 105B (/v2/chat/completions) reusing the shared HTTP client."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=True)
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    client = get_shared_http_client()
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


async def chat_completion_stream(
    messages: list[dict[str, str]],
    model: str = "sarvam-105b",
    temperature: float = 0.2,
    max_tokens: int = 800,
) -> AsyncIterator[str]:
    """Stream tokens from Sarvam 105B (/v2/chat/completions with stream=True)."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=True)
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    client = get_shared_http_client()
    async with client.stream(
        "POST",
        f"{base_url}/v2/chat/completions",
        headers=headers,
        json=payload,
    ) as resp:
        if resp.status_code >= 400:
            await resp.aread()
            raise_for_sarvam_response(resp, "Chat stream")
        async for line in resp.aiter_lines():
            if not line or not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                break
            try:
                obj = json.loads(chunk)
            except json.JSONDecodeError:
                continue
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            content = delta.get("content")
            if content:
                yield str(content)


async def identify_language(text: str) -> dict[str, Any]:
    """Identify the primary language code and script of text via Sarvam LID API."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=True)
    client = get_shared_http_client()
    resp = await client.post(
        f"{base_url}/text-lid",
        headers=headers,
        json={"input": text},
    )
    raise_for_sarvam_response(resp, "Language ID")
    return resp.json()
