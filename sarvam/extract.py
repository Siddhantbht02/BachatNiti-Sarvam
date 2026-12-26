"""Sarvam Extract (Document AI) connector for bills and receipts."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from .client import SarvamAPIError, get_sarvam_base_url, get_sarvam_headers, raise_for_sarvam_response

TERMINAL_STATES = {"completed", "partially_completed", "failed", "rejected"}

DEFAULT_BILL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "merchant": {"type": "string", "description": "Merchant or restaurant name"},
        "bill_type": {"type": "string", "description": "Type of bill, e.g. food_delivery, grocery, retail"},
        "date": {"type": "string", "description": "Bill date in YYYY-MM-DD format"},
        "time": {"type": "string", "description": "Order or bill time in HH:MM 24-hour format"},
        "items": {
            "type": "array",
            "description": "Line items on the bill",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Item name"},
                    "quantity": {"type": "number", "description": "Quantity ordered"},
                    "unit_price": {"type": "number", "description": "Unit price per item in INR"},
                    "amount": {"type": "number", "description": "Line item total price in INR"},
                },
            },
        },
        "fees": {"type": "number", "description": "Delivery, packaging, or platform fees in INR"},
        "taxes": {"type": "number", "description": "Total GST or taxes in INR"},
        "discount": {"type": "number", "description": "Total discount applied in INR"},
        "printed_total": {"type": "number", "description": "Final printed grand total in INR"},
    },
}


STATEMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "bank_or_app": {"type": "string", "description": "Bank or UPI app name"},
        "transactions": {
            "type": "array",
            "description": "List of transactions from the bank or UPI statement",
            "items": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Transaction date in YYYY-MM-DD format"},
                    "merchant": {"type": "string", "description": "Merchant or payee name"},
                    "description": {"type": "string", "description": "Transaction narration"},
                    "amount": {"type": "number", "description": "Transaction amount in INR"},
                    "type": {"type": "string", "description": "debit or credit"},
                },
            },
        },
    },
}


async def submit_extract_job(
    file_bytes: bytes,
    filename: str,
    content_type: str = "application/pdf",
    schema: dict[str, Any] | None = None,
    language: str = "en-IN",
) -> dict[str, Any]:
    """Submit a document extraction job to Sarvam Extract."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=False)
    schema_payload = json.dumps(schema or DEFAULT_BILL_SCHEMA)

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{base_url}/doc-ai/v1/job/extract",
            headers=headers,
            files={"file": (filename, file_bytes, content_type)},
            data={"schema": schema_payload, "language": language},
        )
    raise_for_sarvam_response(resp, "Extract submit")
    return resp.json()


async def get_extract_status(job_id: str) -> dict[str, Any]:
    """Fetch the current status of a Sarvam Extract job."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=False)

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            f"{base_url}/doc-ai/v1/job/{job_id}/status",
            headers=headers,
        )
    raise_for_sarvam_response(resp, "Extract status")
    return resp.json()


async def get_extract_results(job_id: str) -> dict[str, Any]:
    """Fetch the completed extraction results for a Sarvam Extract job."""
    base_url = get_sarvam_base_url()
    headers = get_sarvam_headers(json_content=False)

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(
            f"{base_url}/doc-ai/v1/job/{job_id}/results",
            headers=headers,
        )
    raise_for_sarvam_response(resp, "Extract results")
    return resp.json()


async def extract_document(
    file_bytes: bytes,
    filename: str,
    content_type: str = "application/pdf",
    schema: dict[str, Any] | None = None,
    language: str = "en-IN",
    poll_interval: float = 2.0,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    """Submit a Sarvam Extract job, poll until terminal state, and return results."""
    job = await submit_extract_job(
        file_bytes=file_bytes,
        filename=filename,
        content_type=content_type,
        schema=schema,
        language=language,
    )
    job_id = job.get("job_id")
    if not job_id:
        raise SarvamAPIError("Sarvam Extract did not return a job_id.", detail=job)

    elapsed = 0.0
    status_data: dict[str, Any] = {}
    while elapsed < timeout_seconds:
        status_data = await get_extract_status(job_id)
        current_status = status_data.get("status")
        if current_status in TERMINAL_STATES:
            break
        await asyncio.sleep(poll_interval)
        elapsed += poll_interval
    else:
        raise SarvamAPIError(
            f"Sarvam Extract job {job_id} timed out after {timeout_seconds}s.",
            status_code=504,
            detail=status_data,
        )

    if status_data.get("status") not in {"completed", "partially_completed"}:
        raise SarvamAPIError(
            f"Sarvam Extract job {job_id} ended with status '{status_data.get('status')}'.",
            status_code=502,
            detail=status_data,
        )

    results = await get_extract_results(job_id)
    return {
        "job_id": job_id,
        "status": status_data.get("status"),
        "results": results,
    }
