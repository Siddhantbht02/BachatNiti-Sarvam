# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
Students and young professionals in India who order food online, pay via UPI, shop for monthly groceries, and speak English, Hindi, or Hinglish. They want to reflect on a bill in about a minute without tedious manual budgeting or shame.

## Product Purpose
**BachatNiti** turns past spending into an actionable feedback loop: **audit → rule → next bill → rule kept or broken**. Users upload a bill or enter an expense, the app auto-categorises items and flags up to three impulse candidates, asks "Worth it?" (`Yes`, `Partly`, `No`) with a Hinglish or English reason, proposes one rule, and checks future bills against that rule—or compares a new bill against any saved named bill (such as Monthly Grocery) to surface extra expenses and ask why.

## Positioning
Unlike passive expense trackers that only show monthly totals after the fact, BachatNiti closes the behavior loop on the very next bill: it uses Sarvam Extract for receipt fields and bounding boxes, Sarvam Prism for personalized priority-to-ask triage and reason tagging, and Sarvam Translate (`mayura:v1`) for Hinglish-to-English understanding, while keeping arithmetic and rule verification deterministic in Python.

## Operating Context
Mobile-first web app (phone and desktop browsers) backed by FastAPI, SQLite, and Supabase Authentication. Used right after ordering food or reviewing monthly grocery/delivery bills, including a 60-second demo replay mode with saved fixtures.

## Capabilities and Constraints
- **Authentication:** Supabase Auth (email/password via Publishable & Secret keys).
- **Bill & Expense Input:** Upload PDF/image bills (Sarvam Extract, uploaded file discarded after extraction), quick-add expenses (auto-categorised), or run saved demo replays.
- **Comparison:** Any bill can be saved with a custom name and selected during upload/entry to compare against a new bill and explain extra expenses.
- **Rules & Summary:** Plain-Python rule evaluation (`kept`, `broken`, `not_applicable`) with estimated money not spent and a one-click `Delete All Data` privacy control.
- **Non-judgmental UX:** Asks "Worth it?" (`Yes`, `Partly`, `No`) without shaming or scoring the user.

## Brand Commitments
- **Name:** BachatNiti
- **Tone:** Calm, practical, supportive, non-judgmental; supports English and Hinglish inputs naturally.

## Evidence on Hand
- Working FastAPI + SQLite + single-page web app (`main.py`, `static/index.html`, `checks.py`, `db.py`, `auth.py`, `sarvam/`).
- Saved 60-second demo fixtures (`fixtures/sample_bills.py`) and 8 passing unit tests (`tests/test_app.py`).

## Product Principles
- **Close the loop:** Every audit should lead to one concrete rule and a check on the next bill.
- **Zero tedious work:** Auto-categorise expenses and pre-fill bill fields so the user only confirms or corrects.
- **Traceable numbers, plain math:** Keep totals and rule checks deterministic; show confidence and bounding boxes when available.
- **Respect privacy and tone:** Discard uploaded receipt files after extraction, offer delete-all, and never shame the user.

## Accessibility & Inclusion
Mobile-first responsive layout usable on phones and desktop browsers, supporting English, Hindi, and Hinglish text inputs with quick-tap reason chips as fallback.
