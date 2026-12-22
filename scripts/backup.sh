#!/bin/sh
# Encrypted backup of the app's data: consistent copies of every database (the server's and each household's)
# plus the households' reviews and any settings files.
#
#   BACKUP_DEST=/path/to/folder BACKUP_AGE_RECIPIENT=age1... scripts/backup.sh
#
# It refuses to write anything unencrypted. Encrypt with only a PUBLIC key (age or gpg), so the server never
# holds what is needed to read its own backups; keep the private key somewhere else (docs/backup.md).
#
# Settings (environment):
#   BACKUP_DEST            folder for the finished files (required; created with mode 700)
#   BACKUP_AGE_RECIPIENT   an age public key (age1...), or
#   BACKUP_GPG_RECIPIENT   a gpg key id or address whose public key is in the keyring
#   BACKUP_KEEP            how many backups to keep (default 30; older ones made by this script are deleted)
#   BACKUP_MODE            docker (default: the app runs in compose; run this from the repo folder) or
#                          local (the app runs on this machine; needs the sqlite3 command)
#   BACKUP_SERVICE         compose service name (default finances)
#   BACKUP_ENV             which databases: production (default) or sandbox
#   BACKUP_PYTHON          local mode only: the app's Python (default .venv/bin/python)
# Works the same whether or not the databases are encrypted (docs/encryption.md): the copies are made by the app
# itself, so encrypted databases stay encrypted (each with its key derived from the same DB_KEY) inside the archive.
#
# Not included on purpose: .env (keys and secrets; keep that copy apart, in a password manager), generated
# pages and logs (rebuilt by the app). Exit status is 0 only when a verified, encrypted file was written;
# a heartbeat file .last-ok in the destination is touched at the same time, for a monitor to watch.
set -eu
umask 077
# From a checkout (scripts/backup.sh) it works in the app's folder; copied next to an install's compose.yml
# (docs/install.md) it works where it is run.
[ "$(basename "$(cd "$(dirname "$0")" && pwd)")" != scripts ] || cd "$(dirname "$0")/.."

DEST=${BACKUP_DEST:-}
KEEP=${BACKUP_KEEP:-30}
MODE=${BACKUP_MODE:-docker}
SERVICE=${BACKUP_SERVICE:-finances}
BENV=${BACKUP_ENV:-production}
PYBIN=${BACKUP_PYTHON:-.venv/bin/python}
AGE=${BACKUP_AGE_RECIPIENT:-}
GPG=${BACKUP_GPG_RECIPIENT:-}

die() { echo "backup: $*" >&2; exit "${2:-1}"; }

[ -n "$DEST" ] || die "set BACKUP_DEST to the folder that should receive the backups" 2
[ -n "$AGE$GPG" ] || die "refusing to write an unencrypted backup: set BACKUP_AGE_RECIPIENT (age1...) or BACKUP_GPG_RECIPIENT" 2
[ -z "$AGE" ] || command -v age >/dev/null 2>&1 || die "age is not installed (https://age-encryption.org)" 2
[ -z "$GPG" ] || command -v gpg >/dev/null 2>&1 || die "gpg is not installed" 2
case "$KEEP" in ''|*[!0-9]*) die "BACKUP_KEEP must be a number" 2;; esac
[ "$KEEP" -ge 1 ] || die "BACKUP_KEEP must be at least 1" 2
# Docker mode reads everything from inside the container, so it works whether data is a folder here or a named
# volume (the ready-made install, docs/install.md). Local mode reads the data/ folder here.
[ "$MODE" = docker ] || [ -d data ] || die "no data/ folder here: run this from the app's folder" 2
[ "$MODE" != docker ] || docker compose ps --status running --services 2>/dev/null | grep -qx "$SERVICE" \
  || die "the $SERVICE service isn't running here: run this from the folder with its compose.yml (BACKUP_SERVICE names another service)" 2

mkdir -p "$DEST"
chmod 700 "$DEST"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT INT TERM

# 1. Consistent copies of the databases (never copy the live files: the app may be writing to them). The app makes
#    the copies and checks each, so this works for plain and encrypted databases alike. They land in $stage/dbs
#    in the same layout as data/ (server-<env>.db, households/<id>/finances-<env>.db).
if [ "$MODE" = docker ]; then
  inside=/tmp/rexbank-backup
  docker compose exec -T "$SERVICE" rm -rf "$inside"
  check=$(docker compose exec -T "$SERVICE" .venv/bin/python fin.py --env "$BENV" db-backup --all "$inside" | tail -n 1 | tr -d '\r') \
    || { docker compose exec -T "$SERVICE" rm -rf "$inside"; die "the database copy failed"; }
  [ "$check" = ok ] || { docker compose exec -T "$SERVICE" rm -rf "$inside"; die "a database copy is damaged ($check); nothing written"; }
  # Streamed out, not "docker compose cp": cp can't read the container's /tmp, which is a tmpfs.
  mkdir "$stage/dbs"
  docker compose exec -T "$SERVICE" tar -C "$inside" -cf - . | tar -C "$stage/dbs" -xf - \
    || { docker compose exec -T "$SERVICE" rm -rf "$inside"; die "couldn't copy the databases out of the container"; }
  docker compose exec -T "$SERVICE" rm -rf "$inside"
elif [ "$MODE" = local ]; then
  [ -x "$PYBIN" ] || command -v "$PYBIN" >/dev/null 2>&1 || die "$PYBIN not found: set BACKUP_PYTHON to the app's Python" 2
  check=$("$PYBIN" fin.py --env "$BENV" db-backup --all "$stage/dbs" | tail -n 1) || die "the database copy failed"
  [ "$check" = ok ] || die "a database copy is damaged ($check); nothing written"
else
  die "BACKUP_MODE must be docker or local" 2
fi
[ -s "$stage/dbs/server-$BENV.db" ] || die "the server database copy is missing or empty"
[ -n "$(find "$stage/dbs/households" -name "finances-*.db" -size +0 2>/dev/null)" ] || die "no household database was copied"

# 2. Reviews and settings files (small, and not rebuildable), without the live databases, generated pages and logs,
#    then the database copies on top, in the same places.
mkdir "$stage/data"
set -- --exclude='*.db' --exclude='*.db-*' --exclude='*.new' --exclude='dashboard-*' --exclude='advisor-pack.json' \
    --exclude='review.log' --exclude='*.log' --exclude='.layout.lock' -cf - .
if [ "$MODE" = docker ]; then
  docker compose exec -T "$SERVICE" tar -C /app/data "$@" | tar -C "$stage/data" -xf - \
    || die "couldn't copy the data folder out of the container"
else
  tar -C data "$@" | tar -C "$stage/data" -xf -
fi
(cd "$stage/dbs" && tar -cf - .) | tar -C "$stage/data" -xf -

# 3. Pack and encrypt in one stream; only the encrypted file ever reaches DEST.
stamp=$(date +%Y-%m-%d-%H%M%S)
if [ -n "$AGE" ]; then
  out="$DEST/rexbank-$stamp.tar.age"
  tar -C "$stage/data" -cf - . | age -r "$AGE" > "$out.part" || { rm -f "$out.part"; die "encryption failed"; }
else
  out="$DEST/rexbank-$stamp.tar.gpg"
  tar -C "$stage/data" -cf - . | gpg --batch --yes --trust-model always -e -r "$GPG" -o "$out.part" || { rm -f "$out.part"; die "encryption failed"; }
fi
[ -s "$out.part" ] || { rm -f "$out.part"; die "the encrypted file is empty"; }
mv "$out.part" "$out"
touch "$DEST/.last-ok"

# 4. Keep the newest KEEP files this script made; never touch anything else in the folder.
ls -1t "$DEST"/rexbank-*.tar.age "$DEST"/rexbank-*.tar.gpg 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f -- "$old"; done

echo "backup: wrote $out ($(wc -c < "$out" | tr -d ' ') bytes)"
