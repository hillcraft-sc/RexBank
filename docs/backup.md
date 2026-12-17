# Backups

A backup holds all your financial data, so it must be encrypted before it leaves the server,
and the key must not be stored next to it.

## What to back up

- `data/` (the databases: `server-production.db` with the accounts and sign-ins, and one
  `households/<id>/finances-production.db` per household, which also holds its profiles, loans and sorting rules;
  plus each household's generated pages and reviews).
- `.env` (keys and secrets). Keep this copy **separate** from the data backup, for example in
  your password manager. Without `TOKEN_ENCRYPTION_KEY` bank links must be redone. Keys you didn't set there
  were made by the app on its first start and are in `data/keys.json`, so they're in the data backup.
- With the ready-made install ([install.md](install.md)) the data is a Docker volume, not a `data/` folder;
  `scripts/backup.sh` reads it from inside the container either way.
- The `caddy_data` volume if you use `compose.caddy.yml` (otherwise Caddy just gets a new
  certificate).

## A consistent copy of the database

Copying a SQLite file while the app writes to it can give a broken copy. Ask the app to make clean,
checked copies of every database, in the same layout as `data/` (this works for encrypted databases too):

```sh
docker compose exec -T finances .venv/bin/python fin.py db-backup --all /tmp/backup
docker compose exec -T finances tar -C /tmp/backup -cf - . > databases.tar
docker compose exec -T finances rm -rf /tmp/backup
```

## The ready-made script

`scripts/backup.sh` does the steps below in one go: consistent copies of every database with an integrity check,
your settings and reviews, encrypted to a **public** key, written to a folder with mode 700, keeping the newest
N files. It refuses to run without a key, so it can't write a readable backup by mistake, and it leaves out
`.env`.

```sh
BACKUP_DEST=/path/to/backups BACKUP_AGE_RECIPIENT=age1yourpublickey... scripts/backup.sh
```

Run it from the app's folder (daily from cron or a systemd timer). Settings are listed at the top of the script
(`BACKUP_KEEP`, `BACKUP_MODE=local` if the app isn't in Docker, `BACKUP_GPG_RECIPIENT` instead of age). On success it
touches `.last-ok` in the folder: have a monitor warn you when that file is older than two days.

To check a backup, on the machine that holds your private key:

```sh
scripts/restore-check.sh rexbank-2026-12-11-020000.tar.age backup-key.txt
```

It decrypts to a temporary folder, runs SQLite's integrity check, prints the result and deletes the copy.
Do this once after you set the backups up, and again now and then.

## Encrypt it with age (by hand)

[age](https://age-encryption.org) is a small, widely reviewed tool. Make a key pair once, on
your own computer, and keep the private key somewhere safe and apart from the server:

```sh
age-keygen -o backup-key.txt          # prints the public key (starts with age1...)
```

On the server, encrypt with only the public key, so the server never holds the means to
decrypt its own backups:

```sh
tar -C data -cf - . | age -r age1yourpublickey... > finances-$(date +%F).tar.age
```

Send the `.tar.age` file anywhere (another disk, cloud storage, a friend's server): it is
unreadable without your private key.

## Rotating the token key

Do this if the key may have leaked, or on a schedule you choose. No bank needs relinking.

1. Make a new key: `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
2. In `.env`, put the new key **first**, a comma, then the old key: `TOKEN_ENCRYPTION_KEY=NEWKEY,OLDKEY`. Restart.
   The app encrypts with the first key and can still read tokens made with either.
3. Run `fin.py rotate-key` (in the container: `docker compose exec finances .venv/bin/python fin.py rotate-key`).
   It re-encrypts every stored token with the new key and says how many, and how many it could not read.
4. When it reports none unreadable, remove the old key from `.env` and restart. Store the new key in your
   password manager, apart from the server. Old backups of the database need the old key, so keep it with them.

## Restore, and test it

A backup you haven't restored is a hope. Once, then after any big change:

```sh
mkdir restore-test && age -d -i backup-key.txt finances-2026-12-11.tar.age | tar -C restore-test -xf -
sqlite3 restore-test/households/1/finances-production.db "select count(*) from transactions;"
```

To restore for real, restore `.env` first, then put the files back while the app is stopped: in the ready-made install they go into its Docker volume, as [Moving or restoring your data](install.md#moving-or-restoring-your-data) shows; in an install built from the code, into its `data/` folder.

## How often

Daily is plenty; keep at least a week of dailies and a few monthlies. A scheduled job on the
host (cron or a systemd timer) running the three commands above is enough.
