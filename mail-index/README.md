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

## One-off setup (about 20 minutes)

### 1. Register the app in your Microsoft 365 tenant

The system runs on its own schedule on your Mac, so it needs its own sign-in to your mailbox. In the Entra admin centre (entra.microsoft.com):

1. App registrations > New registration. Name it `Mail Intelligence`, single tenant, no redirect URI.
2. Authentication > Advanced settings > **Allow public client flows: Yes**. Save.
3. API permissions > Add > Microsoft Graph > **Delegated**: `Mail.Read`, `Calendars.Read`, `User.Read`, `offline_access`. Grant admin consent.
4. Copy the **Application (client) ID** and **Directory (tenant) ID**.

No client secret is created, and delegated permissions can only reach the mailbox of whoever signs in. (Application permissions would reach every mailbox in the tenant, which is why they are not used.)

### 2. Install

Needs Python 3.11 or later.

```bash
git clone -b claude/relaxed-hypatia-xk5k4r https://github.com/daniejacobs-prog/starkhorn-delivery-sandbox.git
cd starkhorn-delivery-sandbox/mail-index
python3 -m venv ~/.mailindex-venv
~/.mailindex-venv/bin/pip install .
mkdir -p ~/bin && ln -sf ~/.mailindex-venv/bin/mailindex ~/bin/mailindex   # ~/bin must be on your PATH
mailindex init
```

### 3. Configure

Edit `~/Library/Application Support/StarkhornMailIndex/config.toml`: the two IDs, your addresses (including client-tenant addresses whose mail is copied into this mailbox), priority folders, customers with their folders, domains and weights, and any key people.

### 4. Store the Anthropic API key in the Keychain

```bash
security add-generic-password -s mailindex-anthropic -a api -w
```

### 5. First run

```bash
mailindex login                 # device code: open the link, enter the code, sign in
mailindex sync                  # every folder, attachment and the calendar window; resumable
mailindex analyse --limit 20    # a small sample at standard prices: check the quality on the board
mailindex open                  # opens the dashboard
mailindex backfill --dry-run    # cost estimate for everything else
mailindex backfill              # submit the backlog at half price
mailindex install-launchd --load
```

The scheduled job (`mailindex run`, every 30 minutes) syncs, collects finished batches, analyses the last 7 days of mail within the daily cap and replans. Each stage is isolated, so one failure does not stop the others. A notification with the brief arrives at 07:40 on weekdays. If `mailindex status` ever shows older mail queued (for example after a batch expired), run `mailindex backfill` again.

## Commands

| Command | Purpose |
|---|---|
| `init` | Create the data folder and config |
| `login` | Sign in to Microsoft 365 |
| `sync` | Ingest mail, attachments and calendar; replan. No model calls |
| `analyse [--limit N] [--dry-run]` | Analyse queued mail now at standard prices |
| `backfill [--dry-run]` | Submit the whole backlog to the Batches API at half price |
| `collect` | Collect finished batches (the scheduled run does this too) |
| `run` | The scheduled job (recent mail only; older mail goes to `backfill`) |
| `brief [--notify]` | Print the daily intelligence brief |
| `serve` / `open` | Run the dashboard / open it in your browser |
| `status` | Counts, spend today, folder errors, recent runs |
| `install-launchd [--load]` | Schedule runs, the brief and the dashboard |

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

## Development

```bash
pip install -e ".[test]"
pytest
```

Tests use fictional data and fake Graph and Claude clients; they make no network calls.
