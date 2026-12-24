"""Supabase authentication helpers and FastAPI dependencies."""

from __future__ import annotations

import os
from typing import Any

import httpx
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

_bearer_scheme = HTTPBearer(auto_error=False)


def get_supabase_config() -> dict[str, str]:
    """Return Supabase URL and publishable/anon key from environment variables."""
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    publishable_key = (
        os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip()
        or os.getenv("SUPABASE_ANON_KEY", "").strip()
    )
    return {"supabase_url": url, "supabase_anon_key": publishable_key}


def _get_supabase_secret_key() -> str:
    return (
        os.getenv("SUPABASE_SECRET_KEY", "").strip()
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    )


def _require_supabase_config() -> tuple[str, str]:
    cfg = get_supabase_config()
    if not cfg["supabase_url"] or not cfg["supabase_anon_key"]:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Supabase authentication is not configured. "
                "Set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY (or SUPABASE_ANON_KEY) in .env."
            ),
        )
    return cfg["supabase_url"], cfg["supabase_anon_key"]


async def verify_supabase_token(token: str) -> dict[str, Any]:
    """Validate a Supabase JWT access token against Supabase Auth (/auth/v1/user)."""
    supabase_url, anon_key = _require_supabase_config()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{supabase_url}/auth/v1/user",
            headers={
                "apikey": anon_key,
                "Authorization": f"Bearer {token}",
            },
        )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Supabase access token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return resp.json()


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> dict[str, Any]:
    """FastAPI dependency requiring a valid Supabase Bearer token."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization Bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await verify_supabase_token(credentials.credentials)


async def supabase_signup(email: str, password: str) -> dict[str, Any]:
    """Create a new user via Supabase Auth REST API.

    If SUPABASE_SECRET_KEY (or SUPABASE_SERVICE_ROLE_KEY) is configured, creates
    the user with email_confirm=True via the Admin API and immediately logs them in.
    """
    supabase_url, publishable_key = _require_supabase_config()
    secret_key = _get_supabase_secret_key()

    if secret_key:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{supabase_url}/auth/v1/admin/users",
                headers={
                    "apikey": secret_key,
                    "Authorization": f"Bearer {secret_key}",
                    "Content-Type": "application/json",
                },
                json={"email": email, "password": password, "email_confirm": True},
            )
        data = resp.json()
        if resp.status_code >= 400:
            raise HTTPException(
                status_code=resp.status_code,
                detail=data.get("msg") or data.get("error_description") or data.get("message") or "Signup failed",
            )
        return await supabase_login(email, password)

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{supabase_url}/auth/v1/signup",
            headers={"apikey": publishable_key, "Content-Type": "application/json"},
            json={"email": email, "password": password},
        )
    data = resp.json()
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=resp.status_code,
            detail=data.get("msg") or data.get("error_description") or data.get("message") or "Signup failed",
        )
    return data


async def supabase_login(email: str, password: str) -> dict[str, Any]:
    """Sign in with email and password via Supabase Auth REST API."""
    supabase_url, anon_key = _require_supabase_config()
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{supabase_url}/auth/v1/token?grant_type=password",
            headers={"apikey": anon_key, "Content-Type": "application/json"},
            json={"email": email, "password": password},
        )
    data = resp.json()
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=resp.status_code,
            detail=data.get("error_description") or data.get("msg") or data.get("message") or "Login failed",
        )
    return data
