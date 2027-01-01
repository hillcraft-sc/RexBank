# API for apps

RexBank's native apps (and any client you write) talk to the server over a small JSON API with a per-device
bearer token. The web pages use the same server with a browser cookie; the two never mix: a request with an
`Authorization: Bearer` header is treated only as that token and never falls back to a cookie.

## Signing in from an app

Ask the server how it wants people to sign in (no sign-in needed):

```http
GET /api/app/config
{"name": "RexBank", "api_version": 2, "signin": "password", "pairing": false}
```

`signin` is `password` (the server has its own accounts) or `sso` (an OpenID Connect provider). `pairing` says
whether pairing codes are switched on. Then use one of these. Each ends with the same answer and a bearer token.

```json
{"token": "rbk_...", "scope": "write", "expires_at": 1798000000,
 "user": {"name": "Pat", "email": "pat@example.com"},
 "server": {"name": "RexBank", "api_version": 2}}
```

The token is shown once: store it in the Keychain. Send `Authorization: Bearer rbk_...` on every later request.
Every sign-in sends the household a notification and appears under Settings > Devices and security, where anyone can remove the device.

**Email, password and authenticator code** (`signin: password`, the default). Same rules as the web form: the
same lockout after 5 wrong tries, the same per-address limit (429), the same security log.

```http
POST /api/app/signin
{"email": "pat@example.com", "password": "...", "code": "123456", "device": "Pat's iPhone"}
```

A wrong email, password or code is always the same 401 `Email, password or code didn't match.`

**Single sign-on** (`signin: sso`). The app opens `GET /auth/app` in the system's secure sign-in sheet
(`ASWebAuthenticationSession`, callback scheme `rexbank`). After the provider signs the person in, the sheet is sent to
`rexbank://signed-in?code=K7QD-4MX2-9PTW`, a one-time code valid for 2 minutes. No web session is created. The app
sends the code to `POST /api/pair`.

**Single sign-on on the Mac** uses the person's own browser instead of the sheet, because browsers such as Brave won't
follow a redirect into another app and several copies of the app can claim `rexbank://`. The app makes 32 random bytes
(`secret`) and opens `GET /auth/app?via=browser&challenge=<sha256 of secret, 64 hex characters>`. After the provider signs the
person in, the browser shows a short check code (the first 8 hex characters of the challenge, as `XXXX-XXXX`) and a
button; the app shows the same code. Nothing is handed over until the person clicks it (`POST /auth/app/confirm`, once, from
the same browser, within 5 minutes). The app meanwhile asks `POST /api/app/sso-poll` with `{"secret": ...}` every
1.5 seconds and gets `{"pending": true}`, then once `{"code": "K7QD-4MX2-9PTW"}` (valid 2 minutes, handed over once),
which it sends to `POST /api/pair` as above. The poll takes no sign-in, is limited to 120 requests a minute per address
(429 beyond that), and answers only to the secret whose hash started the sign-in. Without a `challenge`, `via=browser`
falls back to a page with an Open button that redirects to `rexbank://`.

**Pairing code** (only if the admin sets `APP_PAIRING=1`). On **Settings > Devices and security**, **Add an app with a code** shows a
QR code and a code like `K7QD-4MX2-9PTW`: 12 characters, valid for 10 minutes, usable once (at most two open per
person). The QR holds the link `rexbank://pair?server=<url>&code=<code>`. The app sends the code:

```http
POST /api/pair
{"code": "K7QD-4MX2-9PTW", "device": "Pat's iPhone"}
```

A wrong, used or expired code is a 400; many wrong codes from one address are a 429 for a few minutes. With pairing
off, the page does not offer codes and `POST /api/devices/pair` answers 404 (single sign-on codes still work).

## Scopes and lifetime

| Scope | May |
|---|---|
| `read` | look at everything the web pages show (any `GET /api/...`), ask questions (`/api/chat`) and sign the app out |
| `write` | also change everything the web pages change (any `POST /api/...`): what an owner's or member's app gets; people never choose |

A viewer's token is always `read`. Owner-only actions (people, the AI switch, ...) also need the token's person to
be an owner, exactly as on the web. A token ends when it is removed (Settings > Devices and security, the person is removed or
reset, `fin.py signout-all`, or the app signs itself out), after 60 days without use
(`API_TOKEN_IDLE_DAYS`), or 365 days after signing in (`API_TOKEN_MAX_DAYS`). Sign in again when it ends: any request
with an ended token is a 401.

## What a token can reach

The apps have full parity with the web: every `/api/...` endpoint the pages use, with the same JSON bodies and
answers (`GET` with a `read` token, `POST` with a `write` token). Never through a token:

- `POST /api/devices/pair` (making pairing codes): a stolen token could otherwise mint new tokens that outlive
  revoking it. Pair more devices from the web page or by signing in on the device.
- the sign-in endpoints (`/api/pair`, `/api/app/*`), which take no token, and everything outside `/api`: the
  pages, `/auth` (passwords, authenticator codes, sign-out of browser sessions).

These answer `403 {"error": "Not available to apps."}` before any handler runs. A `POST` with a `read` token
answers `403 {"error": "This device is paired read-only."}`. No token can move money.

Commonly used by the apps:

| Method and path | Notes |
|---|---|
| `GET /api/me` | who the token is, its scope, role (in the household it's looking at) and device, `household` (`{id, name}`, or null when the person is in none yet), `households` (`[{id, name, role}]`), `invitations` (how many are waiting), `admin`, and the server: `name`, `api_version`, `currency` (for example `USD`), `locale` (for example `en-US`), `chat`, `review`, `ai_name` (what to call the server's AI: "Claude", "ChatGPT", "your local AI"...), `plaid` |
| `GET /api/households`, `POST /api/households/accept`, `/decline`, `/start` | the person's households and the invitations waiting for them (below) |
| `GET /api/dashboard` | everything the dashboard's tabs show (see below) |
| `GET /api/kakeibo?month=YYYY-MM`, `POST /api/kakeibo/plan`, `/map`, `/reflect` | the month plan; `yearly` holds the non-monthly bills, and the plan's `set_aside` is their monthly share (a plan save without `set_aside` keeps it) |
| `GET /api/retirement?extra=N` | the retirement projection with N more saved a month (`retirement` in `/api/dashboard` has the same shape) |
| `POST /api/savings-plan/focus` (`on`: true or false) | one goal at a time in the savings plan (`focus` in `savings_plan`; items then carry `queue`, `starts`, and `status` may be `queued`) |
| `POST /api/kakeibo/raise-rule` (`share`: 0, 25, 50, 75 or 100), `/api/kakeibo/raise` (`id`, `month`, `add`) | the share of a pay rise to save; add a detected raise to the month's Save first, or set it aside (`raises` in `/api/kakeibo`) |
| `POST /api/yearly/save`, `/api/yearly/delete`, `/api/yearly/hide` | add or edit, remove a yearly bill; leave a found one out (`hide`: true) or put it back |
| `POST /api/goals/save`, `/api/goals/delete`, `/api/budgets/save` | goals and category limits |
| `GET /api/budgets/fill-preview?months=3\|6\|12&replace=true\|false`, `POST /api/budgets/fill` (`{months, replace}`) | limits worked out from past spending (average a month, rounded to $5); the preview lists `rows` with `current`, `proposed` and `change`, the POST sets them as one undoable change |
| `POST /api/merchant-rules/save`, `/api/splits/save`, `/api/categories/save` | rename, recategorize, split |
| `GET /api/report?measure=spending\|income&group_by=category\|merchant\|month\|person\|account&start=&end=&categories=&person=&account=` | a custom report: totals (net of refunds, transfers excluded) over any dates, with `rows` (`label`, `total`, `share`, `count`), `total`, `count`, and for `month` an `average`; defaults to spending by category over the last six months; `period` (`last3`, `last6`, `last12`, `ytd`, or `custom` with `start` and `end`) sets the dates by name so a saved report always runs on fresh ones; 400 with a plain `error` for bad input |
| `GET /api/report.csv` (the same query) | the same report as a CSV download (header, one row per group, a total row; names that look like spreadsheet formulas are prefixed with `'`) |
| `GET /api/reports`, `POST /api/reports/save` (`{name, params}`), `POST /api/reports/delete` (`{id}`) | reports saved by name for the household (up to 50; saving under an existing name replaces it; `params` are checked by running the report) |
| `GET /api/duplicates`, `POST /api/duplicates/merge` (`{pairs: [{keep, drop}]}`) | purchases that look recorded twice (the same amount within two days, a shared word in the name, an import against a bank connection); merging counts the `drop` one as money moving, and only pairs the finder currently proposes are accepted |
| `GET /api/edit-history` | the last 20 renames, recategorizations and splits (`entries`: `id`, `summary`, `undone`, `by`, `at`), and what `undo` and `redo` would do next |
| `POST /api/edit-history/undo`, `/api/edit-history/redo` | take back the newest change, or bring back the one just undone (400 when there is nothing to do) |
| `GET /api/household`, `POST /api/household/...` | the Household page |
| `GET /api/reminders`, `POST /api/reminders...` | Reminders and alerts |
| `GET /api/subscriptions`, `POST /api/subscriptions/save`, `/status`, `/reviewed` | the Subscriptions list: entries kept by hand, each checked against bank charges; every POST answers with the whole list |
| `GET /api/items`, `POST /api/sync` | banks and syncing |
| `POST /api/review/run` | write the monthly review now (409 with a plain `error` when AI is off); poll `GET /api/status` until `review_result` (`{ok, why}`) is set, then reload the dashboard |
| `POST /api/link/hosted`, `/api/link/hosted/finish` | link or repair a bank through Plaid (below) |
| `GET /api/users`, `POST /api/users/...` | people (owners) |
| `POST /api/chat` | ask a question (server-sent stream, as on the web) |
| `POST /api/tokens/revoke-self` | the app signs itself out |

## Households

One server can hold several households, and one person can be in more than one. A token belongs to a person, not
to a household: it reaches every household that person is in, with their role in each.

- **Which household a request is about.** Send `X-Household: <id>` (an id from `households` in `/api/me`). A request
  for a household the person isn't in (or one that was deleted) answers `403 {"error": "You're not in that
  household.", "no_household": true}`, never another household's data: drop the saved choice and ask again without
  the header. Without the header, the request is about the household the person last looked at (on the web or in
  an app), else the one the token was made in. Apps should send the header once someone has picked a household, so
  a switch on the web doesn't move the app.
- **Someone in no household yet** (signed in before accepting an invitation, or whose household was deleted):
  `GET /api/me` answers with `household: null`, and every household path answers `403` with `"no_household": true`.
  `GET /api/households` lists `invitations` (`[{kind, household_id, household, role}]`, `kind` `join` or `new`) and
  `can_start`. `POST /api/households/accept` (or `/decline`) with `{"kind", "household_id"}` answers `{"current": id}`;
  `POST /api/households/start {"name"}` starts an empty household when `can_start` is true. A new household has no
  data: `/api/dashboard` answers 404 until its first-run setup is done (`/setup` on the web) or an account is added.
- Invitations, roles and removing people work as on the web (`/api/users`, owners only). Managing the server
  (`/api/admin*`) is web-only.
- **Leaving or deleting the household a request is about:** `POST /api/households/leave {}` answers
  `{"left": name}` (refused with 400 for its last owner); `POST /api/households/delete {"confirm": name}` (owners
  only, the household's exact name) answers `{"deleted": name}` after disconnecting its Plaid banks. Both leave the
  person looking at another of their households, or none.

## Removing a bank

`POST /api/items/remove {"item_id"}` (owners only) removes one bank from `GET /api/items` and answers
`{"removed": name}`: a Plaid bank is disconnected at Plaid first, a file import just goes; either way its accounts
and transactions are deleted. `409` with a message when Plaid couldn't be told (nothing was removed: try again).
SimpleFIN and Enable Banking links have their own `/api/simplefin/remove` and `/api/enablebanking/remove`.

## Apple Wallet from the iPhone app

The iPhone app can read Apple Card, Apple Cash and Savings from Wallet through Apple's FinanceKit (only in builds that
carry Apple's entitlement, and only if the person switches it on) and sends them here. The server never contacts
Apple. The Mac app and builds without the entitlement use the statement import instead.

`POST /api/wallet/sync` (write scope) takes
`{"owner"?, "replace_pending"?, "accounts": [{"id", "name", "institution", "kind": "credit"|"checking"|"savings", "currency", "balance"}],
"transactions": [{"id", "account", "date": "YYYY-MM-DD", "name", "merchant"?, "amount", "direction": "out"|"in", "pending"?, "mcc"?}],
"deleted"?: [{"account", "id"}]}`. `amount` is never negative; `direction` says whether money left (a purchase) or came in
(a payment, a refund). A card's `balance` is what is owed. Rows keep Apple's own ids, so repeating a sync updates and never
duplicates; `replace_pending` (set on the first part of a full sync) drops pending rows Apple no longer lists. The
app sends at most 1,000 transactions per request. Answers `{"accounts", "added", "updated", "removed"}`; `400` with a
message for a payload it can't use. The accounts appear on the Banks page as "Apple Wallet".

`POST /api/wallet/remove {"accounts": [{"id", "institution"}]}` deletes the Wallet accounts named (the same ids the phone
sent), with their transactions, for someone who switches it off on that phone. Other phones' Wallet accounts stay.

## Linking a bank from an app

Plaid: `POST /api/link/hosted` (with `{"item_id": ...}` to repair a bank) answers `{"session", "url", "complete"}`.
Open `url` in the system's secure sign-in sheet (`ASWebAuthenticationSession`, callback scheme `rexbank`), never
in a web view. It ends at `complete` (`rexbank://bank-done`) whether the person finished or gave up; then
`POST /api/link/hosted/finish {"session"}` answers `{"institution", "accounts"}` (linked), `{"repaired": true}`,
`{"state": "exited"}` or `{"state": "open"}` (not finished: offer to try again), or an error such as a bank that is
already linked. The link_token never leaves the server. See `PLAID_PLAN.md`.

Enable Banking (European and UK banks): `POST /api/enablebanking/start` from an app answers the bank's `url` as on
the web; open it the same way. The bank's return comes back to the app as `rexbank://bank-done?code=...&state=...`;
send that whole address to `POST /api/enablebanking/finish {"url"}`.

Send exactly one `Authorization` header: a request with several is refused with `400` (which one to believe would be a guess).

Bearer requests need no `X-CSRF` header or `Origin`: a token is not sent by a browser on its own, so there is
no cross-site request to guard against. Send `Content-Type: application/json` on POSTs.

## GET /api/dashboard

The same data the web dashboard embeds, rebuilt after each sync and edit:

- `api_version`: 2 (2 added households: `role` is per household, and `X-Household`). It changes only when a field an app reads changes meaning or is removed; new fields can appear
  at any time, so ignore unknown ones.
- `today`, `generated`, `synced`, `env`, `people`
- `accounts[]`: `id, inst, name, mask, type, subtype, balance, limit, stmt, min, due, overdue, used_by`
- `txns[]`: `id, a (account id), d (date), n (display name), amt, g (group), f (flow), p (pending), o, u`, and
  optional split and rule fields. **Sign: positive `amt` is money out.** `f` is one of `internal`, `income`,
  `inflow`, `invest`, `work`, `spend`; only `spend` counts toward spending.
- `insights[]`, `loans[]`, `recurring[]`, `review`, `net_worth`, `forecast`, `budgets`, `score`, `savings_plan`,
  `goals`, `taxes`

The response has an `ETag`; send it back as `If-None-Match` to get `304` when nothing changed. A server with
no data yet answers `404`. Responses are `Cache-Control: private, no-cache`; keep a copy on the device only
in protected storage.

## Errors

`401` not signed in or token ended (re-pair); `403` not available to apps, or the scope is too low; `404` no
data; `429` slow down. Error bodies are `{"error": "..."}` in plain English.
