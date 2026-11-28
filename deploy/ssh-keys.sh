#!/usr/bin/env bash
# Lets the owner's computers into this server with their SSH keys, no password:
#   bash /opt/content-hub/app/deploy/ssh-keys.sh
# The keys come from the owner's GitHub account (github.com/maxseleznov.keys), so a key is added
# on GitHub once (Settings → SSH and GPG keys) and this script is run again for each new one.
# Nothing is removed: keys already allowed on the server stay.
set -euo pipefail

main() {
  local account=maxseleznov dir=/root/.ssh file=/root/.ssh/authorized_keys
  [ "$(id -u)" = 0 ] || { echo "Запустіть від імені root."; exit 1; }
  local keys
  keys=$(curl -fsSL --max-time 15 "https://github.com/$account.keys") || { echo "GitHub не відповів, спробуйте ще раз."; exit 1; }
  keys=$(printf '%s\n' "$keys" | grep -E '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9-]+|sk-ssh-ed25519@openssh.com|sk-ecdsa-sha2-nistp256@openssh.com) [A-Za-z0-9+/=]+' || true)
  if [ -z "$keys" ]; then
    echo "На GitHub у $account ще немає SSH-ключа. Додайте його: github.com/settings/ssh/new"
    exit 1
  fi
  install -d -m 700 "$dir"
  touch "$file" && chmod 600 "$file"
  local added=0 line
  while IFS= read -r line; do
    grep -qF "$(cut -d' ' -f2 <<<"$line")" "$file" && continue
    printf '%s %s@github\n' "$line" "$account" >> "$file"
    added=$((added + 1))
  done <<<"$keys"
  local ip
  ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' || true)
  echo "Додано ключів: $added. Тепер з Mac у Терміналі: ssh root@${ip:-<IP сервера>}"
}

main "$@"
exit
