# Japanese Invoice Processor

Upload Japanese PDF/image invoices, extract fields with local Ollama models,
review or edit API data, and push invoices to the supplied unchanged accounting API.

## Setup

Install Python 3.13 and [Ollama](https://ollama.com/download) yourself.
Run these commands in the project folder using Windows PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull qwen2.5vl:latest
```

Skip creating `.venv` if it already exists. Start Ollama before running the app.
Second-model review is optional; download Gemma only if you want to use it:

```powershell
ollama pull gemma3:4b
```

## Run

```powershell
.\.venv\Scripts\python.exe run.py
```

Open the URL printed by Streamlit (normally <http://localhost:8501>).
The launcher also starts the accounting API on
port 8080 if needed. Press `Ctrl+C` to stop processes it started.

## Use

1. Upload one or more PDFs, PNGs, or JPEGs and click **Process invoices**.
   Editing tables appear only after processing, not on upload.
2. Choose an invoice; check its matched **Supplier (partner_code)** or select one if needed.
3. Edit the compact invoice row and item rows; press Enter to commit a cell.
4. Click **Push data to API**, **Push all data to API**, or enable automatic push.
   Rejections identify the field/item, sent value, and expected value when available;
   affected fields also show the API error in **Validation**.
5. **Download all results** gives a ZIP containing `comparison.csv`, `reviewed.csv`,
   and `invoices.json`. The JSON preserves model outputs, edits, warnings, payloads,
   and API receipts/errors when available.

Models, image sizing, second-model review, and automatic push are under **Model and image settings**.
Qwen is the default; Gemma was faster but less accurate on the supplied samples.
For a fresh model comparison, export first, turn off automatic push and second-model
review, keep the same image size, and remove/re-upload the files. Edited, registered,
and uncertain records are protected from reprocessing.

The model is asked for compact schema-constrained JSON with all items and printed
tax summaries; it can still omit or misassign data. Supplier and tax-summary
evidence is used by the application but is not sent to the accounting API.
Missing integers show `0`; missing text stays empty. **Validation** marks these
as "Value could not be found"; zero is a placeholder, not proof of a printed zero.
Recognized tax rates `10%` and `8%` become API codes `T10` and `T08`.
Missing or unsupported rates are not guessed.
A single captured tax summary can fill missing item codes only when its taxable
base matches the item sum and subtotal, its tax matches invoice tax and recalculation,
and no item has a conflicting rate. Recovery currently rejects negative item amounts;
mixed, inconsistent, or discount cases need manual tax-code review.
Checks cover dates, amounts, tax, and optional model disagreements.
Validation warnings **do not block push attempts**.
The unchanged API can still reject invalid data. Already registered invoices
are read-only; uncertain submissions must be checked before retrying.

## Verify registration

```powershell
Invoke-RestMethod -Uri http://localhost:8080/invoices -Headers @{"X-API-Key" = "demo-key-1234"} | ConvertTo-Json -Depth 10
```

A successful push returns an accounting ID. The API list shows headers, not
full line details; the export preserves the submitted payload.
For text PDFs, printed issuer names and nearby registration numbers are checked
against the supplier master; ambiguous matches still require supplier selection.

## Structure and limitations

- `app.py`: UI; `run.py`: startup.
- `invoice_processor\`: extraction, checks, editing, API client, exports.
- `mock_api\accounting_api.py`: unchanged supplied API.

This is a local prototype: processing can be slow, and model agreement, balanced
totals, or API acceptance do not prove field accuracy. Item counts cannot be
edited; missing items require re-extraction. Browser-session results are
not persistent; export them. API registrations disappear when the API restarts.
