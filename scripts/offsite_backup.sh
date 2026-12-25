#!/usr/bin/env bash
# Daily encrypted, incremental copy of what this host cannot lose, to storage
# outside the Hetzner server (ops BAK-1025).
#
# Why this exists: until 2026-10-27 the daily DB dump (backup_db.sh, 03:00 UTC)
# and the code archive (backup_moltrust.sh) lay only on / of this host. A lost
# disk or a lost server took the backups with it.
#
# What it copies, as two restic snapshots per day. The first, tag daily-db:
#   - the DB dump of today, only once it is complete. It lies age-encrypted in
#     ~/backups; restic gets the decrypted stream through a pipe and encrypts it
#     with its own key. So the copy can be read without this server and without
#     the age identity, and restic still finds the parts that did not change.
# The second, tag daily, only after the first succeeded:
#   - the age-encrypted files with credentials from /var/backups/moltstack-secrets.
#     This run first adds a new one for each original that changed since its newest
#     (secrets_backup.sh --if-changed, ops DEFEKT-SECRETS-SICHERUNG-TAKT-1224; the
#     originals stand there as MUST and ALSO),
#   - /etc/nginx and /etc/systemd/system,
#   - the live crontab of this user,
#   - the source trees ~/moltstack, ~/moltguard and /var/www/html, without
#     .env*, virtualenvs, caches and logs. The tar.gz from backup_moltrust.sh is
#     left out on purpose: it is packed new each day, so restic could not
#     deduplicate it and 530 MB would land in the target every day.
# Not copied: the files with credentials in plain text, they only exist encrypted
# in the target, and the age identity, which does not exist there at all.
#
# Where the target and the key live: in ~/.config/restic/offsite.env, outside
# this public repository. It sets RESTIC_REPOSITORY and RESTIC_PASSWORD_FILE.
# The password file lies on this host only, never in the target; a second copy
# is kept by Lars outside the server. Without it the backup cannot be read.
#
# Retention: 7 daily, 4 weekly, 6 monthly snapshots per host and tag, for
# everything in the repository. The invariant c-offsite-retention
# (scripts/check_offsite_retention.py) counts them.
#
# On success it writes the snapshot time to $STATE/last-success, which
# offsite_backup_check.sh compares against the repository.
#
# Restore one dump (pick the day with `restic snapshots --tag daily-db`):
#   set -a; . ~/.config/restic/offsite.env; set +a
#   ~/bin/restic dump --tag daily-db latest /moltstack.sql | psql -d <empty database>
# Snapshots older than 2026-12-24 carry the dump as a file in tag daily:
#   ~/bin/restic restore <id> --include '/home/moltstack/backups' --target /tmp/r
set -euo pipefail

ENV_FILE="${OFFSITE_ENV:-${HOME}/.config/restic/offsite.env}"
RESTIC="${RESTIC_BIN:-${HOME}/bin/restic}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_DB="${BACKUP_DB_SCRIPT:-$HERE/backup_db.sh}"
DUMPS="${OFFSITE_DUMP_DIR:-${HOME}/backups}"
IDENT="${DB_BACKUP_IDENTITY:-${HOME}/.config/age/secrets.key}"
PATH="$PATH:/usr/local/bin:${HOME}/bin"
STATE="${OFFSITE_STATE_DIR:-${HOME}/.local/state/offsite-backup}"
SECRETS_DIR="${SECRETS_BACKUP_DIR:-/var/backups/moltstack-secrets}"
WAIT_MIN="${OFFSITE_WAIT_MIN:-60}"

die() { printf 'offsite_backup: %s\n' "$1" >&2; exit 1; }
say() { printf '[%s] %s\n' "$(date -u +%FT%TZ)" "$1"; }

[ -r "$ENV_FILE" ] || die "$ENV_FILE fehlt"
[ -x "$RESTIC" ] || die "restic fehlt unter $RESTIC"
set -a; . "$ENV_FILE"; set +a
[ -n "${RESTIC_REPOSITORY:-}" ] || die "RESTIC_REPOSITORY nicht gesetzt"
[ -r "${RESTIC_PASSWORD_FILE:-/nonexistent}" ] || die "Passwortdatei nicht lesbar"

# The dump of today, and only a finished one: backup_db.sh --today decrypts it
# and looks for the last line of pg_dump. Is there none, this run writes it
# itself, and tries again for up to WAIT_MIN minutes, so a slow night does not
# turn into a missing backup.
dump=""
for i in $(seq 1 "$WAIT_MIN"); do
  if dump=$("$HERE/backup_db.sh" --today); then break; fi
  dump=""
  "$BACKUP_DB" --if-missing >/dev/null || true
  if dump=$("$HERE/backup_db.sh" --today); then break; fi
  dump=""
  [ "$i" -eq "$WAIT_MIN" ] || sleep 60
done
[ -n "$dump" ] || die "kein vollstaendiger DB-Dump von heute in $DUMPS"
say "Dump: $dump ($(stat -c %s "$dump") Byte)"

# One restic run at a time (ops BAK-REPAIR): scripts/backup_repair.sh starts
# this script outside the nightly slot, and two runs against one repository
# lock each other out. Taken after the wait for the dump, so a nightly run
# that waits for backup_db.sh holds nothing. The nightly run does not wait for
# the lock; the repair does (OFFSITE_LOCK_WAIT seconds).
LOCK_WAIT="${OFFSITE_LOCK_WAIT:-0}"
mkdir -p "$STATE"
chmod 700 "$STATE"
exec 8>>"$STATE/run.lock"
if [ "$LOCK_WAIT" -gt 0 ]; then
  flock -w "$LOCK_WAIT" 8 || die "ein anderer Lauf von offsite_backup.sh haelt die Sperre noch nach $LOCK_WAIT s"
else
  flock -n 8 || die "ein anderer Lauf von offsite_backup.sh laeuft noch"
fi

crontab -l > "$STATE/crontab.txt"

# A failure here must not cost the copy of the database and the rest; the
# invariant c-secrets-backup-current reports it half an hour later. Code 3 means
# the file was written and a plaintext copy lies in $HOME, which
# c-secrets-no-plaintext-copy reports.
rc=0
"$HERE/secrets_backup.sh" --if-changed 2>&1 || rc=$?
case "$rc" in 0|3) ;; *) say "Zugangsdaten nicht vollstaendig gesichert (Code $rc), die Kopie laeuft weiter" ;; esac

# restic starts age itself and saves nothing when age fails.
"$RESTIC" backup --tag daily-db --host moltstack --stdin-filename moltstack.sql \
  --stdin-from-command -- age --decrypt --identity "$IDENT" "$dump"

"$RESTIC" backup --tag daily --host moltstack --one-file-system \
  --exclude '.env*' --exclude 'venv' --exclude '.venv' --exclude 'node_modules' \
  --exclude '__pycache__' --exclude '*.pyc' --exclude '.pytest_cache' \
  --exclude "${HOME}/moltstack/logs" \
  "$SECRETS_DIR" \
  /etc/nginx /etc/systemd/system \
  "$STATE/crontab.txt" \
  "${HOME}/moltstack" "${HOME}/moltguard" /var/www/html

# One policy for the whole repository, per host and tag, without a filter: a
# second writer into it has no other retention. Not per list of paths, which is
# what restic does by default: a snapshot whose list no longer occurs is then
# the only one of its group and never leaves (ops DEFEKT-RESTIC-AUFBEWAHRUNG-1223).
"$RESTIC" forget --group-by host,tags \
  --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune

"$RESTIC" check

snap=$("$RESTIC" snapshots --tag daily --host moltstack --latest 1 --json \
  | python3 -I -c 'import json,sys; s=json.load(sys.stdin)[-1]; print(s["short_id"], s["time"])')
printf '%s\n' "$snap" > "$STATE/last-success"
say "fertig: Snapshot $snap"
