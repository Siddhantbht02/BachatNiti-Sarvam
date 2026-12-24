"""Sarvam Prism (System-1 Decisions API) connector."""

from __future__ import annotations

from typing import Any

import httpx

from .client import get_sarvam_base_url, get_sarvam_headers, raise_for_sarvam_response


async def evaluate_prism(
    state: Any,
    questions: dict[str, dict[str, Any]],
    model: str = "sarvam-prism",
) -> dict[str, Any]:
    """Send a state and typed questions (noul, choice, score) to Sarvam Prism."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=True)

    payload = {
        "model": model,
        "state": state,
        "questions": questions,
    }

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"{base_url}/v2/systemone",
            headers=headers,
            json=payload,
        )
    raise_for_sarvam_response(resp, "Prism")
    return resp.json()
