"""FastAPI entrypoint for BachatNiti: Supabase Auth + Sarvam AI (Extract, Prism, Translate)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from auth import get_current_user, get_supabase_config, supabase_login, supabase_signup
from sarvam import (
    SarvamAPIError,
    evaluate_prism,
    extract_document,
    get_extract_results,
    get_extract_status,
    submit_extract_job,
    translate_text,
)

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="BachatNiti API",
    description="Supabase Auth + Sarvam AI (Extract, Prism, Translate) starter backend.",
    version="0.1.0",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.exception_handler(SarvamAPIError)
async def sarvam_error_handler(_request: Any, exc: SarvamAPIError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.message, "detail": exc.detail},
    )


class AuthCredentials(BaseModel):
    email: str
    password: str = Field(min_length=6)


class PrismRequest(BaseModel):
    state: Any
    questions: dict[str, dict[str, Any]]
    model: str = "sarvam-prism"


class TranslateRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    source_language_code: str = "auto"
    target_language_code: str = "en-IN"
    model: str = "mayura:v1"
    mode: str | None = "code-mixed"
    output_script: str | None = None
    numerals_format: str = "international"
    enable_preprocessing: bool = True


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/config")
async def public_config() -> dict[str, Any]:
    """Return public client configuration (never exposes secret keys)."""
    supa = get_supabase_config()
    return {
        "supabase_url": supa["supabase_url"],
        "supabase_anon_key": supa["supabase_anon_key"],
        "supabase_configured": bool(supa["supabase_url"] and supa["supabase_anon_key"]),
        "sarvam_configured": bool(os.getenv("SARVAM_API_KEY", "").strip()),
    }


@app.post("/api/auth/signup")
async def auth_signup(body: AuthCredentials) -> dict[str, Any]:
    return await supabase_signup(body.email, body.password)


@app.post("/api/auth/login")
async def auth_login(body: AuthCredentials) -> dict[str, Any]:
    return await supabase_login(body.email, body.password)


@app.get("/api/me")
async def auth_me(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"user": user}


@app.post("/api/sarvam/extract")
async def sarvam_extract(
    file: UploadFile = File(...),
    language: str = Form("en-IN"),
    schema_json: str | None = Form(None),
    wait: bool = Form(True),
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Upload a bill/receipt (PDF or image) to Sarvam Extract."""
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    parsed_schema: dict[str, Any] | None = None
    if schema_json and schema_json.strip():
        try:
            parsed_schema = json.loads(schema_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid schema_json: {exc}") from exc

    content_type = file.content_type or "application/pdf"
    filename = file.filename or "document.pdf"

    if wait:
        return await extract_document(
            file_bytes=content,
            filename=filename,
            content_type=content_type,
            schema=parsed_schema,
            language=language,
        )
    return await submit_extract_job(
        file_bytes=content,
        filename=filename,
        content_type=content_type,
        schema=parsed_schema,
        language=language,
    )


@app.get("/api/sarvam/extract/{job_id}/status")
async def sarvam_extract_status(
    job_id: str,
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return await get_extract_status(job_id)


@app.get("/api/sarvam/extract/{job_id}/results")
async def sarvam_extract_results(
    job_id: str,
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return await get_extract_results(job_id)


@app.post("/api/sarvam/prism")
async def sarvam_prism(
    body: PrismRequest,
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Evaluate state & typed questions with Sarvam Prism."""
    return await evaluate_prism(
        state=body.state,
        questions=body.questions,
        model=body.model,
    )


@app.post("/api/sarvam/translate")
async def sarvam_translate(
    body: TranslateRequest,
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Translate text using Sarvam Translate."""
    return await translate_text(
        text=body.text,
        source_language_code=body.source_language_code,
        target_language_code=body.target_language_code,
        model=body.model,
        mode=body.mode,
        output_script=body.output_script,
        numerals_format=body.numerals_format,
        enable_preprocessing=body.enable_preprocessing,
    )
