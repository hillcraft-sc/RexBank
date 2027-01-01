# Encrypting the database at rest

By default the database is a plain SQLite file in `data/`. Anyone who gets a copy of that file (a stolen disk,
an unencrypted backup, a snapshot) can read every transaction. With a key set, the app opens the database with
[SQLCipher](https://www.zetetic.net/sqlcipher/) instead: the file on disk is AES-256 encrypted, including its
table names and its journal, and is useless without the key. Turning it on is optional and reversible only by
exporting the data, so read this page first.

## What it protects, and what it doesn't

Protects: the database files (`data/server-<env>.db` and each household's `data/households/<id>/finances-<env>.db`)
and copies of them (backups, snapshots, a disk taken out of the machine), as long as the key is not stored with them.
Each file is encrypted with its own key, derived from `DB_KEY`; whoever holds `DB_KEY` (the person running the
server) can open them all.

Does **not** protect:
- **Files the app generates from the data**, which sit in each household's folder as plain text: `dashboard-<env>.html` and
  `.json` (every transaction in the page), `advisor-pack.json` and the written `reviews/` (and, on an older install, its `*.toml.imported`
  files, which hold what was moved into the database and can be deleted once you've checked the Household page).
  They are rebuilt from the database, but while they exist they hold the same information. Use full-disk or volume encryption (LUKS, FileVault, BitLocker) on the machine as well; that covers
  these files and is the other half of encryption at rest.
- A running app: while it runs the key is in its memory and environment, so someone who controls the machine or
  the container can use it.
- **A key stored beside the data.** If `.env` (with `DB_KEY`) is in the same folder or backup as `data/`, an
  attacker who takes that backup gets both. Keep the key where the data is not: a password manager, or a
  `DB_KEY_FILE` on a different disk or mount, and keep `.env` out of data backups (`scripts/backup.sh` does).

## The key

A key is 32 random bytes written as 64 hex characters. Make one:

```sh
docker compose exec finances .venv/bin/python fin.py db-key      # or: .venv/bin/python fin.py db-key
```

**Store it in your password manager before you use it.** There is no recovery: if the key is lost, the database
and every backup of it are unreadable. Then give it to the app in `.env` (`DB_KEY=...`), or put it in a file
that only the app can read and set `DB_KEY_FILE=/path/to/file`.

## Turning it on

New install: set `DB_KEY` before the first start. The databases are created encrypted, and so is every household added later.

Existing install (the app is stopped for a minute):

1. Make a backup first (`docs/backup.md`) and check it restores.
2. Stop the app. `docker compose stop finances`
3. Put `DB_KEY=...` in `.env`.
4. Convert: `docker compose run --rm --no-deps finances .venv/bin/python fin.py --env production encrypt-db`
   For each database it copies everything into a new encrypted file, checks that the integrity test passes and that
   every table has the same number of rows, and only then swaps it in. Each old plain file stays beside it as
   `<name>.db.plain-YYYYMMDD` (mode 600). Running it again changes nothing.
5. Start the app and check it. `docker compose up -d`
6. Delete the `.plain-` files and any older plain backups, or the data is still readable from them.

Without the `sqlcipher3` package the app refuses to start rather than silently using a plain database (the
container image includes it).

## Changing the key

Stop the app, then run `fin.py rekey-db` with the current key in `DB_KEY` and the new one in `DB_KEY_NEW`. It
checks every database opens first, then re-encrypts each in place and checks the new key opens it. Update `DB_KEY`, restart. Old backups still need
the old key, so keep it with them.

## Backups

`scripts/backup.sh` and `scripts/restore-check.sh` work either way: the app makes the copies, so encrypted
databases stay encrypted (opened with the same `DB_KEY`) inside the archive, which is then encrypted again to your
backup key. To check an encrypted backup, run `restore-check.sh` from the app's folder with `DB_KEY` set.
The plain `sqlite3` command cannot open an encrypted database; use `fin.py` instead.

## On ARM (Raspberry Pi, Apple Silicon, ARM cloud servers)

The prebuilt SQLCipher package exists for x86-64 Linux only, so a container built on an ARM machine runs
without it: the app works, with an unencrypted database, and refuses to start if `DB_KEY` is set (it never
falls back to a plain database silently). Encryption on ARM isn't supported in the container yet.

## Not using Docker

SQLCipher needs its own library. On Linux x86-64 the lock file installs a prebuilt `sqlcipher3-binary`. Elsewhere,
install the library and the Python binding yourself, for example on a Mac:
`brew install sqlcipher && pip install sqlcipher3`, or on Debian/Ubuntu `apt install libsqlcipher-dev && pip install sqlcipher3`.

## Cost

Opening a connection takes about the same time as before (measured: 0.3 ms either way), and the key needs no slow
password stretching because it is already random. The file is a little larger.
