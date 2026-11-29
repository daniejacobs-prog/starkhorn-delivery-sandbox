# mailindex

A local mail index for one Microsoft 365 mailbox. It pulls every email into a
SQLite database on your Mac, identifies the customer, category and actions in
each one, and shows open work on a kanban board at `http://127.0.0.1:8765`.

Nothing leaves the Mac except two kinds of call: Microsoft Graph, to read your
mail with your own delegated sign-in, and the Claude API, which reads each
email once to extract its actions.

## What it does

| Stage | How | Model call? |
|---|---|---|
| Sync | Graph delta queries per folder. The first run pulls everything; later runs pull only new, changed, moved or deleted mail. | No |
| Customer | Folder rule first (e.g. folder `Client A` = Client A), then sender and recipient domains, then "internal" if only your own addresses. Anything still unknown gets a model-suggested organisation, marked "(suggested)" on the board. | Only as fallback |
| Noise | Senders matching `noreply`, `newsletter` and similar are filed as notifications and never sent to the model. Planner due-date notices are kept. | No |
| Extraction | Category, one-line summary, and every action: my action, needs reply, assigned to others, risk, decision. Each has an owner, due date, priority (P1 to P3), confidence, a supporting quote and, where useful, a suggested reply or chase. | Yes, once per email |
| Auto-close | A "needs reply" card moves to Done when you reply in the same thread. Cards you have moved yourself are never touched. | No |
| Board | To do, In progress, Waiting on others, Done (last 14 days). Filter by customer, priority, type, category or text. Drag cards between columns. Decisions are kept in a separate register. | No |

## One-off setup (about 20 minutes)

### 1. Register the app in your Microsoft 365 tenant

In the Entra admin centre (entra.microsoft.com), signed in to the tenant that holds the mailbox:

1. App registrations > New registration. Name it `Mail Index`, single tenant, no redirect URI.
2. Authentication > Advanced settings > **Allow public client flows: Yes**. Save.
3. API permissions > Add > Microsoft Graph > **Delegated**: `Mail.Read`, `User.Read`, `offline_access`. Grant admin consent.
4. Copy the **Application (client) ID** and **Directory (tenant) ID** from the Overview page.

No client secret is created. The app can read only the mailbox of whoever signs in.

### 2. Install on the Mac

Needs Python 3.11 or later (`brew install python@3.12` if `python3 --version` is older).

```bash
git clone -b claude/relaxed-hypatia-xk5k4r https://github.com/daniejacobs-prog/starkhorn-delivery-sandbox.git
cd starkhorn-delivery-sandbox/mail-index
python3 -m venv ~/.mailindex-venv
~/.mailindex-venv/bin/pip install .
mkdir -p ~/bin && ln -sf ~/.mailindex-venv/bin/mailindex ~/bin/mailindex   # ensure ~/bin is on your PATH
mailindex init
```

`init` creates `~/Library/Application Support/StarkhornMailIndex/` (owner-only access) and a `config.toml` there.

### 3. Configure

Edit `config.toml`: tenant and client IDs, your name and every address that is you (including client-tenant addresses whose mail is copied into this mailbox), your own domain, and one `[[customers]]` block per customer with its folders and domains.

### 4. Store the Anthropic API key in the Keychain

```bash
security add-generic-password -s mailindex-anthropic -a api -w
```

It prompts for the key, so it never appears in your shell history. `ANTHROPIC_API_KEY` in the environment also works for manual runs.

### 5. First run

```bash
mailindex login                       # device code: open the link, enter the code, sign in
mailindex sync                        # pulls the whole mailbox; first run can take a while
mailindex extract --dry-run           # shows how many emails and the estimated cost
mailindex extract --since-days 30     # analyse the last 30 days first
mailindex serve --open                # opens the board
```

Widen `--since-days` once you are happy with the quality and cost. Extraction asks for confirmation above USD 5 unless you pass `--yes`.

### 6. Keep it running

```bash
mailindex install-launchd --load
```

This adds two LaunchAgents: one runs `mailindex run` (sync, extract, auto-close) every 30 minutes, and one keeps the board up. Logs are in `~/Library/Application Support/StarkhornMailIndex/logs/`. To remove them:

```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/uk.co.starkhorn.mailindex.run.plist
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/uk.co.starkhorn.mailindex.web.plist
```

## Commands

| Command | Purpose |
|---|---|
| `mailindex init` | Create data folder and config |
| `mailindex login` | Sign in to Microsoft 365 |
| `mailindex sync [--full]` | Pull new and changed mail (`--full` ignores saved delta links) |
| `mailindex extract [--since-days N] [--limit N] [--dry-run] [--yes]` | Analyse pending mail |
| `mailindex run` | Scheduled job: sync, extract (configured window, max 500 per run), auto-close |
| `mailindex serve [--open]` | Start the board |
| `mailindex status` | Counts and recent runs |
| `mailindex install-launchd [--load]` | Schedule runs and keep the board up |

## Security and data handling

- **Data stays local.** The database and config live in your user Library folder with owner-only permissions. Keep FileVault on.
- **Least privilege.** Delegated `Mail.Read` only: no send, no write, no access to other mailboxes.
- **Secrets in the Keychain.** Microsoft tokens (via MSAL) and the Anthropic key are stored in the macOS Keychain, not in files.
- **Board is local-only.** It binds to 127.0.0.1, rejects requests addressed to any other host name (blocks DNS-rebinding attacks), and every change needs a per-launch token, so other websites open in your browser cannot read or alter it. Email text is always rendered as text, never as HTML.
- **Model calls.** Each analysed email is sent once to the Claude API. Under Anthropic's commercial terms API inputs are not used for training by default; confirm this fits each client's data terms before widening the window to their mail.
- **Deletions follow the mailbox.** Mail deleted in Outlook is marked deleted on the next sync. Its cards stay on the board, flagged "source deleted", until you close them.

## Development

```bash
pip install -e ".[test]"
pytest
```

Tests use fictional data and fake Graph and Claude clients; they make no network calls.
