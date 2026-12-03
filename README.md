# RTC Support-to-Sales Inbox

A demo workbench for technical support teams at real-time communications (RTC) providers. A support agent can keep troubleshooting a ticket while handing a migration or pilot opportunity to a solutions engineer.

## Run the demo locally

Use Node.js 20.9 or newer and Python 3.12. Run these commands from the repository root in PowerShell.

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r api/requirements.txt
npm.cmd ci
```

Start FastAPI in one terminal.

```powershell
.venv/Scripts/python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 5
```

Start Next.js in a second terminal.

```powershell
npm.cmd run dev
```

Open [the workbench](http://127.0.0.1:3000). On macOS or Linux, use `.venv/bin/python` and `npm` in place of the PowerShell commands.

FastAPI reads `.env` from the repository root when it starts. A value already set in the shell takes precedence. Restart FastAPI after changing `.env`.

Each support person has their own token. Put them in `.env` as `Name=token`, separated by commas.

```dotenv
RTC_SUPPORT_STAFF=Your Name=local-token
```

Open the support entrance and sign in with that token. The customer entrance does not ask for it. Customers return through the ticket address, which contains an unguessable credential. A ticket number alone does not open the customer entrance.

### Ask about TRTC as a customer

Open [the customer entrance](http://127.0.0.1:3000/customer) and ask how to join a room with Web SDK v5. The page saves the question and opens its ticket while checking the official documentation. Open the cited reading page, then reload the ticket address and ask how to pass a string room ID. The same conversation contains both questions and replies.

The pilot covers selected Web SDK v5 room entry steps, native authentication and errors, the App SDK 13.5 OHOS camera flashlight, and cloud recording modes. It answers in Chinese or English and quotes the page in its original language. If the question is outside the pilot or the evidence cannot be verified, support can reply on the same ticket. Customer document replies work without a model key. A configured model still provides internal triage.

The API creates its local index on demand at `.rtc-docs/passages.sqlite3`. Set `RTC_TRTC_DOC_INDEX` to use a different location. Keep that file across restarts if the API should retain previously verified passages. When the official page is temporarily unavailable, the API can use a passage verified less than 48 hours ago. An observed 404, 410, or removal invalidates the cached passage.

### Enable Web SDK document search

Set `RTC_TRTC_RAG=1` and configure the Responses API key and model in `.env`. Import the Web corpus, then restart FastAPI.

```powershell
.venv/Scripts/python.exe -m api.trtc_documents --web-corpus
```

The customer entrance can then search official Web SDK sections when the built-in document replies have no usable result. Search uses SQLite FTS5 with BM25, exact API and error-code terms, Chinese bigrams, and additional sections from the highest-ranked page. The model receives recent messages after credential redaction and a bounded excerpt list. It can decline to answer. The server checks that each quote occurs verbatim in a retrieved excerpt and rechecks every cited page before publication. If verification fails, the ticket goes to support.

To expand coverage, add an official reading URL to `api/trtc_web_sources.json` and reimport. If a guide limits a section to a minimum SDK version, record the reading URL, heading and minimum version in the same manifest. The limit applies to child headings and is checked before ranking and again before publication. If the top result requires a newer version and the customer has not given an exact version, ask for it. If a scoped heading disappears, refresh reports the page and removes its searchable passages until the mapping is updated.

An FAQ can support a reply when it explains the applicable behavior or steps. If it only points to a guide, the guide supplies the evidence. If official sources conflict and the applicable version cannot resolve the conflict, the ticket goes to support. A retrieved passage or an exact quote alone cannot establish that every claim in a generated answer is correct.

Refresh the curated index manually from the official reading pages. Repeat imports replace the passages for each page. A temporarily unavailable page retains its existing cache and the command reports the failed refresh.

```powershell
.venv/Scripts/python.exe -m api.trtc_documents
```

Run `python -m tests.evaluate_document_search --index .rtc-docs/passages.sqlite3` after importing the Web corpus. The baseline checks the five existing questions and six new questions adapted from official Web FAQs and guides. FAQ cases report the exact evidence rank in the first 12 results, and distinguish missing documents, missing text, version exclusions and ranking misses. The offscreen-video case also checks that 5.4.0 instructions cannot reach a 5.3.x query. Add `--live-answers` with a configured key to print actual answers, citations, abstentions, and timing for review. Run `test_customer_docs.py` for output validation and support fallback.

### Share TRTC documents and citation checks in PostgreSQL

For multi-instance deployments, set `DATABASE_URL`, `RTC_TRTC_RAG=1`, and `RTC_TRTC_DOC_BACKEND=postgres` in `.env`. Optionally set `RTC_TRTC_CANDIDATE_LIMIT` (default `96`; raise to `192` as the corpus approaches 1,000 sections). Run the importer from the repository root in WSL Ubuntu or Linux:

```bash
.venv/bin/python -m api.trtc_documents
```

The importer creates the PostgreSQL document tables and loads both curated TRTC passages and all approved Web SDK reading pages in Chinese and English, without reading or creating a local SQLite file. PostgreSQL filters source and SDK version eligibility, retrieves bounded full-text candidates, and reranks them with BM25 statistics cached per corpus revision. At publication time, citation eligibility is checked inside the ticket write transaction (`FOR SHARE` on `rtc_document_pages`) so any 404, 410, or deleted quote committed by one instance immediately prevents other instances from citing it.

**Cutover order:**
1. Keep existing instances running while importing into PostgreSQL (`RTC_TRTC_DOC_BACKEND=postgres .venv/bin/python -m api.trtc_documents`).
2. Verify retrieval and live-model answers against PostgreSQL (`.venv/bin/python -m tests.evaluate_document_search --backend postgres --include-holdouts --live-answers`).
3. Set `RTC_TRTC_DOC_BACKEND=postgres` across API instances and perform a rolling restart.
4. Smoke-test a customer ticket in both entrances (for example, the two-turn UserSig flow in [answer comparison](docs/agents/trtc-answer-comparison.md)).

**Safe rollback to SQLite:**
1. Export PostgreSQL's current valid quotes and passages to each instance's SQLite index path so citations revoked in PostgreSQL cannot be revived from an older on-disk SQLite cache, while preserving original `verified_at` 48-hour windows:
   ```bash
   .venv/bin/python -m api.trtc_documents --export-sqlite .rtc-docs/passages.sqlite3
   ```
   (If PostgreSQL itself is unreachable, delete stale `.rtc-docs/passages.sqlite3` files first and reimport directly from live official pages with `RTC_TRTC_DOC_BACKEND=sqlite .venv/bin/python -m api.trtc_documents --web-corpus`.)
2. Switch `RTC_TRTC_DOC_BACKEND=sqlite` (keeping `DATABASE_URL` set so tickets, conversations, handoffs, and already-published replies remain in PostgreSQL) and restart API instances.

## Walk through the three tickets

1. Open **RTC-1042**. Check the original recording report and the evidence for a migration pilot. Select a solutions engineer and confirm the handoff. The support ticket remains open.
2. Open **RTC-1041**. Review the Flutter token troubleshooting steps.
3. Open **RTC-1040**. Review what to ask about the recording use case and launch date.

FastAPI serves three fictional tickets with prepared triage results. After you sign in, you can review them and confirm a handoff without a model key. The demo uses in-memory storage when `DATABASE_URL` is empty.

## Analyze a new letter

Put `OPENAI_API_KEY` in `.env`. Set `OPENAI_MODEL` to override the default model, `gpt-5.4-mini`.

To use Quanzil, set `OPENAI_BASE_URL=https://quanzil.com/v1` and use a Quanzil key and a model that supports Responses API structured output. The base URL defaults to `https://api.openai.com/v1`.

1. Open **New letter**. Enter the customer name and paste a fictional customer message.
2. Click **Analyze letter**. The workbench selects the new ticket and shows its triage under **Live analysis**.
3. For an opportunity, compare each quote with the highlighted text in the customer message.

The customer’s words are saved on the ticket before analysis runs. If analysis times out or fails, the ticket and those words remain, and support sees that waiting has stopped. A quote that is not in the customer’s message is still rejected, and that submission is not kept.

## Persist tickets and handoffs

Use a PostgreSQL database for the workbench. Put `DATABASE_URL` in `.env`. For example, a local development database named `rtc_inbox` with a dedicated user could use this configuration.

```dotenv
DATABASE_URL=postgresql://rtc_inbox:local_password@127.0.0.1:5432/rtc_inbox
```

Start FastAPI as above. It creates the two workbench tables and inserts the three samples if needed. The database user needs permission to create tables in the target schema. New tickets, original text, quote positions, and confirmed handoffs survive API restarts. Repeat confirmations return the owner who was first saved.

Open customer tickets use same-origin SSE to receive update signals for committed customer messages and published replies. The page reads the conversation through the existing ticket API and clears the documentation wait hint at the latest message's deadline. With PostgreSQL, each API instance listens for changes committed by any instance. When the browser stream or the database listener reconnects, the page reads the conversation again. During a disruption, customers can keep reading the displayed messages and use Refresh conversation to check for saved replies. The Next.js rewrite forwards the stream. If you run another proxy in front of it, configure that proxy to forward events as they arrive. Keep a bounded graceful shutdown timeout on Uvicorn so open streams cannot hold up a restart.

## Verify the workbench

With Chrome installed, run `npm run verify` from the repository root. Playwright starts a fresh API and workbench on ports 8100 and 3100. It tests the three samples, handoff, and new-letter analysis with a fixed model response. Run `npm run build` to check the production build.

To run the PostgreSQL integration tests, set `RTC_TEST_DATABASE_URL` to a development database whose user can create schemas. The tests create and remove an isolated schema. Run `python -m unittest discover -s tests -p "test_*.py"` with the project virtual environment active.

To exercise the same-origin event stream in Chrome against two API instances, set `RTC_PLAYWRIGHT_DATABASE_URL` to an empty disposable PostgreSQL database and run `npm run verify`. Playwright starts the second API on port 8101. The API fixtures create tables and leave their test rows in that database.
