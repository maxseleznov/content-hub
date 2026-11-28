#!/usr/bin/env bash
# Run every 2 minutes by content-hub-update.timer: when GitHub has a new commit on main,
# take it and restart the programs. The work is in a function so that a new copy of this very
# file, written by the reset, can't change what runs halfway.
set -euo pipefail

main() {
  local base=/opt/content-hub app=/opt/content-hub/app
  # a private repository is read with the deploy key; a public one needs none
  [ -f "$base/deploy_key" ] && export GIT_SSH_COMMAND="ssh -i $base/deploy_key -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
  cd "$app"
  git fetch -q origin main
  local now new
  now=$(git rev-parse HEAD)
  new=$(git rev-parse origin/main)
  [ "$now" = "$new" ] && return 0
  git reset -q --hard origin/main
  docker compose up -d --build --remove-orphans
  docker image prune -f >/dev/null
  # A changed timer or service file takes effect too
  install -m 644 deploy/systemd/content-hub-*.service deploy/systemd/content-hub-*.timer /etc/systemd/system/
  systemctl daemon-reload
  logger -t content-hub "updated ${now:0:7} -> ${new:0:7}"
}

main "$@"
exit
