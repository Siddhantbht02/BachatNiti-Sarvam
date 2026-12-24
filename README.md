# BachatNiti (ImpulseLedger)

Starter backend and test workbench for **BachatNiti / ImpulseLedger**, connecting **Supabase Authentication** with **Sarvam AI** tools:

- **Sarvam Extract** (`POST /doc-ai/v1/job/extract` + job polling) — extracts structured bill/receipt items, fees, taxes, totals, timestamps, confidence scores, and bounding boxes.
- **Sarvam Prism** (`POST /v2/systemone`, `sarvam-prism`) — System-1 decision model returning calibrated probabilities for `noul` (yes/no), `choice`, and `score` questions.
- **Sarvam Translate** (`POST /translate`, `sarvam-translate:v1`) — translates text across English, Hindi, and Indian languages.

## Setup

1. Create and activate the virtual environment, then install dependencies:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and fill in your credentials:
   ```powershell
   Copy-Item .env.example .env
   ```
   - `SUPABASE_URL` & `SUPABASE_ANON_KEY` from your Supabase Project Settings → API.
   - `SARVAM_API_KEY` from your Sarvam AI dashboard.

3. Run the FastAPI server:
   ```powershell
   .\.venv\Scripts\uvicorn.exe main:app --reload
   ```
   Open http://127.0.0.1:8000 in your browser to sign in with Supabase and test Extract, Prism, and Translate.

4. Run tests:
   ```powershell
   .\.venv\Scripts\pytest.exe -v
   ```
