# RTC Support-to-Sales Inbox

A demo workbench for technical support at a real-time communications provider. A support person keeps troubleshooting a ticket and can hand a migration or pilot to a solutions engineer.

## Run the demo

Use Node.js 20.9 or newer and Python 3.12. Run the commands below from the repository root.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r api/requirements.txt
npm ci
```

On Windows PowerShell, use `python`, `.venv\Scripts\python.exe`, and `npm.cmd`.

Copy `.env.example` to `.env`. FastAPI reads `.env` from the repository root when it starts. A value already set in the shell overrides the file. Restart FastAPI after you change `.env`.

Leave `DATABASE_URL` empty. The demo then keeps tickets in memory.

Each support person has one token. Set `RTC_SUPPORT_STAFF` to `Name=token` pairs, separated by commas. The text after `=` is the access token.

```dotenv
RTC_SUPPORT_STAFF=Your Name=local-token
```

Start FastAPI.

```bash
.venv/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 5
```

Start Next.js in a second terminal.

```bash
npm run dev
```

Open http://127.0.0.1:3000. Enter the token in **Access token**. Select **Sign in**.

## Walk through the three tickets

The API serves three sample tickets. You can review them and confirm a handoff without a model key.

1. Open **RTC-1042**. Read the recording report and the evidence for a migration pilot. Select a solutions engineer. Select **Confirm handoff**. The support ticket stays open.
2. Open **RTC-1041**. Read the Flutter token steps.
3. Open **RTC-1040**. Read the questions about the recording use case and the launch date.

## Ask a TRTC question as a customer

Open http://127.0.0.1:3000/customer. The customer page does not ask for the support token.

Enter a name. Ask how to join a room with Web SDK v5. The page saves the question and opens the ticket while it checks the official documentation. Open the cited page. Reload the ticket address. Ask how to pass a string room ID. Both questions stay on the same ticket.

A customer returns through that ticket address. The address contains a credential. A ticket number alone does not open the ticket.

Document replies for this pilot do not need `OPENAI_API_KEY`. If you set a model key, the API still uses it for internal triage.

Checked passages live in PostgreSQL with the tickets. Set `DATABASE_URL` and run `.venv/bin/python -m api.db.migrations` before asking a question that needs a documentation reply.

To search more official Web SDK pages, set `RTC_TRTC_RAG=1` and `OPENAI_API_KEY`. Run `.venv/bin/python -m api.documents.service --web-corpus`. Restart FastAPI.

## Ingest the official TRTC Markdown corpus

With a migrated PostgreSQL database in `DATABASE_URL`, run the batch importer from the repository root.

```bash
source .venv/bin/activate
python -m api.db.migrations
python -m api.documents.ingest
```

The default run reads the Chinese and English product, Web, iOS, Android and Flutter indexes from [trtc.io](https://trtc.io/llms/rtc-engine.txt). A scoped run can use `--languages en --platforms general,web --limit 10 --concurrency 4`. The limit applies after canonical URLs are deduplicated. Locales such as `ja` and `ko` use their corresponding site prefixes when the official indexes are available.

The importer reports discoveries, selected pages, additions, updates, skips, failures and elapsed time. Repeated runs verify unchanged pages without rebuilding their passages. A URL found in multiple indexes keeps the union of its discovered platforms. Failed requests are reported by URL and the command exits nonzero after processing the rest of the batch.

Markdown passages use `source_format = 'markdown'`. They have their own verification timestamp and leave the Web SDK question flow on its HTML evidence while the Markdown corpus is prepared for retrieval.

## Analyze a new letter

Set `OPENAI_API_KEY` in `.env`. The default model is `gpt-5.4-mini`. Set `OPENAI_MODEL` to use another model. The default base URL is `https://api.openai.com/v1`. For Quanzil, set `OPENAI_BASE_URL` to `https://quanzil.com/v1`. Use a Quanzil key and a model that supports Responses API structured output.

Restart FastAPI.

1. Open **New letter**.
2. Enter the customer name and paste a message.
3. Select **Analyze letter**.

The workbench selects the new ticket and shows **Live analysis**. The API saves the customer's words before analysis runs. If analysis times out or fails, the ticket and those words remain. Support sees that waiting has stopped. The API rejects a quote that is not in the customer's message. It does not keep that submission.

## Keep tickets after a restart

Set `DATABASE_URL` to a PostgreSQL database. For a local database named `rtc_inbox`, use a URL like this.

```dotenv
DATABASE_URL=postgresql://rtc_inbox:local_password@127.0.0.1:5432/rtc_inbox
```

Run the database migrations once before starting FastAPI (and before deploying a new release):

```bash
.venv/bin/python -m api.db.migrations
```

The migration command creates or upgrades the workbench and public-document tables. FastAPI checks that the schema matches the expected revision at startup without running DDL, so the runtime database user does not need table-creation privileges. Restart FastAPI to insert the three samples if they are missing. New tickets, original text, quote positions, confirmed handoffs, and checked passages remain after a restart. A repeated confirmation returns the owner saved first.

## Check the workbench

With Chrome installed, run `npm run verify` from the repository root. Playwright starts a fresh API on port 8100 and the workbench on port 3100. It covers the three samples, a handoff, and new-letter analysis with a fixed model response. Run `npm run build` to check the production build.

To run the Python tests, set `RTC_TEST_DATABASE_URL` to a development database whose user can create schemas. The tests create and remove an isolated schema. Then run this command.

```bash
.venv/bin/python -m unittest discover -s tests -p "test_*.py"
```

Document checks in `npm run verify` need PostgreSQL. Set `RTC_TEST_DATABASE_URL` or `DATABASE_URL` when the event-stream database is unset. The fixture keeps those passages in an isolated schema.

To exercise the event stream against two API processes, set `RTC_PLAYWRIGHT_DATABASE_URL` to an empty disposable PostgreSQL database. Then run `npm run verify`. Playwright starts the second API on port 8101. Both API processes share the `rtc_playwright` schema on that database for tickets and public documents, and leave their test rows there.

### Debug Python tests in PyCharm on Windows

Use the project's Python 3.12 virtual environment in WSL Ubuntu. If you need to set it up, run these commands from the repository root in the Ubuntu terminal.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r api/requirements.txt
```

For PostgreSQL-backed tests, create a dedicated test database. With PostgreSQL running locally in Ubuntu and a PostgreSQL role matching your WSL username, run this once.

```bash
sudo -u postgres createdb --owner="$(whoami)" rtc_debug_test
```

1. In **Settings → Python → Interpreter**, add an existing WSL Ubuntu interpreter and select `.venv/bin/python` using its full WSL path, such as `/mnt/d/repos/github/rtc-support-to-sales-inbox/.venv/bin/python`.
2. In **Run → Edit Configurations**, add or select a **Python tests → Unittests** configuration. Select the WSL interpreter and set **Working directory** to the repository root.
3. Set the target type to **module** and enter `tests.test_customer_docs` for the whole file, or append the class and method to debug one test, for example `tests.test_customer_docs.CustomerDocumentTests.test_web_search_uses_imported_pages_on_an_unmapped_question`.
4. Under **Environment variables**, set `RTC_TEST_DATABASE_URL` to `postgresql://YOUR_WSL_USER@/rtc_debug_test?host=/var/run/postgresql`, replacing `YOUR_WSL_USER` with your PostgreSQL role. The tests create and remove an isolated schema in this database. Keep the app's `DATABASE_URL` pointed at your development database.
5. Set a breakpoint on a line inside the test method and click **Debug**. If the console shows `OK (skipped=1)` and asks for `RTC_TEST_DATABASE_URL`, check that the variable is set in the configuration you just ran.
