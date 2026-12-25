# BachatNiti

**Audit → Rule → Next Bill → Rule Kept or Broken**

BachatNiti is a mobile-first bill-auditing and spending-reflection web application powered by **FastAPI**, **SQLite**, **Supabase Authentication**, and **Sarvam AI** (**Extract**, **Prism**, **Translate**, and **Saaras Speech-to-Text**). Instead of passive monthly expense charts, BachatNiti extracts line items from receipts, categorises them into buckets, asks about suspected impulse or luxury buys at your chosen daily review time, turns your reason into one concrete rule, and checks future bills against it.

---

## Current Status

- **Landing Page (`/` & `/landing`):** Complete 8-section Host Grotesk dark-theme landing page (`static/landing.html`).
- **Mobile-First Web App (`/app`):** Full end-to-end interface (`static/index.html`) with:
  - Top bar navigation (**Home**, **Reviews** with pending count, **Account**).
  - **Monthly Stats** on the main screen: **Daily Spend Calendar Heatmap** (Blue = low spend → Red = high spend; tap any date to view that day's bills and items) and **Categories Pie Chart**.
  - Fixed 3-button bottom action bar: **Record Voice** (live microphone waveform + Sarvam STT), centered **Click Image** (opens camera/picker directly), and **Type Expense** (slide-up bottom sheet).
  - **Account Page:** **Your Ledger Summary**, Active Rules, Recent Bills, Review Schedule (timezone + daily time), Learned Patterns, Reversible Bill Merge, **Load Sample Data** (`POST /demo/seed`), and a bottom **Danger Zone** with two-step reconfirmation for resetting patterns and deleting all data.
- **Test Suite:** 14 automated unit tests in `tests/test_app.py` (with mocked external HTTP calls to Supabase and Sarvam APIs).

---

## Features

### 1. Input, Extraction & Storage
- **Multiple Input Modes:** Camera photo / PDF receipt upload (`POST /bills`), typed quick entry (`POST /expenses`), voice transcription (`POST /api/sarvam/transcribe`), and one-click sample data (`POST /demo/seed`).
- **Sarvam Extract (`sarvam/extract.py`):** Extracts merchant, date, time, line items, quantity, unit price, line total, fees, taxes, discount, printed total, confidence scores, and bounding boxes.
- **Searchable Storage & Flags:** Saves uploaded originals under `uploads/<user_id>/` with consistent names (`YYYY-MM-DD_MerchantName_Type_Total.ext`), detects duplicate uploads via SHA-256 `file_hash`, and flags low-confidence items (`< 0.75`) and total mismatches.

### 2. Automatic Categorisation & Buckets
- **Item Types:** `grocery`, `meal`, `dessert`, `beverage`, `snack`, `add_on`, `shopping`, `transport`, `subscription`, `other`.
- **Spending Buckets:** Classifies each item into **Essential**, **Luxury**, or **Impulsive** via **Sarvam Prism** (with deterministic Python rules as fallback).
- **Pending Review:** Suspected `Luxury` and `Impulsive` items are marked `pending_review` without interrupting you at upload.

### 3. Scheduled Review & 10-Language Support
- **Scheduled Queue:** Configure your timezone (default `Asia/Kolkata`) and daily review time (`GET/PUT /preferences`). View pending items in **Reviews** (`GET /reviews/pending`) with **Snooze (24h)** and **Skip** (`POST /reviews/{item_id}/action`).
- **Voice & Text in 10 Languages:** Accepts typed or spoken replies in **English**, **Hindi & Hinglish** (Romanized & code-mixed), and major Indian languages (**Bengali, Gujarati, Kannada, Malayalam, Marathi, Odia, Punjabi, Tamil, Telugu**) via **Sarvam Saaras STT** (`saaras:v3`) and **Sarvam Translate** (`mayura:v1` for code-mixed Hinglish, `sarvam-translate:v1` available for formal text across 22 scheduled Indian languages).
- **Explanation, Follow-up & Override:** Returns a one-line explanation, asks a follow-up question when a reply is unclear, stores original + translated text + label, and always honours manual bucket/category overrides.
- **Known Language Limits:** `mayura:v1` caps single requests at 1,000 characters (`sarvam-translate:v1` at 2,000 characters); heavy background noise and rare non-scheduled regional dialects can reduce STT/translation accuracy.

### 4. Reversible Merge, Comparison & Learned Patterns
- **Reversible Bill Merging (`POST /bills/merge`, `POST /bills/{id}/unmerge`):** Group smaller bills into a parent/monthly bill without double-counting in `GET /summary`.
- **Bill & Month Comparison (`compare_with_bill_id`, `GET /stats/monthly`, `GET /compare`):** Save any bill with a name (e.g., `Monthly Grocery`) and compare subsequent bills by total, category, item, quantity, and unit price—surfacing the exact cause (`new_item`, `unit_price_increase`, `quantity_increase`).
- **Learned Patterns (`GET/PATCH/DELETE /patterns`):** Learns from your past verdicts to suggest categories, buckets, and reasons on repeat items, with full edit and reset controls.

---

## Project Structure

```text
BachatNiti/
├── main.py                  # FastAPI routes, auth wiring, and static page serving
├── db.py                    # SQLite (WAL mode) schema, migrations, and queries
├── checks.py                # Totals math, Sarvam Prism triage, buckets, rules & diffs
├── auth.py                  # Supabase Auth (Publishable & Secret key) verification
├── sarvam/
│   ├── client.py            # Shared Sarvam HTTP config & error handling
│   ├── extract.py           # Sarvam Document AI Extract connector
│   ├── prism.py             # Sarvam Prism (System-1 Decisions API) connector
│   ├── translate.py         # Sarvam Translate (mayura:v1 / sarvam-translate:v1)
│   └── dictate.py           # Sarvam Speech-to-Text (saaras:v3) connector
├── static/
│   ├── landing.html         # Public landing page (/ and /landing)
│   └── index.html           # Mobile-first web app (/app)
├── fixtures/sample_bills.py # Saved demo bill fixtures
├── tests/test_app.py        # 14 unit tests (mocked external APIs)
├── requirements.txt
└── .env.example
```

---

## Setup & Running Locally

1. **Create and activate a virtual environment, then install dependencies:**
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Configure environment variables:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Fill in `.env`:
   - `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY` (optional, enables instant signup without email confirmation)
   - `SARVAM_API_KEY` (from the Sarvam AI dashboard)

3. **Start the server:**
   ```powershell
   .\.venv\Scripts\uvicorn.exe main:app --host 127.0.0.1 --port 8000 --reload
   ```
   - Landing page: `http://127.0.0.1:8000`
   - Web app: `http://127.0.0.1:8000/app`
   - API docs: `http://127.0.0.1:8000/docs`

4. **Run the test suite:**
   ```powershell
   .\.venv\Scripts\pytest.exe -v
   ```
