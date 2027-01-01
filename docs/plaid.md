# How the Plaid integration works

The app reads accounts through Plaid. It is read-only: it never initiates payments
or transfers, and it asks for the minimum products below.

## Products

| Product | Slot | Why |
|---|---|---|
| transactions | `products` | Spending, income, cash flow (730 days requested at link) |
| liabilities | `additional_consented_products` | Credit-card statement balance, due date, APRs; called only on items with credit accounts |

No Auth, Transfer, Identity or add-ons (no recurring/refresh endpoints). US
institutions only for now.

## Flow

- A link token is created server-side per request (`fin.create_link_token`), in new
  or update mode.
- The public token is exchanged immediately, server-side. The access token is
  stored encrypted (Fernet, `TOKEN_ENCRYPTION_KEY`) in `item_tokens` (container) or
  the macOS Keychain (local use). It never reaches the browser, the logs or the repo.
- Duplicate institutions are refused before exchange (use Repair instead).
- `ITEM_LOGIN_REQUIRED` makes the Banks page show "needs repair", which opens update
  mode (no products, no re-exchange).
- `/transactions/sync`: all pages are buffered, then data and cursor are written in
  one transaction; it restarts from the starting cursor on
  `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION`; added, modified and removed
  transactions are all applied.
- Logs carry `request_id` and `link_session_id`, never tokens.

## Design decisions

- **Freshness: a daily scheduled sync plus "Sync now", no webhooks.** A webhook
  receiver would have to be reachable from the internet without the sign-in, which
  is a larger attack surface than a household dashboard needs. If near-real-time
  data is ever wanted, add a public `/plaid/webhook` route that verifies Plaid's
  JWT signature.
- **Routes:** `/` dashboard, `/banks` linking and repair, `/link/oauth-return` OAuth
  resume, `/api/*` JSON (session and CSRF), `/auth/*` OpenID Connect sign-in,
  `/healthz` open.
- **Access:** everyone who can sign in has full access. Use `ALLOWED_GROUPS` or your
  provider's application assignment to control who that is.

## Setting up Plaid

1. Create a Plaid account. Signed in as the server's admin, paste its client ID and Production
   secret on the Server admin page (Paid services) or in the setup steps; the app checks them with
   Plaid and keeps them encrypted. Or put `PLAID_CLIENT_ID` and `PLAID_SECRET_PRODUCTION` (or the
   sandbox secret with `PLAID_ENV=sandbox`) in `.env`, which wins.
2. Sandbox needs nothing else (a step-by-step check is in [plaid-sandbox-check.md](plaid-sandbox-check.md)). Real banks need Plaid's Production access, which Plaid
   approves per application.
3. To let OAuth banks (Amex, Capital One, ...) link from a phone browser, register
   `PUBLIC_URL/link/oauth-return` under Plaid Dashboard, Developers, API, Allowed
   redirect URIs, then set `PLAID_REDIRECT_URI` to the same address.
