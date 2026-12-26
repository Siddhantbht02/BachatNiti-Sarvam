"""Sarvam Bulbul v4 Flash Text-to-Speech (TTS) connector."""

from __future__ import annotations

from typing import Any

import httpx

from .client import get_sarvam_base_url, get_sarvam_headers, raise_for_sarvam_response

DEFAULT_SPEAKER_BY_LANG: dict[str, str] = {
    "en-IN": "simran_en_customer",
    "hi-IN": "shreya_hi_news",
    "bn-IN": "shreya_hi_news",
    "ta-IN": "simran_en_customer",
    "te-IN": "simran_en_customer",
    "kn-IN": "simran_en_customer",
    "ml-IN": "simran_en_customer",
    "mr-IN": "shreya_hi_news",
    "gu-IN": "shreya_hi_news",
    "pa-IN": "shreya_hi_news",
    "od-IN": "shreya_hi_news",
}


async def text_to_speech(
    text: str,
    language_code: str = "en-IN",
    speaker: str | None = None,
    model: str = "bulbul:v4-flash",
    output_audio_codec: str = "mp3",
    speech_sample_rate: int = 24000,
) -> dict[str, Any]:
    """Convert text (up to 2500 chars) to speech audio via Sarvam Bulbul v4 Flash."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=True)
    chosen_speaker = speaker or DEFAULT_SPEAKER_BY_LANG.get(language_code, "simran_en_customer")
    payload = {
        "text": text[:2500],
        "language_code": language_code,
        "model": model,
        "speaker": chosen_speaker,
        "output_audio_codec": output_audio_codec,
        "speech_sample_rate": speech_sample_rate,
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{base_url}/text-to-speech",
            headers=headers,
            json=payload,
        )
    raise_for_sarvam_response(resp, "TTS")
    data = resp.json()
    audios = data.get("audios") or []
    return {
        "audio_base64": audios[0] if audios else "",
        "codec": output_audio_codec,
        "language_code": language_code,
        "model": model,
    }
