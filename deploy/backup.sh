#!/bin/sh
# Nightly logical backup with 14-day retention. Runs inside the `backup`
# service (postgres:16-alpine) with PGHOST/PGUSER/PGPASSWORD set.
set -eu

KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
DIR=/backups

mkdir -p "$DIR"

echo "backup: started $(date -u +%Y-%m-%dT%H:%M:%SZ)"
while true; do
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    file="$DIR/xinqidian-$stamp.dump"
    if pg_dump --format=custom --no-owner --file="$file.partial"; then
        mv "$file.partial" "$file"
        echo "backup: wrote $file ($(du -h "$file" | cut -f1))"
    else
        rm -f "$file.partial"
        echo "backup: FAILED at $stamp" >&2
    fi
    find "$DIR" -name 'xinqidian-*.dump' -mtime +"$KEEP_DAYS" -delete
    sleep 86400
done
