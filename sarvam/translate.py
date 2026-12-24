"""Sarvam Translate connector."""

from __future__ import annotations

from typing import Any

import httpx

from .client import get_sarvam_base_url, get_sarvam_headers, raise_for_sarvam_response


async def translate_text(
    text: str,
    source_language_code: str = "auto",
    target_language_code: str = "en-IN",
    model: str = "mayura:v1",
    mode: str | None = "code-mixed",
    output_script: str | None = None,
    numerals_format: str = "international",
    enable_preprocessing: bool = True,
) -> dict[str, Any]:
    """Translate text using Sarvam Translate API."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=True)

    payload: dict[str, Any] = {
        "input": text,
        "source_language_code": source_language_code,
        "target_language_code": target_language_code,
        "model": model,
        "numerals_format": numerals_format,
        "enable_preprocessing": enable_preprocessing,
    }
    if mode:
        payload["mode"] = mode
    if output_script:
        payload["output_script"] = output_script

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"{base_url}/translate",
            headers=headers,
            json=payload,
        )
    raise_for_sarvam_response(resp, "Translate")
    return resp.json()
