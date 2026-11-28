#!/usr/bin/env bash
# Run daily by content-hub-backup.timer: a consistent copy of the ideas database, compressed,
# kept 30 days. If /opt/content-hub/offsite holds an rsync target (e.g. a Hetzner Storage Box:
# u123456@u123456.your-storagebox.de:content-hub/), the copies also go there, off this server.
set -euo pipefail

main() {
  local base=/opt/content-hub db=/opt/content-hub/app/data/ideas.db dir=/opt/content-hub/backups
  [ -f "$db" ] || return 0
  local file="$dir/ideas-$(date +%F).db"
  sqlite3 "$db" ".backup '$file'"
  sqlite3 "$file" 'PRAGMA integrity_check;' | grep -qx ok
  gzip -f "$file"
  chmod 600 "$file.gz"
  find "$dir" -name 'ideas-*.db.gz' -mtime +30 -delete
  if [ -s "$base/offsite" ]; then
    rsync -a -e "ssh -p 23 -i $base/offsite_key -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new" \
      "$dir/" "$(cat "$base/offsite")"
  fi
  logger -t content-hub "backup $(basename "$file").gz"
}

main "$@"
exit
