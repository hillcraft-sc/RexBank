# Open banking (EU and UK): provider decision

Status: December 2026. `sources/enablebanking.py` is built and tested against a faked API only; it has not been tried with a real Enable Banking application. Re-check the vendor pages
before relying on any price or access rule; several facts below come from secondary
sources and are marked.

## What the app needs

Read-only account and transaction access for one household, run by that household on
their own server. No payments through the provider. No business or hosted service.

## Options

| Provider | Self-serve live access to your own accounts? | Notes |
|---|---|---|
| **Enable Banking** | Yes, free. A production app can be activated in "restricted" mode by linking your own accounts. Described as for evaluation or individual non-commercial use. | REST only, no official SDK. JWT (RS256) signed with a key pair you generate. Chosen. |
| GoCardless Bank Account Data (ex-Nordigen) | Reported closed to new signups since mid-2025 (secondary sources, one conflicting). | Existing users continue. Actual Budget and Firefly III still document it for people who already have keys. Check GoCardless's own site before ruling it out for good. |
| Tink, TrueLayer, Yapily | Free sandboxes only. Live access means a sales conversation and a contract. | Built for companies, not households. |
| Teller | 100 free live connections reported. | US only, so no help for EU/UK. |

## Why Enable Banking

- It is the only one with a documented free path for an individual to connect their own
  accounts, which matches "each household runs their own copy".
- Firefly III's importer already supports it, so there is a working precedent for a
  self-hosted tool.
- Each household registers its own Enable Banking application (their own key pair, their
  own linked accounts). The project never holds anyone's credentials or needs a contract.
  Enable Banking says applications can't be offered to the public without a contract, so
  the project must not ship a shared application key.

## Facts to design around (from Enable Banking's own docs)

- Auth: `Authorization: Bearer <JWT>`; header `kid` is the application id, `alg` RS256 only,
  claims `iss=enablebanking.com`, `aud=api.enablebanking.com`, `iat`, `exp` (at most 24 h).
  The private key is a secret: keep it in the secret store, never in the page or the DB in
  clear text.
- Flow: `POST /auth` (aspsp name and country, state, redirect_url, access.valid_until) returns
  a URL for the person to open at their bank. The bank sends them back to our redirect URL with
  `code` and `state`. `POST /sessions` with the code returns the session and its accounts.
  Account uids are shown once, so store them at that moment.
- Consent lasts until `valid_until`, at most the bank's maximum (usually 180 days). Then the
  person must authorize again. Re-authorizing gives new account uids; match old to new
  with `identification_hash`. We need a "renew by" date on the Banks page and an alert,
  like the existing Plaid consent-expiry one.
- Transactions: `GET /accounts/{uid}/transactions` with `date_from`, `date_to`,
  `continuation_key` paging, and `strategy=longest` for the first fetch (many banks give only
  90 days a little after authorization, most give a year or more).
  Amount is an unsigned string plus `credit_debit_indicator` (`CRDT` money in, `DBIT` out).
  Status `BOOK` is posted, `PDNG` pending.
- Ids: `entry_reference` is the best key but is not globally unique, can be missing, and
  is often absent for pending rows. `transaction_id` is unstable. Plan: use `entry_reference`
  per account when present, else a hash of the row, and replace pending rows on each sync
  (the same approach as SimpleFIN).
- Limits: many banks allow about 4 unattended fetches a day. A 429 means wait about 6 hours.
  Sending the person's own IP and user-agent headers marks a fetch as user-initiated and lifts
  that limit, so use them only for "Sync now" clicks, never for the scheduled sync.

## Not found yet (check before building)

- Redirect URL rules in restricted mode: are `http://localhost`, a LAN address or a
  non-HTTPS address accepted? This decides whether a household with no public HTTPS address
  can use it. Test this first with a free sandbox or restricted application.
- The terms page could not be read; confirm the wording on free, personal and evaluation use.
- Country coverage (the supported-bank list comes from `GET /aspsps?country=`).
- Whether restricted mode has a cap on linked accounts (none stated).

## What was built

Because the redirect rules are unknown, the connection works both ways: the normal redirect to
`PUBLIC_URL/bank/callback`, and a paste-back box on the Banks page for when the browser can't
open that address (a LAN-only install, for example). Both end in the same `finish()` step.
The app makes the key and certificate itself (4096-bit RSA, private key in the secret store).

## Original plan

1. Register a restricted production application with a throwaway test account and answer the
   unknowns above, especially redirect URLs.
2. If redirects work for typical self-hosted addresses, build `sources/enablebanking.py`
   with the same shape as `sources/simplefin.py`: connect (bank picker, redirect, session),
   sync (one request set per account, paging), renew, disconnect, tests with a faked HTTP layer.
3. If they don't, the fallback is a copy-paste flow: the person opens the bank URL, then
   pastes the final redirect address back into the app.
