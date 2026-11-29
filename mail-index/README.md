# mailindex

A local intelligence system for one Microsoft 365 mailbox. It treats the mailbox
as a continuously updated operational signal source: it ingests every email,
attachment and calendar event, extracts structured signals, plans the work, and
proposes actions. Nothing is sent, scheduled or changed in Microsoft 365. You
review and act.

Everything runs on your Mac. The only outbound calls are Microsoft Graph (your
own delegated sign-in) and the Claude API (analysis).

## How it works

| Layer | What happens | Output |
|---|---|---|
| Ingest | Graph delta sync of every folder (priority folders first), attachments, calendar window | A current, searchable local record |
| Understand | Each conversation is analysed once: new text only, plus summaries of earlier messages and attachments | Typed signals with owner, dates, impact, evidence and a link to the source |
| Plan | A local, transparent score and horizon for every open item | Now / Next / Later, P1 to P3 |
| Act | Kanban board, daily brief, chase flags, reply drafts on request | Reviewable actions; nothing sent |
| Retrieve | Full-text search across mail, attachments and signals; questions answered with citations | Grounded answers |
| Learn | Confirm, reject (with a reason), edit, done; accuracy and delivery statistics | Corrections fed back into extraction |

### Signal types

| Type | Meaning | Where it goes |
|---|---|---|
| My action | You must do something, or you committed to it (including in mail you sent) | Board: To do |
| Request | Someone asks you for a reply, decision, approval or information | Board: To do; closes itself when you reply to that person |
| Waiting on | Someone else owes something | Board: Waiting; flagged "chase" when it goes quiet |
| Risk | Issue, blocker, escalation, deadline exposure | Board: To do |
| Dependency | One piece of work cannot proceed until another completes | Board: To do |
| Decision | Something agreed | Register |
| Relationship | Concern, frustration, praise, change of tone | Register and brief |
| Opportunity | New work, repeat request, possible extension | Register and brief |

Every signal keeps its source email link, participants, date, customer, project,
confidence and an exact quote. Quotes are checked against the source text; a
quote that cannot be found is marked "unverified" and the confidence drops to low.

### Priority

Computed locally, so you can see and challenge it on every card:

    score = business impact (1-3) + deadline pressure (0-3) + stakeholder importance (0-3) - dependency delay (0-1)

- Impact comes from the model (money, delivery, security, contractual or reputational consequence).
- Deadline pressure: overdue or within 2 working days 3, within 5 days 2, within 20 days 1.
- Stakeholder importance: customer weight in `config.toml` (0 to 2), plus 1 for anyone listed in `key_people`.
- Dependency delay: 1 if the item is blocked and the owner is not you.

P1 is 7 or more, P2 is 5 or more, otherwise P3. Scores are recalculated every run, so items rise as dates approach. Your own priority choice always wins.

Horizon: **Now** = P1, due within 2 working days, or a request older than 2 days. **Next** = P2 or due within 10 working days. **Later** = the rest.

## Efficiency

| Choice | Why |
|---|---|
| Analyse each conversation once, using only the new text of each email (Graph `uniqueBody`, with local quote stripping as a fallback) | Reply chains repeat their history; on a sample client reply, stripping removed 85% of the text |
| Earlier messages reach the model as one-line summaries | Context without paying for the same text again |
| Attachments de-duplicated by content hash; each analysed once. Small inline logos are never downloaded | The same file is often attached to every reply |
| Large spreadsheets reach the model as a profile (sheets, headers, row counts, value counts, first rows); the full text stays local and searchable | Data exports of thousands of rows cost a lot and add little |
| Copies of the same email (same Internet message ID) analysed once | Mail copied into more than one folder |
| The backlog uses the Message Batches API | Half the standard price |
| Scheduled runs analyse only mail from the last 7 days, synchronously with server-side refusal fallbacks, under a daily spend cap; older mail always goes through the half-price backfill | Fresh mail is analysed within 30 minutes; the backlog never runs at full price by accident |
| Reply drafts are generated only when you press the button | Output tokens cost five times input tokens |
| Measured token usage is stored and drives later estimates | Estimates become accurate after the first run |

### Cost model

Per request: `cost = (input tokens x input price + output tokens x output price) / 1,000,000`, halved for batches.
At the configured list prices (Claude Opus 5.5: USD 4 input, USD 20 output per million tokens):

- Input: about 4 characters per token for the new email text, the summaries of earlier messages, each attachment not analysed before (capped per file), and images (roughly 1,200 to 1,600 tokens each). Until measured, the estimate also assumes 900 output tokens per email.
- `mailindex backfill --dry-run` and `mailindex analyse --dry-run` print the estimate for your actual mailbox before anything is spent. After about 50 analysed emails, estimates switch to measured averages.

## Setup (about 15 minutes)

Three scripted steps. Each is safe to re-run.

### 1. Install on the Mac

Needs Python 3.11 or later (`brew install python@3.12` if `python3 --version` is older).

```bash
git clone -b claude/relaxed-hypatia-xk5k4r https://github.com/daniejacobs-prog/starkhorn-delivery-sandbox.git
cd starkhorn-delivery-sandbox/mail-index
scripts/install-macos.sh path/to/your/config.toml
```

The installer creates a private virtual environment from hash-pinned dependencies
(`requirements.lock`), links `mailindex` into `~/bin`, creates the data folder
`~/Library/Application Support/StarkhornMailIndex/` (owner-only), installs your
config, asks for your Anthropic API key and stores it in the macOS Keychain
(typing hidden), then runs `mailindex doctor --offline`.

### 2. Register the app in your Microsoft 365 tenant

```bash
brew install azure-cli          # once
scripts/register-entra-app.sh   # creates "Mail Intelligence" and writes the IDs into config.toml
```

If your account cannot grant consent for the organisation, the script still saves
the IDs and tells you what to ask an administrator for.

The script registers a public-client app (device-code sign-in, no client secret)
whose only permissions are delegated, read-only Microsoft Graph scopes:
`Mail.Read`, `Calendars.Read`, `User.Read`, `offline_access`. It reuses an app
only on an exact name match, declares the complete permission list (so nothing
extra can ride along), looks the permission IDs up in your tenant, and grants
consent for those four scopes only. Delegated permissions only reach the mailbox
of whoever signs in; application permissions would reach every mailbox in the
tenant, which is why they are not used.

Prefer the portal? In entra.microsoft.com: App registrations > New registration
(single tenant, no redirect URI); Authentication > Allow public client flows:
Yes; API permissions > Microsoft Graph > Delegated: the four above; Grant admin
consent. Copy the Application (client) ID and Directory (tenant) ID into the
`[graph]` section of `config.toml`.

### 3. Sign in, check, run

```bash
mailindex login                 # device code: open the link, enter the code, sign in
mailindex doctor                # every check should say OK, including your folder names
mailindex sync                  # every folder, attachment and the calendar window; resumable
mailindex analyse --limit 20    # a small sample at standard prices: check the quality
mailindex open                  # the dashboard
mailindex backfill --dry-run    # estimate for everything else
mailindex backfill              # submit the backlog at half price
mailindex install-launchd --load
```

The scheduled job (`mailindex run`, every 30 minutes) syncs, collects finished
batches, analyses the last 7 days of mail within the daily cap, replans and takes
the daily backup. Each stage is isolated, so one failure does not stop the
others. A notification with the brief arrives at 07:40 on weekdays. If
`mailindex status` shows older mail queued (for example after a batch expired),
run `mailindex backfill` again.

## Operations

| Need | How |
|---|---|
| Is everything healthy? | `mailindex doctor` (configuration, folder names, sign-in, API key, database integrity, last run, disk space, scheduled jobs) |
| Logs | `~/Library/Application Support/StarkhornMailIndex/logs/` (`mailindex.log` rotates at 5 MB, 5 kept) |
| Backups | Taken daily by the scheduled run, 3 kept, in `.../StarkhornMailIndex/backups/` (Time Machine gives you older, off-disk copies); `mailindex backup` takes one now |
| Restore | `mailindex uninstall-launchd`; in the data folder `rm -f mailindex.db-wal mailindex.db-shm` (otherwise SQLite replays newer changes onto the restored file); copy the backup to `mailindex.db`; `mailindex install-launchd --load` |
| Upgrade | `git pull`, then `scripts/install-macos.sh`. The database schema is versioned and migrates itself; an older program refuses a newer database |
| Stop | `mailindex uninstall-launchd` (your data stays) |
| Remove everything | `mailindex uninstall-launchd`; delete the data folder, `~/.mailindex-venv` and `~/bin/mailindex`; `security delete-generic-password -s mailindex-anthropic` (API key) and `security delete-generic-password -s msal-extensions` (Microsoft sign-in); delete the app registration in Entra |

## Commands

| Command | Purpose |
|---|---|
| `init` | Create the data folder and config |
| `login` | Sign in to Microsoft 365 |
| `doctor [--offline]` | Check the whole setup; each failure comes with its fix |
| `sync` | Ingest mail, attachments and calendar; replan. No model calls |
| `analyse [--limit N] [--dry-run]` | Analyse queued mail now at standard prices |
| `backfill [--dry-run]` | Submit the whole backlog to the Batches API at half price |
| `collect` | Collect finished batches (the scheduled run does this too) |
| `run` | The scheduled job (recent mail only; older mail goes to `backfill`) |
| `brief [--notify]` | Print the daily intelligence brief |
| `serve` / `open` | Run the dashboard / open it in your browser |
| `status` | Counts, spend today, folder errors, recent runs |
| `install-launchd [--load]` / `uninstall-launchd` | Add or remove the scheduled run, brief and dashboard |
| `backup` | Write a database backup now |

## Security and data handling

- **Local data.** The database, extracted text and the few files the model reads directly (images and scanned PDFs) are stored in your Library folder with owner-only permissions. Keep FileVault on.
- **Least privilege.** Delegated read-only scopes; nothing can be sent, moved or deleted.
- **Secrets in the Keychain.** Microsoft tokens (MSAL) and the Anthropic key.
- **Dashboard.** It listens on 127.0.0.1 only and needs a sign-in link (`mailindex open`) that sets a secure cookie; every change also needs a per-install token. Other websites in your browser and other users on the Mac cannot read or change it. Email text is always rendered as text, never HTML.
- **Untrusted content.** Email and attachment text is fenced and the model is told never to follow instructions in it. Evidence quotes are checked. Drafts that contain links or account-style numbers carry a warning.
- **Attachments are parsed in a separate worker process with a time limit and a size cap.**
- **Model calls.** Each email is analysed once. Confirm that this processing fits each client's data terms.
- **Cost control.** The daily cap covers scheduled analysis, questions and drafts. The backfill shows its estimate and asks before submitting; its spend does not count against the daily cap.

## Known limits

- The Online Archive mailbox is not reached through the Graph endpoints used here.
- Cloud-file links (OneDrive or SharePoint "attachments") are recorded but not opened; that would need file permissions.
- Images over 3.7 MB, scanned PDFs over 15 MB or 100 pages, and files over 60 MB are recorded but not sent to the model (their text, where extractable, is still searchable). A file the API rejects is marked and the email is analysed without it. Legacy `.doc` and `.rtf` are read with macOS `textutil`. Attached `.msg` files are recorded but not parsed; attached Outlook emails are opened, including their own attachments.
- Updates arrive by polling every 30 minutes. Graph change notifications need a public HTTPS endpoint, which a laptop does not have.
- Meeting proposals are not generated; the brief links meetings to open items for each customer instead.

## Development and quality gates

```bash
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.lock -r requirements-dev.lock
.venv/bin/pip install --no-deps --no-build-isolation -e .
.venv/bin/ruff check src tests && .venv/bin/ruff format --check src tests
.venv/bin/mypy src
.venv/bin/pytest
```

- Tests use fictional data and fake Graph and Claude clients; they make no network
  calls, except one that points the real Anthropic SDK at a closed local port to
  prove the request shape is accepted.
- CI (`.github/workflows/mailindex.yml`) runs the same steps on Linux and macOS,
  on Python 3.11 and 3.13, for every pull request and push to `claude/**`
  branches. Python versions are provisioned by a hash-pinned `uv`. The repository's
  security workflow (semgrep, trivy, gitleaks) runs on pull requests.
- Dependencies, including the build backend, are pinned with hashes for all
  platforms (`uv pip compile --universal --generate-hashes`):
  `requirements.lock` from `pyproject.toml` + `requirements-build.in`,
  `requirements-dev.lock` from `requirements-dev.in`, `requirements-ci.lock`
  from `requirements-ci.in`. To update: edit the inputs, regenerate, run
  `pip-audit -r requirements.lock`, and run the tests.
- The scripts in `scripts/` pass `shellcheck`. They have not been run against a
  live tenant or Mac from this repository's CI.
