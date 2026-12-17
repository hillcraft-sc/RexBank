# Contributing

Thanks for helping. This is a household finance app: Python (Starlette, SQLite) and hand-written HTML pages, with no build step.

## Run it

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
FIN_DATA_DIR=$(mktemp -d) .venv/bin/python fin.py --env sandbox demo-seed
```

Or use Docker (see the README). Demo data needs no bank account or keys.

## Check your change

```sh
scripts/check.sh
```

It compiles every module, runs `node --check` on each page's scripts, and runs every file in `smoke/`. CI runs the same script, plus a dependency audit and a secret scan. A smoke test is a plain script that prints `PASS`/`FAIL` lines and a final "passed"; copy a small one (`smoke/score.py`) to start.

## Rules that keep it safe

- **Pages** are served through `server.page()` under a strict nonce Content-Security-Policy and Trusted Types. No `style="..."` or `on*=` attributes, no `innerHTML` (use `el()` and `addEventListener`), no new external scripts, fonts or fetch targets without updating `csp()`. `smoke/csp.py` checks this.
- **Money sign:** positive amount means money out (Plaid's convention). Every source converts to it.
- **Derived on read:** classification, budgets, scores and plans are computed from the stored transactions. Store only what a person types in.
- **Schema changes** go in `db.SCHEMA` as `CREATE TABLE IF NOT EXISTS`, plus a guarded `ALTER TABLE` in `db.connect`. There is no migration tool.
- **SQLite connections** can't cross threads. Code that runs in a worker opens its own.
- **Secrets** never go in logs, URLs, notifications or the repository. Notifications carry no amounts.
- **New sources** live in `sources/` and produce the same transaction shape as the others; a read-only source should never move money.
- **Plain language:** text people read is non-technical English, and a new feature gets a section in `help.html`.
- **Dependencies:** each one is a risk. Add one only if the standard library can't do the job, and regenerate `requirements.lock` (command at its top) on Linux inside the Dockerfile's base image.

## Pull requests

Keep them small and say what you ran. Don't include personal data, real account numbers or screenshots of real finances. Security problems go through `SECURITY.md`, not a PR.

## License

By contributing you agree your work is released under the GNU General Public License, version 3 or later, in `LICENSE`.
