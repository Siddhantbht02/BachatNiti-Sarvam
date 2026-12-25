"""Math checks, Sarvam Prism triage, reason tagging, and rule matching."""

from __future__ import annotations

from typing import Any

from sarvam.client import SarvamAPIError
from sarvam.prism import evaluate_prism
from sarvam.translate import translate_text

ITEM_CATEGORIES = [
    "grocery",
    "meal",
    "dessert",
    "beverage",
    "snack",
    "add_on",
    "shopping",
    "transport",
    "subscription",
    "other",
]
ITEM_BUCKETS = ["Essential", "Luxury", "Impulsive"]

BUCKET_RULES: dict[str, str] = {
    "Essential": "Everyday needs: groceries, daily transport/travel, and regular meals.",
    "Luxury": "Planned upgrades & non-essential wants: shopping, subscriptions, or high-value meals (> ₹500).",
    "Impulsive": "Unplanned add-ons, desserts, snacks, or late-night (10 pm–5 am) treats.",
}

SUPPORTED_LANGUAGE_LIMITS: dict[str, Any] = {
    "well_supported": [
        "English (en-IN)",
        "Hindi & Hinglish / Romanized code-mixed (hi-IN, mayura:v1)",
        "Major Indian languages: Bengali, Gujarati, Kannada, Malayalam, Marathi, Odia, Punjabi, Tamil, Telugu (10 core for Prism/Mayura; 22 scheduled languages for sarvam-translate:v1)",
    ],
    "limitations": [
        "mayura:v1 caps single translation requests at 1,000 characters; sarvam-translate:v1 caps at 2,000 characters.",
        "Non-scheduled regional dialects, heavy slang outside Hindi/English code-mixing, and noisy voice clips may degrade STT/translation accuracy.",
        "For languages outside Prism's 10 core Indian languages, replies are translated to English first before classification.",
    ],
}

REASON_TAGS = ["Craving", "Convenience", "Peer pressure", "Sale bait", "Fatigue", "Other"]

REASON_RULE_TEMPLATES: dict[str, dict[str, str]] = {
    "Craving": {
        "condition": "Wait 10 minutes before adding this kind of item",
        "time_window": "",
    },
    "Convenience": {
        "condition": "Check for a cheaper option first",
        "time_window": "",
    },
    "Peer pressure": {
        "condition": "Set your limit before ordering with others",
        "time_window": "",
    },
    "Sale bait": {
        "condition": "Buy only if it was on your list",
        "time_window": "",
    },
    "Fatigue": {
        "condition": "No add-ons of this kind after 10 pm",
        "time_window": "22:00-05:00",
    },
    "Other": {
        "condition": "Avoid this impulse purchase next time",
        "time_window": "",
    },
}

_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "grocery": ("milk", "bread", "eggs", "atta", "rice", "dal", "oil", "sugar", "salt", "vegetable", "fruit", "onion", "tomato", "potato", "butter", "curd", "paneer", "grocery", "blinkit", "zepto", "instamart", "bigbasket"),
    "dessert": ("brownie", "cake", "ice cream", "gulab", "jamun", "halwa", "pastry", "cookie", "donut", "dessert", "sweet", "waffle"),
    "beverage": ("cola", "coke", "pepsi", "chai", "coffee", "tea", "shake", "juice", "soda", "chaas", "lassi", "mojito", "water"),
    "snack": ("fries", "nuggets", "chips", "samosa", "momos", "garlic bread", "wings", "nachos", "popcorn", "pakora"),
    "add_on": ("dip", "cheese", "extra", "topping", "raita", "papad", "sauce", "mayo", "add-on"),
    "shopping": ("shirt", "shoes", "jeans", "amazon", "flipkart", "myntra", "headphones", "charger", "bag", "watch"),
    "transport": ("uber", "ola", "rapido", "auto", "metro", "cab", "petrol", "fuel", "flight", "train"),
    "subscription": ("netflix", "spotify", "prime", "youtube", "hotstar", "subscription", "plan", "recharge"),
    "meal": ("biryani", "bowl", "thali", "curry", "pizza", "burger", "pasta", "roti", "naan", "chicken"),
}


def compute_bill_totals(
    items: list[dict[str, Any]],
    fees: float = 0.0,
    taxes: float = 0.0,
    discount: float = 0.0,
    printed_total: float = 0.0,
) -> dict[str, float]:
    """Compute bill total in plain Python and return difference from printed total."""
    items_sum = sum(float(i.get("amount", 0) or 0) for i in items)
    computed = round(items_sum + float(fees or 0) + float(taxes or 0) - float(discount or 0), 2)
    printed = round(float(printed_total or 0), 2)
    diff = round(computed - printed, 2)
    return {"computed_total": computed, "difference": diff}


def _parse_minutes(hhmm: str) -> int | None:
    parts = (hhmm or "").strip().split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h * 60 + m


def is_time_in_window(bill_time: str, time_window: str) -> bool:
    """Check whether bill_time (HH:MM) falls inside time_window (e.g. '22:00-05:00')."""
    if not time_window or "-" not in time_window:
        return True
    bill_mins = _parse_minutes(bill_time)
    if bill_mins is None:
        return False
    start_str, end_str = time_window.split("-", 1)
    start_mins = _parse_minutes(start_str)
    end_mins = _parse_minutes(end_str)
    if start_mins is None or end_mins is None:
        return True
    if start_mins <= end_mins:
        return start_mins <= bill_mins <= end_mins
    return bill_mins >= start_mins or bill_mins <= end_mins


def evaluate_rules_for_bill(
    bill_type: str,
    bill_time: str,
    items: list[dict[str, Any]],
    rules: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Evaluate active rules against a bill: kept, broken, or not_applicable."""
    item_categories = {str(i.get("category", "other")).lower() for i in items}
    results: list[dict[str, Any]] = []

    for rule in rules:
        if rule.get("status", "active") != "active":
            continue
        rule_bill_type = str(rule.get("bill_type") or "food_delivery").lower()
        time_window = str(rule.get("time_window") or "")
        applies = (rule_bill_type == str(bill_type or "food_delivery").lower()) and is_time_in_window(
            bill_time, time_window
        )
        if not applies:
            results.append({"rule_id": rule["id"], "result": "not_applicable", "estimate": 0.0})
            continue

        target_cat = str(rule.get("category") or "other").lower()
        if target_cat in item_categories:
            results.append({"rule_id": rule["id"], "result": "broken", "estimate": 0.0})
        else:
            results.append(
                {
                    "rule_id": rule["id"],
                    "result": "kept",
                    "estimate": round(float(rule.get("amount") or 0.0), 2),
                }
            )
    return results


def _guess_category(name: str) -> str:
    lower = name.lower()
    for cat, words in _CATEGORY_KEYWORDS.items():
        if any(w in lower for w in words):
            return cat
    return "other"


def guess_bucket(category: str, amount: float, bill_time: str) -> str:
    """Deterministic bucket classification rule for Essential, Luxury, or Impulsive."""
    cat = (category or "other").lower()
    bill_mins = _parse_minutes(bill_time)
    late_night = bill_mins is not None and (bill_mins >= 22 * 60 or bill_mins < 5 * 60)

    if cat in {"dessert", "snack", "add_on"} or (late_night and cat in {"beverage", "other"}):
        return "Impulsive"
    if cat in {"shopping", "subscription"} or (cat in {"meal", "beverage"} and float(amount or 0) > 500):
        return "Luxury"
    if cat in {"grocery", "transport", "meal", "beverage"}:
        return "Essential"
    return "Impulsive" if float(amount or 0) <= 250 else "Luxury"


def rule_based_item_picker(items: list[dict[str, Any]], bill_time: str) -> list[dict[str, Any]]:
    """Fallback item scorer when Sarvam Prism is unavailable."""
    bill_mins = _parse_minutes(bill_time)
    late_night = bill_mins is not None and (bill_mins >= 22 * 60 or bill_mins < 5 * 60)
    scored: list[dict[str, Any]] = []
    for item in items:
        name = str(item.get("name", "Item"))
        amt = float(item.get("amount", 0) or 0)
        cat = str(item.get("category") or _guess_category(name))
        bucket = str(item.get("bucket") or guess_bucket(cat, amt, bill_time))
        review_status = "pending_review" if bucket in {"Luxury", "Impulsive"} else "none"
        score = 0.25
        if cat in {"dessert", "snack", "beverage", "add_on"}:
            score += 0.45
        if late_night and cat in {"dessert", "snack", "beverage"}:
            score += 0.15
        if amt <= 200:
            score += 0.05
        scored.append(
            {
                **item,
                "category": cat,
                "bucket": bucket,
                "review_status": review_status,
                "priority": round(min(score, 0.99), 4),
                "flagged": False,
            }
        )
    return _flag_top_three(scored)


def _flag_top_three(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ranked = sorted(range(len(items)), key=lambda idx: float(items[idx].get("priority", 0)), reverse=True)
    flagged_indices = [idx for idx in ranked if float(items[idx].get("priority", 0)) >= 0.45][:3]
    if not flagged_indices and ranked:
        flagged_indices = ranked[:1]
    flagged_set = set(flagged_indices)
    return [{**item, "flagged": idx in flagged_set} for idx, item in enumerate(items)]


async def pick_items_to_ask(
    items: list[dict[str, Any]],
    bill_time: str,
    past_verdicts: list[str],
) -> tuple[list[dict[str, Any]], str]:
    """Use Sarvam Prism to rank up to 3 items to ask about and assign categories."""
    if not items:
        return [], "fallback"

    questions: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(items):
        name = item.get("name", "Item")
        amount = item.get("amount", 0)
        questions[f"ask_{idx}"] = {
            "type": "noul",
            "instructions": f"Is '{name}' (₹{amount}) an optional add-on or impulse item worth asking the user about?",
        }
        questions[f"cat_{idx}"] = {
            "type": "choice",
            "instructions": f"Which category best fits '{name}'?",
            "options": ITEM_CATEGORIES,
        }
        questions[f"bucket_{idx}"] = {
            "type": "choice",
            "instructions": f"Classify '{name}' (₹{amount}) as Essential, Luxury, or Impulsive.",
            "options": ITEM_BUCKETS,
        }

    state = {
        "time": bill_time or "unknown",
        "items": [f"{i.get('name', 'Item')} {i.get('amount', 0)}" for i in items],
        "past": past_verdicts,
    }

    try:
        resp = await evaluate_prism(state=state, questions=questions)
        answers = resp.get("answers", {})
        enriched: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            ask_ans = answers.get(f"ask_{idx}", {})
            cat_ans = answers.get(f"cat_{idx}", {})
            bucket_ans = answers.get(f"bucket_{idx}", {})
            priority = float(ask_ans.get("noul", 0.0) or 0.0)
            amt = float(item.get("amount", 0) or 0)
            cat = _pick_top_choice(cat_ans) or _guess_category(str(item.get("name", "")))
            bucket = _pick_top_choice(bucket_ans) or guess_bucket(cat, amt, bill_time)
            review_status = "pending_review" if bucket in {"Luxury", "Impulsive"} else "none"
            enriched.append(
                {
                    **item,
                    "category": cat,
                    "bucket": bucket,
                    "review_status": review_status,
                    "priority": round(priority, 4),
                    "flagged": False,
                }
            )
        return _flag_top_three(enriched), "prism"
    except (SarvamAPIError, Exception):
        return rule_based_item_picker(items, bill_time), "fallback"


def _pick_top_choice(choice_answer: dict[str, Any]) -> str | None:
    if not isinstance(choice_answer, dict):
        return None
    if isinstance(choice_answer.get("choice"), str):
        return choice_answer["choice"]
    probs = choice_answer.get("probabilities") or choice_answer.get("choices") or choice_answer.get("scores")
    if isinstance(probs, dict) and probs:
        return max(probs.items(), key=lambda kv: float(kv[1]))[0]
    return None


def _keyword_reason_fallback(text: str) -> str:
    lower = (text or "").lower()
    if any(w in lower for w in ("tired", "late", "exhausted", "sleepy", "thak", "fatigue", "stress")):
        return "Fatigue"
    if any(w in lower for w in ("crav", "sweet", "taste", "mann", "dil", "chocolate", "hungry")):
        return "Craving"
    if any(w in lower for w in ("fast", "easy", "quick", "lazy", "convenien", "close", "near")):
        return "Convenience"
    if any(w in lower for w in ("friend", "group", "party", "everyone", "ordered together", "peer")):
        return "Peer pressure"
    if any(w in lower for w in ("offer", "discount", "deal", "free delivery", "combo", "sale", "bogo")):
        return "Sale bait"
    return "Other"


async def classify_reason_and_propose_rule(
    worth_it: str,
    user_text: str,
    item: dict[str, Any],
    bill_type: str,
    bill_time: str,
) -> dict[str, Any]:
    """Translate Hinglish/Hindi answer if present, tag reason with Prism, and propose a rule."""
    transcript = (user_text or "").strip()
    english_text = transcript
    translate_source = "none"

    if transcript:
        try:
            tr = await translate_text(
                text=transcript,
                source_language_code="auto",
                target_language_code="en-IN",
                model="mayura:v1",
                mode="code-mixed",
                enable_preprocessing=True,
            )
            english_text = tr.get("translated_text") or transcript
            translate_source = "sarvam_translate"
        except (SarvamAPIError, Exception):
            english_text = transcript
            translate_source = "fallback"

    if worth_it == "Yes":
        return {
            "transcript": transcript,
            "english_text": english_text,
            "translate_source": translate_source,
            "reason_tag": "",
            "bucket": "Essential",
            "explanation": f"Marked Essential: you confirmed '{item.get('name')}' was worth it.",
            "needs_followup": False,
            "followup_question": "",
            "tag_source": "none",
            "proposed_rule": None,
        }

    reason_tag = _keyword_reason_fallback(english_text)
    bucket = str(item.get("bucket") or guess_bucket(str(item.get("category") or "other"), float(item.get("amount") or 0), bill_time))
    tag_source = "fallback"

    if english_text:
        try:
            resp = await evaluate_prism(
                state={
                    "item": f"{item.get('name')} (₹{item.get('amount')})",
                    "time": bill_time or "unknown",
                    "user_reason": english_text,
                },
                questions={
                    "reason": {
                        "type": "choice",
                        "instructions": "Which spending reason best fits the user's answer?",
                        "options": REASON_TAGS,
                    },
                    "bucket": {
                        "type": "choice",
                        "instructions": "Based on the user's reason, is this Essential, Luxury, or Impulsive?",
                        "options": ITEM_BUCKETS,
                    },
                },
            )
            answers = resp.get("answers", {})
            picked = _pick_top_choice(answers.get("reason", {}))
            if picked in REASON_TAGS:
                reason_tag = picked
                tag_source = "prism"
            picked_bucket = _pick_top_choice(answers.get("bucket", {}))
            if picked_bucket in ITEM_BUCKETS:
                bucket = picked_bucket
        except (SarvamAPIError, Exception):
            pass

    needs_followup = (not english_text or len(english_text) < 4) or (reason_tag == "Other" and len(english_text) < 15)
    followup_question = (
        f"Could you share a bit more about why you bought '{item.get('name')}' so we can classify it accurately?"
        if needs_followup
        else ""
    )
    explanation = f"Classified as {bucket} ({reason_tag}): {english_text or 'based on item category and timing.'}"

    template = REASON_RULE_TEMPLATES.get(reason_tag, REASON_RULE_TEMPLATES["Other"])
    return {
        "transcript": transcript,
        "english_text": english_text,
        "translate_source": translate_source,
        "reason_tag": reason_tag,
        "bucket": bucket,
        "explanation": explanation,
        "needs_followup": needs_followup,
        "followup_question": followup_question,
        "tag_source": tag_source,
        "proposed_rule": {
            "bill_type": bill_type or "food_delivery",
            "category": item.get("category") or "other",
            "reason": reason_tag,
            "condition": template["condition"],
            "time_window": template["time_window"],
            "amount": round(float(item.get("amount") or 0.0), 2),
        },
    }


def _unwrap_value(val: Any) -> tuple[Any, float | None, Any]:
    """Unwrap Sarvam Extract {value, confidence, box/bounding_box} objects if present."""
    if isinstance(val, dict) and "value" in val:
        return val.get("value"), val.get("confidence"), val.get("box") or val.get("bounding_box")
    return val, None, None


def _extract_annotation(ann: Any) -> tuple[float | None, dict[str, Any] | None]:
    """Extract confidence and normalized bounding box from a Sarvam annotation node."""
    if not isinstance(ann, dict):
        return None, None
    conf = ann.get("confidence")
    sources = ann.get("sources")
    box = None
    if isinstance(sources, list) and sources and isinstance(sources[0], dict):
        bbox = sources[0].get("bbox_norm") or sources[0].get("bbox")
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            x1, y1, x2, y2 = [round(float(v), 4) for v in bbox]
            box = {"x": x1, "y": y1, "w": round(x2 - x1, 4), "h": round(y2 - y1, 4), "page": sources[0].get("page_num", 1)}
    return (float(conf) if conf is not None else None), box


def normalize_extract_response(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize Sarvam Extract response into ImpulseLedger bill fields."""
    results = raw.get("results") if isinstance(raw.get("results"), dict) else raw
    data = (
        results.get("result")
        or results.get("extracted_data")
        or results.get("data")
        or results.get("fields")
        or results
    )
    if not isinstance(data, dict):
        data = {}

    annotations = results.get("annotations") if isinstance(results.get("annotations"), dict) else {}
    ann_items = annotations.get("items") if isinstance(annotations.get("items"), list) else []

    merchant, _, _ = _unwrap_value(data.get("merchant"))
    bill_type, _, _ = _unwrap_value(data.get("bill_type"))
    date, _, _ = _unwrap_value(data.get("date"))
    time_val, _, _ = _unwrap_value(data.get("time"))
    fees, _, _ = _unwrap_value(data.get("fees"))
    taxes, _, _ = _unwrap_value(data.get("taxes"))
    discount, _, _ = _unwrap_value(data.get("discount"))
    printed_total, _, _ = _unwrap_value(data.get("printed_total"))

    raw_items = data.get("items")
    if isinstance(raw_items, dict) and "value" in raw_items:
        raw_items = raw_items.get("value")
    if not isinstance(raw_items, list):
        raw_items = []

    items: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_items):
        if not isinstance(entry, dict):
            continue
        name, conf, box = _unwrap_value(entry.get("name"))
        qty, _, _ = _unwrap_value(entry.get("quantity"))
        unit_p, _, _ = _unwrap_value(entry.get("unit_price"))
        amt, amt_conf, amt_box = _unwrap_value(entry.get("amount"))

        if idx < len(ann_items) and isinstance(ann_items[idx], dict):
            ann_entry = ann_items[idx]
            n_conf, n_box = _extract_annotation(ann_entry.get("name"))
            a_conf, a_box = _extract_annotation(ann_entry.get("amount"))
            conf = n_conf if n_conf is not None else a_conf
            box = n_box or a_box

        q_val = float(qty or 1)
        a_val = float(amt or 0)
        u_val = float(unit_p) if unit_p is not None else (round(a_val / q_val, 2) if q_val else a_val)
        final_conf = conf if conf is not None else amt_conf
        items.append(
            {
                "name": str(name or "Item"),
                "quantity": q_val,
                "unit_price": u_val,
                "amount": a_val,
                "box": box or amt_box or entry.get("box") or entry.get("bounding_box"),
                "confidence": final_conf,
                "low_confidence": final_conf is not None and float(final_conf) < 0.75,
            }
        )

    return {
        "merchant": str(merchant or "Uploaded Bill"),
        "bill_type": str(bill_type or "food_delivery"),
        "date": str(date or ""),
        "time": str(time_val or ""),
        "fees": float(fees or 0),
        "taxes": float(taxes or 0),
        "discount": float(discount or 0),
        "printed_total": float(printed_total or 0),
        "items": items,
    }


def build_searchable_name(date: str, merchant: str, bill_type: str, total: float) -> str:
    """Build consistent searchable name: YYYY-MM-DD_MerchantName_Type_Total."""
    import re
    from datetime import datetime, timezone

    d_part = (date or "")[:10] or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    m_part = re.sub(r"[^A-Za-z0-9]+", "", (merchant or "Bill").title())[:24] or "Bill"
    t_part = re.sub(r"[^A-Za-z0-9]+", "", (bill_type or "Expense").title())[:16] or "Expense"
    amt_part = str(int(round(float(total or 0))))
    return f"{d_part}_{m_part}_{t_part}_{amt_part}"


def compare_month_with_baseline(
    baseline_items: list[dict[str, Any]],
    baseline_total: float,
    current_items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare items by total, category, item, quantity, and unit price, showing causes."""
    base_by_item: dict[str, dict[str, float]] = {}
    base_by_cat: dict[str, float] = {}
    for b in baseline_items:
        key = str(b.get("name", "")).strip().lower()
        cat = str(b.get("category", "other")).lower()
        qty = float(b.get("quantity", 1) or 1)
        amt = float(b.get("amount", 0) or 0)
        unit_p = float(b.get("unit_price") or (round(amt / qty, 2) if qty else amt))
        base_by_cat[cat] = round(base_by_cat.get(cat, 0.0) + amt, 2)
        if key:
            prev = base_by_item.get(key, {"amount": 0.0, "quantity": 0.0, "unit_price": unit_p})
            base_by_item[key] = {
                "amount": round(prev["amount"] + amt, 2),
                "quantity": round(prev["quantity"] + qty, 2),
                "unit_price": unit_p,
            }

    item_base_total = round(sum(float(b.get("amount", 0) or 0) for b in baseline_items), 2)
    effective_base_total = item_base_total if baseline_items else round(float(baseline_total or 0), 2)
    current_total = round(sum(float(i.get("amount", 0) or 0) for i in current_items), 2)
    extra_amount = round(max(0.0, current_total - effective_base_total), 2)

    curr_by_cat: dict[str, float] = {}
    extra_items: list[dict[str, Any]] = []
    seen_items: dict[str, dict[str, float]] = {}
    for item in current_items:
        name = str(item.get("name", "Item"))
        key = name.strip().lower()
        cat = str(item.get("category", "other")).lower()
        qty = float(item.get("quantity", 1) or 1)
        amt = round(float(item.get("amount", 0) or 0), 2)
        unit_p = float(item.get("unit_price") or (round(amt / qty, 2) if qty else amt))
        curr_by_cat[cat] = round(curr_by_cat.get(cat, 0.0) + amt, 2)

        prev_seen = seen_items.get(key, {"amount": 0.0, "quantity": 0.0})
        seen_items[key] = {"amount": round(prev_seen["amount"] + amt, 2), "quantity": round(prev_seen["quantity"] + qty, 2)}

        if key not in base_by_item:
            extra_items.append(
                {
                    **item,
                    "extra_reason_needed": True,
                    "diff_amount": amt,
                    "quantity_diff": qty,
                    "unit_price_diff": unit_p,
                    "cause": "new_item",
                    "status": "new_expense",
                }
            )
        elif seen_items[key]["amount"] > base_by_item[key]["amount"] + 1e-6:
            b_info = base_by_item[key]
            over = round(seen_items[key]["amount"] - b_info["amount"], 2)
            q_diff = round(seen_items[key]["quantity"] - b_info["quantity"], 2)
            u_diff = round(unit_p - b_info["unit_price"], 2)
            if u_diff > 0 and q_diff <= 0:
                cause = "unit_price_increase"
            elif q_diff > 0 and u_diff <= 0:
                cause = "quantity_increase"
            else:
                cause = "quantity_and_price_increase"
            extra_items.append(
                {
                    **item,
                    "extra_reason_needed": True,
                    "diff_amount": over,
                    "quantity_diff": q_diff,
                    "unit_price_diff": u_diff,
                    "cause": cause,
                    "status": "over_baseline",
                }
            )

    all_cats = sorted(set(base_by_cat) | set(curr_by_cat))
    by_category = {
        c: {
            "baseline": base_by_cat.get(c, 0.0),
            "current": curr_by_cat.get(c, 0.0),
            "diff": round(curr_by_cat.get(c, 0.0) - base_by_cat.get(c, 0.0), 2),
        }
        for c in all_cats
    }

    return {
        "baseline_total": effective_base_total,
        "current_total": current_total,
        "extra_amount": extra_amount,
        "needs_reason": len(extra_items) > 0 or extra_amount > 0,
        "by_category": by_category,
        "extra_items": extra_items,
    }
