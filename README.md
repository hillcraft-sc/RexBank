# RexBank

A household finance dashboard and advisor that you run yourself. It reads your
accounts (read-only: Plaid, SimpleFIN, European/UK open banking, or files you import), works out what every transaction really
means, and shows where the money goes, what is coming up, how your goals are
doing, and answers questions in plain English. Nothing in it can move money.

> **Status:** early release. The Taxes tab covers the US only, and the iPhone and Mac apps aren't in the App
> Store yet. Expect rough edges. RexBank is a personal-finance tool, not a bank: it never holds or moves money.

Website, support, privacy and accessibility pages: <https://rexbank.hillcraft-sc.com>.

## Install

You need a machine with Docker that stays on (a home server, a NAS, a Raspberry Pi 4 or 5, a small cloud server;
x86 or ARM, 1 GB of memory). Nothing to build: it runs the ready-made image `ghcr.io/hillcraft-sc/rexbank`.

```sh
mkdir rexbank && cd rexbank
curl -fsSLO https://raw.githubusercontent.com/hillcraft-sc/RexBank/main/install/compose.yml
curl -fsSL https://raw.githubusercontent.com/hillcraft-sc/RexBank/main/.env.example -o .env && chmod 600 .env
docker compose up -d
docker compose logs finances | grep "first-run setup"    # the one-time link for your first account
```

Then open that link, create your account, and add your accounts on the Banks page. The
[install guide](docs/install.md) goes on from there: an HTTPS address, the optional settings, inviting people,
backups and updating. To update later: `docker compose pull && docker compose up -d`.

## What it does

- **Spending, income and cash flow** without double counting: transfers between
  your own accounts, card payments, PayPal/Venmo funded from your bank, and
  reimbursed work expenses are recognized and kept out of the totals.
- **Budgets, goals, forecast and alerts**: monthly category budgets, savings and
  payoff goals, a cash forecast that warns before checking runs low, and phone
  alerts (through [ntfy](https://ntfy.sh)) for unusual charges, new subscriptions,
  price increases and card due dates.
- **Ask tab**: an AI assistant that answers from your own data with read-only
  tools, picks the cheapest model that can answer, and stops at a monthly spending
  cap you set. You choose the AI: Claude, ChatGPT, Gemini, any OpenAI-compatible
  service, or a model on your own computer (Ollama, LM Studio). Off until you turn it on.
- **Monthly written review**: the same AI writes an advisor report from your data.
- **Kakeibo, score and quarterly reviews**: a monthly plan and intention in the Japanese
  household-ledger style, a 0-100 money score that shows its working, savings plans
  toward a date, and a quarterly review of plan against what happened.
- **Subscriptions**: a list you keep by hand of everything billed on a schedule (streaming, a phone plan, lawn care), checked against bank charges, with review and renewal reminders.
- **Reminders**: bills, the weekly reflection, month-end and quarterly reviews, with quiet hours.
- **Taxes tab**: a yearly summary of income and possibly deductible items, as CSV.
- **Private by design**: your data stays in a SQLite file on your machine. Bank
  access tokens are encrypted, pages run under a strict content-security policy,
  sign-in is the app's own accounts (password plus authenticator code) or your OpenID
  Connect provider, with server-side sessions, and the database can be encrypted
  at rest (`docs/encryption.md`).

## What you need

- Docker and Docker Compose.
- Optional: a [Plaid](https://plaid.com) account with API keys (the free Sandbox lets you
  try it with fake data; real banks need Plaid's Production access).
- Nothing for sign-in: the app keeps its own accounts (email, password and an
  authenticator-app code, with owner, member and viewer roles). If you already run an
  OpenID Connect provider (Authentik, Authelia, Keycloak, ...) you can use that instead.
- A Plaid account is optional: you can import bank files, use SimpleFIN, or connect
  European and UK banks instead.
- Optional: an AI service for the Ask tab and the monthly review (a key for Claude,
  ChatGPT or Gemini, or a local model with Ollama or LM Studio: `docs/ai.md`), and an
  ntfy server for alerts.
- HTTPS in front of the app for anything beyond trying it on one machine.

## Quick start

**To run it:** see [Install](#install) above.

**To work on the code**, build it from a checkout:

```sh
git clone <this repository> && cd <folder>
cp .env.example .env && chmod 600 .env     # works as it is; every setting is explained in it
printf 'UID=%s\nGID=%s\n' "$(id -u)" "$(id -g)" >> .env   # the container writes ./data as you
mkdir -p data
docker compose up -d --build
docker compose logs -f                      # watch it start
```

The app listens on `127.0.0.1:8098` only. For HTTPS, either switch on the bundled Caddy
overlay (`compose.caddy.yml`, which gets its own certificate; the steps are at the top of
that file), the Cloudflare Tunnel overlay (`compose.tunnel.yml`, on a private network shared only with cloudflared), or your own proxy.

With the default local sign-in, the first start prints a one-time link in the log:

```sh
docker compose logs finances | grep "first-run setup"
```

Open it to create the first owner account (password plus an authenticator app); then
invite others from the **People** page. With an OpenID Connect provider configured you
sign in there instead. Either way, a short setup then asks who is in the
household, the currency and time zone, and how to add accounts (import a file, connect
through SimpleFIN or Enable Banking, connect with Plaid if its keys are set, or try demo data). More accounts can be added any time on the **Banks** page.

Useful commands:

```sh
docker compose exec finances .venv/bin/python fin.py --env production summary
docker compose exec finances .venv/bin/python fin.py --help
```

## Make it yours

Everything about your household lives in the database, never in the code, and is edited in the app on the
**Household** page (open it from your name at the top right):

| Part | What it holds |
|---|---|
| Household | Shared goals in priority order, how your accounts are used, changes coming up, open questions, home value |
| People | One profile per person: own goals and notes, pay, retirement and benefits, employers and work cards whose expenses are paid back |
| Loans | Balances and rates that banks don't send |
| Advice we've already handled | Decisions on past advice, so it isn't repeated |
| How we count things | Loan payees, merchants in the wrong category, shared bills paid back, rewards cards, payment apps |

Everyone who signs in sees the same profiles, and the Ask tab, the tips and the monthly review use all of them,
whoever is asking. Installs that used `data/household.toml`, `loans.toml` or `profile.toml` have them moved
into the database the first time the app starts (each file is renamed `*.imported`).

Settings such as the app's name (`APP_NAME`), currency and locale (`CURRENCY`, `LOCALE`), spending limits and alert choices are
in `.env`. Back up `data/` and your `TOKEN_ENCRYPTION_KEY`: losing the key means
relinking every bank.

## One household, or several

Out of the box an install is one household, and nothing below changes that. The first account (the setup link
in the log with the app's own accounts; the first sign-in, or `ADMIN_EMAILS`, with an identity provider) is the
server's **admin** and owns that household.

To host others (family, friends) on the same server, an admin opens **Server admin** from the menu under their
name. From there they can:

- **Start a household for someone.** It starts empty, with that person as its owner. With the app's own accounts
  the admin gets a one-time link to send them; with an identity provider it waits for that email's next sign-in.
  Owners invite others into their own household from **People**.
- **Choose who can start one.** *Only people you invite* is the default. With *Anyone who can sign in*, everyone
  your identity provider lets in gets an empty household. With the app's own accounts it puts a "Create an
  account" link on the sign-in page, so anyone who can reach the server can sign up: only use that on a private
  network. A third choice, *Everyone joins the first household* (the old behaviour), is only offered with an
  identity provider.
- **Choose who may use what you pay for.** Plaid, the Ask tab and the monthly review run on your keys. Each can be
  on for every household or only for the ones you tick. `AI_SERVER_MONTHLY_BUDGET` caps the server's AI
  spending on top of each household's `AI_CHAT_MONTHLY_BUDGET`. Bank links a household brings itself (files,
  SimpleFIN, Enable Banking with its own registration) always work.

Each household has its own database and folder under `data/households/`, encrypted with its own key when
`DB_KEY` is set (see [docs/encryption.md](docs/encryption.md)). Its alerts go to its own ntfy topic, set on its
Reminders page: on a shared server the `NTFY_*` settings in `.env` carry only the server's own alerts.

The admin page shows names, people, sizes and AI costs, never anyone's money. Be honest with the people you host:
whoever runs the server holds the keys (the nightly bank sync needs them), so they can technically read every
household. People in several households switch from the menu, and in the iPhone and Mac apps under Settings.
An install from before households existed is moved into household 1 the first time it starts. A backup is made
first, as `data/pre-households-<env>-<date>.db`, and sign-ins and paired apps keep working.

## How it is built

Python (Starlette, uvicorn), SQLite, and hand-written HTML/JS pages with no build
step. Everything shown is derived from the raw transactions on every read, so a
fix to how something is classified applies to all of your history.

| File | Purpose |
|---|---|
| `fin.py` | CLI: `link`, `sync`, `accounts`, `summary`, `dashboard`, `advisor-pack`, `review`, `unlink` |
| `classify.py`, `household_config.py` | What each transaction means; your household's sorting rules |
| `profiles.py`, `household.html` | The household and personal profiles, loans, advice log and sorting rules (the Household page) |
| `insights.py` | Metrics, rule-based insights, loan payoff projections, recurring charges |
| `ai_provider.py` | The one AI connection: the service the admin chose (Claude's API, or OpenAI's for everything else), its settings, prices and errors |
| `chat.py`, `chat_router.py` | Ask tab: the AI with read-only tools; picks a model per question and tracks cost |
| `review.py`, `prompts/review.md` | The monthly written review: the household's summary and these instructions, sent to the AI |
| `ai.py` | Which AI parts are on and ready for a household (server set-up, access, the household's switch); everything else works without it |
| `tidy.py` | Category suggestions for purchases in Other, and category splits |
| `goals.py`, `budgets.py`, `forecast.py` | Goals, monthly budgets, cash forecast |
| `report.py` | The custom report (`/api/report`, the Ask tab's `run_report`): one measure grouped one way over any dates |
| `subscriptions.py`, `subscriptions.html` | The hand-kept Subscriptions list, its check against bank charges, and what the review and renewal reminders ask |
| `kakeibo.py`, `yearly.py`, `raises.py` | The month plan; yearly and other non-monthly bills and their monthly set-aside; saving a chosen share of pay rises |
| `retirement.py` | The retirement projection: retirement-account balances and contributions grown at three rates after inflation, with the 4% rule |
| `taxes.py` | Yearly tax summary with CSV download |
| `smart_alerts.py`, `monitor.py`, `notify.py` | Spending alerts, health checks, ntfy delivery |
| `dashboard.html`, `banks.html`, `help.html`, `link.html` | The pages |
| `server.py`, `jobs.py`, `websessions.py`, `audit.py` | Web app, scheduler, sign-in sessions, security log |
| `apitokens.py` | Per-device tokens, app sign-in and optional one-time pairing codes for the native apps (`docs/api.md`) |
| `db.py`, `secretstore.py`, `keychain.py`, `autokeys.py` | SQLite store (a server database plus one per household); where secrets live; the keys a new install makes for itself |
| `install/` | The ready-made install: `compose.yml` (pulls the image CI publishes) and the optional HTTPS file `compose.caddy.yml` |
| `households.py`, `welcome.html`, `admin.html` | Households on one server: memberships and roles, invitations, sign-up, paid-service access, the one-time move of an older install into household 1; the page for someone not in a household yet; the admins' Server admin page |
| `importer.py` | Apple Card statement import (CSV) |
| `sources/` | Data sources: Plaid, SimpleFIN Bridge, Enable Banking (EU/UK), generic CSV with a column mapping, OFX/QFX, Mint, Monarch and YNAB exports (`migrate.py`), and a demo household |

## Checking changes

There is no test suite yet; `smoke/` holds the security and behavior checks. Run
them with the project's Python:

```sh
for t in smoke/*.py; do FIN_DATA_DIR=$(mktemp -d) .venv/bin/python $t; done
```

None of them calls a real AI service (`smoke/ai_services.py` runs a fake one). For pages, extract the `<script>` blocks and run
`node --check` on them. `CLAUDE.md` has the details for contributors working with
Claude Code.

## Security

This app handles financial data. `docs/threat-model.md` says what it protects against and
what it doesn't, and `docs/backup.md` has an encrypted-backup recipe, and `docs/encryption.md` explains encrypting the database itself. `docs/payments-design.md` is the design for paying bills from the app someday; it is not built. Please report
vulnerabilities privately rather than in a public issue; `SECURITY.md` says how.

## License

GNU General Public License, version 3 or later (GPL-3.0-or-later); see `LICENSE`. Copyright (C) 2026 RexBank contributors.

In short: you may use, change and share it, including running it for yourself or others, but a version you distribute must stay under the same license with its source available.
