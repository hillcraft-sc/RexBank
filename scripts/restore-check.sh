#!/bin/sh
# Prove a backup can be read: decrypt it into a temporary folder, check the database, then delete the copy.
#
#   scripts/restore-check.sh rexbank-2026-12-11-020000.tar.age /path/to/age-private-key.txt
#   scripts/restore-check.sh rexbank-2026-12-11-020000.tar.gpg          (gpg uses your keyring)
#
# Run it on a machine that holds the PRIVATE key, not on the server. It prints the integrity result and the
# table count only; it does not show your data. A plain database is checked with the sqlite3 command. An
# ENCRYPTED one (docs/encryption.md) needs the key and the app's Python, run from the app's folder:
#   DB_KEY=... scripts/restore-check.sh FILE KEYFILE        (RESTORE_PYTHON=path to override .venv/bin/python)
set -eu
umask 077
file=${1:?usage: restore-check.sh BACKUP_FILE [AGE_PRIVATE_KEY_FILE]}
key=${2:-}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT INT TERM
case "$file" in
  *.age) [ -n "$key" ] || { echo "restore-check: give the age private key file as the second argument" >&2; exit 2; }
         age -d -i "$key" "$file" | tar -C "$tmp" -xf - ;;
  *.gpg) gpg --batch -d "$file" | tar -C "$tmp" -xf - ;;
  *) echo "restore-check: expected a .tar.age or .tar.gpg file" >&2; exit 2 ;;
esac
# Every database in it: the server's and each household's (an older backup has a single finances-<env>.db).
dbs=$(cd "$tmp" && find . -name 'server-*.db' -o -name 'finances-*.db' | sort)
[ -n "$dbs" ] || { echo "restore-check: no database in the backup" >&2; exit 1; }
first=$(echo "$dbs" | head -n 1)
result=ok
if [ "$(head -c 15 "$tmp/$first")" = "SQLite format 3" ]; then
  command -v sqlite3 >/dev/null 2>&1 || { echo "restore-check: sqlite3 is not installed" >&2; exit 2; }
  for db in $dbs; do
    r=$(sqlite3 "$tmp/$db" "PRAGMA integrity_check" 2>&1) || r="unreadable"
    tables=$(sqlite3 "$tmp/$db" "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'" 2>/dev/null || echo "?")
    echo "database: ${db#./}  integrity: $r  tables: $tables"
    [ "$r" = ok ] || result="$r"
  done
else
  [ -n "${DB_KEY:-}${DB_KEY_FILE:-}" ] || { echo "restore-check: the databases are encrypted: set DB_KEY (or DB_KEY_FILE) to the key" >&2; exit 2; }
  py=${RESTORE_PYTHON:-.venv/bin/python}
  root=$(cd "$(dirname "$0")/.." && pwd)
  env=$(basename "$first" .db | sed 's/^server-//; s/^finances-//')
  # the app opens every database with its key and checks a fresh copy of each
  out=$(FIN_DATA_DIR="$tmp" "$py" "$root/fin.py" --env "$env" db-backup --all "$tmp/.check" 2>/dev/null | tail -n 2) \
    || { echo "restore-check: could not open the encrypted databases (wrong key?)" >&2; exit 1; }
  result=$(echo "$out" | tail -n 1)
  echo "databases: $(echo "$out" | head -n 1) (encrypted)  integrity: $result"
fi
# Reviews are kept per household. Settings files from older installs show up only until the app has moved them
# into the database (it renames them *.imported).
for f in $(cd "$tmp" && find . -name household.toml -o -name loans.toml -o -name profile.toml -o -name advisor-feedback.md | sort); do
  echo "settings: ${f#./} present (not moved into the database yet)"
done
for d in $(cd "$tmp" && find . -type d -name reviews | sort); do
  echo "reviews: $(ls "$tmp/$d" | wc -l | tr -d ' ') file(s) in ${d#./}"
done
[ "$result" = ok ] && echo "RESTORE CHECK PASSED" || { echo "RESTORE CHECK FAILED"; exit 1; }
