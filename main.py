"""FastAPI entrypoint for BachatNiti / ImpulseLedger: Supabase Auth + Sarvam AI."""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from auth import get_current_user, get_supabase_config, supabase_login, supabase_signup
from checks import (
    BUCKET_RULES,
    SUPPORTED_LANGUAGE_LIMITS,
    build_searchable_name,
    classify_reason_and_propose_rule,
    compare_month_with_baseline,
    compute_bill_totals,
    evaluate_rules_for_bill,
    normalize_extract_response,
    pick_items_to_ask,
)
from db import (
    create_baseline,
    create_bill,
    create_rule,
    delete_bills,
    delete_learned_patterns,
    delete_user_data,
    find_duplicate_bill,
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
    get_user_preferences,
    init_db,
    list_baselines,
    list_bills,
    list_learned_patterns,
    list_named_bills,
    merge_bills,
    record_learned_pattern,
    replace_rule_checks_for_bill,
    save_bill_name,
    save_verdict,
    unmerge_bill,
    update_bill_items_and_totals,
    update_item_review_status,
    update_learned_pattern,
    upsert_user_preferences,
)
from fixtures.sample_bills import REPLAY_BILLS
from sarvam import (
    SarvamAPIError,
    evaluate_prism,
    extract_document,
    get_extract_results,
    get_extract_status,
    submit_extract_job,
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
) -> dict[str, Any]:
    """Shared pipeline: compute totals, triage items, persist bill, check rules, and compare."""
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


@app.post("/api/sarvam/transcribe")
async def sarvam_transcribe(
    file: UploadFile = File(...),
    language_code: str = Form("unknown"),
    _user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Uploaded audio is empty.")
    return await transcribe_audio(
        audio_bytes=audio_bytes,
        filename=file.filename or "voice.webm",
        content_type=file.content_type or "audio/webm",
        language_code=language_code,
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
