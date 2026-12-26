# BachatNiti

**Speak it. Snap it. Track it — in English, Hinglish, or 10 Indian languages.**

BachatNiti is a mobile-first personal finance and bill-auditing web application built with **FastAPI**, **SQLite (WAL)**, **Supabase Auth**, and the full **Sarvam AI** stack (**Sarvam 105B**, **Bulbul v4 Flash**, **Sarvam Extract / Vision**, **Sarvam Prism**, **Sarvam Translate**, **Language ID**, and **Saaras Speech-to-Text**).

Instead of forcing you through tedious forms, BachatNiti lets you **speak or type naturally**—whether you're logging an expense, recording income, splitting a dinner bill, asking how much you spent on chai last month, or checking *"Should I buy this?"* before checking out.

---

## Why BachatNiti?

- **Zero-Friction Input:** Type `"500 ruppees brownie baught from bakery"` or `"today got 20000 salary"` or `"Chai 20, auto 60, lunch 150"`—or just say it out loud.
- **Deterministic Math, AI Language:** **Sarvam 105B** turns natural questions into structured filters and words the reply, while **SQLite** always performs the exact sums.
- **Deferred Reflection, Not Upload Interruptions:** Suspected **Impulsive** or **Luxury** buys are queued quietly for review instead of nagging you at upload.
- **Built for Indian Households & Students:** Handles **Udhaar & Splits** (`"Rahul ko 500 diye"`, `"dinner 1200, split with 3"`), **UPI/Bank Statement PDFs**, **Hinglish**, and **10 Indian languages + English**.

---

## Core Features

### 1. Unified Smart Voice & Text Input (`/api/smart-input`)
Both the bottom-bar **Mic** (with live waveform + real-time transcript) and **Type** sheets route automatically based on what you say or write:
- **Single Expense & Income:** Auto-detects merchant, item, amount, and whether it's an expense (`-₹`) or income (`+₹`).
- **Multi-Expense Splitting:** `"Chai 20, auto 60, lunch 150"` splits via **Sarvam 105B** into 3 structured entries for one-tap confirmation.
- **Ask BachatNiti + Follow-Ups:** Ask `"Is mahine chai pe kitna gaya?"` and follow up with `"aur pichhle mahine?"`—preserving the previous filter while shifting only the month.
- **"Should I Buy This?" Check:** Evaluates item & price against learned impulse patterns, remaining category budget, and active **Savings Goals** using **Sarvam Prism**, with spoken verdicts via **Bulbul v4 Flash**.
- **30-Second Spoken Recap:** Summarizes monthly spend, top category, rules kept, and estimated savings in text and **Bulbul v4 Flash** audio.
- **Better Name Recognition:** Automatically feeds up to 50 of your distinct merchant and item names to **Saaras STT** as `keyterms` (plus `WS /ws/transcribe` live streaming support).

### 2. Camera, Receipt Audit & Statement Import
- **Camera or File Sheet:** Centered Camera button opens a clean sheet to **Open Camera** or **Add File** (receipt photo or PDF).
- **Sarvam Extract (`sarvam/extract.py`):** Extracts merchant, date, time, line items, quantity, unit price, fees, taxes, discount, and printed total; detects duplicate uploads via SHA-256 `file_hash`; supports inline corrections (`PATCH /bills/{id}/items`) and named bill comparisons (`Monthly Grocery`).
- **Bank / UPI Statement PDF Import (`POST /api/statements/import`):** Extracts transactions with `STATEMENT_SCHEMA` and automatically skips entries that already exist as bills.

### 3. Home Dashboard & Monthly Analytics
- **Monthly `+Income / -Expense` Strip:** Green `+₹` income on the left, red `-₹` expense on the right.
- **Daily Spend Calendar Heatmap:** Color-graded from blue (low spend) to red (high spend); tap any date to inspect that day's entries.
- **Categories Pie Chart:** Visual breakdown of monthly expenses by category (excluding income).

### 4. Notifications: Alerts & Deferred Reviews
Accessible from the top-bar **Bell** icon:
- **Subscription, Upcoming Bill & Price-Rise Alerts (`GET /api/alerts/subscriptions`):**
  - Detects repeat charges, warns **before** the next expected charge (`-2` to `+7` days), flags unit-price increases (`>= 5%`), and summarizes them via **Sarvam 105B**.
- **Pending Reviews & Decisions (`GET /reviews/pending`):**
  - Review flagged `Impulsive` / `Luxury` items with **Snooze (24h)**, **Skip**, manual bucket override, and typed or spoken explanations in English, Hinglish, or Indian languages.

### 5. All Bills, Udhaar & Splits
Accessible from the top-bar **Bills** icon:
- **Multi-Select Bill Manager:** Select all or specific entries to **Merge** (reversibly, without double-counting), **Ungroup**, or **Bulk Delete**.
- **Udhaar & Split Tracker (`/api/udhaar*`):** Tracks money lent/owed (`"Rahul ko 500 diye"`, `"dinner 1200, split with 3"`), drafts polite reminders in your chosen language, and marks entries settled.

### 6. Account, Budgets, Savings Goals & Month-End PDF
Accessible from the top-bar **Account** icon:
- **Profile & Language:** Set **Name**, **Age** (collected at sign-up and editable anytime), and **App Language** (`Auto-detect (LID)`, English, Hindi, Bengali, Gujarati, Kannada, Malayalam, Marathi, Odia, Punjabi, Tamil, Telugu).
- **Category Budgets (`/api/budgets`):** Set monthly limits per category and receive localized usage nudges (`"Dessert budget 80.0% used"`).
- **Savings Goals (`/api/goals`):** Create target goals (e.g. `"Save ₹15,000 for a phone by April"`), log contributions (`+₹500`), and see goal setback percentages in *"Should I buy this?"* checks.
- **Month-End PDF Report (`GET /api/reports/monthly.pdf`):** One-click downloadable PDF with income, expenses, category breakdown, and month-over-month change (with Sarvam translation support).
- **Danger Zone:** Reconfirmed **Reset All Learned Patterns**, **Delete All Data**, and **Sign Out**.

---

## Project Structure

```text
BachatNiti/
├── main.py                  # FastAPI routes, smart intent router, WebSocket & PDF report
├── db.py                    # SQLite (WAL) schema, migrations, budgets, udhaar & goals
├── checks.py                # Totals math, Sarvam Prism triage, buckets, rules & diffs
├── auth.py                  # Supabase Auth (Publishable & Secret key) verification
├── sarvam/
│   ├── client.py            # Shared Sarvam HTTP config & error handling
│   ├── chat.py              # Sarvam 105B (/v2/chat/completions) & Language ID (/text-lid)
│   ├── tts.py               # Bulbul v4 Flash (/text-to-speech)
│   ├── extract.py           # Sarvam Document AI Extract (bills & statements)
│   ├── prism.py             # Sarvam Prism (/v2/systemone)
│   ├── translate.py         # Sarvam Translate (mayura:v1 / sarvam-translate:v1)
│   └── dictate.py           # Sarvam Speech-to-Text (saaras:v3 + keyterms)
├── static/
│   ├── landing.html         # Public landing page (/ and /landing)
│   └── index.html           # Mobile-first web app (/app)
├── fixtures/sample_bills.py # Demo bill fixtures
├── tests/test_app.py        # 19 automated unit & integration tests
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
   Set in `.env`:
   - `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY` (optional, enables instant sign-up without email confirmation)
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
   All **19 tests** pass (`tests/test_app.py`).
