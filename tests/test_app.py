"""Unit tests for Supabase Auth, Sarvam API connectors, and ImpulseLedger loop."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from auth import get_current_user
from checks import compute_bill_totals, evaluate_rules_for_bill, normalize_extract_response
from db import init_db
from main import app

client = TestClient(app)


def _mock_user() -> dict:
    return {"id": "user-123", "email": "tester@example.com"}


def test_health_and_config(monkeypatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_demo")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_demo")
    monkeypatch.setenv("SARVAM_API_KEY", "sarvam-key")

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    assert client.get("/").status_code == 200
    assert "Know what you'd take back." in client.get("/landing").text
    assert client.get("/app").status_code == 200

    cfg = client.get("/api/config")
    assert cfg.status_code == 200
    data = cfg.json()
    assert data["supabase_configured"] is True
    assert data["sarvam_configured"] is True
    assert "sarvam-key" not in str(data)
    assert "sb_secret_demo" not in str(data)


def test_protected_route_requires_token() -> None:
    app.dependency_overrides.clear()
    assert client.get("/api/me").status_code == 401
    assert client.get("/summary").status_code == 401


def test_math_check_fees_taxes_discounts_and_mismatch() -> None:
    items = [{"name": "Biryani", "amount": 280}, {"name": "Brownie", "amount": 149}]
    ok = compute_bill_totals(items, fees=39, taxes=43, discount=20, printed_total=491)
    assert ok == {"computed_total": 491.0, "difference": 0.0}

    wrong = compute_bill_totals(items, fees=39, taxes=43, discount=0, printed_total=500)
    assert wrong == {"computed_total": 511.0, "difference": 11.0}


def test_rule_evaluation_kept_broken_and_not_applicable() -> None:
    rules = [
        {
            "id": 1,
            "bill_type": "food_delivery",
            "category": "dessert",
            "time_window": "22:00-05:00",
            "amount": 149.0,
            "status": "active",
        }
    ]
    # Kept: late-night food delivery without dessert
    kept = evaluate_rules_for_bill("food_delivery", "23:25", [{"category": "meal"}], rules)
    assert kept == [{"rule_id": 1, "result": "kept", "estimate": 149.0}]

    # Broken: late-night food delivery with dessert
    broken = evaluate_rules_for_bill("food_delivery", "23:10", [{"category": "dessert"}], rules)
    assert broken == [{"rule_id": 1, "result": "broken", "estimate": 0.0}]

    # Not applicable: daytime order (outside 22:00-05:00)
    na = evaluate_rules_for_bill("food_delivery", "13:15", [{"category": "meal"}], rules)
    assert na == [{"rule_id": 1, "result": "not_applicable", "estimate": 0.0}]


def test_full_impulse_ledger_loop(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        # 1. Replay Bill 1 (₹571 late-night order, fallback triage since SARVAM_API_KEY unset)
        b1_resp = client.post("/bills", data={"replay_id": "demo_bill_1"})
        assert b1_resp.status_code == 200
        b1 = b1_resp.json()
        assert b1["computed_total"] == 571.0
        assert b1["difference"] == 0.0
        assert b1["triage_source"] == "fallback"
        brownie = next(i for i in b1["items"] if "Brownie" in i["name"])
        assert brownie["flagged"] is True

        # 2. Answer "No" with Hinglish reason -> proposes Fatigue rule
        ans_resp = client.post(
            "/answers",
            json={
                "bill_id": b1["id"],
                "item_id": brownie["id"],
                "worth_it": "No",
                "text": "tired, checkout pe add kar diya",
            },
        )
        assert ans_resp.status_code == 200
        ans = ans_resp.json()
        assert ans["reason_tag"] == "Fatigue"
        assert ans["proposed_rule"]["category"] == "dessert"
        assert ans["proposed_rule"]["time_window"] == "22:00-05:00"

        # 3. Accept the proposed rule
        rule_resp = client.post(
            "/rules",
            json={
                "source_verdict_id": ans["verdict_id"],
                **ans["proposed_rule"],
                "status": "active",
            },
        )
        assert rule_resp.status_code == 200

        # 4. Replay Bill 2 (next night 23:25, no dessert) -> Rule kept (~₹149)
        b2_resp = client.post("/bills", data={"replay_id": "demo_bill_2"})
        assert b2_resp.status_code == 200
        b2 = b2_resp.json()
        assert len(b2["rule_checks"]) == 1
        assert b2["rule_checks"][0]["result"] == "kept"
        assert b2["rule_checks"][0]["estimate"] == 149.0

        # 5. Summary reflects 1 rule kept and ~149 estimated not spent
        sum_resp = client.get("/summary")
        assert sum_resp.status_code == 200
        s = sum_resp.json()
        assert s["bill_count"] == 2
        assert s["rules_kept"] == 1
        assert s["estimated_not_spent"] == 149.0

        # 6. Delete all user data
        del_resp = client.delete("/data")
        assert del_resp.status_code == 200
        assert client.get("/summary").json()["bill_count"] == 0
    finally:
        app.dependency_overrides.clear()


def test_sarvam_direct_routes(monkeypatch) -> None:
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        with patch("main.extract_document", new=AsyncMock(return_value={"job_id": "j1", "status": "completed"})):
            r1 = client.post(
                "/api/sarvam/extract",
                files={"file": ("bill.pdf", b"%PDF-1.4 fake", "application/pdf")},
                data={"language": "en-IN", "wait": "true"},
            )
            assert r1.status_code == 200

        with patch("main.evaluate_prism", new=AsyncMock(return_value={"answers": {"item_2": {"noul": 0.78}}})):
            r2 = client.post(
                "/api/sarvam/prism",
                json={"state": {"time": "23:10"}, "questions": {"item_2": {"type": "noul", "instructions": "Ask?"}}},
            )
            assert r2.status_code == 200

        with patch("main.translate_text", new=AsyncMock(return_value={"translated_text": "Too tired"})):
            r3 = client.post(
                "/api/sarvam/translate",
                json={"text": "bahut tired tha", "source_language_code": "auto", "target_language_code": "en-IN"},
            )
            assert r3.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_normalize_sarvam_extract_result_and_annotations() -> None:
    raw = {
        "job_id": "job-1",
        "status": "completed",
        "results": {
            "job_id": "job-1",
            "type": "extract",
            "status": "completed",
            "result": {
                "merchant": "Nawab Biryani",
                "bill_type": "food_delivery",
                "date": "2026-12-24",
                "time": "23:10",
                "items": [{"name": "Brownie", "quantity": 1, "amount": 149.0}],
                "fees": 39.0,
                "taxes": 43.0,
                "discount": 0.0,
                "printed_total": 231.0,
            },
            "annotations": {
                "items": [
                    {
                        "name": {
                            "confidence": 0.97,
                            "sources": [{"page_num": 1, "bbox_norm": [0.1, 0.4, 0.9, 0.46]}],
                        }
                    }
                ]
            },
        },
    }
    parsed = normalize_extract_response(raw)
    assert parsed["merchant"] == "Nawab Biryani"
    assert parsed["time"] == "23:10"
    assert parsed["printed_total"] == 231.0
    assert len(parsed["items"]) == 1
    assert parsed["items"][0]["name"] == "Brownie"
    assert parsed["items"][0]["amount"] == 149.0
    assert parsed["items"][0]["confidence"] == 0.97
    assert parsed["items"][0]["box"] == {"x": 0.1, "y": 0.4, "w": 0.8, "h": 0.06, "page": 1}


def test_quick_expense_and_monthly_grocery_comparison(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "cmp.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        # 1. Save November Monthly Grocery baseline
        bl_resp = client.post(
            "/baselines",
            json={
                "label": "Monthly Grocery",
                "month": "2026-11",
                "category": "grocery",
                "items": [
                    {"name": "Milk", "amount": 600, "category": "grocery"},
                    {"name": "Rice", "amount": 1200, "category": "grocery"},
                ],
            },
        )
        assert bl_resp.status_code == 200
        baseline_id = bl_resp.json()["id"]

        # 2. Quick-add December expenses (auto-categorised as grocery)
        e1 = client.post(
            "/expenses",
            json={
                "merchant": "Blinkit",
                "date": "2026-12-10",
                "items": [
                    {"name": "Milk", "amount": 750},
                    {"name": "Rice", "amount": 1200},
                    {"name": "Paneer", "amount": 350},
                ],
            },
        )
        assert e1.status_code == 200
        categories = {i["name"]: i["category"] for i in e1.json()["items"]}
        assert categories["Milk"] == "grocery"
        assert categories["Paneer"] == "grocery"

        # 3. Compare December against November baseline -> catches extra ₹500 (Milk +150, Paneer +350)
        cmp_resp = client.get(f"/compare?baseline_id={baseline_id}&month=2026-12")
        assert cmp_resp.status_code == 200
        cmp_data = cmp_resp.json()
        assert cmp_data["baseline_total"] == 1800.0
        assert cmp_data["current_total"] == 2300.0
        assert cmp_data["extra_amount"] == 500.0
        assert cmp_data["needs_reason"] is True
        extra_names = {i["name"]: i["status"] for i in cmp_data["extra_items"]}
        assert extra_names == {"Milk": "over_baseline", "Paneer": "new_expense"}

        # 4. Inline save-name on a bill and compare directly on next upload/add
        save_resp = client.post(
            f"/bills/{e1.json()['id']}/save-name",
            json={"saved_name": "Dec Grocery"},
        )
        assert save_resp.status_code == 200
        named = client.get("/bills/named").json()["bills"]
        assert any(b["saved_name"] == "Dec Grocery" for b in named)

        e2 = client.post(
            "/expenses",
            json={
                "merchant": "Blinkit",
                "date": "2027-01-10",
                "items": [
                    {"name": "Milk", "amount": 750},
                    {"name": "Rice", "amount": 1200},
                    {"name": "Paneer", "amount": 350},
                    {"name": "Imported Cheese", "amount": 450},
                ],
                "compare_with_bill_id": e1.json()["id"],
            },
        )
        assert e2.status_code == 200
        cmp_inline = e2.json()["comparison"]
        assert cmp_inline["saved_name"] == "Dec Grocery"
        assert cmp_inline["extra_amount"] == 450.0
        assert [i["name"] for i in cmp_inline["extra_items"]] == ["Imported Cheese"]
    finally:
        app.dependency_overrides.clear()


def test_bill_list_get_and_patch_items(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "patch.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        b1 = client.post("/bills", data={"replay_id": "demo_bill_1"}).json()
        bill_id = b1["id"]

        listed = client.get("/bills").json()["bills"]
        assert len(listed) == 1
        assert listed[0]["id"] == bill_id

        fetched = client.get(f"/bills/{bill_id}").json()
        assert fetched["merchant"] == b1["merchant"]

        patch_resp = client.patch(
            f"/bills/{bill_id}/items",
            json={
                "time": "22:45",
                "fees": 20.0,
                "taxes": 30.0,
                "discount": 10.0,
                "printed_total": 529.0,
                "items": [
                    {
                        "id": it["id"],
                        "name": it["name"],
                        "quantity": it["quantity"],
                        "amount": it["amount"],
                        "category": it["category"],
                    }
                    for it in b1["items"]
                ],
            },
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()
        assert patched["time"] == "22:45"
        assert patched["computed_total"] == 529.0
        assert patched["difference"] == 0.0
    finally:
        app.dependency_overrides.clear()


def test_phase2_storage_unit_price_low_confidence_and_duplicates(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "p2.db"))
    monkeypatch.setenv("BACHATNITI_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    mock_extract = {
        "job_id": "j-p2",
        "status": "completed",
        "results": {
            "result": {
                "merchant": "FreshMart Grocery",
                "bill_type": "grocery",
                "date": "2026-12-05",
                "time": "18:30",
                "items": [{"name": "Basmati Rice", "quantity": 2, "amount": 240.0}],
                "fees": 0.0,
                "taxes": 0.0,
                "discount": 0.0,
                "printed_total": 250.0,
            },
            "annotations": {"items": [{"name": {"confidence": 0.55, "sources": []}}]},
        },
    }

    try:
        with patch("main.extract_document", new=AsyncMock(return_value=mock_extract)):
            r1 = client.post(
                "/bills",
                files={"file": ("receipt.png", b"fake-image-bytes", "image/png")},
            )
            assert r1.status_code == 200
            b1 = r1.json()
            assert b1["searchable_name"] == "2026-12-05_FreshmartGrocery_Grocery_240"
            assert b1["total_mismatch"] is True
            assert len(b1["low_confidence_items"]) == 1
            assert b1["items"][0]["unit_price"] == 120.0
            assert b1["duplicate_of"] is None if "duplicate_of" in b1 else True
            assert (tmp_path / "uploads" / "user-123").exists()

            # Second upload of identical bytes flags duplicate_of
            r2 = client.post(
                "/bills",
                files={"file": ("receipt_copy.png", b"fake-image-bytes", "image/png")},
            )
            assert r2.status_code == 200
            assert r2.json()["duplicate_of"]["id"] == b1["id"]
    finally:
        app.dependency_overrides.clear()


def test_phase3_buckets_and_pending_review(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "p3.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        res = client.post(
            "/expenses",
            json={
                "merchant": "Mixed Store",
                "date": "2026-12-10",
                "time": "23:10",
                "items": [
                    {"name": "Milk", "amount": 68},
                    {"name": "Chocolate Brownie", "amount": 149},
                    {"name": "Netflix Plan", "amount": 649},
                ],
            },
        )
        assert res.status_code == 200
        by_name = {i["name"]: i for i in res.json()["items"]}
        assert by_name["Milk"]["bucket"] == "Essential"
        assert by_name["Milk"]["review_status"] == "none"
        assert by_name["Chocolate Brownie"]["bucket"] == "Impulsive"
        assert by_name["Chocolate Brownie"]["review_status"] == "pending_review"
        assert by_name["Netflix Plan"]["bucket"] == "Luxury"
        assert by_name["Netflix Plan"]["review_status"] == "pending_review"
    finally:
        app.dependency_overrides.clear()


def test_phase4_preferences_snooze_skip_transcribe_and_followup(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "p4.db"))
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        # 1. Preferences with valid & invalid timezone
        bad_tz = client.put("/preferences", json={"timezone": "Mars/Olympus", "review_time": "20:00"})
        assert bad_tz.status_code == 400
        good_tz = client.put("/preferences", json={"timezone": "Asia/Kolkata", "review_time": "20:30", "review_frequency": "daily"})
        assert good_tz.status_code == 200
        assert good_tz.json()["review_time"] == "20:30"

        # 2. Add impulsive item -> appears in pending review queue
        exp = client.post(
            "/expenses",
            json={"merchant": "Cafe", "date": "2026-12-12", "time": "23:15", "items": [{"name": "Brownie", "amount": 149}]},
        ).json()
        item_id = exp["items"][0]["id"]
        pending = client.get("/reviews/pending").json()
        assert pending["pending_count"] == 1

        # 3. Skip keeps it pending; Snooze hides it until snooze_until
        skip = client.post(f"/reviews/{item_id}/action", json={"action": "skip"})
        assert skip.status_code == 200
        assert client.get("/reviews/pending").json()["pending_count"] == 1

        snooze = client.post(f"/reviews/{item_id}/action", json={"action": "snooze", "snooze_hours": 24})
        assert snooze.status_code == 200
        assert client.get("/reviews/pending").json()["pending_count"] == 0

        # 4. Vague answer triggers follow-up; manual bucket_override wins
        with patch("main.translate_text", new=AsyncMock(return_value={"translated_text": "ok"})), \
             patch("main.evaluate_prism", new=AsyncMock(side_effect=Exception("offline"))):
            vague = client.post(
                "/answers",
                json={"bill_id": exp["id"], "item_id": item_id, "worth_it": "No", "text": "ok", "bucket_override": "Essential"},
            ).json()
            assert vague["needs_followup"] is True
            assert vague["followup_question"]
            assert vague["bucket"] == "Essential"
            assert "Essential" in vague["explanation"]

        # 5. Voice transcription route
        with patch("main.transcribe_audio", new=AsyncMock(return_value={"transcript": "bahut tired tha", "language_code": "hi-IN"})):
            stt = client.post(
                "/api/sarvam/transcribe",
                files={"file": ("voice.webm", b"RIFFfake", "audio/webm")},
                data={"language_code": "unknown"},
            )
            assert stt.status_code == 200
            assert stt.json()["transcript"] == "bahut tired tha"
    finally:
        app.dependency_overrides.clear()


def test_phase5_merge_unmerge_unit_price_diff_and_patterns(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "p5.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        # 1. Create two bills and merge child into parent -> summary never double-counts
        b1 = client.post(
            "/expenses",
            json={"merchant": "BigBasket", "date": "2026-12-01", "items": [{"name": "Milk", "quantity": 2, "amount": 120}]},
        ).json()
        b2 = client.post(
            "/expenses",
            json={"merchant": "Corner Store", "date": "2026-12-02", "items": [{"name": "Milk", "quantity": 2, "amount": 140}]},
        ).json()

        before_sum = client.get("/summary").json()["total_spend"]
        assert before_sum == 260.0

        merged = client.post("/bills/merge", json={"target_bill_id": b1["id"], "child_bill_ids": [b2["id"]]}).json()
        assert merged["combined_total"] == 260.0
        assert client.get("/summary").json()["total_spend"] == 260.0

        # Unmerge cleanly reverses it
        unmerged = client.post(f"/bills/{b2['id']}/unmerge")
        assert unmerged.status_code == 200
        assert client.get("/summary").json()["total_spend"] == 260.0

        # 2. Unit price & category diff comparison
        b3 = client.post(
            "/expenses",
            json={
                "merchant": "BigBasket Jan",
                "date": "2027-01-01",
                "items": [{"name": "Milk", "quantity": 2, "amount": 160}],
                "compare_with_bill_id": b1["id"],
            },
        ).json()
        cmp = b3["comparison"]
        assert cmp["extra_amount"] == 40.0
        assert cmp["extra_items"][0]["cause"] == "unit_price_increase"
        assert cmp["extra_items"][0]["unit_price_diff"] == 20.0
        assert "grocery" in cmp["by_category"]

        # 3. Learned patterns: answer once -> pattern recorded -> suggested on next bill -> editable & resettable
        client.post(
            "/answers",
            json={"bill_id": b1["id"], "item_id": b1["items"][0]["id"], "worth_it": "Yes", "text": "daily staple"},
        )
        patterns = client.get("/patterns").json()["patterns"]
        assert len(patterns) == 1
        pid = patterns[0]["id"]

        b4 = client.post(
            "/expenses",
            json={"merchant": "Milk Repeat", "date": "2027-01-05", "items": [{"name": "Milk", "amount": 70}]},
        ).json()
        assert len(b4["pattern_suggestions"]) == 1

        assert client.patch(f"/patterns/{pid}", json={"bucket": "Essential", "reason_tag": "Staple"}).status_code == 200
        assert client.delete("/patterns").json()["deleted"] == 1
        assert client.get("/patterns").json()["patterns"] == []

        # 4. Monthly stats endpoint returns daily graph & category breakdown
        ms = client.get("/stats/monthly?month=2026-12").json()
        assert ms["bill_count"] == 2
        assert ms["total_spend"] == 260.0
        assert len(ms["daily"]) == 2
        assert ms["by_category"][0]["category"] == "grocery"
    finally:
        app.dependency_overrides.clear()


def test_demo_seed_populates_stats_and_reviews(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "seed.db"))
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        r = client.post("/demo/seed")
        assert r.status_code == 200
        assert len(r.json()["seeded_bills"]) == 3
        assert client.get("/reviews/pending").json()["pending_count"] == 3
        assert client.get("/stats/monthly").json()["bill_count"] == 3
        pat_data = client.get("/patterns").json()
        assert len(pat_data["patterns"]) == 1
        assert len(pat_data["by_hour"]) == 3
        assert pat_data["insights"]["weekly_impulsive_total"] > 0
        assert "Impulsive/Luxury" not in pat_data["insights"]["weekly_fact"]
        assert "₹" in pat_data["insights"]["weekly_fact"]
        assert len(pat_data["insights"]["advice"]) >= 1
    finally:
        app.dependency_overrides.clear()


def test_income_natural_text_and_summary_separation(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "income.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        inc_resp = client.post(
            "/expenses",
            json={"text": "today god 20000 salary"},
        )
        assert inc_resp.status_code == 200
        inc = inc_resp.json()
        assert inc["entry_type"] == "income"
        assert inc["computed_total"] == 20000.0
        assert inc["items"][0]["bucket"] == "Income"
        assert inc["items"][0]["category"] == "income"
        assert inc["items"][0]["review_status"] == "none"

        exp_resp = client.post(
            "/expenses",
            json={"text": "Cold Coffee 150"},
        )
        assert exp_resp.status_code == 200
        exp = exp_resp.json()
        assert exp["entry_type"] == "expense"
        assert exp["computed_total"] == 150.0

        summary = client.get("/summary").json()
        assert summary["total_income"] == 20000.0
        assert summary["total_spend"] == 150.0
        assert summary["bill_count"] == 1

        monthly = client.get("/stats/monthly").json()
        assert monthly["total_income"] == 20000.0
        assert monthly["total_spend"] == 150.0
        assert monthly["bill_count"] == 1
    finally:
        app.dependency_overrides.clear()


def test_account_profile_name_age_and_spending_nickname(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "profile.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        # Auto nickname before any bills
        p0 = client.get("/preferences").json()
        assert p0["spending_nickname"] == "Fresh Starter"

        # Add a late-night food delivery -> auto-nickname becomes Midnight Craver
        client.post(
            "/expenses",
            json={
                "merchant": "Swiggy",
                "time": "23:30",
                "items": [{"name": "Biryani", "amount": 350}],
            },
        )
        p1 = client.get("/preferences").json()
        assert p1["auto_nickname"] == "Midnight Craver"
        assert p1["spending_nickname"] == "Midnight Craver"

        # Save name, age, and custom nickname
        upd = client.put(
            "/preferences",
            json={
                "timezone": "Asia/Kolkata",
                "review_time": "21:00",
                "review_frequency": "daily",
                "display_name": "Siddhant",
                "age": 24,
                "spending_nickname": "Late Night Foodie",
            },
        )
        assert upd.status_code == 200
        body = upd.json()
        assert body["display_name"] == "Siddhant"
        assert body["age"] == 24
        assert body["spending_nickname"] == "Late Night Foodie"
    finally:
        app.dependency_overrides.clear()


def test_bulk_delete_and_unmerge_bills(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "bulkdel.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        b1 = client.post("/expenses", json={"merchant": "Store A", "items": [{"name": "Milk", "amount": 100}]}).json()
        b2 = client.post("/expenses", json={"merchant": "Store B", "items": [{"name": "Bread", "amount": 50}]}).json()
        b3 = client.post("/expenses", json={"merchant": "Store C", "items": [{"name": "Eggs", "amount": 80}]}).json()

        # Merge b2 and b3 into b1, then delete b1 -> b2 and b3 should be unmerged cleanly, not orphaned
        m = client.post("/bills/merge", json={"target_bill_id": b1["id"], "child_bill_ids": [b2["id"], b3["id"]]})
        assert m.status_code == 200

        del_resp = client.post("/bills/delete", json={"bill_ids": [b1["id"]]})
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] == 1

        remaining = client.get("/bills").json()["bills"]
        assert len(remaining) == 2
        assert all(r["merged_into_bill_id"] is None for r in remaining)

        # Bulk delete remaining
        del_all = client.post("/bills/delete", json={"bill_ids": [b2["id"], b3["id"]]})
        assert del_all.status_code == 200
        assert del_all.json()["deleted"] == 2
        assert client.get("/bills").json()["bills"] == []

        # Natural-text expense with merchant ("from bakery") & typo ("ruppees ... baught")
        nat = client.post("/expenses", json={"text": "500 ruppees brownie baught from bakery"})
        assert nat.status_code == 200
        nat_data = nat.json()
        assert nat_data["entry_type"] == "expense"
        assert nat_data["merchant"] == "Bakery"
        assert nat_data["computed_total"] == 500.0
        assert nat_data["items"][0]["name"] == "Brownie"
    finally:
        app.dependency_overrides.clear()


def test_ask_recap_multi_should_i_buy_budgets_alerts_and_statement(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "ai_features.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        ym = "2026-12"
        # Seed chai, dessert, and repeat Netflix + Milk price rise
        client.post("/expenses", json={"merchant": "Chai Tapri", "date": f"{ym}-02", "items": [{"name": "Chai", "amount": 20}]})
        client.post("/expenses", json={"merchant": "Chai Point", "date": f"{ym}-05", "items": [{"name": "Masala Chai", "amount": 40}]})
        client.post("/expenses", json={"merchant": "Bakery", "date": f"{ym}-06", "items": [{"name": "Brownie", "amount": 400, "category": "dessert"}]})
        client.post("/expenses", json={"merchant": "Netflix", "date": f"{ym}-01", "items": [{"name": "Netflix Plan", "amount": 649}]})
        client.post("/expenses", json={"merchant": "Netflix", "date": f"{ym}-15", "items": [{"name": "Netflix Plan", "amount": 649}]})
        client.post("/expenses", json={"merchant": "Dairy", "date": f"{ym}-03", "items": [{"name": "Fresh Milk", "quantity": 1, "amount": 60}]})
        client.post("/expenses", json={"merchant": "Dairy", "date": f"{ym}-10", "items": [{"name": "Fresh Milk", "quantity": 1, "amount": 75}]})

        # 1. Ask BachatNiti (DB does exact math)
        ask_res = client.post("/api/ask", json={"question": "Is mahine chai pe kitna gaya?"})
        assert ask_res.status_code == 200
        ask_data = ask_res.json()
        assert ask_data["language_code"] == "hi-IN"
        assert ask_data["stats"]["total_amount"] == 60.0
        assert ask_data["stats"]["match_count"] == 2

        # 2. Spoken recap text
        recap_res = client.get("/api/recap")
        assert recap_res.status_code == 200
        assert "BachatNiti recap" in recap_res.json()["recap_text"]

        # 3. Several expenses in one sentence
        multi_res = client.post("/api/expenses/parse-multi", json={"text": "Chai 20, auto 60, lunch 150"})
        assert multi_res.status_code == 200
        multi_items = multi_res.json()["items"]
        assert len(multi_items) == 3
        assert [i["amount"] for i in multi_items] == [20.0, 60.0, 150.0]

        # 4. Budget coach (dessert 400/500 = 80% used)
        assert client.put("/api/budgets", json={"category": "dessert", "monthly_limit": 500}).status_code == 200
        bud_res = client.get(f"/api/budgets?month={ym}")
        assert bud_res.status_code == 200
        bud_data = bud_res.json()
        assert bud_data["budgets"][0]["pct_used"] == 80.0
        assert any("80.0% used" in n for n in bud_data["nudges"])

        # 5. Should I buy this? (exceeds remaining ₹100 dessert budget -> Skip)
        buy_res = client.post("/api/should-i-buy", json={"item": "Chocolate Cake", "price": 250, "category": "dessert"})
        assert buy_res.status_code == 200
        assert buy_res.json()["verdict"] == "Skip"

        # 6. Subscription & price-rise alerts
        alerts_res = client.get("/api/alerts/subscriptions")
        assert alerts_res.status_code == 200
        alerts_data = alerts_res.json()
        assert any(s["merchant"] == "Netflix" for s in alerts_data["subscriptions"])
        assert any(p["item"] == "Fresh Milk" and p["pct_increase"] == 25.0 for p in alerts_data["price_rises"])

        # 7. Statement import with duplicate skipping
        async def _fake_extract(**_kwargs):
            return {
                "transactions": [
                    {"date": f"{ym}-01", "merchant": "Netflix", "description": "Netflix Plan", "amount": 649, "type": "debit"},
                    {"date": f"{ym}-18", "merchant": "Metro Rail", "description": "Metro Card Recharge", "amount": 200, "type": "debit"},
                ]
            }

        monkeypatch.setattr("main.extract_document", _fake_extract)
        stmt_res = client.post(
            "/api/statements/import",
            files={"file": ("statement.pdf", b"%PDF-1.4 fake", "application/pdf")},
        )
        assert stmt_res.status_code == 200
        stmt_data = stmt_res.json()
        assert stmt_data["skipped_duplicates"] == 1
        assert stmt_data["imported"] == 1

        # 8. Preferred language saved in preferences
        pref_res = client.put(
            "/preferences",
            json={"timezone": "Asia/Kolkata", "review_time": "21:00", "review_frequency": "daily", "preferred_language": "ta-IN"},
        )
        assert pref_res.status_code == 200
        assert pref_res.json()["preferred_language"] == "ta-IN"

        # 9. Unified /api/smart-input routing (entry vs query vs should_i_buy vs multi_entry)
        s_query = client.post("/api/smart-input", json={"text": "Is mahine chai pe kitna gaya?"})
        assert s_query.status_code == 200
        assert s_query.json()["intent"] == "query"
        assert s_query.json()["stats"]["total_amount"] == 60.0

        s_buy = client.post("/api/smart-input", json={"text": "Should I buy chocolate cake for 250?"})
        assert s_buy.status_code == 200
        assert s_buy.json()["intent"] == "should_i_buy"

        s_multi = client.post("/api/smart-input", json={"text": "Chai 20, auto 60, lunch 150"})
        assert s_multi.status_code == 200
        assert s_multi.json()["intent"] == "multi_entry"
        assert len(s_multi.json()["items"]) == 3

        s_entry = client.post("/api/smart-input", json={"text": "120 samosa from canteen"})
        assert s_entry.status_code == 200
        assert s_entry.json()["intent"] == "entry"
        assert s_entry.json()["bill"]["computed_total"] == 120.0
    finally:
        app.dependency_overrides.clear()


def test_followup_keyterms_udhaar_goals_upcoming_and_pdf_report(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "next_gains.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        from datetime import datetime, timedelta, timezone

        today = datetime.now(timezone.utc).date()
        ym_curr = today.strftime("%Y-%m")
        ym_prev = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")

        # Seed chai in current & previous month, plus a subscription due in ~3 days
        client.post("/expenses", json={"merchant": "Chai Tapri", "date": f"{ym_curr}-05", "items": [{"name": "Chai", "amount": 40}]})
        client.post("/expenses", json={"merchant": "Chai Tapri", "date": f"{ym_prev}-05", "items": [{"name": "Chai", "amount": 90}]})
        d_prev_sub = (today - timedelta(days=54)).isoformat()
        d_last_sub = (today - timedelta(days=27)).isoformat()
        client.post("/expenses", json={"merchant": "Spotify", "date": d_prev_sub, "items": [{"name": "Spotify Duo", "amount": 149}]})
        client.post("/expenses", json={"merchant": "Spotify", "date": d_last_sub, "items": [{"name": "Spotify Duo", "amount": 149}]})

        # 1. Follow-up question preserves item_query and shifts month back
        q1 = client.post("/api/smart-input", json={"text": "Is mahine chai pe kitna gaya?"}).json()
        assert q1["stats"]["total_amount"] == 40.0
        q2 = client.post(
            "/api/smart-input",
            json={"text": "aur pichhle mahine?", "previous_filter": q1["filter"]},
        ).json()
        assert q2["intent"] == "query"
        assert q2["filter"]["item_query"] == "chai"
        assert q2["stats"]["total_amount"] == 90.0

        # 2. Keyterms include user's merchants and items
        kt = client.get("/api/sarvam/keyterms").json()["keyterms"]
        assert "Chai Tapri" in kt
        assert "Spotify" in kt

        # 3. Udhaar & Split tracking + reminder + settle
        u1 = client.post("/api/smart-input", json={"text": "Rahul ko 500 diye"}).json()
        assert u1["intent"] == "udhaar"
        assert u1["udhaar"]["person_name"] == "Rahul"
        assert u1["udhaar"]["amount"] == 500.0

        u2 = client.post("/api/smart-input", json={"text": "dinner 1200, split with 3"}).json()
        assert u2["intent"] == "udhaar"
        assert u2["udhaar"]["amount"] == 800.0

        uid1 = u1["udhaar"]["id"]
        rem = client.post(f"/api/udhaar/{uid1}/reminder").json()
        assert "Rahul" in rem["reminder"]
        assert client.post(f"/api/udhaar/{uid1}/settle").status_code == 200
        assert len(client.get("/api/udhaar").json()["entries"]) == 2

        # 4. Savings goal + Should I buy setback
        g_res = client.post("/api/smart-input", json={"text": "Save ₹15,000 for a phone by April"}).json()
        assert g_res["intent"] == "goal"
        gid = g_res["goal"]["id"]
        assert client.post(f"/api/goals/{gid}/contribute", json={"amount": 3000}).json()["pct_saved"] == 20.0

        buy_goal = client.post("/api/should-i-buy", json={"item": "Smartwatch", "price": 3000}).json()
        assert "Phone" in buy_goal["message"]
        assert "20.0%" in buy_goal["message"]

        # 5. Upcoming bill reminder before next Spotify charge
        alerts = client.get("/api/alerts/subscriptions").json()
        assert any(u["merchant"] == "Spotify" for u in alerts["upcoming_bills"])

        # 6. Month-end PDF report
        pdf_resp = client.get(f"/api/reports/monthly.pdf?month={ym_curr}")
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers["content-type"] == "application/pdf"
        assert pdf_resp.content.startswith(b"%PDF-1.4")

        # 7. SSE streaming endpoint (/api/smart-input/stream)
        stream_resp = client.post("/api/smart-input/stream", json={"text": "Is mahine chai pe kitna gaya?"})
        assert stream_resp.status_code == 200
        assert "text/event-stream" in stream_resp.headers["content-type"]
        assert '"type": "done"' in stream_resp.text
    finally:
        app.dependency_overrides.clear()


def test_bill_list_get_and_patch_items(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "patch.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        b1 = client.post("/bills", data={"replay_id": "demo_bill_1"}).json()
        bill_id = b1["id"]

        listed = client.get("/bills").json()["bills"]
        assert len(listed) == 1
        assert listed[0]["id"] == bill_id

        fetched = client.get(f"/bills/{bill_id}").json()
        assert fetched["merchant"] == b1["merchant"]

        patch_resp = client.patch(
            f"/bills/{bill_id}/items",
            json={
                "time": "22:45",
                "fees": 20.0,
                "taxes": 30.0,
                "discount": 10.0,
                "printed_total": 529.0,
                "items": [
                    {
                        "id": it["id"],
                        "name": it["name"],
                        "quantity": it["quantity"],
                        "amount": it["amount"],
                        "category": it["category"],
                    }
                    for it in b1["items"]
                ],
            },
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()
        assert patched["time"] == "22:45"
        assert patched["computed_total"] == 529.0
        assert patched["difference"] == 0.0
    finally:
        app.dependency_overrides.clear()


def test_phase2_storage_unit_price_low_confidence_and_duplicates(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "p2.db"))
    monkeypatch.setenv("BACHATNITI_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    mock_extract = {
        "job_id": "j-p2",
        "status": "completed",
        "results": {
            "result": {
                "merchant": "FreshMart Grocery",
                "bill_type": "grocery",
                "date": "2026-12-05",
                "time": "18:30",
                "items": [{"name": "Basmati Rice", "quantity": 2, "amount": 240.0}],
                "fees": 0.0,
                "taxes": 0.0,
                "discount": 0.0,
                "printed_total": 250.0,
            },
            "annotations": {"items": [{"name": {"confidence": 0.55, "sources": []}}]},
        },
    }

    try:
        with patch("main.extract_document", new=AsyncMock(return_value=mock_extract)):
            r1 = client.post(
                "/bills",
                files={"file": ("receipt.png", b"fake-image-bytes", "image/png")},
            )
            assert r1.status_code == 200
            b1 = r1.json()
            assert b1["searchable_name"] == "2026-12-05_FreshmartGrocery_Grocery_240"
            assert b1["total_mismatch"] is True
            assert len(b1["low_confidence_items"]) == 1
            assert b1["items"][0]["unit_price"] == 120.0
            assert b1["duplicate_of"] is None if "duplicate_of" in b1 else True
            assert (tmp_path / "uploads" / "user-123").exists()

            # Second upload of identical bytes flags duplicate_of
            r2 = client.post(
                "/bills",
                files={"file": ("receipt_copy.png", b"fake-image-bytes", "image/png")},
            )
            assert r2.status_code == 200
            assert r2.json()["duplicate_of"]["id"] == b1["id"]
    finally:
        app.dependency_overrides.clear()


def test_phase3_buckets_and_pending_review(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "p3.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        res = client.post(
            "/expenses",
            json={
                "merchant": "Mixed Store",
                "date": "2026-12-10",
                "time": "23:10",
                "items": [
                    {"name": "Milk", "amount": 68},
                    {"name": "Chocolate Brownie", "amount": 149},
                    {"name": "Netflix Plan", "amount": 649},
                ],
            },
        )
        assert res.status_code == 200
        by_name = {i["name"]: i for i in res.json()["items"]}
        assert by_name["Milk"]["bucket"] == "Essential"
        assert by_name["Milk"]["review_status"] == "none"
        assert by_name["Chocolate Brownie"]["bucket"] == "Impulsive"
        assert by_name["Chocolate Brownie"]["review_status"] == "pending_review"
        assert by_name["Netflix Plan"]["bucket"] == "Luxury"
        assert by_name["Netflix Plan"]["review_status"] == "pending_review"
    finally:
        app.dependency_overrides.clear()


def test_phase4_preferences_snooze_skip_transcribe_and_followup(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "p4.db"))
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        # 1. Preferences with valid & invalid timezone
        bad_tz = client.put("/preferences", json={"timezone": "Mars/Olympus", "review_time": "20:00"})
        assert bad_tz.status_code == 400
        good_tz = client.put("/preferences", json={"timezone": "Asia/Kolkata", "review_time": "20:30", "review_frequency": "daily"})
        assert good_tz.status_code == 200
        assert good_tz.json()["review_time"] == "20:30"

        # 2. Add impulsive item -> appears in pending review queue
        exp = client.post(
            "/expenses",
            json={"merchant": "Cafe", "date": "2026-12-12", "time": "23:15", "items": [{"name": "Brownie", "amount": 149}]},
        ).json()
        item_id = exp["items"][0]["id"]
        pending = client.get("/reviews/pending").json()
        assert pending["pending_count"] == 1

        # 3. Skip keeps it pending; Snooze hides it until snooze_until
        skip = client.post(f"/reviews/{item_id}/action", json={"action": "skip"})
        assert skip.status_code == 200
        assert client.get("/reviews/pending").json()["pending_count"] == 1

        snooze = client.post(f"/reviews/{item_id}/action", json={"action": "snooze", "snooze_hours": 24})
        assert snooze.status_code == 200
        assert client.get("/reviews/pending").json()["pending_count"] == 0

        # 4. Vague answer triggers follow-up; manual bucket_override wins
        with patch("main.translate_text", new=AsyncMock(return_value={"translated_text": "ok"})), \
             patch("main.evaluate_prism", new=AsyncMock(side_effect=Exception("offline"))):
            vague = client.post(
                "/answers",
                json={"bill_id": exp["id"], "item_id": item_id, "worth_it": "No", "text": "ok", "bucket_override": "Essential"},
            ).json()
            assert vague["needs_followup"] is True
            assert vague["followup_question"]
            assert vague["bucket"] == "Essential"
            assert "Essential" in vague["explanation"]

        # 5. Voice transcription route
        with patch("main.transcribe_audio", new=AsyncMock(return_value={"transcript": "bahut tired tha", "language_code": "hi-IN"})):
            stt = client.post(
                "/api/sarvam/transcribe",
                files={"file": ("voice.webm", b"RIFFfake", "audio/webm")},
                data={"language_code": "unknown"},
            )
            assert stt.status_code == 200
            assert stt.json()["transcript"] == "bahut tired tha"
    finally:
        app.dependency_overrides.clear()


def test_phase5_merge_unmerge_unit_price_diff_and_patterns(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "p5.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user

    try:
        # 1. Create two bills and merge child into parent -> summary never double-counts
        b1 = client.post(
            "/expenses",
            json={"merchant": "BigBasket", "date": "2026-12-01", "items": [{"name": "Milk", "quantity": 2, "amount": 120}]},
        ).json()
        b2 = client.post(
            "/expenses",
            json={"merchant": "Corner Store", "date": "2026-12-02", "items": [{"name": "Milk", "quantity": 2, "amount": 140}]},
        ).json()

        before_sum = client.get("/summary").json()["total_spend"]
        assert before_sum == 260.0

        merged = client.post("/bills/merge", json={"target_bill_id": b1["id"], "child_bill_ids": [b2["id"]]}).json()
        assert merged["combined_total"] == 260.0
        assert client.get("/summary").json()["total_spend"] == 260.0

        # Unmerge cleanly reverses it
        unmerged = client.post(f"/bills/{b2['id']}/unmerge")
        assert unmerged.status_code == 200
        assert client.get("/summary").json()["total_spend"] == 260.0

        # 2. Unit price & category diff comparison
        b3 = client.post(
            "/expenses",
            json={
                "merchant": "BigBasket Jan",
                "date": "2027-01-01",
                "items": [{"name": "Milk", "quantity": 2, "amount": 160}],
                "compare_with_bill_id": b1["id"],
            },
        ).json()
        cmp = b3["comparison"]
        assert cmp["extra_amount"] == 40.0
        assert cmp["extra_items"][0]["cause"] == "unit_price_increase"
        assert cmp["extra_items"][0]["unit_price_diff"] == 20.0
        assert "grocery" in cmp["by_category"]

        # 3. Learned patterns: answer once -> pattern recorded -> suggested on next bill -> editable & resettable
        client.post(
            "/answers",
            json={"bill_id": b1["id"], "item_id": b1["items"][0]["id"], "worth_it": "Yes", "text": "daily staple"},
        )
        patterns = client.get("/patterns").json()["patterns"]
        assert len(patterns) == 1
        pid = patterns[0]["id"]

        b4 = client.post(
            "/expenses",
            json={"merchant": "Milk Repeat", "date": "2027-01-05", "items": [{"name": "Milk", "amount": 70}]},
        ).json()
        assert len(b4["pattern_suggestions"]) == 1

        assert client.patch(f"/patterns/{pid}", json={"bucket": "Essential", "reason_tag": "Staple"}).status_code == 200
        assert client.delete("/patterns").json()["deleted"] == 1
        assert client.get("/patterns").json()["patterns"] == []

        # 4. Monthly stats endpoint returns daily graph & category breakdown
        ms = client.get("/stats/monthly?month=2026-12").json()
        assert ms["bill_count"] == 2
        assert ms["total_spend"] == 260.0
        assert len(ms["daily"]) == 2
        assert ms["by_category"][0]["category"] == "grocery"
    finally:
        app.dependency_overrides.clear()


def test_demo_seed_populates_stats_and_reviews(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "seed.db"))
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        r = client.post("/demo/seed")
        assert r.status_code == 200
        assert len(r.json()["seeded_bills"]) == 3
        assert client.get("/reviews/pending").json()["pending_count"] == 3
        assert client.get("/stats/monthly").json()["bill_count"] == 3
        pat_data = client.get("/patterns").json()
        assert len(pat_data["patterns"]) == 1
        assert len(pat_data["by_hour"]) == 3
        assert pat_data["insights"]["weekly_impulsive_total"] > 0
        assert "Impulsive/Luxury" not in pat_data["insights"]["weekly_fact"]
        assert "₹" in pat_data["insights"]["weekly_fact"]
        assert len(pat_data["insights"]["advice"]) >= 1
    finally:
        app.dependency_overrides.clear()


def test_income_natural_text_and_summary_separation(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "income.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        inc_resp = client.post(
            "/expenses",
            json={"text": "today god 20000 salary"},
        )
        assert inc_resp.status_code == 200
        inc = inc_resp.json()
        assert inc["entry_type"] == "income"
        assert inc["computed_total"] == 20000.0
        assert inc["items"][0]["bucket"] == "Income"
        assert inc["items"][0]["category"] == "income"
        assert inc["items"][0]["review_status"] == "none"

        exp_resp = client.post(
            "/expenses",
            json={"text": "Cold Coffee 150"},
        )
        assert exp_resp.status_code == 200
        exp = exp_resp.json()
        assert exp["entry_type"] == "expense"
        assert exp["computed_total"] == 150.0

        summary = client.get("/summary").json()
        assert summary["total_income"] == 20000.0
        assert summary["total_spend"] == 150.0
        assert summary["bill_count"] == 1

        monthly = client.get("/stats/monthly").json()
        assert monthly["total_income"] == 20000.0
        assert monthly["total_spend"] == 150.0
        assert monthly["bill_count"] == 1
    finally:
        app.dependency_overrides.clear()


def test_account_profile_name_age_and_spending_nickname(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "profile.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        # Auto nickname before any bills
        p0 = client.get("/preferences").json()
        assert p0["spending_nickname"] == "Fresh Starter"

        # Add a late-night food delivery -> auto-nickname becomes Midnight Craver
        client.post(
            "/expenses",
            json={
                "merchant": "Swiggy",
                "time": "23:30",
                "items": [{"name": "Biryani", "amount": 350}],
            },
        )
        p1 = client.get("/preferences").json()
        assert p1["auto_nickname"] == "Midnight Craver"
        assert p1["spending_nickname"] == "Midnight Craver"

        # Save name, age, and custom nickname
        upd = client.put(
            "/preferences",
            json={
                "timezone": "Asia/Kolkata",
                "review_time": "21:00",
                "review_frequency": "daily",
                "display_name": "Siddhant",
                "age": 24,
                "spending_nickname": "Late Night Foodie",
            },
        )
        assert upd.status_code == 200
        body = upd.json()
        assert body["display_name"] == "Siddhant"
        assert body["age"] == 24
        assert body["spending_nickname"] == "Late Night Foodie"
    finally:
        app.dependency_overrides.clear()


def test_bulk_delete_and_unmerge_bills(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "bulkdel.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        b1 = client.post("/expenses", json={"merchant": "Store A", "items": [{"name": "Milk", "amount": 100}]}).json()
        b2 = client.post("/expenses", json={"merchant": "Store B", "items": [{"name": "Bread", "amount": 50}]}).json()
        b3 = client.post("/expenses", json={"merchant": "Store C", "items": [{"name": "Eggs", "amount": 80}]}).json()

        # Merge b2 and b3 into b1, then delete b1 -> b2 and b3 should be unmerged cleanly, not orphaned
        m = client.post("/bills/merge", json={"target_bill_id": b1["id"], "child_bill_ids": [b2["id"], b3["id"]]})
        assert m.status_code == 200

        del_resp = client.post("/bills/delete", json={"bill_ids": [b1["id"]]})
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] == 1

        remaining = client.get("/bills").json()["bills"]
        assert len(remaining) == 2
        assert all(r["merged_into_bill_id"] is None for r in remaining)

        # Bulk delete remaining
        del_all = client.post("/bills/delete", json={"bill_ids": [b2["id"], b3["id"]]})
        assert del_all.status_code == 200
        assert del_all.json()["deleted"] == 2
        assert client.get("/bills").json()["bills"] == []

        # Natural-text expense with merchant ("from bakery") & typo ("ruppees ... baught")
        nat = client.post("/expenses", json={"text": "500 ruppees brownie baught from bakery"})
        assert nat.status_code == 200
        nat_data = nat.json()
        assert nat_data["entry_type"] == "expense"
        assert nat_data["merchant"] == "Bakery"
        assert nat_data["computed_total"] == 500.0
        assert nat_data["items"][0]["name"] == "Brownie"
    finally:
        app.dependency_overrides.clear()


def test_ask_recap_multi_should_i_buy_budgets_alerts_and_statement(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "ai_features.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        ym = "2026-12"
        # Seed chai, dessert, and repeat Netflix + Milk price rise
        client.post("/expenses", json={"merchant": "Chai Tapri", "date": f"{ym}-02", "items": [{"name": "Chai", "amount": 20}]})
        client.post("/expenses", json={"merchant": "Chai Point", "date": f"{ym}-05", "items": [{"name": "Masala Chai", "amount": 40}]})
        client.post("/expenses", json={"merchant": "Bakery", "date": f"{ym}-06", "items": [{"name": "Brownie", "amount": 400, "category": "dessert"}]})
        client.post("/expenses", json={"merchant": "Netflix", "date": f"{ym}-01", "items": [{"name": "Netflix Plan", "amount": 649}]})
        client.post("/expenses", json={"merchant": "Netflix", "date": f"{ym}-15", "items": [{"name": "Netflix Plan", "amount": 649}]})
        client.post("/expenses", json={"merchant": "Dairy", "date": f"{ym}-03", "items": [{"name": "Fresh Milk", "quantity": 1, "amount": 60}]})
        client.post("/expenses", json={"merchant": "Dairy", "date": f"{ym}-10", "items": [{"name": "Fresh Milk", "quantity": 1, "amount": 75}]})

        # 1. Ask BachatNiti (DB does exact math)
        ask_res = client.post("/api/ask", json={"question": "Is mahine chai pe kitna gaya?"})
        assert ask_res.status_code == 200
        ask_data = ask_res.json()
        assert ask_data["language_code"] == "hi-IN"
        assert ask_data["stats"]["total_amount"] == 60.0
        assert ask_data["stats"]["match_count"] == 2

        # 2. Spoken recap text
        recap_res = client.get("/api/recap")
        assert recap_res.status_code == 200
        assert "BachatNiti recap" in recap_res.json()["recap_text"]

        # 3. Several expenses in one sentence
        multi_res = client.post("/api/expenses/parse-multi", json={"text": "Chai 20, auto 60, lunch 150"})
        assert multi_res.status_code == 200
        multi_items = multi_res.json()["items"]
        assert len(multi_items) == 3
        assert [i["amount"] for i in multi_items] == [20.0, 60.0, 150.0]

        # 4. Budget coach (dessert 400/500 = 80% used)
        assert client.put("/api/budgets", json={"category": "dessert", "monthly_limit": 500}).status_code == 200
        bud_res = client.get(f"/api/budgets?month={ym}")
        assert bud_res.status_code == 200
        bud_data = bud_res.json()
        assert bud_data["budgets"][0]["pct_used"] == 80.0
        assert any("80.0% used" in n for n in bud_data["nudges"])

        # 5. Should I buy this? (exceeds remaining ₹100 dessert budget -> Skip)
        buy_res = client.post("/api/should-i-buy", json={"item": "Chocolate Cake", "price": 250, "category": "dessert"})
        assert buy_res.status_code == 200
        assert buy_res.json()["verdict"] == "Skip"

        # 6. Subscription & price-rise alerts
        alerts_res = client.get("/api/alerts/subscriptions")
        assert alerts_res.status_code == 200
        alerts_data = alerts_res.json()
        assert any(s["merchant"] == "Netflix" for s in alerts_data["subscriptions"])
        assert any(p["item"] == "Fresh Milk" and p["pct_increase"] == 25.0 for p in alerts_data["price_rises"])

        # 7. Statement import with duplicate skipping
        async def _fake_extract(**_kwargs):
            return {
                "transactions": [
                    {"date": f"{ym}-01", "merchant": "Netflix", "description": "Netflix Plan", "amount": 649, "type": "debit"},
                    {"date": f"{ym}-18", "merchant": "Metro Rail", "description": "Metro Card Recharge", "amount": 200, "type": "debit"},
                ]
            }

        monkeypatch.setattr("main.extract_document", _fake_extract)
        stmt_res = client.post(
            "/api/statements/import",
            files={"file": ("statement.pdf", b"%PDF-1.4 fake", "application/pdf")},
        )
        assert stmt_res.status_code == 200
        stmt_data = stmt_res.json()
        assert stmt_data["skipped_duplicates"] == 1
        assert stmt_data["imported"] == 1

        # 8. Preferred language saved in preferences
        pref_res = client.put(
            "/preferences",
            json={"timezone": "Asia/Kolkata", "review_time": "21:00", "review_frequency": "daily", "preferred_language": "ta-IN"},
        )
        assert pref_res.status_code == 200
        assert pref_res.json()["preferred_language"] == "ta-IN"

        # 9. Unified /api/smart-input routing (entry vs query vs should_i_buy vs multi_entry)
        s_query = client.post("/api/smart-input", json={"text": "Is mahine chai pe kitna gaya?"})
        assert s_query.status_code == 200
        assert s_query.json()["intent"] == "query"
        assert s_query.json()["stats"]["total_amount"] == 60.0

        s_buy = client.post("/api/smart-input", json={"text": "Should I buy chocolate cake for 250?"})
        assert s_buy.status_code == 200
        assert s_buy.json()["intent"] == "should_i_buy"

        s_multi = client.post("/api/smart-input", json={"text": "Chai 20, auto 60, lunch 150"})
        assert s_multi.status_code == 200
        assert s_multi.json()["intent"] == "multi_entry"
        assert len(s_multi.json()["items"]) == 3

        s_entry = client.post("/api/smart-input", json={"text": "120 samosa from canteen"})
        assert s_entry.status_code == 200
        assert s_entry.json()["intent"] == "entry"
        assert s_entry.json()["bill"]["computed_total"] == 120.0
    finally:
        app.dependency_overrides.clear()


def test_followup_keyterms_udhaar_goals_upcoming_and_pdf_report(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMPULSELEDGER_DB_PATH", str(tmp_path / "next_gains.db"))
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    init_db()
    app.dependency_overrides[get_current_user] = _mock_user
    try:
        from datetime import datetime, timedelta, timezone

        today = datetime.now(timezone.utc).date()
        ym_curr = today.strftime("%Y-%m")
        ym_prev = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")

        # Seed chai in current & previous month, plus a subscription due in ~3 days
        client.post("/expenses", json={"merchant": "Chai Tapri", "date": f"{ym_curr}-05", "items": [{"name": "Chai", "amount": 40}]})
        client.post("/expenses", json={"merchant": "Chai Tapri", "date": f"{ym_prev}-05", "items": [{"name": "Chai", "amount": 90}]})
        d_prev_sub = (today - timedelta(days=54)).isoformat()
        d_last_sub = (today - timedelta(days=27)).isoformat()
        client.post("/expenses", json={"merchant": "Spotify", "date": d_prev_sub, "items": [{"name": "Spotify Duo", "amount": 149}]})
        client.post("/expenses", json={"merchant": "Spotify", "date": d_last_sub, "items": [{"name": "Spotify Duo", "amount": 149}]})

        # 1. Follow-up question preserves item_query and shifts month back
        q1 = client.post("/api/smart-input", json={"text": "Is mahine chai pe kitna gaya?"}).json()
        assert q1["stats"]["total_amount"] == 40.0
        q2 = client.post(
            "/api/smart-input",
            json={"text": "aur pichhle mahine?", "previous_filter": q1["filter"]},
        ).json()
        assert q2["intent"] == "query"
        assert q2["filter"]["item_query"] == "chai"
        assert q2["stats"]["total_amount"] == 90.0

        # 2. Keyterms include user's merchants and items
        kt = client.get("/api/sarvam/keyterms").json()["keyterms"]
        assert "Chai Tapri" in kt
        assert "Spotify" in kt

        # 3. Udhaar & Split tracking + reminder + settle
        u1 = client.post("/api/smart-input", json={"text": "Rahul ko 500 diye"}).json()
        assert u1["intent"] == "udhaar"
        assert u1["udhaar"]["person_name"] == "Rahul"
        assert u1["udhaar"]["amount"] == 500.0

        u2 = client.post("/api/smart-input", json={"text": "dinner 1200, split with 3"}).json()
        assert u2["intent"] == "udhaar"
        assert u2["udhaar"]["amount"] == 800.0

        uid1 = u1["udhaar"]["id"]
        rem = client.post(f"/api/udhaar/{uid1}/reminder").json()
        assert "Rahul" in rem["reminder"]
        assert client.post(f"/api/udhaar/{uid1}/settle").status_code == 200
        assert len(client.get("/api/udhaar").json()["entries"]) == 2

        # 4. Savings goal + Should I buy setback
        g_res = client.post("/api/smart-input", json={"text": "Save ₹15,000 for a phone by April"}).json()
        assert g_res["intent"] == "goal"
        gid = g_res["goal"]["id"]
        assert client.post(f"/api/goals/{gid}/contribute", json={"amount": 3000}).json()["pct_saved"] == 20.0

        buy_goal = client.post("/api/should-i-buy", json={"item": "Smartwatch", "price": 3000}).json()
        assert "Phone" in buy_goal["message"]
        assert "20.0%" in buy_goal["message"]

        # 5. Upcoming bill reminder before next Spotify charge
        alerts = client.get("/api/alerts/subscriptions").json()
        assert any(u["merchant"] == "Spotify" for u in alerts["upcoming_bills"])

        # 6. Month-end PDF report
        pdf_resp = client.get(f"/api/reports/monthly.pdf?month={ym_curr}")
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers["content-type"] == "application/pdf"
        assert pdf_resp.content.startswith(b"%PDF-1.4")

        # 7. SSE streaming endpoint (/api/smart-input/stream)
        stream_resp = client.post("/api/smart-input/stream", json={"text": "Is mahine chai pe kitna gaya?"})
        assert stream_resp.status_code == 200
        assert "text/event-stream" in stream_resp.headers["content-type"]
        assert '"type": "done"' in stream_resp.text
    finally:
        app.dependency_overrides.clear()
