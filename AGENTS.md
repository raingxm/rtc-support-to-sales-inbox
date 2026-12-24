## Command environment

On Windows, prefer running repository commands in WSL Ubuntu. From PowerShell, use `wsl.exe -d Ubuntu -- bash -lc '<command>'` to load Ubuntu's login-shell PATH.

When giving the user commands on Windows, default to Bash commands they can paste directly into the WSL Ubuntu terminal. Use Linux paths and, for Python commands that need the project virtual environment, include `source .venv/bin/activate` from the repository root. Give PowerShell or CMD commands when the user asks for them or when the operation must run on the Windows host.

## Agent skills

### Issue tracker

Issues and specs live as GitHub issues on raingxm/rtc-support-to-sales-inbox. On Windows, prefer Ubuntu's `gh` for reading issues, for example `wsl.exe -d Ubuntu -- bash -lc 'gh issue view 123 --comments'`. See `docs/agents/issue-tracker.md`.

### Triage labels

Five default roles, each label string equal to its name: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### TRTC answer comparison

When evaluating customer-facing TRTC answers or verifying #25, see [TRTC answer comparison](docs/agents/trtc-answer-comparison.md) for the real onboarding question and the official Tencent Cloud MCP comparison procedure.
