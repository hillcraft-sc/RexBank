# Threat model

What this app protects, from whom, and what it leaves to you. It is written for the person
running the server and for anyone reviewing the code.

## What is worth protecting

- **Bank data:** balances and every transaction, in each household's `data/households/<id>/finances-<env>.db` (SQLite); accounts, sign-ins and app tokens in `data/server-<env>.db`.
- **Bank credentials:** Plaid access tokens (encrypted in the database with
  `TOKEN_ENCRYPTION_KEY`), SimpleFIN access URLs and the Enable Banking private key (in the
  secret store). None of these can move money: Plaid is read-only here, and this app has no
  payment feature.
- **Accounts:** local password hashes (scrypt), authenticator secrets (encrypted with a key
  made from `SESSION_SECRET` or `LOCAL_AUTH_KEY`) and hashed recovery codes.
- **API keys:** the Anthropic key and the Claude Code token, in `.env`.

## Who it defends against

| Threat | What stops it |
|---|---|
| Someone on the internet reaching the app | Everything needs a sign-in. The app listens on 127.0.0.1; HTTPS comes from a proxy you choose. `/healthz`, the sign-in pages, icons and the CSP report endpoint are the only open routes and reveal nothing about your data. |
| Guessing or stealing a password | Passwords need 12+ characters, are stored as scrypt hashes, and every sign-in also needs an authenticator code that can't be reused. Five wrong tries lock the account (doubling after that) and 20 failures from one address in 15 minutes block it. Failures give one generic message. |
| Taking over a fresh install | The first owner can only be created with a one-time link printed in the server log, valid 24 hours. Anyone who can read that log already controls the server. |
| A stolen session cookie | The cookie holds only a random id; the server keeps its hash. It expires after 12 idle hours or 7 days, and signing out, removing a person, or "sign out everywhere" ends it at once. |
| Another website acting as you (CSRF) | Every change needs a per-session token and a matching Origin header; cookies are `SameSite=Lax` and `Secure`. |
| Injected scripts (XSS) | A strict nonce-based Content-Security-Policy with Trusted Types: no inline handlers, no `innerHTML` except through one escaping policy, no external scripts, and only this site may be contacted. Violations are logged. |
| A viewer changing things | Viewer accounts are refused on every change endpoint (they can still ask questions in the Ask tab). |
| A malicious file or merchant name | Imports are parsed as data, never executed; text from banks is escaped everywhere it is shown; the Ask tab and monthly review only get read-only tools and a stripped environment. |
| A bank-link provider redirecting you somewhere hostile | SimpleFIN and Enable Banking hosts are fixed or allow-listed, https only, redirects are never followed, and credentials go only in headers. |

## What it does not defend against (your part)

- **The server itself.** Anyone with root on the machine, or a copy of the data folder *and*
  `.env`, can read everything. The database is encrypted at rest by the app only if you
  turn that on (SQLCipher, `docs/encryption.md`); a key kept beside the data protects nothing
  against someone who takes both. The generated dashboard and report files are never encrypted
  by the app. Use full-disk or volume encryption (LUKS, FileVault, an encrypted cloud volume)
  as well, and keep `.env` readable only by you.
- **Your own device.** Malware on a phone or computer that is signed in can see what you see.
- **A compromised provider.** If your OpenID Connect provider is taken over, so is this app.
  Local sign-in avoids that dependency.
- **Backups.** A backup is a copy of everything above. See `docs/backup.md`.
- **Denial of service.** Rate limits protect sign-in, not the whole app.

## Things that rely on you

- Keep `SESSION_SECRET`, `TOKEN_ENCRYPTION_KEY` and `LOCAL_AUTH_KEY` secret and backed up
  *separately from the database*. Without `TOKEN_ENCRYPTION_KEY` bank links must be redone;
  changing `SESSION_SECRET` or `LOCAL_AUTH_KEY` means everyone is invited again.
- With the Cloudflare Tunnel overlay, put cloudflared and the app on a Docker network of their own (`finances_edge`), not one shared with other containers: a neighbour that could reach the app directly could forge the visitor address and dodge the per-address limits.
- Set `TRUSTED_PROXY_HEADER` only to a header your proxy always overwrites; otherwise a
  visitor could invent their address and dodge the per-address limit.
- Keep the container image and dependencies up to date. Dependencies are installed from a
  hash-locked file and the base images are pinned by digest, so updates are deliberate.

## Device tokens (apps)

Native apps use per-device bearer tokens (`docs/api.md`). A token is 256 random bits, stored only as a SHA-256 hash, shown once, scoped
(`read` or `write`), and ends on removal, 60 idle days or 365 days. It is limited by a path allow-list enforced before any handler runs
(`server.BearerGate`), so a stolen token can read the dashboard and ask questions, and if signed in as an owner or member keep the Kakeibo plan, but it can't
reach sign-in, people, bank linking, imports, rules, goals or sync. An app signs in with the person's email, password and authenticator code (the same lockout, address limits and log as the web form), or
single sign-on, or, only if the admin turns `APP_PAIRING` on, a 12-character one-time code made in a signed-in browser (10 minutes). This means
a stolen password plus a current authenticator code can mint an app token without any signed-in browser; the authenticator code is what makes
that hard, and lockout, address limits, the audit log and the household notification are what make it noticed. Every app sign-in is audited and
notifies the household. A phone that is stolen unlocked can read what its token
reads until someone removes it on the Banks page; that is the reason tokens expire and are listed. Tokens never authorize money movement: a future
payment feature needs a separate step-up that no token can satisfy (the design is in `payments-design.md`; nothing of it is built).


### Single sign-on on the Mac (browser sign-in)

The Mac app signs in through the person's default browser and collects its one-time code by polling the server, so nothing is redirected into
the app (see `docs/api.md`). What stops this from being used against someone:

- **The secret never leaves the app.** The link carries only its SHA-256. Anyone who sees or copies the link (history, logs, a proxy) can't
  collect the result; the poll needs the secret itself, which has 256 bits, and is limited to 120 requests a minute per address.
- **A link someone else made can't silently sign them in.** Without a check, an attacker could send a victim a link containing the attacker's
  own challenge: if the victim was already signed in to the identity provider, the attacker's program would collect a device token for the
  victim's account. So the server never makes the code at the callback. It shows a confirmation page with a check code taken from the
  challenge, which the real app shows too, and makes the code only when the person clicks. A link from an attacker shows a code that matches
  nothing in the person's app. The click is single-use, bound to the browser session that did the sign-in, and expires in 5 minutes.
- **Short-lived and single-use.** The code lasts 2 minutes and is handed over once; the device token is made only when the app trades it at
  `/api/pair`. The code sits in the server database in plain form for those 2 minutes (the poll has to return it), which is a deliberate trade:
  it is useless without the secret to collect it and useless after the app has used it.
- **Not a web session.** The browser is left with nothing but a page saying it can be closed. Every app sign-in is audited and notifies the
  household, as for any other.

Residual risk: someone who both controls the person's browser session at the provider and can make them confirm a code that happens to match
(the person must compare eight characters). The confirmation is a human check, like pairing a device by code, and is as strong as the care taken in comparing the codes.

## Database encryption at rest

Optional (`DB_KEY`, `docs/encryption.md`). It makes the database file, and copies of it, unreadable without the key.
It does not cover the pages and reports generated from the data (`dashboard-*.html/json`, `advisor-pack.json`,
`reviews/`) or settings files in `data/`, so pair it with full-disk or volume encryption; and a key kept in the same
folder or backup as the data protects nothing against someone who takes that backup.
