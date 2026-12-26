"""FastAPI entrypoint for BachatNiti / ImpulseLedger: Supabase Auth + Sarvam AI."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from auth import get_current_user, get_supabase_config, supabase_login, supabase_signup
from checks import (
    BUCKET_RULES,
    SUPPORTED_LANGUAGE_LIMITS,
    _guess_category,
    build_searchable_name,
    classify_reason_and_propose_rule,
    compare_month_with_baseline,
    compute_bill_totals,
    evaluate_rules_for_bill,
    guess_bucket,
    normalize_extract_response,
    pick_items_to_ask,
)
from db import (
    contribute_savings_goal,
    create_baseline,
    create_bill,
    create_rule,
    create_savings_goal,
    create_udhaar,
    delete_bills,
    delete_budget,
    delete_learned_patterns,
    delete_savings_goal,
    delete_user_data,
    detect_subscriptions_and_price_rises,
    find_duplicate_bill,
    find_matching_bill_for_statement_entry,
    get_active_rules,
    get_baseline,
    get_bill_with_details,
    get_items_for_month,
    get_monthly_stats,
    get_past_verdicts_summary,
    get_pending_reviews,
    get_purchase_time_distribution,
    get_spending_insights,
    get_summary,
    get_user_cache,
    get_user_keyterms,
    get_user_preferences,
    init_db,
    invalidate_user_cache,
    list_baselines,
    list_bills,
    list_budgets_with_usage,
    list_learned_patterns,
    list_named_bills,
    list_savings_goals,
    list_udhaar,
    merge_bills,
    query_expenses_by_filter,
    record_learned_pattern,
    replace_rule_checks_for_bill,
    save_bill_name,
    save_verdict,
    set_user_cache,
    settle_udhaar,
    unmerge_bill,
    update_bill_items_and_totals,
    update_bill_items_triage,
    update_item_review_status,
    update_learned_pattern,
    upsert_budget,
    upsert_user_preferences,
)
from fixtures.sample_bills import REPLAY_BILLS
from sarvam import (
    STATEMENT_SCHEMA,
    SarvamAPIError,
    chat_completion,
    chat_completion_stream,
    close_shared_http_client,
    evaluate_prism,
    extract_document,
    get_extract_results,
    get_extract_status,
    identify_language,
    submit_extract_job,
    text_to_speech,
    transcribe_audio,
    translate_text,
)

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield
    await close_shared_http_client()


app = FastAPI(
    title="ImpulseLedger (BachatNiti)",
    description="Audit -> Rule -> Next Bill -> Rule Kept or Broken, powered by Supabase Auth & Sarvam AI.",
    version="0.2.0",
    lifespan=lifespan,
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


class AuthSignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=6)
    display_name: str = Field(min_length=1, max_length=100)
    age: int = Field(ge=1, le=120)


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


class BillItemPatch(BaseModel):
    id: int | None = None
    name: str
    quantity: float = 1.0
    unit_price: float | None = None
    amount: float = 0.0
    category: str = "other"
    bucket: Literal["Essential", "Luxury", "Impulsive"] | None = None


class PatchBillItemsRequest(BaseModel):
    time: str = ""
    fees: float = 0.0
    taxes: float = 0.0
    discount: float = 0.0
    printed_total: float = 0.0
    items: list[BillItemPatch]


class AnswerRequest(BaseModel):
    bill_id: int
    item_id: int
    worth_it: Literal["Yes", "Partly", "No"]
    text: str = ""
    reason_tag: str = ""
    bucket_override: Literal["Essential", "Luxury", "Impulsive"] | None = None


class PreferencesRequest(BaseModel):
    timezone: str = "Asia/Kolkata"
    review_time: str = "21:00"
    review_frequency: Literal["daily", "weekly"] = "daily"
    display_name: str | None = None
    age: int | None = Field(default=None, ge=1, le=120)
    spending_nickname: str | None = None
    preferred_language: str | None = None


class ReviewActionRequest(BaseModel):
    action: Literal["snooze", "skip"]
    snooze_hours: int = Field(default=24, ge=1, le=168)


class MergeBillsRequest(BaseModel):
    target_bill_id: int
    child_bill_ids: list[int] = Field(min_length=1)


class DeleteBillsRequest(BaseModel):
    bill_ids: list[int] = Field(min_length=1)


class PatternPatchRequest(BaseModel):
    category: str | None = None
    bucket: Literal["Essential", "Luxury", "Impulsive"] | None = None
    reason_tag: str | None = None


class RuleCreateRequest(BaseModel):
    source_verdict_id: int | None = None
    bill_type: str = "food_delivery"
    category: str
    reason: str
    condition: str
    time_window: str = ""
    amount: float = 0.0
    status: Literal["active", "paused"] = "active"


class QuickExpenseItem(BaseModel):
    name: str
    amount: float = Field(gt=0)
    quantity: float = 1.0


class QuickExpenseRequest(BaseModel):
    merchant: str = "Quick Expense"
    bill_type: str = "food_delivery"
    date: str = ""
    time: str = ""
    entry_type: str = "auto"  # auto | expense | income
    text: str = ""
    items: list[QuickExpenseItem] = Field(default_factory=list)
    compare_with_bill_id: int | None = None


class SaveBillNameRequest(BaseModel):
    saved_name: str = Field(min_length=1, max_length=100)


class BaselineItem(BaseModel):
    name: str
    amount: float = Field(ge=0)
    category: str = "grocery"


class BaselineCreateRequest(BaseModel):
    label: str = "Monthly Grocery"
    month: str
    category: str = "grocery"
    items: list[BaselineItem] = []
    snapshot_from_existing: bool = False


@app.get("/", include_in_schema=False)
@app.get("/landing", include_in_schema=False)
async def serve_landing() -> FileResponse:
    return FileResponse(STATIC_DIR / "landing.html")


@app.get("/app", include_in_schema=False)
async def serve_app() -> FileResponse:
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
        "bucket_rules": BUCKET_RULES,
        "language_limits": SUPPORTED_LANGUAGE_LIMITS,
    }


@app.post("/api/auth/signup")
async def auth_signup(body: AuthSignupRequest) -> dict[str, Any]:
    res = await supabase_signup(body.email, body.password)
    uid = (res.get("user") or {}).get("id")
    if uid:
        upsert_user_preferences(
            str(uid),
            "Asia/Kolkata",
            "21:00",
            "daily",
            display_name=body.display_name,
            age=body.age,
        )
    return res


@app.post("/api/auth/login")
async def auth_login(body: AuthCredentials) -> dict[str, Any]:
    return await supabase_login(body.email, body.password)


@app.get("/api/me")
async def auth_me(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"user": user}


# ---------------------------------------------------------------------------
# ImpulseLedger Core Loop: /bills, /answers, /rules, /summary, /data
# ---------------------------------------------------------------------------


def _save_original_upload(user_id: str, searchable_name: str, filename: str, content: bytes) -> str:
    upload_root = Path(os.getenv("BACHATNITI_UPLOAD_DIR", str(BASE_DIR / "uploads")))
    user_dir = upload_root / user_id
    user_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix or ".bin"
    target = user_dir / f"{searchable_name}{ext}"
    counter = 1
    while target.exists():
        target = user_dir / f"{searchable_name}_{counter}{ext}"
        counter += 1
    target.write_bytes(content)
    return str(target)


async def _bg_enrich_and_precompute(user_id: str, bill_id: int | None, parsed: dict[str, Any] | None) -> None:
    """Run non-urgent Prism triage and precompute recap/alerts cache in the background."""
    try:
        if bill_id and parsed and parsed.get("entry_type", "expense") != "income":
            triaged, src = await pick_items_to_ask(
                items=parsed["items"],
                bill_time=parsed.get("time", ""),
                past_verdicts=get_past_verdicts_summary(user_id),
            )
            update_bill_items_triage(bill_id, triaged, src)
        # Precompute recap & alerts so they're ready when opened
        invalidate_user_cache(user_id)
        await _build_recap_payload(user_id, speak=False, language_code=None)
        await _build_alerts_payload(user_id)
    except Exception:
        pass


async def _finalize_bill(
    user_id: str,
    parsed: dict[str, Any],
    compare_with_bill_id: int | None = None,
    is_replay: bool = False,
    warning: str = "",
    original_filename: str = "",
    stored_path: str = "",
    file_hash: str = "",
    duplicate_of: dict[str, Any] | None = None,
    background_tasks: BackgroundTasks | None = None,
) -> dict[str, Any]:
    """Shared pipeline: compute totals, triage items (fast-save + bg Prism if requested), persist bill, check rules."""
    totals = compute_bill_totals(
        items=parsed["items"],
        fees=parsed.get("fees", 0.0),
        taxes=parsed.get("taxes", 0.0),
        discount=parsed.get("discount", 0.0),
        printed_total=parsed.get("printed_total", 0.0),
    )
    searchable_name = build_searchable_name(
        date=parsed.get("date", ""),
        merchant=parsed.get("merchant", "Bill"),
        bill_type=parsed.get("bill_type", "food_delivery"),
        total=totals["computed_total"] or parsed.get("printed_total", 0.0),
    )
    entry_type = parsed.get("entry_type", "expense")
    defer_prism = bool(background_tasks is not None and os.getenv("SARVAM_API_KEY", "").strip() and entry_type != "income")
    if entry_type == "income":
        triaged_items = [
            {
                **it,
                "category": "income",
                "bucket": "Income",
                "review_status": "none",
                "flagged": False,
            }
            for it in parsed["items"]
        ]
        triage_source = "income"
    elif defer_prism:
        triaged_items = []
        bill_time = parsed.get("time", "")
        for it in parsed["items"]:
            amt = float(it.get("amount", 0) or 0)
            cat = str(it.get("category") or "").strip() or _guess_category(str(it.get("name", "")))
            bucket = str(it.get("bucket") or "").strip() or guess_bucket(cat, amt, bill_time)
            triaged_items.append(
                {
                    **it,
                    "category": cat,
                    "bucket": bucket,
                    "review_status": "pending_review" if bucket in {"Luxury", "Impulsive"} else "none",
                    "flagged": bucket in {"Luxury", "Impulsive"},
                    "priority": 0.7 if bucket in {"Luxury", "Impulsive"} else 0.1,
                }
            )
        triage_source = "pending_prism"
    else:
        triaged_items, triage_source = await pick_items_to_ask(
            items=parsed["items"],
            bill_time=parsed.get("time", ""),
            past_verdicts=get_past_verdicts_summary(user_id),
        )
    bill_id = create_bill(
        user_id=user_id,
        merchant=parsed["merchant"],
        bill_type=parsed.get("bill_type", "food_delivery"),
        date=parsed.get("date", ""),
        time=parsed.get("time", ""),
        fees=parsed.get("fees", 0.0),
        taxes=parsed.get("taxes", 0.0),
        discount=parsed.get("discount", 0.0),
        printed_total=parsed.get("printed_total", 0.0),
        computed_total=totals["computed_total"],
        difference=totals["difference"],
        items=triaged_items,
        triage_source=triage_source,
        is_replay=is_replay,
        original_filename=original_filename,
        stored_path=stored_path,
        file_hash=file_hash,
        searchable_name=searchable_name,
        entry_type=entry_type,
    )
    if entry_type != "income":
        rule_results = evaluate_rules_for_bill(
            bill_type=parsed.get("bill_type", "food_delivery"),
            bill_time=parsed.get("time", ""),
            items=triaged_items,
            rules=get_active_rules(user_id),
        )
        replace_rule_checks_for_bill(bill_id, rule_results)

    bill = get_bill_with_details(bill_id, user_id)
    if background_tasks is not None:
        background_tasks.add_task(_bg_enrich_and_precompute, user_id, bill_id if defer_prism else None, parsed if defer_prism else None)
    else:
        invalidate_user_cache(user_id)
    if bill:
        if warning:
            bill["warning"] = warning
        if duplicate_of:
            bill["duplicate_of"] = duplicate_of
        bill["total_mismatch"] = abs(totals["difference"]) >= 0.01
        bill["low_confidence_items"] = [i["id"] for i in bill["items"] if i.get("low_confidence")]
        patterns = {p["item_pattern"]: p for p in list_learned_patterns(user_id)}
        bill["pattern_suggestions"] = [
            {
                "item_id": i["id"],
                "item_name": i["name"],
                "suggested_category": patterns[i["name"].strip().lower()]["category"],
                "suggested_bucket": patterns[i["name"].strip().lower()]["bucket"],
                "suggested_reason": patterns[i["name"].strip().lower()]["reason_tag"],
                "hit_count": patterns[i["name"].strip().lower()]["hit_count"],
            }
            for i in bill["items"]
            if i["name"].strip().lower() in patterns
        ]
    if bill and compare_with_bill_id:
        ref = get_bill_with_details(compare_with_bill_id, user_id)
        if ref:
            cmp = compare_month_with_baseline(
                baseline_items=ref["items"],
                baseline_total=ref["computed_total"],
                current_items=bill["items"],
            )
            bill["comparison"] = {
                "saved_name": ref.get("saved_name") or ref["merchant"],
                "reference_bill_id": ref["id"],
                **cmp,
            }
    return bill or {"id": bill_id}


@app.post("/bills")
async def create_and_audit_bill(
    file: UploadFile | None = File(None),
    replay_id: str | None = Form(None),
    language: str = Form("en-IN"),
    compare_with_bill_id: int | None = Form(None),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Upload a bill photo/PDF (processed in memory & discarded) or run a saved demo replay."""
    user_id = str(user["id"])
    is_replay = False
    extract_warning = ""
    original_filename = ""
    stored_path = ""
    file_hash = ""
    duplicate_of = None

    if replay_id:
        fixture = REPLAY_BILLS.get(replay_id)
        if not fixture:
            raise HTTPException(status_code=404, detail=f"Unknown replay_id '{replay_id}'")
        parsed = {**fixture, "items": [dict(i) for i in fixture["items"]]}
        is_replay = True
    elif file is not None:
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        content_type = file.content_type or "application/pdf"
        filename = file.filename or "bill.pdf"
        original_filename = filename
        file_hash = hashlib.sha256(content).hexdigest()
        duplicate_of = find_duplicate_bill(user_id, file_hash)
        try:
            raw = await extract_document(
                file_bytes=content,
                filename=filename,
                content_type=content_type,
                language=language,
            )
            parsed = normalize_extract_response(raw)
        except SarvamAPIError as exc:
            parsed = {
                "merchant": filename,
                "bill_type": "food_delivery",
                "date": "",
                "time": "",
                "fees": 0.0,
                "taxes": 0.0,
                "discount": 0.0,
                "printed_total": 0.0,
                "items": [],
            }
            extract_warning = f"Sarvam Extract unavailable ({exc.message}); switched to manual entry."

        s_name = build_searchable_name(
            date=parsed.get("date", ""),
            merchant=parsed.get("merchant", filename),
            bill_type=parsed.get("bill_type", "food_delivery"),
            total=parsed.get("printed_total", 0.0),
        )
        stored_path = _save_original_upload(user_id, s_name, filename, content)
        del content
    else:
        raise HTTPException(status_code=400, detail="Provide either a bill file or a replay_id.")

    return await _finalize_bill(
        user_id=user_id,
        parsed=parsed,
        compare_with_bill_id=compare_with_bill_id,
        is_replay=is_replay,
        warning=extract_warning,
        original_filename=original_filename,
        stored_path=stored_path,
        file_hash=file_hash,
        duplicate_of=duplicate_of,
    )


@app.get("/bills/named")
async def get_named_bills(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"bills": list_named_bills(str(user["id"]))}


@app.post("/bills/{bill_id}/save-name")
async def save_bill_with_name(
    bill_id: int,
    body: SaveBillNameRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    ok = save_bill_name(bill_id, str(user["id"]), body.saved_name)
    if not ok:
        raise HTTPException(status_code=404, detail="Bill not found.")
    return {"id": bill_id, "saved_name": body.saved_name.strip()}


@app.get("/bills")
async def get_user_bills(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"bills": list_bills(str(user["id"]))}


@app.get("/bills/{bill_id}")
async def get_bill(bill_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    bill = get_bill_with_details(bill_id, str(user["id"]))
    if not bill:
        raise HTTPException(status_code=404, detail="Bill not found.")
    return bill


@app.patch("/bills/{bill_id}/items")
async def patch_bill_items(
    bill_id: int,
    body: PatchBillItemsRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Save user corrections to bill items/totals/time and re-run math & rule checks."""
    user_id = str(user["id"])
    existing = get_bill_with_details(bill_id, user_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Bill not found.")

    items_dicts = [i.model_dump() for i in body.items]
    totals = compute_bill_totals(
        items=items_dicts,
        fees=body.fees,
        taxes=body.taxes,
        discount=body.discount,
        printed_total=body.printed_total,
    )

    update_bill_items_and_totals(
        bill_id=bill_id,
        user_id=user_id,
        time=body.time,
        fees=body.fees,
        taxes=body.taxes,
        discount=body.discount,
        printed_total=body.printed_total,
        computed_total=totals["computed_total"],
        difference=totals["difference"],
        items=items_dicts,
    )

    active_rules = get_active_rules(user_id)
    rule_results = evaluate_rules_for_bill(
        bill_type=existing["bill_type"],
        bill_time=body.time,
        items=items_dicts,
        rules=active_rules,
    )
    replace_rule_checks_for_bill(bill_id, rule_results)
    return get_bill_with_details(bill_id, user_id)  # type: ignore[return-value]


@app.post("/answers")
async def submit_answer(
    body: AnswerRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Save a 'Worth it?' verdict, translate/tag reason, and propose a rule."""
    user_id = str(user["id"])
    bill = get_bill_with_details(body.bill_id, user_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Bill not found.")

    item = next((i for i in bill["items"] if i["id"] == body.item_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Bill item not found.")

    analysis = await classify_reason_and_propose_rule(
        worth_it=body.worth_it,
        user_text=body.text,
        item=item,
        bill_type=bill["bill_type"],
        bill_time=bill["time"],
    )

    chosen_tag = body.reason_tag.strip() or analysis["reason_tag"]
    if analysis["proposed_rule"] and body.reason_tag.strip():
        analysis["proposed_rule"]["reason"] = chosen_tag

    final_bucket = body.bucket_override or analysis["bucket"]
    explanation = (
        f"Manually classified as {final_bucket} ({chosen_tag}): {analysis['english_text'] or 'user override.'}"
        if body.bucket_override
        else analysis["explanation"]
    )
    saved = save_verdict(
        user_id=user_id,
        bill_id=body.bill_id,
        item_id=body.item_id,
        worth_it=body.worth_it,
        reason_tag=chosen_tag,
        transcript=analysis["transcript"],
        english_text=analysis["english_text"],
        explanation=explanation,
        needs_followup=analysis["needs_followup"] and not body.reason_tag.strip(),
        followup_question=analysis["followup_question"],
        bucket=final_bucket,
        manual_bucket=bool(body.bucket_override),
    )
    record_learned_pattern(
        user_id=user_id,
        item_name=item["name"],
        category=item.get("category") or "other",
        bucket=final_bucket,
        reason_tag=chosen_tag or "Worth it",
    )

    return {
        "verdict_id": saved["verdict_id"],
        "worth_it": body.worth_it,
        "reason_tag": chosen_tag,
        "bucket": final_bucket,
        "explanation": explanation,
        "needs_followup": analysis["needs_followup"] and not body.reason_tag.strip(),
        "followup_question": analysis["followup_question"],
        "transcript": analysis["transcript"],
        "english_text": analysis["english_text"],
        "translate_source": analysis["translate_source"],
        "tag_source": analysis["tag_source"],
        "proposed_rule": analysis["proposed_rule"],
    }


_FALLBACK_TZ_OFFSETS = {
    "UTC": timezone.utc,
    "Asia/Kolkata": timezone(timedelta(hours=5, minutes=30)),
    "Asia/Calcutta": timezone(timedelta(hours=5, minutes=30)),
    "America/New_York": timezone(timedelta(hours=-5)),
    "Europe/London": timezone.utc,
}


def _resolve_tz(tz_name: str) -> Any:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        if tz_name in _FALLBACK_TZ_OFFSETS:
            return _FALLBACK_TZ_OFFSETS[tz_name]
        raise HTTPException(status_code=400, detail=f"Invalid timezone '{tz_name}'") from exc


@app.get("/preferences")
async def get_preferences(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return get_user_preferences(str(user["id"]))


@app.put("/preferences")
async def update_preferences(
    body: PreferencesRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    _resolve_tz(body.timezone)
    return upsert_user_preferences(
        str(user["id"]),
        body.timezone,
        body.review_time,
        body.review_frequency,
        display_name=body.display_name,
        age=body.age,
        spending_nickname=body.spending_nickname,
        preferred_language=body.preferred_language,
    )


@app.get("/reviews/pending")
async def list_pending_reviews(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    user_id = str(user["id"])
    prefs = get_user_preferences(user_id)
    try:
        tz = _resolve_tz(prefs["timezone"])
    except HTTPException:
        tz = _FALLBACK_TZ_OFFSETS["Asia/Kolkata"]
    local_now = datetime.now(tz)
    is_due = local_now.strftime("%H:%M") >= prefs["review_time"]
    items = get_pending_reviews(user_id)
    return {
        "preferences": prefs,
        "local_time": local_now.strftime("%Y-%m-%d %H:%M"),
        "is_review_window": is_due,
        "pending_count": len(items),
        "items": items,
    }


@app.post("/reviews/{item_id}/action")
async def review_item_action(
    item_id: int,
    body: ReviewActionRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    user_id = str(user["id"])
    if body.action == "snooze":
        until = (datetime.now(timezone.utc) + timedelta(hours=body.snooze_hours)).isoformat()
        ok = update_item_review_status(item_id, user_id, "snoozed", snooze_until=until)
        next_status = "snoozed"
    else:
        ok = update_item_review_status(item_id, user_id, "pending_review", snooze_until="")
        next_status = "pending_review"
    if not ok:
        raise HTTPException(status_code=404, detail="Item not found.")
    return {"item_id": item_id, "review_status": next_status}


@app.get("/api/sarvam/keyterms")
async def sarvam_keyterms(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"keyterms": get_user_keyterms(str(user["id"]))}


@app.post("/api/sarvam/transcribe")
async def sarvam_transcribe(
    file: UploadFile = File(...),
    language_code: str = Form("unknown"),
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Uploaded audio is empty.")
    keyterms = get_user_keyterms(str(_user["id"]))
    return await transcribe_audio(
        audio_bytes=audio_bytes,
        filename=file.filename or "voice.webm",
        content_type=file.content_type or "audio/webm",
        language_code=language_code,
        keyterms=keyterms,
    )


@app.post("/bills/merge")
async def merge_user_bills(
    body: MergeBillsRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return merge_bills(str(user["id"]), body.target_bill_id, body.child_bill_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/bills/{bill_id}/unmerge")
async def unmerge_user_bill(
    bill_id: int,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    ok = unmerge_bill(str(user["id"]), bill_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Merged bill not found.")
    return {"id": bill_id, "merged_into_bill_id": None}


@app.post("/bills/delete")
async def delete_user_bills(
    body: DeleteBillsRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, int]:
    deleted = delete_bills(str(user["id"]), body.bill_ids)
    return {"deleted": deleted}


@app.get("/patterns")
async def get_patterns(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    uid = str(user["id"])
    return {
        "patterns": list_learned_patterns(uid),
        "by_hour": get_purchase_time_distribution(uid),
        "insights": get_spending_insights(uid),
    }


@app.patch("/patterns/{pattern_id}")
async def patch_pattern(
    pattern_id: int,
    body: PatternPatchRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    ok = update_learned_pattern(
        pattern_id=pattern_id,
        user_id=str(user["id"]),
        category=body.category,
        bucket=body.bucket,
        reason_tag=body.reason_tag,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Pattern not found.")
    return {"id": pattern_id, "updated": True}


@app.delete("/patterns")
async def reset_patterns(
    pattern_id: int | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    deleted = delete_learned_patterns(str(user["id"]), pattern_id=pattern_id)
    return {"deleted": deleted}


@app.post("/rules")
async def save_rule(
    body: RuleCreateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Accept or edit a proposed rule."""
    user_id = str(user["id"])
    rule_id = create_rule(
        user_id=user_id,
        source_verdict_id=body.source_verdict_id,
        bill_type=body.bill_type,
        category=body.category,
        reason=body.reason,
        condition=body.condition,
        time_window=body.time_window,
        amount=body.amount,
        status=body.status,
    )
    return {"id": rule_id, **body.model_dump()}


@app.get("/summary")
async def summary(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return get_summary(str(user["id"]))


@app.get("/stats/monthly")
async def monthly_stats(
    month: str | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    return get_monthly_stats(str(user["id"]), target_month)


@app.post("/demo/seed")
async def seed_sample_data(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    """Seed realistic sample bills, pending reviews, rules, and learned patterns for previewing."""
    user_id = str(user["id"])
    ym = datetime.now(timezone.utc).strftime("%Y-%m")

    sample_bills = [
        {
            "merchant": "FreshMart Grocery",
            "bill_type": "grocery",
            "date": f"{ym}-05",
            "time": "18:20",
            "fees": 0.0,
            "taxes": 0.0,
            "discount": 0.0,
            "printed_total": 1240.0,
            "items": [
                {"name": "Basmati Rice 5kg", "quantity": 1, "amount": 620.0, "category": "grocery", "bucket": "Essential", "review_status": "none"},
                {"name": "Milk & Curd", "quantity": 2, "amount": 240.0, "category": "grocery", "bucket": "Essential", "review_status": "none"},
                {"name": "Fresh Vegetables", "quantity": 1, "amount": 380.0, "category": "grocery", "bucket": "Essential", "review_status": "none"},
            ],
            "save_name": "Monthly Grocery",
        },
        {
            "merchant": "Nawab Biryani House (Swiggy)",
            "bill_type": "food_delivery",
            "date": f"{ym}-14",
            "time": "23:10",
            "fees": 39.0,
            "taxes": 43.0,
            "discount": 0.0,
            "printed_total": 571.0,
            "items": [
                {"name": "Hyderabadi Chicken Biryani", "quantity": 1, "amount": 280.0, "category": "meal", "bucket": "Essential", "review_status": "none"},
                {"name": "Belgian Chocolate Brownie", "quantity": 1, "amount": 149.0, "category": "dessert", "bucket": "Impulsive", "review_status": "pending_review", "flagged": True, "priority": 0.88},
                {"name": "Masala Cola 300ml", "quantity": 1, "amount": 60.0, "category": "beverage", "bucket": "Impulsive", "review_status": "pending_review", "flagged": True, "priority": 0.72},
            ],
        },
        {
            "merchant": "Urban Threads",
            "bill_type": "shopping",
            "date": f"{ym}-22",
            "time": "16:40",
            "fees": 0.0,
            "taxes": 0.0,
            "discount": 0.0,
            "printed_total": 899.0,
            "items": [
                {"name": "Linen Overshirt", "quantity": 1, "amount": 899.0, "category": "shopping", "bucket": "Luxury", "review_status": "pending_review", "flagged": True, "priority": 0.81},
            ],
        },
    ]

    created_ids = []
    for sb in sample_bills:
        totals = compute_bill_totals(sb["items"], sb["fees"], sb["taxes"], sb["discount"], sb["printed_total"])
        bid = create_bill(
            user_id=user_id,
            merchant=sb["merchant"],
            bill_type=sb["bill_type"],
            date=sb["date"],
            time=sb["time"],
            fees=sb["fees"],
            taxes=sb["taxes"],
            discount=sb["discount"],
            printed_total=sb["printed_total"],
            computed_total=totals["computed_total"],
            difference=totals["difference"],
            items=sb["items"],
            triage_source="prism",
            is_replay=True,
            searchable_name=build_searchable_name(sb["date"], sb["merchant"], sb["bill_type"], totals["computed_total"]),
        )
        if sb.get("save_name"):
            save_bill_name(bid, user_id, sb["save_name"])
        created_ids.append(bid)

    create_rule(
        user_id=user_id,
        source_verdict_id=None,
        bill_type="food_delivery",
        category="dessert",
        reason="Fatigue",
        condition="No add-ons of this kind after 10 pm",
        time_window="22:00-05:00",
        amount=149.0,
        status="active",
    )
    record_learned_pattern(user_id, "Belgian Chocolate Brownie", "dessert", "Impulsive", "Fatigue")
    return {"seeded_bills": created_ids}


@app.post("/demo/seed")
async def seed_sample_data(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    """Seed realistic sample bills, pending reviews, rules, and learned patterns for previewing."""
    user_id = str(user["id"])
    ym = datetime.now(timezone.utc).strftime("%Y-%m")

    sample_bills = [
        {
            "merchant": "FreshMart Grocery",
            "bill_type": "grocery",
            "date": f"{ym}-05",
            "time": "18:20",
            "fees": 0.0,
            "taxes": 0.0,
            "discount": 0.0,
            "printed_total": 1240.0,
            "items": [
                {"name": "Basmati Rice 5kg", "quantity": 1, "amount": 620.0, "category": "grocery", "bucket": "Essential", "review_status": "none"},
                {"name": "Milk & Curd", "quantity": 2, "amount": 240.0, "category": "grocery", "bucket": "Essential", "review_status": "none"},
                {"name": "Fresh Vegetables", "quantity": 1, "amount": 380.0, "category": "grocery", "bucket": "Essential", "review_status": "none"},
            ],
            "save_name": "Monthly Grocery",
        },
        {
            "merchant": "Nawab Biryani House (Swiggy)",
            "bill_type": "food_delivery",
            "date": f"{ym}-14",
            "time": "23:10",
            "fees": 39.0,
            "taxes": 43.0,
            "discount": 0.0,
            "printed_total": 571.0,
            "items": [
                {"name": "Hyderabadi Chicken Biryani", "quantity": 1, "amount": 280.0, "category": "meal", "bucket": "Essential", "review_status": "none"},
                {"name": "Belgian Chocolate Brownie", "quantity": 1, "amount": 149.0, "category": "dessert", "bucket": "Impulsive", "review_status": "pending_review", "flagged": True, "priority": 0.88},
                {"name": "Masala Cola 300ml", "quantity": 1, "amount": 60.0, "category": "beverage", "bucket": "Impulsive", "review_status": "pending_review", "flagged": True, "priority": 0.72},
            ],
        },
        {
            "merchant": "Urban Threads",
            "bill_type": "shopping",
            "date": f"{ym}-22",
            "time": "16:40",
            "fees": 0.0,
            "taxes": 0.0,
            "discount": 0.0,
            "printed_total": 899.0,
            "items": [
                {"name": "Linen Overshirt", "quantity": 1, "amount": 899.0, "category": "shopping", "bucket": "Luxury", "review_status": "pending_review", "flagged": True, "priority": 0.81},
            ],
        },
    ]

    created_ids = []
    for sb in sample_bills:
        totals = compute_bill_totals(sb["items"], sb["fees"], sb["taxes"], sb["discount"], sb["printed_total"])
        bid = create_bill(
            user_id=user_id,
            merchant=sb["merchant"],
            bill_type=sb["bill_type"],
            date=sb["date"],
            time=sb["time"],
            fees=sb["fees"],
            taxes=sb["taxes"],
            discount=sb["discount"],
            printed_total=sb["printed_total"],
            computed_total=totals["computed_total"],
            difference=totals["difference"],
            items=sb["items"],
            triage_source="prism",
            is_replay=True,
            searchable_name=build_searchable_name(sb["date"], sb["merchant"], sb["bill_type"], totals["computed_total"]),
        )
        if sb.get("save_name"):
            save_bill_name(bid, user_id, sb["save_name"])
        created_ids.append(bid)

    create_rule(
        user_id=user_id,
        source_verdict_id=None,
        bill_type="food_delivery",
        category="dessert",
        reason="Fatigue",
        condition="No add-ons of this kind after 10 pm",
        time_window="22:00-05:00",
        amount=149.0,
        status="active",
    )
    record_learned_pattern(user_id, "Belgian Chocolate Brownie", "dessert", "Impulsive", "Fatigue")
    return {"seeded_bills": created_ids}


@app.delete("/data")
async def delete_all_user_data(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, str]:
    delete_user_data(str(user["id"]))
    return {"status": "deleted"}


_INCOME_KEYWORDS = (
    "salary",
    "income",
    "received",
    "credited",
    "earned",
    "bonus",
    "stipend",
    "freelance",
    "refund",
    "cashback",
    "allowance",
    "pocket money",
    "dividend",
    "profit",
    "wages",
    "paycheck",
    "got paid",
    "got ",
    "god ",
)


def _detect_entry_type(text: str, explicit_type: str = "auto") -> str:
    if explicit_type in {"income", "expense"}:
        return explicit_type
    low = f" {text.strip().lower()} "
    if text.strip().startswith("+") or any(kw in low for kw in _INCOME_KEYWORDS):
        return "income"
    return "expense"


def _parse_quick_text_entry(text: str, explicit_type: str = "auto") -> dict[str, Any]:
    import re

    raw = text.strip()
    entry_type = _detect_entry_type(raw, explicit_type)
    amt_match = re.search(r"[+]?\s*(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d+)?)", raw, flags=re.IGNORECASE)
    amount = float(amt_match.group(1).replace(",", "")) if amt_match else 0.0

    cleaned = raw
    if amt_match:
        cleaned = (cleaned[: amt_match.start()] + " " + cleaned[amt_match.end() :]).strip()

    merchant_match = re.search(r"\b(?:from|at)\s+([a-zA-Z0-9 &'._-]+)$", cleaned, flags=re.IGNORECASE)
    extracted_merchant = ""
    if merchant_match:
        extracted_merchant = merchant_match.group(1).strip(" ,.-").title()
        cleaned = cleaned[: merchant_match.start()].strip()

    cleaned = re.sub(
        r"\b(today|got|god|received|credited|earned|spent|paid|bought|baught|purchased|rupees|ruppees|rupee|rs|inr|for|on|of|from|at|my|i)\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[₹+]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-")
    label = cleaned.title() if cleaned else ("Salary / Income" if entry_type == "income" else "Quick Expense")

    return {
        "name": label,
        "merchant": extracted_merchant or label,
        "amount": amount,
        "entry_type": entry_type,
        "has_today": "today" in raw.lower(),
    }


@app.post("/expenses")
async def quick_add_expense(
    body: QuickExpenseRequest,
    background_tasks: BackgroundTasks = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Quickly enter expenses or income; auto-detects income and auto-categorises expenses."""
    raw_items = [i.model_dump() for i in body.items]
    entry_type = body.entry_type if body.entry_type in {"income", "expense"} else "auto"
    merchant = body.merchant
    date = body.date
    bill_type = body.bill_type

    if body.text.strip() and not raw_items:
        parsed_text = _parse_quick_text_entry(body.text, entry_type)
        if parsed_text["amount"] <= 0:
            raise HTTPException(status_code=400, detail="Could not find an amount > 0 in the text.")
        entry_type = parsed_text["entry_type"]
        raw_items = [{"name": parsed_text["name"], "quantity": 1, "amount": parsed_text["amount"], "category": "income" if entry_type == "income" else "other"}]
        if merchant in {"", "Quick Expense"}:
            merchant = parsed_text["merchant"]
        if not date:
            date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    else:
        if not raw_items:
            raise HTTPException(status_code=400, detail="Provide at least one item or a text description.")
        if entry_type == "auto":
            combined = f"{merchant} " + " ".join(i.get("name", "") for i in raw_items)
            entry_type = _detect_entry_type(combined, "auto")

    if entry_type == "income":
        bill_type = "income"
        if merchant == "Quick Expense":
            merchant = raw_items[0].get("name") or "Income"

    parsed = {
        "merchant": merchant,
        "bill_type": bill_type,
        "date": date,
        "time": body.time,
        "fees": 0.0,
        "taxes": 0.0,
        "discount": 0.0,
        "printed_total": sum(i["amount"] for i in raw_items),
        "items": raw_items,
        "entry_type": entry_type,
    }
    return await _finalize_bill(
        user_id=str(user["id"]),
        parsed=parsed,
        compare_with_bill_id=body.compare_with_bill_id,
        background_tasks=background_tasks,
    )


@app.post("/baselines")
async def save_monthly_baseline(
    body: BaselineCreateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Save a monthly baseline (e.g. Monthly Grocery) from explicit items or an existing month."""
    user_id = str(user["id"])
    if body.snapshot_from_existing:
        existing = get_items_for_month(user_id, body.month, body.category)
        items = [
            {"name": i["name"], "amount": i["amount"], "category": i["category"]}
            for i in existing
        ]
    else:
        items = [i.model_dump() for i in body.items]

    if not items:
        raise HTTPException(
            status_code=400,
            detail="No items found to save as baseline. Add items or pick a month with existing expenses.",
        )

    baseline_id = create_baseline(
        user_id=user_id,
        label=body.label,
        month=body.month,
        category=body.category,
        items=items,
    )
    return get_baseline(baseline_id, user_id) or {"id": baseline_id}


@app.get("/baselines")
async def get_monthly_baselines(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"baselines": list_baselines(str(user["id"]))}


@app.get("/compare")
async def compare_monthly_expenses(
    baseline_id: int,
    month: str,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Compare a month's expenses against a saved baseline and surface extra expenses needing a reason."""
    user_id = str(user["id"])
    baseline = get_baseline(baseline_id, user_id)
    if not baseline:
        raise HTTPException(status_code=404, detail="Baseline not found.")

    current_items = get_items_for_month(user_id, month, baseline["category"])
    comparison = compare_month_with_baseline(
        baseline_items=baseline["items"],
        baseline_total=baseline["total_amount"],
        current_items=current_items,
    )
    return {
        "baseline": {
            "id": baseline["id"],
            "label": baseline["label"],
            "month": baseline["month"],
            "category": baseline["category"],
            "total_amount": baseline["total_amount"],
        },
        "target_month": month,
        **comparison,
    }


# ---------------------------------------------------------------------------
# Direct Sarvam Tool Endpoints (Extract, Prism, Translate)
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# AI Coach, Ask BachatNiti, Bulbul TTS, Budgets, Alerts & Statement Import
# ---------------------------------------------------------------------------


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    speak: bool = False
    language_code: str | None = None
    previous_filter: dict[str, Any] | None = None


class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2500)
    language_code: str = "en-IN"
    speaker: str | None = None


class MultiExpenseParseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class ShouldIBuyRequest(BaseModel):
    item: str = Field(min_length=1, max_length=200)
    price: float = Field(gt=0)
    category: str = ""
    speak: bool = False
    language_code: str | None = None


class BudgetUpsertRequest(BaseModel):
    category: str = Field(min_length=1, max_length=60)
    monthly_limit: float = Field(gt=0)


class TranslateUIRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=40)
    target_language_code: str = "hi-IN"


def _heuristic_lang(text: str) -> str:
    low = f" {text.lower()} "
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "hi-IN"
    if any(w in low for w in (" kitna ", " mahine ", " hafta ", " pe ", " kharch ", " gaya ", " mera ", " aaj ", " kal ")):
        return "hi-IN"
    return "en-IN"


async def _detect_reply_language(text: str, user_id: str, explicit: str | None = None) -> str:
    if explicit and explicit != "auto":
        return explicit
    prefs = get_user_preferences(user_id)
    pref_lang = prefs.get("preferred_language") or "auto"
    if pref_lang != "auto":
        return pref_lang
    if os.getenv("SARVAM_API_KEY", "").strip():
        try:
            lid = await identify_language(text)
            code = lid.get("language_code") or lid.get("detected_language")
            if code:
                return str(code)
        except Exception:
            pass
    return _heuristic_lang(text)


def _extract_json_block(raw: str) -> Any:
    import re

    m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", raw)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def _prev_month_str(ym: str) -> str:
    try:
        dt = datetime.strptime(ym + "-01", "%Y-%m-%d")
        prev = dt.replace(day=1) - timedelta(days=1)
        return prev.strftime("%Y-%m")
    except ValueError:
        return ym


def _heuristic_question_filter(question: str, previous_filter: dict[str, Any] | None = None) -> dict[str, Any]:
    import re

    low = question.lower()
    now_ym = datetime.now(timezone.utc).strftime("%Y-%m")
    is_prev_month = any(k in low for k in ("last month", "previous month", "pichhle mahine", "pichle mahine"))
    if previous_filter and is_prev_month:
        base_ym = previous_filter.get("month") or now_ym
        return {
            **previous_filter,
            "month": _prev_month_str(base_ym),
            "days": None,
        }

    month = _prev_month_str(now_ym) if is_prev_month else (now_ym if any(k in low for k in ("this month", "is mahine", "mahine", "month")) else None)
    days = 7 if any(k in low for k in ("this week", "is hafte", "hafta", "week", "7 days")) else None
    bucket = None
    for b in ("Impulsive", "Luxury", "Essential"):
        if b.lower() in low:
            bucket = b
            break
    known_cats = ("grocery", "coffee", "dessert", "food_delivery", "shopping", "travel", "snacks", "chai")
    category = None
    item_query = None
    for c in known_cats:
        if c in low:
            if c == "chai":
                item_query = "chai"
            else:
                category = c
            break
    if not category and not item_query:
        m = re.search(r"\b(?:on|pe|par|for)\s+([a-zA-Z]+)\b", low)
        if m and m.group(1) not in {"this", "month", "week", "mahine", "it"}:
            item_query = m.group(1)
    if previous_filter and not category and not item_query and not bucket:
        category = previous_filter.get("category")
        item_query = previous_filter.get("item_query")
        merchant = previous_filter.get("merchant")
        bucket = previous_filter.get("bucket")
    else:
        merchant = None
    return {
        "category": category,
        "item_query": item_query,
        "merchant": merchant,
        "month": month,
        "bucket": bucket,
        "days": days,
    }


@app.post("/api/ask")
async def ask_bachatniti(
    body: AskRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Ask BachatNiti: run LID + Sarvam 105B filter in parallel, DB does exact math, 105B words reply."""
    user_id = str(user["id"])
    filt = _heuristic_question_filter(body.question, body.previous_filter)
    used_model = "heuristic"

    if os.getenv("SARVAM_API_KEY", "").strip():
        now_ym = datetime.now(timezone.utc).strftime("%Y-%m")
        prev_ctx = f" Prev filter: {json.dumps(body.previous_filter)}. Update only what changed." if body.previous_filter else ""
        sys_prompt = (
            "Output ONLY JSON filter keys: category, item_query, merchant, "
            f"month (YYYY-MM, now={now_ym}), bucket (Essential|Luxury|Impulsive|null), days (int|null).{prev_ctx}"
        )
        lang_res, filt_res = await asyncio.gather(
            _detect_reply_language(body.question, user_id, body.language_code),
            chat_completion(
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": body.question}],
                temperature=0.0,
                max_tokens=500,
            ),
            return_exceptions=True,
        )
        lang = lang_res if isinstance(lang_res, str) else _heuristic_lang(body.question)
        if isinstance(filt_res, str):
            parsed_filt = _extract_json_block(filt_res)
            if isinstance(parsed_filt, dict):
                filt = parsed_filt
                used_model = "sarvam-105b"
    else:
        lang = await _detect_reply_language(body.question, user_id, body.language_code)

    stats = query_expenses_by_filter(
        user_id=user_id,
        category=filt.get("category"),
        item_query=filt.get("item_query"),
        merchant=filt.get("merchant"),
        month=filt.get("month"),
        bucket=filt.get("bucket"),
        days=filt.get("days"),
    )

    target_desc = filt.get("item_query") or filt.get("category") or filt.get("merchant") or filt.get("bucket") or "expenses"
    answer = f"You spent ₹{stats['total_amount']} on {target_desc} across {stats['match_count']} item(s)."
    if lang.startswith("hi") and used_model == "heuristic":
        answer = f"{target_desc} par total ₹{stats['total_amount']} kharch hua ({stats['match_count']} items)."

    if os.getenv("SARVAM_API_KEY", "").strip():
        try:
            wording_prompt = (
                f"You are BachatNiti. Reply in language {lang} in 1-2 short natural sentences using ONLY these exact "
                f"database numbers (never recalculate): total_amount=₹{stats['total_amount']}, "
                f"match_count={stats['match_count']}, bill_count={stats['bill_count']}, filter={json.dumps(filt)}."
            )
            worded = await chat_completion(
                [{"role": "system", "content": wording_prompt}, {"role": "user", "content": body.question}],
                temperature=0.2,
                max_tokens=800,
            )
            if worded:
                answer = worded
                used_model = "sarvam-105b"
        except Exception:
            pass

    tts_data = None
    if body.speak and os.getenv("SARVAM_API_KEY", "").strip():
        try:
            tts_data = await text_to_speech(answer, language_code=lang)
        except Exception:
            tts_data = None

    return {
        "answer": answer,
        "language_code": lang,
        "filter": filt,
        "stats": stats,
        "source": used_model,
        "audio_base64": tts_data["audio_base64"] if tts_data else "",
        "audio_codec": tts_data["codec"] if tts_data else "",
    }


@app.post("/api/tts")
async def speak_text(
    body: TTSRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Generate speech audio via Sarvam Bulbul v4 Flash."""
    lang = await _detect_reply_language(body.text, str(user["id"]), body.language_code)
    return await text_to_speech(body.text, language_code=lang, speaker=body.speaker)


async def _build_recap_payload(
    user_id: str,
    speak: bool = False,
    language_code: str | None = None,
) -> dict[str, Any]:
    cached = None if speak else get_user_cache(user_id, "recap")
    if cached and (not language_code or cached.get("language_code") == language_code):
        return cached
    summary_data = get_summary(user_id)
    ym = datetime.now(timezone.utc).strftime("%Y-%m")
    monthly = get_monthly_stats(user_id, ym)
    top_cat = monthly["by_category"][0]["category"] if monthly["by_category"] else "general items"
    recap_text = (
        f"Here is your BachatNiti recap. This month you spent ₹{monthly['total_spend']} across "
        f"{monthly['bill_count']} bills, with {top_cat} as your top category, and earned ₹{monthly['total_income']}. "
        f"Overall you kept {summary_data['rules_kept']} spending rules and saved about ₹{summary_data['estimated_not_spent']}."
    )
    lang = await _detect_reply_language(recap_text, user_id, language_code)
    if lang != "en-IN" and os.getenv("SARVAM_API_KEY", "").strip():
        try:
            tr = await translate_text(recap_text, source_language_code="en-IN", target_language_code=lang)
            recap_text = tr.get("translated_text") or recap_text
        except Exception:
            pass
    payload = {
        "recap_text": recap_text,
        "language_code": lang,
        "audio_base64": "",
        "audio_codec": "",
    }
    set_user_cache(user_id, "recap", payload)
    if speak and os.getenv("SARVAM_API_KEY", "").strip():
        try:
            tts_data = await text_to_speech(recap_text, language_code=lang)
            payload = {**payload, "audio_base64": tts_data["audio_base64"], "audio_codec": tts_data["codec"]}
        except Exception:
            pass
    return payload


@app.get("/api/recap")
async def spoken_recap(
    speak: bool = False,
    language_code: str | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """30-second recap of spending, rules kept, and money not spent, precomputed and spoken via Bulbul v4 Flash."""
    return await _build_recap_payload(str(user["id"]), speak=speak, language_code=language_code)


def _heuristic_split_multi_expenses(text: str) -> list[dict[str, Any]]:
    import re

    parts = [p.strip() for p in re.split(r"[,;\n]+|\band\b", text, flags=re.IGNORECASE) if p.strip()]
    items: list[dict[str, Any]] = []
    for part in parts:
        parsed = _parse_quick_text_entry(part, "auto")
        if parsed["amount"] > 0:
            items.append(
                {
                    "name": parsed["name"],
                    "amount": parsed["amount"],
                    "category": "income" if parsed["entry_type"] == "income" else "other",
                    "entry_type": parsed["entry_type"],
                }
            )
    return items


@app.post("/api/expenses/parse-multi")
async def parse_multi_expenses(
    body: MultiExpenseParseRequest,
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Split a multi-expense sentence like 'Chai 20, auto 60, lunch 150' into structured items to confirm."""
    items = _heuristic_split_multi_expenses(body.text)
    source = "heuristic"
    if os.getenv("SARVAM_API_KEY", "").strip():
        try:
            prompt = (
                "Split the user's expense text into a JSON array of objects with keys: "
                "name (string), amount (number), category (string, e.g. tea, travel, food, grocery, coffee), "
                "entry_type ('expense' or 'income'). Return ONLY a JSON array."
            )
            raw = await chat_completion(
                [{"role": "system", "content": prompt}, {"role": "user", "content": body.text}],
                temperature=0.0,
                max_tokens=800,
            )
            parsed_arr = _extract_json_block(raw)
            if isinstance(parsed_arr, list) and parsed_arr:
                valid = [
                    {
                        "name": str(it.get("name") or "Item").strip(),
                        "amount": float(it.get("amount") or 0),
                        "category": str(it.get("category") or "other").strip().lower(),
                        "entry_type": "income" if it.get("entry_type") == "income" else "expense",
                    }
                    for it in parsed_arr
                    if float(it.get("amount") or 0) > 0
                ]
                if valid:
                    items = valid
                    source = "sarvam-105b"
        except Exception:
            pass

    if not items:
        raise HTTPException(status_code=400, detail="Could not find any expense items with amounts > 0.")
    return {"items": items, "source": source}


@app.post("/api/should-i-buy")
async def should_i_buy(
    body: ShouldIBuyRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Pre-purchase check: Prism + past patterns + remaining category budget, optionally spoken by Bulbul."""
    user_id = str(user["id"])
    ym = datetime.now(timezone.utc).strftime("%Y-%m")
    cat = (body.category or _guess_category(body.item)).lower()
    budgets = {b["category"]: b for b in list_budgets_with_usage(user_id, ym)}
    budget_info = budgets.get(cat)
    patterns = {p["item_pattern"]: p for p in list_learned_patterns(user_id)}
    pat = patterns.get(body.item.strip().lower())

    verdict = "Buy"
    reason = f"₹{body.price} for {body.item} looks reasonable."
    source = "heuristic"

    if budget_info and budget_info["remaining"] < body.price:
        verdict = "Skip"
        reason = f"Exceeds your remaining {cat} budget (₹{budget_info['remaining']} left of ₹{budget_info['monthly_limit']})."
    elif pat and pat["bucket"] in ("Impulsive", "Luxury"):
        verdict = "Think Twice"
        reason = f"Past pattern flagged '{body.item}' as {pat['bucket']} ({pat['hit_count']}x, reason: {pat['reason_tag']})."

    if os.getenv("SARVAM_API_KEY", "").strip():
        try:
            prism_res = await evaluate_prism(
                state={
                    "item": body.item,
                    "price": body.price,
                    "category": cat,
                    "remaining_budget": budget_info["remaining"] if budget_info else None,
                    "past_pattern": pat,
                },
                questions={
                    "should_skip": {
                        "type": "noul",
                        "instructions": f"Is buying '{body.item}' for Rs.{body.price} impulsive or risky for the user's budget and past patterns?",
                    }
                },
            )
            ans = (prism_res.get("answers") or {}).get("should_skip") or {}
            if "noul" in ans:
                score = float(ans["noul"])
                if not (budget_info and budget_info["remaining"] < body.price):
                    verdict = "Skip" if score >= 0.72 else ("Think Twice" if score >= 0.45 else "Buy")
                source = "sarvam-prism"
        except Exception:
            pass

    lang = await _detect_reply_language(body.item, user_id, body.language_code)
    goals = list_savings_goals(user_id)
    goal_note = ""
    if goals:
        g = goals[0]
        if float(g["target_amount"]) > 0:
            pct_setback = round((body.price / float(g["target_amount"])) * 100, 1)
            goal_note = f" Sets your '{g['title']}' goal back by {pct_setback}% (₹{g['remaining']} left to save)."
    message = f"{verdict}: {reason}{goal_note}"
    if lang != "en-IN" and os.getenv("SARVAM_API_KEY", "").strip():
        try:
            tr = await translate_text(message, source_language_code="en-IN", target_language_code=lang)
            message = tr.get("translated_text") or message
        except Exception:
            pass

    tts_data = None
    if body.speak and os.getenv("SARVAM_API_KEY", "").strip():
        try:
            tts_data = await text_to_speech(message, language_code=lang)
        except Exception:
            tts_data = None

    return {
        "verdict": verdict,
        "reason": reason,
        "message": message,
        "category": cat,
        "budget": budget_info,
        "source": source,
        "language_code": lang,
        "audio_base64": tts_data["audio_base64"] if tts_data else "",
        "audio_codec": tts_data["codec"] if tts_data else "",
    }


@app.get("/api/budgets")
async def get_budgets(
    month: str | None = None,
    language_code: str | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    user_id = str(user["id"])
    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    budgets = list_budgets_with_usage(user_id, target_month)
    lang = await _detect_reply_language("budget", user_id, language_code)

    nudges: list[str] = []
    for b in budgets:
        if b["pct_used"] >= 100:
            nudges.append(f"{b['category'].title()} budget exceeded ({b['pct_used']}% used).")
        elif b["pct_used"] >= 75:
            nudges.append(f"{b['category'].title()} budget {b['pct_used']}% used — ₹{b['remaining']} left.")

    if nudges and lang != "en-IN" and os.getenv("SARVAM_API_KEY", "").strip():
        translated_nudges: list[str] = []
        for n in nudges:
            try:
                tr = await translate_text(n, source_language_code="en-IN", target_language_code=lang)
                translated_nudges.append(tr.get("translated_text") or n)
            except Exception:
                translated_nudges.append(n)
        nudges = translated_nudges

    return {"month": target_month, "budgets": budgets, "nudges": nudges, "language_code": lang}


@app.put("/api/budgets")
async def set_budget(
    body: BudgetUpsertRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return upsert_budget(str(user["id"]), body.category, body.monthly_limit)


@app.delete("/api/budgets/{category}")
async def remove_budget(
    category: str,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, bool]:
    return {"deleted": delete_budget(str(user["id"]), category)}


async def _build_alerts_payload(user_id: str) -> dict[str, Any]:
    cached = get_user_cache(user_id, "alerts")
    if cached:
        return cached
    raw = detect_subscriptions_and_price_rises(user_id)
    explanations: list[str] = []
    for sub in raw["subscriptions"]:
        explanations.append(
            f"Repeat charge: {sub['merchant']} (~₹{sub['typical_amount']}, {sub['count']} times, last {sub['last_date']})."
        )
    for up in raw.get("upcoming_bills", []):
        due_msg = "due today" if up["days_until_due"] == 0 else (f"due in {up['days_until_due']} day(s)" if up["days_until_due"] > 0 else "overdue")
        explanations.append(
            f"Upcoming bill reminder: {up['merchant']} (~₹{up['expected_amount']}) is {due_msg} on {up['due_date']}."
        )
    for pr in raw["price_rises"]:
        explanations.append(
            f"Price rise: {pr['item']} at {pr['merchant']} jumped {pr['pct_increase']}% (₹{pr['previous_price']} → ₹{pr['current_price']})."
        )

    summary_text = " ".join(explanations) if explanations else "No repeat subscriptions or price rises detected yet."
    source = "heuristic"
    if explanations and os.getenv("SARVAM_API_KEY", "").strip():
        try:
            prompt = "Summarize these alerts in 2 short plain-English sentences using the exact numbers."
            res_text = await chat_completion(
                [{"role": "system", "content": prompt}, {"role": "user", "content": json.dumps(raw)}],
                temperature=0.2,
                max_tokens=600,
            )
            if res_text:
                summary_text = res_text
                source = "sarvam-105b"
        except Exception:
            pass

    payload = {
        "subscriptions": raw["subscriptions"],
        "upcoming_bills": raw.get("upcoming_bills", []),
        "price_rises": raw["price_rises"],
        "explanations": explanations,
        "summary": summary_text,
        "source": source,
    }
    set_user_cache(user_id, "alerts", payload)
    return payload


@app.get("/api/alerts/subscriptions")
async def subscription_and_price_alerts(
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Return precomputed or fresh subscription, upcoming bill, and price-rise alerts."""
    return await _build_alerts_payload(str(user["id"]))


@app.post("/api/statements/import")
async def import_bank_statement(
    file: UploadFile = File(...),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Upload a bank/UPI statement PDF, extract via Sarvam Vision/Extract, and skip duplicates."""
    user_id = str(user["id"])
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded statement file is empty.")

    transactions: list[dict[str, Any]] = []
    source = "sarvam-extract"
    try:
        extracted = await extract_document(
            file_bytes=content,
            filename=file.filename or "statement.pdf",
            content_type=file.content_type or "application/pdf",
            schema=STATEMENT_SCHEMA,
        )
        transactions = extracted.get("transactions") or (extracted.get("data") or {}).get("transactions") or []
    except SarvamAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)

    imported = 0
    skipped_duplicates = 0
    imported_bills: list[dict[str, Any]] = []

    for tx in transactions:
        amt = float(tx.get("amount") or 0)
        if amt <= 0:
            continue
        tx_date = str(tx.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d"))[:10]
        merchant = str(tx.get("merchant") or tx.get("description") or "Statement Entry").strip()
        is_credit = str(tx.get("type") or "debit").lower() == "credit"

        existing_id = find_matching_bill_for_statement_entry(user_id, tx_date, amt, merchant)
        if existing_id is not None:
            skipped_duplicates += 1
            continue

        bill = await _finalize_bill(
            user_id=user_id,
            parsed={
                "merchant": merchant,
                "bill_type": "income" if is_credit else "statement_import",
                "date": tx_date,
                "time": "",
                "fees": 0.0,
                "taxes": 0.0,
                "discount": 0.0,
                "printed_total": amt,
                "entry_type": "income" if is_credit else "expense",
                "items": [
                    {
                        "name": str(tx.get("description") or merchant),
                        "quantity": 1,
                        "amount": amt,
                        "category": "income" if is_credit else _guess_category(merchant),
                    }
                ],
            },
        )
        imported += 1
        imported_bills.append(bill)

    return {
        "imported": imported,
        "skipped_duplicates": skipped_duplicates,
        "total_found": len(transactions),
        "bills": imported_bills,
        "source": source,
    }


@app.post("/api/translate-ui")
async def translate_ui_batch(
    body: TranslateUIRequest,
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Translate dynamic UI strings into the target Indian language via Sarvam Translate."""
    if body.target_language_code in {"en-IN", "auto"}:
        return {"translations": body.texts, "target_language_code": body.target_language_code}

    out: list[str] = []
    for txt in body.texts:
        if not txt.strip():
            out.append(txt)
            continue
        try:
            tr = await translate_text(
                text=txt,
                source_language_code="en-IN",
                target_language_code=body.target_language_code,
            )
            out.append(tr.get("translated_text") or txt)
        except Exception:
            out.append(txt)
    return {"translations": out, "target_language_code": body.target_language_code}


class SmartInputRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    speak: bool = False
    language_code: str | None = None
    date: str = ""
    time: str = ""
    compare_with_bill_id: int | None = None
    previous_filter: dict[str, Any] | None = None


def _heuristic_smart_intent(text: str) -> str:
    import re

    low = f" {text.strip().lower()} "
    if any(k in low for k in (" ko ", " diye", " diya", " udhaar", " split with ", " split among ", " owes me ")):
        if re.search(r"\d+", text):
            return "udhaar"
    if re.search(r"\bsave\s+(?:₹|rs\.?|inr)?\s*\d+", low) and any(k in low for k in (" for ", " goal", " by ")):
        return "goal"
    if any(
        k in low
        for k in (
            "should i buy",
            "can i buy",
            "worth buying",
            "kharidu",
            "lena chahiye",
            "lu kya",
        )
    ):
        return "should_i_buy"
    if any(k in low for k in ("recap", "weekly summary", "monthly summary")):
        return "recap"
    if text.strip().endswith("?") or any(
        k in low
        for k in (
            " kitna ",
            " how much ",
            " how many ",
            " what did i spend ",
            " total spent ",
            " pe kitna ",
            " par kitna ",
            " pichhle mahine",
            " pichle mahine",
            " last month",
            " batao ",
            " bata ",
            " kharch ",
        )
    ):
        return "query"
    nums = re.findall(r"\d[\d,]*(?:\.\d+)?", text)
    if len(nums) >= 2 and re.search(r"[,;\n]|\band\b", text, flags=re.IGNORECASE):
        return "multi_entry"
    return "entry"


def _parse_udhaar_or_split(raw: str) -> dict[str, Any]:
    import re

    low = raw.lower()
    m_split = re.search(r"(?:split\s+(?:with|among)\s+)(\d+)", low)
    nums = [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", raw)]
    if m_split and nums:
        total = nums[0]
        ways = max(2, int(m_split.group(1)))
        per_person = round(total / ways, 2)
        return {
            "person_name": f"Split ({ways} ways)",
            "amount": round(total - per_person, 2),
            "direction": "lent",
            "note": raw,
            "per_person": per_person,
        }
    m_person = re.search(r"^([a-zA-Z]+)\s+ko\b", raw.strip(), flags=re.IGNORECASE)
    person = m_person.group(1).title() if m_person else "Friend"
    amount = nums[0] if nums else 0.0
    direction = "owed" if any(k in low for k in ("liya", "liye", "borrowed", "i owe")) else "lent"
    return {"person_name": person, "amount": amount, "direction": direction, "note": raw}


@app.post("/api/smart-input")
async def smart_input(
    body: SmartInputRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Automatically classify voice/text as entry, multi-entry, query, recap, should-i-buy, udhaar, or goal."""
    import re

    raw = body.text.strip()
    intent = _heuristic_smart_intent(raw)

    if os.getenv("SARVAM_API_KEY", "").strip() and intent == "entry":
        try:
            cls_prompt = (
                "Classify the user's message into ONE word: "
                "'entry' (logging an expense or income), 'multi_entry' (multiple expenses in one sentence), "
                "'query' (asking about past spending), 'recap' (asking for a summary), 'should_i_buy', "
                "'udhaar' (money lent/borrowed or bill split), or 'goal' (a savings goal). "
                "Reply with ONLY that single word."
            )
            res_cls = (
                await chat_completion(
                    [{"role": "system", "content": cls_prompt}, {"role": "user", "content": raw}],
                    temperature=0.0,
                    max_tokens=800,
                )
            ).strip().lower()
            if res_cls in {"entry", "multi_entry", "query", "recap", "should_i_buy", "udhaar", "goal"}:
                intent = res_cls
        except Exception:
            pass

    if intent == "udhaar":
        parsed_u = _parse_udhaar_or_split(raw)
        if parsed_u["amount"] <= 0:
            raise HTTPException(status_code=400, detail="Include an amount for Udhaar or split.")
        entry = create_udhaar(
            str(user["id"]),
            parsed_u["person_name"],
            parsed_u["amount"],
            parsed_u["direction"],
            parsed_u["note"],
        )
        reminder = f"Hi {entry['person_name']}, gentle reminder for ₹{entry['amount']} ({entry['note']})."
        return {
            "intent": "udhaar",
            "udhaar": entry,
            "reminder": reminder,
            "answer": f"Recorded Udhaar: {entry['person_name']} — ₹{entry['amount']} ({entry['direction']}).",
        }

    if intent == "goal":
        m_amt = re.search(r"(\d[\d,]*(?:\.\d+)?)", raw)
        target = float(m_amt.group(1).replace(",", "")) if m_amt else 0.0
        m_for = re.search(r"\bfor\s+(?:a\s+|an\s+)?([a-zA-Z0-9 ]+?)(?:\s+by\s+([a-zA-Z0-9-]+))?$", raw, flags=re.IGNORECASE)
        title = m_for.group(1).strip().title() if m_for else "Savings Goal"
        target_date = m_for.group(2).strip() if (m_for and m_for.group(2)) else ""
        if target <= 0:
            raise HTTPException(status_code=400, detail="Include a target amount for your savings goal.")
        goal = create_savings_goal(str(user["id"]), title, target, 0.0, target_date)
        return {
            "intent": "goal",
            "goal": goal,
            "answer": f"Savings goal created: '{goal['title']}' — ₹{goal['target_amount']}{(' by ' + goal['target_date']) if goal['target_date'] else ''}.",
        }

    if intent == "should_i_buy":
        m = re.search(r"(\d[\d,]*(?:\.\d+)?)", raw)
        price = float(m.group(1).replace(",", "")) if m else 0.0
        item = re.sub(r"(\d[\d,]*(?:\.\d+)?)", " ", raw)
        item = re.sub(
            r"\b(should|i|buy|can|this|for|at|rupees|ruppees|rs|inr|kya|main|kharidu|lena|chahiye)\b",
            " ",
            item,
            flags=re.IGNORECASE,
        )
        item = re.sub(r"[₹?]+", " ", item)
        item = re.sub(r"\s+", " ", item).strip() or raw
        if price <= 0:
            raise HTTPException(status_code=400, detail="Include a price to check (e.g. Should I buy sneakers for 2500?).")
        res = await should_i_buy(
            ShouldIBuyRequest(item=item, price=price, speak=body.speak, language_code=body.language_code),
            user=user,
        )
        return {"intent": "should_i_buy", **res, "answer": res["message"]}

    if intent == "recap":
        res = await spoken_recap(speak=body.speak, language_code=body.language_code, user=user)
        return {"intent": "recap", **res, "answer": res["recap_text"]}

    if intent == "query":
        res = await ask_bachatniti(
            AskRequest(
                question=raw,
                speak=body.speak,
                language_code=body.language_code,
                previous_filter=body.previous_filter,
            ),
            user=user,
        )
        return {"intent": "query", **res}

    if intent == "multi_entry":
        res = await parse_multi_expenses(MultiExpenseParseRequest(text=raw), _user=user)
        return {"intent": "multi_entry", **res}

    bill = await quick_add_expense(
        QuickExpenseRequest(
            text=raw,
            entry_type="auto",
            date=body.date,
            time=body.time,
            compare_with_bill_id=body.compare_with_bill_id,
        ),
        user=user,
    )
    return {"intent": "entry", "bill": bill}


@app.post("/api/smart-input/stream")
async def smart_input_stream(
    body: SmartInputRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> StreamingResponse:
    """SSE endpoint: streams Sarvam 105B tokens and sends each finished sentence to Bulbul TTS."""
    import re

    async def _sse_events():
        raw = body.text.strip()
        user_id = str(user["id"])
        intent = _heuristic_smart_intent(raw)

        if intent == "query" and os.getenv("SARVAM_API_KEY", "").strip():
            now_ym = datetime.now(timezone.utc).strftime("%Y-%m")
            prev_ctx = f" Prev filter: {json.dumps(body.previous_filter)}. Update only what changed." if body.previous_filter else ""
            sys_prompt = (
                "Output ONLY JSON filter keys: category, item_query, merchant, "
                f"month (YYYY-MM, now={now_ym}), bucket (Essential|Luxury|Impulsive|null), days (int|null).{prev_ctx}"
            )
            lang_res, filt_res = await asyncio.gather(
                _detect_reply_language(raw, user_id, body.language_code),
                chat_completion(
                    [{"role": "system", "content": sys_prompt}, {"role": "user", "content": raw}],
                    temperature=0.0,
                    max_tokens=500,
                ),
                return_exceptions=True,
            )
            lang = lang_res if isinstance(lang_res, str) else _heuristic_lang(raw)
            filt = _heuristic_question_filter(raw, body.previous_filter)
            if isinstance(filt_res, str):
                parsed_f = _extract_json_block(filt_res)
                if isinstance(parsed_f, dict):
                    filt = parsed_f

            stats = query_expenses_by_filter(
                user_id=user_id,
                category=filt.get("category"),
                item_query=filt.get("item_query"),
                merchant=filt.get("merchant"),
                month=filt.get("month"),
                bucket=filt.get("bucket"),
                days=filt.get("days"),
            )
            wording_prompt = (
                f"Reply in {lang} in 1-2 short sentences using ONLY these exact DB numbers: "
                f"total=₹{stats['total_amount']}, items={stats['match_count']}, bills={stats['bill_count']}."
            )
            full_text = ""
            sent_buf = ""
            try:
                async for delta in chat_completion_stream(
                    [{"role": "system", "content": wording_prompt}, {"role": "user", "content": raw}],
                    temperature=0.2,
                    max_tokens=600,
                ):
                    full_text += delta
                    sent_buf += delta
                    yield f"data: {json.dumps({'type': 'token', 'delta': delta})}\n\n"
                    if body.speak and re.search(r"[.?!।]\s*$", sent_buf) and len(sent_buf.strip()) >= 8:
                        sentence = sent_buf.strip()
                        sent_buf = ""
                        try:
                            tts = await text_to_speech(sentence, language_code=lang)
                            if tts.get("audio_base64"):
                                yield f"data: {json.dumps({'type': 'audio', 'audio_base64': tts['audio_base64'], 'codec': tts['codec']})}\n\n"
                        except Exception:
                            pass
            except Exception:
                pass

            if not full_text.strip():
                target_desc = filt.get("item_query") or filt.get("category") or "expenses"
                full_text = f"You spent ₹{stats['total_amount']} on {target_desc} across {stats['match_count']} item(s)."
                yield f"data: {json.dumps({'type': 'token', 'delta': full_text})}\n\n"
                sent_buf = full_text

            if body.speak and sent_buf.strip():
                try:
                    tts = await text_to_speech(sent_buf.strip(), language_code=lang)
                    if tts.get("audio_base64"):
                        yield f"data: {json.dumps({'type': 'audio', 'audio_base64': tts['audio_base64'], 'codec': tts['codec']})}\n\n"
                except Exception:
                    pass

            yield f"data: {json.dumps({'type': 'done', 'intent': 'query', 'answer': full_text.strip(), 'filter': filt, 'stats': stats, 'language_code': lang})}\n\n"
            return

        # Non-streaming intents delegate cleanly to smart_input
        res = await smart_input(body, user=user)
        if body.speak and res.get("audio_base64"):
            yield f"data: {json.dumps({'type': 'audio', 'audio_base64': res['audio_base64'], 'codec': res.get('audio_codec', 'mp3')})}\n\n"
        yield f"data: {json.dumps({'type': 'done', **res})}\n\n"

    return StreamingResponse(_sse_events(), media_type="text/event-stream")


# ---------------------------------------------------------------------------
# Udhaar, Savings Goals, Month-End PDF Report & Live STT WebSocket
# ---------------------------------------------------------------------------


class GoalCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    target_amount: float = Field(gt=0)
    saved_amount: float = Field(default=0.0, ge=0)
    target_date: str = ""


class GoalContributeRequest(BaseModel):
    amount: float = Field(gt=0)


@app.get("/api/udhaar")
async def get_udhaar_list(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"entries": list_udhaar(str(user["id"]))}


@app.post("/api/udhaar/{udhaar_id}/settle")
async def settle_udhaar_entry(udhaar_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, str]:
    if not settle_udhaar(str(user["id"]), udhaar_id):
        raise HTTPException(status_code=404, detail="Udhaar entry not found.")
    return {"status": "settled"}


@app.post("/api/udhaar/{udhaar_id}/reminder")
async def draft_udhaar_reminder(
    udhaar_id: int,
    language_code: str = "en-IN",
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    entries = {e["id"]: e for e in list_udhaar(str(user["id"]))}
    entry = entries.get(udhaar_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Udhaar entry not found.")
    msg = f"Hi {entry['person_name']}, just a polite reminder about ₹{entry['amount']} ({entry['note'] or 'shared expense'}). Thanks!"
    if language_code not in {"en-IN", "auto"} and os.getenv("SARVAM_API_KEY", "").strip():
        try:
            tr = await translate_text(msg, source_language_code="en-IN", target_language_code=language_code)
            msg = tr.get("translated_text") or msg
        except Exception:
            pass
    return {"reminder": msg, "language_code": language_code}


@app.get("/api/goals")
async def get_goals(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"goals": list_savings_goals(str(user["id"]))}


@app.post("/api/goals")
async def add_goal(body: GoalCreateRequest, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return create_savings_goal(str(user["id"]), body.title, body.target_amount, body.saved_amount, body.target_date)


@app.post("/api/goals/{goal_id}/contribute")
async def contribute_goal(
    goal_id: int,
    body: GoalContributeRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    g = contribute_savings_goal(str(user["id"]), goal_id, body.amount)
    if not g:
        raise HTTPException(status_code=404, detail="Savings goal not found.")
    return g


@app.delete("/api/goals/{goal_id}")
async def remove_goal(goal_id: int, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, bool]:
    return {"deleted": delete_savings_goal(str(user["id"]), goal_id)}


def _build_simple_pdf(lines: list[str]) -> bytes:
    """Build a minimal valid single-page PDF 1.4 document with Helvetica text."""
    def _pdf_escape(s: str) -> str:
        ascii_safe = s.encode("latin-1", "replace").decode("latin-1")
        return ascii_safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    text_ops = ["BT", "/F1 11 Tf", "50 760 Td", "16 TL"]
    for idx, line in enumerate(lines[:42]):
        esc = _pdf_escape(line)
        text_ops.append(f"({esc}) Tj" if idx == 0 else f"T* ({esc}) Tj")
    text_ops.append("ET")
    stream = "\n".join(text_ops).encode("latin-1")

    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.extend(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1"))
    return bytes(buf)


@app.get("/api/reports/monthly.pdf")
async def download_monthly_report_pdf(
    month: str | None = None,
    language_code: str = "en-IN",
    user: dict[str, Any] = Depends(get_current_user),
) -> Response:
    """Generate downloadable month-end PDF with totals, categories, and change from last month."""
    user_id = str(user["id"])
    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    prev_month = _prev_month_str(target_month)
    curr = get_monthly_stats(user_id, target_month)
    prev = get_monthly_stats(user_id, prev_month)
    diff = round(curr["total_spend"] - prev["total_spend"], 2)
    diff_sign = "+" if diff >= 0 else ""

    lines = [
        f"BachatNiti Month-End Report - {target_month}",
        "=" * 48,
        f"Total Income: Rs. {curr['total_income']}",
        f"Total Expense: Rs. {curr['total_spend']} ({curr['bill_count']} bills)",
        f"Last Month ({prev_month}) Expense: Rs. {prev['total_spend']}",
        f"Change vs Last Month: {diff_sign}Rs. {diff}",
        "",
        "Category Breakdown:",
    ]
    for cat in curr["by_category"]:
        lines.append(f"  - {cat['category'].title()}: Rs. {cat['amount']}")
    if not curr["by_category"]:
        lines.append("  - No expenses recorded this month.")

    if language_code not in {"en-IN", "auto"} and os.getenv("SARVAM_API_KEY", "").strip():
        translated: list[str] = []
        for ln in lines:
            if not ln.strip() or ln.startswith("="):
                translated.append(ln)
                continue
            try:
                tr = await translate_text(ln, source_language_code="en-IN", target_language_code=language_code)
                translated.append(tr.get("translated_text") or ln)
            except Exception:
                translated.append(ln)
        lines = translated

    pdf_bytes = _build_simple_pdf(lines)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="BachatNiti_Report_{target_month}.pdf"'},
    )


@app.websocket("/ws/transcribe")
async def live_transcribe_ws(websocket: WebSocket) -> None:
    """Live streaming STT proxy to Sarvam Saaras v4 WebSocket with user keyterms."""
    await websocket.accept()
    api_key = os.getenv("SARVAM_API_KEY", "").strip()
    if not api_key:
        await websocket.send_json({"type": "error", "detail": "SARVAM_API_KEY not configured for live streaming."})
        await websocket.close()
        return
    try:
        import websockets  # type: ignore

        uid = websocket.query_params.get("user_id", "")
        terms = get_user_keyterms(uid) if uid else []
        qs = f"model=saaras:v4&language_code=unknown"
        if terms:
            from urllib.parse import quote

            qs += f"&keyterms={quote(json.dumps(terms))}"
        uri = f"wss://api.sarvam.ai/speech-to-text-realtime/ws?{qs}"
        async with websockets.connect(uri, additional_headers={"api-subscription-key": api_key}) as upstream:
            import asyncio

            async def _c2u() -> None:
                while True:
                    msg = await websocket.receive_text()
                    await upstream.send(msg)

            async def _u2c() -> None:
                async for msg in upstream:
                    await websocket.send_text(msg)

            await asyncio.gather(_c2u(), _u2c())
    except WebSocketDisconnect:
        return
    except Exception as exc:
        try:
            await websocket.send_json({"type": "error", "detail": str(exc)})
        except Exception:
            pass
