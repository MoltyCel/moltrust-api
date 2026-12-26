#!/usr/bin/env bash
# Encrypted backup of the files with credentials (MUST and ALSO below) with age, outside
# $HOME, no plaintext. One encrypted file per original.
#
#   secrets_backup.sh                    write a new encrypted file for each
#   secrets_backup.sh --if-changed       only for those that changed after their
#                                        newest one; offsite_backup.sh calls this
#                                        every night before it copies the directory
#   secrets_backup.sh --check-age [MIN]  for the invariant c-secrets-backup-current:
#                                        which originals have a change older than MIN
#                                        minutes (default 60) and newer than their
#                                        newest file, or are missing?
#   secrets_backup.sh --check-copies     for the invariant c-secrets-no-plaintext-copy
#
# Why this exists: on 2026-10-03 eleven hand-made plaintext copies were found in
# $HOME holding 28 credentials that were still live, the oldest from 2026-06-03,
# plus two more under ~/secret-backups and ~/cleanup-backups. Every one of them
# was a `cp` before an edit.
#
# age rather than gpg because the only gpg key on this host is ed25519 [SC] with
# no encryption subkey — it cannot encrypt at all.
#
# What this enforces so it cannot be forgotten at 2am:
#   - the target lies outside $HOME, so a careless rm or a home-directory backup
#     cannot reach or carry the secrets,
#   - the target is not world-writable, because an encrypted file in a shared
#     directory can still be replaced with someone else's,
#   - age reads stdin and writes the target directly: no temp file, no
#     intermediate plaintext, nothing a crash can leave behind,
#   - the result is 0600 and carries a UTC timestamp,
#   - the run fails unless the result decrypts again, and only then the file gets
#     its final name: a file that does not open must not count as the newest one,
#   - the run fails if a plaintext copy of the secrets lies in $HOME, and names
#     it. The six copies deleted on 2026-10-11 were all a `cp` before an edit,
#     none came from this script. Before editing ~/.moltrust_secrets, run this
#     script instead of copying the file (CLAUDE.md).
#
# Only the PUBLIC recipient is needed to make a backup. Keep the private
# identity off this host if you can: next to the file it protects it only helps
# against the backup directory leaking on its own.
#
# Restore:  age -d -i <identity> <name>.<time>.age > ~/<path> && chmod 600 ~/<path>
#           name is the path below $HOME without its leading dot, / and /. as _
set -euo pipefail

# Paths below $HOME. Until 25.12.2026 only the first one was saved, and
# offsite_backup.sh leaves out every .env*, so a lost server would have taken
# MoltGuard's current .env with it (ops DEFEKT-MOLTGUARD-ENV-SICHERUNG-1224).
# MUST: has to be there. One that is gone makes the guard red until this line changes.
# ALSO: shell patterns for the usual places of credentials. What matches is saved,
# so the .env of a new service is in without a change here. This repository is
# public: a file in an unusual place gets a pattern, not its name.
# Left out on purpose: the keys to the backup itself (~/.config/age, ~/.config/restic)
# and the key of hash_api_keys.py, which must not lie next to what it opens.
MUST=".moltrust_secrets moltguard/.env .taskmarket/keystore.json"
ALSO=".pgpass .pypirc .aws/credentials .config/clawhub/config.json .*_key .*-key.json *-key.txt
  .moltrust/*identity*.json .moltrust_testdids/* .gnupg/private-keys-v1.d/*.key .ssh/*
  */.env */.env.* */*.env */secrets/*"
DIR="${SECRETS_BACKUP_DIR:-/var/backups/moltstack-secrets}"
IDENT="${SECRETS_BACKUP_IDENTITY:-${HOME}/.config/age/secrets.key}"
RECIPIENT="${SECRETS_BACKUP_RECIPIENT:-}"

die() { printf 'secrets_backup: %s\n' "$1" >&2; exit 1; }

# Every plaintext copy of the secrets under $HOME, one path per line.
find_copies() {
  find "$HOME" -xdev -path "$HOME/.cache" -prune -o -type f \
    \( -name '.moltrust_secrets?*' -o -name 'moltrust_secrets*' \
       -o -path "$HOME/cleanup-backups/*/.moltrust_secrets" \) \
    ! -name '*.age' -print 2>/dev/null | sort
}

# Every original, one path per line. The patterns expand here, inside of $HOME.
sources() (
  cd "$HOME" || exit 1
  # shellcheck disable=SC2086
  { printf '%s\n' $MUST
    for p in $ALSO; do
      case "$p" in *.pub|*.bak*|*.example|.ssh/known_hosts*) continue ;; esac
      [ ! -f "$p" ] || printf '%s\n' "$p"
    done
  } | awk '!seen[$0]++'
)

# Name of the encrypted files of one original: moltguard/.env -> moltguard_env.
stem() { local s=${1#.}; s=${s//\/./_}; printf '%s\n' "${s//\//_}"; }

# --check-copies: only the scan, for the daily invariant c-secrets-no-plaintext-copy.
# Paths first, the count as the last line.
if [ "${1:-}" = --check-copies ]; then
  find_copies
  find_copies | grep -c . || true
  exit 0
fi

# Seconds since 1970 of the newest encrypted file with this name, 0 when there is
# none. Read from the file name: it carries the time before the original was read,
# so a change during the run counts as newer than the file.
newest() {
  local f t d2='[0-9][0-9]'
  f=$(find "$DIR" -maxdepth 1 -type f -size +0 \
        -name "$1.$d2$d2$d2${d2}T$d2$d2${d2}Z.age" 2>/dev/null | sort | tail -1)
  [ -n "$f" ] || { echo 0; return; }
  t=${f##*/"$1".}
  date -u -d "${t:0:4}-${t:4:2}-${t:6:5}:${t:11:2}:${t:13:2}Z" +%s
}

# Status change time, not modification time: an older file moved over the original
# (mv, cp -p) keeps its old modification time.
changed() { [ -r "$HOME/$1" ] && stat -c %Z "$HOME/$1" 2>/dev/null; }

utc() { date -u -d "@$1" +%FT%TZ; }

MODE="${1:-}"
case "$MODE" in
  ""|--if-changed) ;;
  --check-age)
    # One line per finding, the count as the last line. Only paths and times.
    n=0
    while IFS= read -r path; do
      if ! at=$(changed "$path"); then
        printf '~/%s: fehlt oder ist nicht lesbar\n' "$path"
        n=$((n + 1))
        continue
      fi
      last=$(newest "$(stem "$path")")
      if [ "$at" -lt "$last" ] || [ $(($(date +%s) - at)) -lt $((${2:-60} * 60)) ]; then continue; fi
      if [ "$last" -eq 0 ]; then have=keine; else have="vom $(utc "$last")"; fi
      printf '~/%s: geaendert am %s, neueste verschluesselte Sicherung: %s (Ursache: logs/offsite_backup.log)\n' \
        "$path" "$(utc "$at")" "$have"
      n=$((n + 1))
    done <<< "$(sources)"
    echo "$n"
    [ "$n" -eq 0 ] || exit 1
    exit 0 ;;
  *) die "unbekannter Aufruf: $MODE" ;;
esac

# What this run has to save. A file that is missing is reported and fails the run
# at its end; it does not keep the others out of the backup.
todo="" failed=0
while IFS= read -r path; do
  if ! at=$(changed "$path"); then
    printf 'secrets_backup: ~/%s fehlt oder ist nicht lesbar\n' "$path" >&2
    failed=1
    continue
  fi
  if [ "$MODE" = --if-changed ]; then
    last=$(newest "$(stem "$path")")
    if [ "$at" -lt "$last" ]; then
      printf 'secrets_backup: ~/%s unveraendert seit der Sicherung vom %s\n' "$path" "$(utc "$last")"
      continue
    fi
  fi
  todo+="$path"$'\n'
done <<< "$(sources)"
[ -n "$todo" ] || exit "$failed"

command -v age >/dev/null || die "age fehlt"

case "$DIR" in
  "$HOME"|"$HOME"/*) die "Ziel liegt in \$HOME ($DIR) — genau der Fehler, den das hier verhindern soll" ;;
esac
[ -d "$DIR" ] || die "Ziel $DIR existiert nicht. Einmalig als root:
    sudo install -d -o $(id -un) -g $(id -gn) -m 700 $DIR"
[ -w "$DIR" ] || die "Ziel $DIR ist nicht beschreibbar"
perm=$(stat -c %a "$DIR")
case "$perm" in
  *7|*6|*3|*2) die "Ziel $DIR ist welt-schreibbar ($perm) — Rechte auf 700 setzen" ;;
esac

# The recipient may be given directly, so a host can make backups without ever
# holding the private identity.
if [ -z "$RECIPIENT" ]; then
  [ -r "$IDENT" ] || die "weder SECRETS_BACKUP_RECIPIENT gesetzt noch Identitaet $IDENT lesbar"
  RECIPIENT=$(age-keygen -y "$IDENT") || die "Empfaenger aus $IDENT nicht ableitbar"
fi

umask 077
PART=""
trap '[ -z "$PART" ] || rm -f -- "$PART"' EXIT

# save PATH: encrypt, prove that it opens, then give it its final name.
save() {
  local src="$HOME/$1" out
  out="$DIR/$(stem "$1").$(date -u +%Y%m%dT%H%M%SZ).age"
  PART="$out.partial"
  if ! { age --encrypt --recipient "$RECIPIENT" --output "$PART" < "$src" && chmod 600 "$PART"; }; then
    printf 'secrets_backup: ~/%s nicht verschluesselt\n' "$1" >&2
    return 1
  fi
  # Prove it decrypts before anyone relies on it. The plaintext never reaches disk.
  if [ ! -r "$IDENT" ]; then
    printf '  Rueckprobe uebersprungen: Identitaet nicht auf diesem Host (gewollt)\n'
  elif age -d -i "$IDENT" "$PART" | cmp -s - "$src"; then
    printf '  Rueckprobe: entschluesselbar und gleich dem Original\n'
  else
    printf '  Rueckprobe FEHLGESCHLAGEN: ~/%s kommt nicht gleich zurueck, Datei verworfen\n' "$1" >&2
    rm -f -- "$PART"
    return 1
  fi
  mv -- "$PART" "$out" || return 1
  printf 'secrets_backup: ~/%s gesichert als %s, %s Byte, Empfaenger %s\n' \
    "$1" "$out" "$(stat -c %s "$out")" "$RECIPIENT"
}

while IFS= read -r path; do
  save "$path" || failed=1
done <<< "${todo%$'\n'}"

# Plaintext copies next to the original are the leak this script replaces.
# Reported after the backup, so a fresh encrypted copy exists before anyone
# deletes them. Only paths are printed, never content.
if [ -n "$(find_copies)" ]; then
  printf '  KLARTEXT-KOPIEN in %s — nicht neben das Original kopieren, sondern dieses Skript nutzen:\n' "$HOME" >&2
  find_copies | sed 's/^/    /' >&2
  [ "$failed" -eq 0 ] || exit 1
  exit 3
fi
printf '  keine Klartext-Kopie in %s\n' "$HOME"
exit "$failed"
