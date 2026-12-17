# Security

RexBank handles bank connections and transaction data, so security reports are welcome and taken seriously.

## Reporting a problem

Please report it privately, not in a public issue: on GitHub, open the repository's **Security** tab and choose **Report a vulnerability**. Include what you found, how to reproduce it, and what an attacker could do with it. Never include real account data or secrets.

This is a small volunteer project, so there is no guaranteed response time, but every report is read, you will get a reply, and confirmed problems are fixed and credited (if you want) in the release notes. Please give a reasonable time to fix a problem before you describe it publicly.

## What counts

Anything that lets someone without access read or change a household's data, skip sign-in or the second step, act as another person, reach another network host through the server, or run code. Weaknesses in the defaults in `compose.yml`, `Caddyfile` or `.env.example` count too.

## What the app defends against, and what it doesn't

`docs/threat-model.md` lists both. In short: the database can be encrypted by the app (optional, `docs/encryption.md`) or by disk or volume encryption, generated reports are not encrypted by the app, and whoever controls the server controls the data.

## Supported versions

Only the latest release and `main`.

## If you run an install

Keep it behind HTTPS, keep `.env` private, back up with `docs/backup.md`, and rebuild regularly to pick up fixes. Do not publish your own data directory, `.env`, or the database in a bug report.
