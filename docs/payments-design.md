# Design: paying bills from the app (not built)

Status: **a design, not a feature.** Nothing in this document exists in the code. Today RexBank cannot move money: its bank access is read-only, and a bill reminder only opens the payee's own pay page. This page says how paying from the app could be added later without weakening that, so the decision and the review can happen before any code is written.

If you are looking for what the app protects against today, read `threat-model.md`.

## Goals and non-goals

Goals:

- Let a household pay a short list of known payees (a mortgage, a utility, a card) from an account the app can already see, after a deliberate approval.
- Keep every way a payment can start, change or be approved narrow, logged and easy to switch off.
- Make the worst case small and bounded, even if a session, a device token or the server is compromised.

Non-goals:

- Sending money to new people, international transfers, scheduled automatic payments, or anything that looks like a bank. The app never holds money; a provider moves it.
- Letting any AI feature (the Ask tab, the monthly review, category suggestions) start, edit or approve a payment. Those never get a payment tool.

## Rules that do not bend

1. **Off by default, and gone when off.** `PAYMENTS_ENABLED` is unset by default. With it unset the payment routes do not exist (404), the pages show nothing about payments, and the provider credentials are never read.
2. **A session alone can never authorize a payment.** Being signed in, even recently, is not approval. Every payment needs a fresh approval step described below.
3. **No device token can approve, create or change a payment.** `BearerGate` already blocks every route a token isn't listed for; payment routes are never listed. A paired app may show a payment's status and pass the person to the web page to approve it.
4. **The server decides what is being approved.** The approval screen is drawn from the stored payment record, never from values the browser sends back, and the approval is bound to a hash of that record. Any change to payee, account, amount or date voids it.
5. **Two keys for anything that moves money.** A person with the sign-in step-up *and* a second household member, when the household has one (see "Approval"). A one-person household uses step-up plus a delay.
6. **Small, fixed limits that the app enforces, not the provider alone.**
7. **Money-moving credentials are separate from read-only ones.** They live in their own secret-store entries, are never in the environment of the review agent (`review_env` already strips anything named like a key or token) and are not readable by the chat tools.
8. **Everything is audited and the household is told**, without amounts in phone alerts (alerts already carry none by default).

## What is stored

New tables, created only when payments are enabled:

| Table | Holds |
|---|---|
| `payees` | id, display name, the provider's reference for the destination (never a full account number in our database where the provider can hold it), kind (bill, loan, card), `pay_url` fallback, `created_by`, `confirmed_at`, `first_payable_at` (the cooling-off end), `identity_hash` (changes if the destination changes) |
| `payments` | id, idempotency key, payee id, source account id, amount in minor units, currency, requested date, `requested_by`, status, `record_hash`, provider reference, created/updated |
| `payment_approvals` | payment id, approver, kind (`stepup` or `second`), the `record_hash` approved, the TOTP step used, created |
| `payment_limits` | per-payment cap, daily cap, monthly cap, currency; changeable only by an owner with step-up, with a delay |

Statuses: `draft` → `awaiting_approval` → `approved` → `submitted` → `settled`, or `cancelled` / `expired` / `failed` / `refused`. Only forward moves are allowed, each one is an audit event, and `submitted` can only follow `approved` with an unexpired, matching approval.

## Payees: an allow-list that is slow to change

- Only payees on the list can be paid. There is no "pay this account number" box.
- Adding a payee, or changing where an existing one points, needs an owner with step-up, is audited, and alerts everyone in the household.
- A new or changed payee has a **cooling-off period** (default 24 hours) before the first payment. Changing the destination restarts it. This is the main defence against a stolen session adding an attacker's account and paying it at once.
- Payees can be seeded from what the app already knows (loan payees in the household's sorting rules, recurring bills), but the person still confirms each one.

## Starting a payment

A payment starts only from a person using the web app: a button on a bill reminder or on the Banks/Debts view that creates a `draft` for a listed payee. The amount is chosen by the person (the bill's amount is a suggestion, never filled in silently), from an account the person owns or is allowed to use.

Reminders can *propose* ("Mortgage is due on the 1st, review and pay") but a reminder never creates a payment by itself and its notification carries a link to the draft, not an amount. Merchant names and memos from bank data are untrusted text; they are shown escaped and never decide a payee, an amount or an account.

## Approval

An approval is two separate things, both required for a household with two or more people able to approve; a one-person household needs the first plus the delay in the last bullet.

1. **Step-up by the requester.** A fresh authenticator code (a code that has not been used for any sign-in or earlier approval; `check_totp(..., after_step=...)` already refuses reuse) entered on a screen that shows payee, account, amount and date from the server record. The approval row stores the `record_hash` and the TOTP step. A passkey (when added) can replace the code, with the same binding.
2. **A second person.** A different household member (owner or member, never a viewer, never the same person) opens the draft, sees the same server-drawn details and approves with their own step-up. This is what stops one stolen account from paying out alone.
3. **Expiry.** An approval is good for 30 minutes and for exactly the record it was given for. Editing the draft, or waiting, means starting again.
4. **One person only?** The payment waits a configurable delay (default 1 hour) after step-up, the household is told, and any owner can cancel during it. The limits below are also lower by default.

Not accepted as approval: the session cookie, a device token, a remembered device, a click on a notification, or anything the model produced.

## Limits

Defaults are deliberately low and are enforced in the app before anything reaches the provider:

- Per payment and per day and per month caps, in the household currency.
- A cap on how many payments can be `awaiting_approval` or `approved` at once.
- A cap on new payees per week.
- A payee's first payment is held to a lower cap than later ones.

Raising a limit needs an owner with step-up and takes effect after a delay, with an alert. Lowering one is immediate.

## Providers

Moving money goes through an adapter, the same idea as `sources/`:

```
class PaymentProvider:
    def link_payee(self, payee) -> reference        # provider-side destination
    def quote(self, payment) -> checks              # does the provider accept it
    def submit(self, payment, idempotency_key) -> provider_reference
    def status(self, provider_reference) -> state
    def cancel(self, provider_reference) -> bool
```

- The adapter is handed an approved payment and nothing else. It cannot read other tables.
- `submit` always sends the idempotency key, so a retry after a timeout cannot pay twice. A payment in doubt (`submitted` with no answer) is never retried automatically: it is reconciled against the provider first, and a person decides.
- A built-in **dry-run provider** records what would have been sent and sends nothing. It is the default whenever payments are enabled until a real provider is configured.
- Candidates for a real provider, to evaluate when there is demand: Plaid Transfer (US, needs Plaid's approval and a separate product agreement), or a bank's own payments API. Each household would use its own credentials; the project does not run a payment service.
- The read-only bank connection and the payment connection are different credentials, so losing one does not give the other.

## After a payment

- The provider's confirmation and, later, the matching line from the bank feed are paired by the classifier so the payment is not counted twice (the same technique as the transfer and card-payment passes in `classify.py`).
- Failures and returns notify the household and move the payment to `failed`, with the provider's reason shown in plain words.

## Switching it off

- `PAYMENTS_ENABLED` unset disables everything, including pending approvals.
- An owner can **pause payments** from the page with one click (no step-up needed to stop things); resuming needs step-up.
- Payments pause themselves on anything unusual: a sign-in from a new device, a wrong approval code, a limit being hit, an unexpected provider answer, or a sync that finds a payment the app did not make. The household is told why.

## Audit and alerts

Every state change is a `security_events` row (the Banks page already lists them): `payee_added`, `payee_changed`, `payment_drafted`, `payment_approved`, `payment_second_approved`, `payment_submitted`, `payment_cancelled`, `payment_failed`, `limits_changed`, `payments_paused`. Phone alerts go out for each, **without amounts** (the amount appears only on the approval screens). Rows never store account numbers, codes or tokens.

## What each attack gets

| Attacker has | Can do | Cannot do |
|---|---|---|
| A signed-in session | Draft a payment to an existing payee, start an approval | Approve it without a fresh code, add a payee and pay it the same day, exceed limits |
| A session and the authenticator code | Pass the first step | Pass the second person; a one-person household still waits the delay and can be cancelled |
| A device token | Read status | Create, change or approve anything |
| A malicious bank-data string or AI output | Be displayed, escaped | Choose a payee, amount or account, or approve |
| The server (root, `.env`, database) | Everything the server can do, including the provider call | (Out of scope for the app; the provider's own limits, the cooling-off and the pause rules reduce the damage, and `threat-model.md` says so plainly) |

## Tests that must exist before any code is enabled

- With the flag unset, no payment route, table, page text or credential is touched.
- A token of any scope, and a cookie alone, are refused on every payment route.
- An approval cannot be reused, replayed after an edit, used after expiry, or given for a different record; the same TOTP step cannot approve two things.
- The requester cannot be their own second approver; a viewer cannot approve.
- Limits are enforced across drafts at the same moment (concurrency), and an idempotent retry creates one payment.
- A changed payee restarts cooling-off; a payee cannot be paid inside it.
- Text from transactions containing HTML, instructions or payee-like strings changes nothing.
- No payment tool exists in `chat.TOOLS`, none is allowed in `REVIEW_ALLOWED`, and `review_env` still hides every payment credential.
- Alerts and audit rows contain no amounts or secrets.

## Rollout

1. **8a (exists):** reminders deep-link to the payee's own pay page.
2. **8b:** payee list, drafts and the approval flow against the dry-run provider only. Everything is real except the send.
3. **8c:** a real provider in its sandbox.
4. **8d:** live, with tiny limits, one household, and a written review against this document first. Raise limits only after weeks of reconciling cleanly.

Each step is its own release, and 8b to 8d need a separate security review (the same phased audit used for the rest of the app) before they are switched on.

## Open questions

- Which provider, if any, is worth supporting; this depends on who wants it and where they live.
- Whether the second approval should be optional per household or always required once there are two members.
- Whether to support passkeys first, so the step-up is a device check and not a typed code.
- What a household in a different country needs (payment rails, rules on who may initiate transfers). The design above is provider-neutral but only reasoned about for single-currency, single-country households.
