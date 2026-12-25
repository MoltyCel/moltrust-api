#!/bin/bash
# Daily archive of the web root and the two checkouts, 0600, kept for 7 days.
# Moved into the repository unchanged on 23.12.2026 (ops FIX-DUMP-KLARTEXT); it
# ran from ~/scripts until then. It holds code and pages, no database dump: that
# one is written by scripts/backup_db.sh, encrypted.
# 11.10.2026: secrets are not in this archive; scripts/secrets_backup.sh keeps them age-encrypted.
# 11.10.2026 (BP2): no .env* files either; they carry the same keys.
umask 077
DATE=$(date +%Y-%m-%d)
BACKUP_DIR=/var/backups/moltrust
mkdir -p $BACKUP_DIR

tar -czf $BACKUP_DIR/moltrust-backup-$DATE.tar.gz \
  --exclude='.env*' \
  /var/www/html/ \
  /home/moltstack/moltstack/ \
  /home/moltstack/moltguard/ \
  2>/dev/null

# Retain only last 7 days
find $BACKUP_DIR -name "moltrust-backup-*.tar.gz" -mtime +7 -delete

echo "[$(date)] Backup completed: $BACKUP_DIR/moltrust-backup-$DATE.tar.gz"
echo "Size: $(du -sh $BACKUP_DIR/moltrust-backup-$DATE.tar.gz | cut -f1)"
