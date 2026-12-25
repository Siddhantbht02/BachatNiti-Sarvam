"""Sarvam Speech-to-Text (Saaras / Dictate) connector."""

from __future__ import annotations

from typing import Any

import httpx

from .client import get_sarvam_base_url, get_sarvam_headers, raise_for_sarvam_response


async def transcribe_audio(
    audio_bytes: bytes,
    filename: str = "voice.webm",
    content_type: str = "audio/webm",
    language_code: str = "unknown",
    model: str = "saaras:v3",
) -> dict[str, Any]:
    """Transcribe Hindi, Hinglish, English, or Indian-language speech via Sarvam STT."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=False)

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{base_url}/speech-to-text",
            headers=headers,
            files={"file": (filename, audio_bytes, content_type)},
            data={"model": model, "language_code": language_code},
        )
    raise_for_sarvam_response(resp, "Speech-to-Text")
    return resp.json()
