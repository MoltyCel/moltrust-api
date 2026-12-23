#!/usr/bin/env bash
# Daily database dump, encrypted with age while it is written.
#
#   backup_db.sh                 write a new dump, then apply the retention
#   backup_db.sh --if-missing    only when there is no complete dump of today
#   backup_db.sh --today         print the newest complete dump of today (UTC), or exit 1
#   backup_db.sh --verify FILE   exit 0 when FILE decrypts and holds a whole dump
#   backup_db.sh --encrypt FILE  encrypt stdin into FILE (0600), for other dump writers
#   backup_db.sh --encrypt-old [--apply] [FILE...]
#                                turn dumps that are not encrypted into FILE.age.
#                                Without --apply it only lists them. Without FILE it
#                                takes the daily dumps moltstack_<date>_<time>.sql;
#                                any other file has to be named.
#
# On success the first two print the path of the dump on stdout; everything
# else goes to stderr.
#
# pg_dump writes into a pipe and age writes the file, so no readable dump ever
# touches the disk, not even when the run is killed. The file gets its final
# name only after it was decrypted again and the last line of pg_dump was found
# in it; age authenticates every chunk, so a truncated file fails that check.
#
# One place decides what "a complete dump" means: --today and --verify here.
# offsite_backup.sh and backup_repair.sh ask this script and do not look at the
# file themselves.
#
# The key is the same age identity secrets_backup.sh uses. Writing a dump needs
# only its public recipient, checking and restoring need the identity. The
# off-site copy does not depend on it: offsite_backup.sh hands restic the
# decrypted stream, and restic encrypts it with its own key. A lost server
# therefore does not take the only key to its backups with it.
#
# Restore:  age -d -i <identity> <dump>.sql.age | psql -d <empty database>
# Measured on a throwaway cluster by scripts/db_restore_probe.sh.
set -euo pipefail

PATH="$PATH:/usr/local/bin:${HOME}/bin"
DUMPS="${OFFSITE_DUMP_DIR:-${HOME}/backups}"
STATE="${OFFSITE_STATE_DIR:-${HOME}/.local/state/offsite-backup}"
IDENT="${DB_BACKUP_IDENTITY:-${HOME}/.config/age/secrets.key}"
RECIPIENT="${DB_BACKUP_RECIPIENT:-}"
SECRETS="${DB_BACKUP_SECRETS:-${HOME}/.moltrust_secrets}"
KEEP_DAYS=7
LAST_LINE='PostgreSQL database dump complete'

die() { printf 'backup_db: %s\n' "$1" >&2; exit 1; }
say() { printf 'backup_db: %s\n' "$1" >&2; }

need_age() {
  command -v age >/dev/null || die "age fehlt"
  if [ -z "$RECIPIENT" ]; then
    [ -r "$IDENT" ] || die "weder DB_BACKUP_RECIPIENT gesetzt noch Identitaet $IDENT lesbar"
    RECIPIENT=$(age-keygen -y "$IDENT") || die "Empfaenger aus $IDENT nicht ableitbar"
  fi
}

# stdin -> $1, encrypted, 0600 from the first byte on.
encrypt_to() {
  ( umask 077; age --encrypt --recipient "$RECIPIENT" --output "$1" )
}

# Decrypts and holds the last line pg_dump writes. A missing identity, a file
# in plain text and a truncated file all answer no.
complete() {
  [ -r "$IDENT" ] && [ -r "$1" ] || return 1
  age --decrypt --identity "$IDENT" "$1" 2>/dev/null | tail -c 4096 \
    | grep -c "$LAST_LINE" >/dev/null
}

today() {
  local cand
  cand=$(ls -1t "$DUMPS"/moltstack_"$(date -u +%Y%m%d)"_*.sql.age 2>/dev/null | head -1) || true
  [ -n "$cand" ] && complete "$cand" || return 1
  printf '%s\n' "$cand"
}

PARTIAL=""
cleanup() { if [ -n "$PARTIAL" ]; then rm -f -- "$PARTIAL"; fi; }
trap cleanup EXIT

db_password() {
  # Only this one value, so pg_dump does not inherit every secret of the host.
  if [ -n "${MOLTSTACK_DB_PW:-}" ]; then printf '%s' "$MOLTSTACK_DB_PW"; return; fi
  [ -r "$SECRETS" ] || return 0
  sed -n -E "s/^(export )?MOLTSTACK_DB_PW=//p" "$SECRETS" | tail -1 \
    | sed -E "s/^\"(.*)\"\$/\1/; s/^'(.*)'\$/\1/" | tr -d '\r\n'
}

dump() {
  local out pw
  need_age
  [ -d "$DUMPS" ] || mkdir -p -m 700 "$DUMPS"
  mkdir -p -m 700 "$STATE"
  # Two callers at once (cron, the off-site run, a repair): the second waits
  # and then finds the dump of the first.
  exec 7>>"$STATE/backup_db.lock"
  flock -w 280 7 || die "ein anderer Lauf von backup_db.sh haelt die Sperre"
  if [ "$1" = if-missing ] && out=$(today); then
    say "Dump von heute ist vollstaendig, nichts zu tun"
    printf '%s\n' "$out"
    return 0
  fi
  out="$DUMPS/moltstack_$(date -u +%Y%m%d_%H%M%S).sql.age"
  PARTIAL="$out.partial"
  pw=$(db_password)
  if [ -n "$pw" ]; then export PGPASSWORD="$pw"; fi
  pg_dump -h "${PGHOST:-localhost}" -U "${PGUSER:-moltstack}" -d "${PGDATABASE:-moltstack}" 7>&- \
    | encrypt_to "$PARTIAL" || die "pg_dump oder age ist gescheitert, kein Dump geschrieben"
  complete "$PARTIAL" || die "der neue Dump ist unvollstaendig oder nicht entschluesselbar, verworfen"
  mv -- "$PARTIAL" "$out"
  PARTIAL=""
  # Retention only after a new complete dump exists. The .sql form is the one
  # from before the encryption; it leaves with the same seven days.
  find "$DUMPS" -maxdepth 1 -type f \
    \( -name 'moltstack_[0-9]*_[0-9]*.sql.age' -o -name 'moltstack_[0-9]*_[0-9]*.sql' \
       -o -name 'moltstack_[0-9]*_[0-9]*.sql.age.partial' \) -mtime +"$KEEP_DAYS" -delete
  say "$(basename "$out") geschrieben, $(stat -c %s "$out") Byte"
  printf '%s\n' "$out"
}

encrypt_old() {
  local apply=0 f src dst n=0
  if [ "${1:-}" = --apply ]; then apply=1; shift; fi
  need_age
  [ -r "$IDENT" ] || die "Identitaet $IDENT nicht lesbar, die Rueckprobe waere nicht moeglich"
  if [ "$#" -eq 0 ]; then
    # Older than an hour: a dump that is being written right now stays alone.
    while IFS= read -r f; do set -- "$@" "$f"; done < <(
      find "$DUMPS" -maxdepth 1 -type f -name 'moltstack_[0-9]*_[0-9]*.sql' -mmin +60 | sort)
  fi
  for f in "$@"; do
    [ -f "$f" ] || die "$f gibt es nicht"
    case "$f" in *.age) die "$f ist schon verschluesselt" ;; esac
    n=$((n + 1))
    if [ "$apply" -eq 0 ]; then
      printf 'wuerde verschluesseln: %s (%s Byte)\n' "$f" "$(stat -c %s "$f")"
      continue
    fi
    [ ! -e "$f.age" ] || die "$f.age gibt es schon, nichts geaendert"
    PARTIAL="$f.age.partial"
    encrypt_to "$PARTIAL" < "$f"
    src=$(sha256sum < "$f")
    dst=$(age --decrypt --identity "$IDENT" "$PARTIAL" | sha256sum) \
      || die "$f: Rueckprobe gescheitert, Original bleibt"
    [ "$src" = "$dst" ] || die "$f: Rueckprobe ergibt einen anderen Inhalt, Original bleibt"
    touch -r "$f" "$PARTIAL"
    mv -- "$PARTIAL" "$f.age"
    PARTIAL=""
    rm -- "$f"
    printf 'verschluesselt: %s.age\n' "$f"
  done
  printf '%s Datei(en)%s\n' "$n" "$([ "$apply" -eq 1 ] || printf ', nichts geaendert (--apply fehlt)')"
}

case "${1:-}" in
  "")            dump always ;;
  --if-missing)  dump if-missing ;;
  --today)       today ;;
  --verify)      [ -n "${2:-}" ] || die "--verify braucht eine Datei"; complete "$2" ;;
  --encrypt)
    [ -n "${2:-}" ] || die "--encrypt braucht eine Zieldatei"
    [ ! -e "$2" ] || die "$2 gibt es schon"
    need_age
    encrypt_to "$2" ;;
  --encrypt-old) shift; encrypt_old "$@" ;;
  *) die "unbekannter Aufruf: $1" ;;
esac
