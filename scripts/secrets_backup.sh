#!/usr/bin/env bash
# Encrypted backup of ~/.moltrust_secrets with age, outside $HOME, no plaintext.
#
#   secrets_backup.sh                    write a new encrypted file
#   secrets_backup.sh --if-changed       only when the original changed after the
#                                        newest one; offsite_backup.sh calls this
#                                        every night before it copies the directory
#   secrets_backup.sh --check-age [MIN]  for the invariant c-secrets-backup-current:
#                                        is there a change older than MIN minutes
#                                        (default 60) and newer than the newest file?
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
# Restore:  age -d -i <identity> <file>.age > ~/.moltrust_secrets && chmod 600 ~/.moltrust_secrets
set -euo pipefail

SRC="${HOME}/.moltrust_secrets"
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

# --check-copies: only the scan, for the daily invariant c-secrets-no-plaintext-copy.
# Paths first, the count as the last line.
if [ "${1:-}" = --check-copies ]; then
  find_copies
  find_copies | grep -c . || true
  exit 0
fi

# Seconds since 1970 of the newest encrypted file, 0 when there is none. Read from
# the name: it carries the time before the original was read, so a change during
# the run counts as newer than the file.
newest() {
  local f t d2='[0-9][0-9]'
  f=$(find "$DIR" -maxdepth 1 -type f -size +0 \
        -name "moltrust_secrets.$d2$d2$d2${d2}T$d2$d2${d2}Z.age" 2>/dev/null | sort | tail -1)
  [ -n "$f" ] || { echo 0; return; }
  t=${f##*/moltrust_secrets.}
  date -u -d "${t:0:4}-${t:4:2}-${t:6:5}:${t:11:2}:${t:13:2}Z" +%s
}

# Status change time, not modification time: an older file moved over the original
# (mv, cp -p) keeps its old modification time.
changed() { stat -c %Z "$SRC" 2>/dev/null; }

utc() { date -u -d "@$1" +%FT%TZ; }

case "${1:-}" in
  "") ;;
  --if-changed)
    at=$(changed) || die "$SRC nicht lesbar"
    last=$(newest)
    if [ "$at" -lt "$last" ]; then
      printf 'secrets_backup: unveraendert seit der Sicherung vom %s\n' "$(utc "$last")"
      exit 0
    fi ;;
  --check-age)
    # Findings first, the count as the last line. Only times, never content.
    at=$(changed) || { echo "UNREADABLE: $SRC nicht lesbar"; exit 2; }
    last=$(newest)
    if [ "$at" -lt "$last" ] || [ $(($(date +%s) - at)) -lt $((${2:-60} * 60)) ]; then
      echo 0
      exit 0
    fi
    if [ "$last" -eq 0 ]; then have="es gibt keine verschluesselte Sicherung"
    else have="die neueste verschluesselte Sicherung ist vom $(utc "$last")"; fi
    printf 'Die Zugangsdaten wurden am %s geaendert, %s. Die Ursache steht in logs/offsite_backup.log.\n1\n' \
      "$(utc "$at")" "$have"
    exit 1 ;;
  *) die "unbekannter Aufruf: $1" ;;
esac

[ -r "$SRC" ] || die "$SRC nicht lesbar"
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

OUT="$DIR/moltrust_secrets.$(date -u +%Y%m%dT%H%M%SZ).age"
umask 077
trap 'rm -f -- "$OUT.partial"' EXIT
age --encrypt --recipient "$RECIPIENT" --output "$OUT.partial" < "$SRC"
chmod 600 "$OUT.partial"

keys=$(grep -cE '^[A-Za-z_][A-Za-z0-9_]*=' "$SRC" || true)
printf 'secrets_backup: %s\n' "$OUT"
printf '  %s Schluessel verschluesselt, %s Byte, Empfaenger %s\n' \
  "$keys" "$(stat -c %s "$OUT.partial")" "$RECIPIENT"

# Prove it decrypts before anyone relies on it. The plaintext never reaches disk.
if [ -r "$IDENT" ]; then
  back=$(age -d -i "$IDENT" "$OUT.partial" | grep -cE '^[A-Za-z_][A-Za-z0-9_]*=' || true)
  if [ "$back" = "$keys" ]; then
    printf '  Rueckprobe: entschluesselbar, %s von %s Schluesseln wiedergefunden\n' "$back" "$keys"
  else
    printf '  Rueckprobe FEHLGESCHLAGEN: %s statt %s Schluessel — Datei verworfen\n' \
      "$back" "$keys" >&2
    exit 1
  fi
else
  printf '  Rueckprobe uebersprungen: Identitaet nicht auf diesem Host (gewollt)\n'
fi
mv -- "$OUT.partial" "$OUT"

# Plaintext copies next to the original are the leak this script replaces.
# Reported after the backup, so a fresh encrypted copy exists before anyone
# deletes them. Only paths are printed, never content.
if [ -n "$(find_copies)" ]; then
  printf '  KLARTEXT-KOPIEN in %s — nicht neben das Original kopieren, sondern dieses Skript nutzen:\n' "$HOME" >&2
  find_copies | sed 's/^/    /' >&2
  exit 3
fi
printf '  keine Klartext-Kopie in %s\n' "$HOME"
