# Plaid plan

## Goal

Let the household's iPhone and Mac apps link and repair banks through Plaid, the same as the web Banks page:
read-only transactions, balances and liabilities for a self-hosted household finance app.
(workflow_id: wf_04e2fe96a503deca)

## Scope

- Products (SELECT-005, LIAB-007, INV-015, confirmed with the developer):
  - `transactions` in `products`: spending, income and daily balances, the core of the app.
  - `liabilities` in `additional_consented_products`: card and loan balances, rates and due dates
    (`/liabilities/get` is called after each sync).
  - `investments` in `additional_consented_products`: consented up front so holdings can be added later
    without a re-consent round trip (CONV-011); billed only once `/investments/*` is called, which the app
    does not do yet.
- Rejected: `balance` (no real-time balance feature; balances come free with transactions, BAL-001/002),
  `auth` and `identity` (no money movement and no ownership checks), Recurring Transactions add-on (the app
  finds recurring charges itself; TXN-016).
- Platform: Python (Starlette) server with the `plaid` SDK; SwiftUI app for iOS and macOS; the web page uses
  Plaid Link for the web.
- Environment: each household runs its own server with its own Plaid keys (`PLAID_ENV`, sandbox or production).
- Countries: `PLAID_COUNTRIES` (default US). Banks outside the US and Canada are out of this plan's scope
  (SELECT-013); European and UK households use Enable Banking instead.

## How the apps link a bank (decisions made)

- **Hosted Link, not LinkKit** (OAUTH-007, IOS-003): LinkKit's OAuth return needs a universal link on the
  server's own domain, with an apple-app-site-association file naming the app's team. A published app
  can't have one for every self-hosted server, and there is no LinkKit for macOS. Hosted Link is opened in
  `ASWebAuthenticationSession` (an out-of-process browser, as Plaid's Hosted Link guide recommends), never in
  a web view. Confirmed with the developer: the apps may do everything an owner can.
- `hosted_link.completion_redirect_uri = rexbank://bank-done`: a custom scheme, which Plaid allows for this
  field (no Dashboard registration). Plaid calls it whether the person finished or gave up, so it is not a
  success signal.
- No top-level `redirect_uri` and `is_mobile_app` false for app sessions: both would need a universal link.
  Plaid's hosted page does the bank's OAuth sign-in in the browser. App-to-app OAuth (a bank's own app) is
  therefore not available from the apps (OAUTH-011); the browser path is what most people use anyway.
- Endpoints (GUIDE-020, defaults proposed and recorded here):
  - `POST /api/link/hosted` `{item_id?}`: creates the link_token server-side (GUIDE-003), stores it with the
    person who started it in `plaid_hosted`, and returns only a random session id and the Hosted Link URL
    (DATA-002). With `item_id` it is update mode (ITEM-003): no products, the existing access token.
  - `POST /api/link/hosted/finish` `{session}`: only the person who started the session can finish it. Calls
    `/link/token/get` once (the documented way without a webhook receiver; no polling loop, PITFALL-005)
    and reads `link_sessions[].results.item_add_results[].public_token`. A new link runs the duplicate
    check by `institution_id` before exchanging (ITEM-011), then exchanges and stores the access token
    before anything else (GUIDE-013/015). A repair exchanges nothing and clears the item's error.
  - The web's `/api/exchange` and the app's finish share the same link and repair code.
- Logging: link_session_id and request_id only, never tokens (GUIDE-006).
- Freshness (WEBHOOK-005, CHECK-014): the scheduled daily sync stays the way new transactions arrive, accepted by
  the developer on 2026-12-12 as the stopgap. Webhooks need a public receiver every household would have to set
  up, so they come later as an option (human task below).

## Human tasks

For whoever runs a RexBank server with Plaid (each household has its own Plaid account):

| Task | Why it matters | Where | State |
|------|----------------|-------|-------|
| Production access, with `transactions`, `liabilities` and `investments` enabled for each country in `PLAID_COUNTRIES` | Without them, creating a link fails with INVALID_PRODUCT | https://dashboard.plaid.com/settings/team/products | per server (TASK-007) |
| Register `https://<your server>/link/oauth-return` as an allowed redirect URI | OAuth banks (Chase and others) on the **web** page | https://dashboard.plaid.com/developers/api | per server (needed for web only) |
| Company profile and data-security questionnaire | Gate OAuth banks such as Chase in production; can't be read by the tools | https://dashboard.plaid.com/settings/company | cannot_verify (TASK-006) |
| Add an optional webhook receiver (`SYNC_UPDATES_AVAILABLE`, item errors) with JWT verification, and let a server opt in | Fresher data without waiting for the daily sync; catches broken logins sooner | code, then each server's `/link/token/create` `webhook` field | needs_human (planned; daily sync accepted as stopgap) |
| Data Transparency Messaging / use case set up | Link creation fails with INVALID_LINK_CUSTOMIZATION without it | https://dashboard.plaid.com/link/data-transparency-v5 | cannot_verify |

## Implementation checklist

- [x] `sources/plaid.py`: shared link options; `investments` added to `additional_consented_products`;
      `create_hosted_link`, `hosted_outcome`
- [x] `db.py`: `plaid_hosted` table
- [x] `server.py`: `/api/link/hosted`, `/api/link/hosted/finish`, shared `_bank_linked` / `_bank_repaired`
- [x] `smoke/app_banks.py`: stubbed checks of both endpoints (ownership, open/exited/done, duplicate refused
      before exchange, repair exchanges nothing, link_token never sent to the app)
- [x] Apps: Banks screen opens the URL in `ASWebAuthenticationSession` with callback scheme `rexbank`, then
      calls finish (retried briefly while still open; an unfinished session is asked about again when Banks
      opens, within the server's hour)
- [ ] Sandbox run against a real Plaid sandbox (user_good / pass_good, and Platypus OAuth Bank ins_127287)

## Acceptance

- Round 1 (server part only): FAIL, as expected at this point. Passed: server-side link token with minimal
  products, server-side exchange, no secrets exposed, update-mode repair, cursor sync with added/modified/removed,
  human tasks listed, self-review, endpoints answered real requests (stubbed Plaid). Failed: CHECK-008 (no sandbox
  run yet), CHECK-012 and CHECK-015 (the apps' Banks screen isn't built, so the journey can't be finished),
  CHECK-014 (freshness comes from the daily scheduled sync, not webhooks; since accepted by the developer as the
  stopgap, with the webhook receiver recorded as a task).

- Round 2 (2026-12-12, with the apps' Banks screen): FAIL on CHECK-008 and CHECK-015 only: no run against a
  real Plaid sandbox yet (no sandbox keys on the development Mac), so linking from the app is verified only with
  stubbed Plaid responses (smoke/app_banks.py, 20 checks) and the app screens against a demo server (iPhone UI
  test). Everything else passed, CHECK-014 by the accepted daily-sync stopgap. To close: the sandbox steps below,
  on two personas, including Platypus OAuth Bank.

## Maintenance

This integration is maintained with the Plaid MCP; this file is its durable state. Agents working in this
repository: consult build_guidance before modifying any Plaid-touching code, and re-run
build_check_acceptance before reporting such a change as working. The acceptance above applies only to the
code as it was verified; later changes invalidate it.

## How to test

### Link a bank from the app (sandbox)

1. Run a server with sandbox keys: `PLAID_ENV=sandbox` and `PLAID_CLIENT_ID` / `PLAID_SECRET` in `.env`.
2. Pair the app, open **Banks and devices** (More, or the Mac's sidebar), then **Add accounts**, **Link a bank**.
3. In the sheet, pick any bank and sign in with `user_good` / `pass_good`.
4. The sheet closes, the app says the bank was added, and its accounts appear after the first sync.

### Repair

1. In the sandbox, put an item into the error state (`/sandbox/item/reset_login`).
2. In the app, press **Repair** on that bank and sign in again. The problem clears; no second bank appears.

## Open questions

- Webhooks: none are registered today; the server learns how a Hosted Link session ended from
  `/link/token/get` when the app's sheet closes. A `SESSION_FINISHED` receiver (with JWT verification,
  WEBHOOK-003/004) would also catch a session whose app was closed mid-way.
- Whether OAuth banks complete inside Hosted Link without a `redirect_uri` must be confirmed in the sandbox
  with Platypus OAuth Bank before relying on it in production.
