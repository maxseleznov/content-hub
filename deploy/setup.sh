#!/usr/bin/env bash
# One-time setup of the content hub on a server (Ubuntu), run as root:
#   curl -fsSL raw.githubusercontent.com/maxseleznov/content-hub/main/deploy/setup.sh -o setup.sh; bash setup.sh
#   (no Shift symbols in it: the browser console of Hetzner may garble them)
#
# What it does, in order (safe to run again: every step skips what is already done):
#   1. installs Docker, git and sqlite3 if they are missing;
#   2. a public repository is read as it is; a private one gets a read-only deploy key, and the
#      script waits until it is added to the repository;
#   3. downloads the code to /opt/content-hub/app;
#   4. asks for the bot token and the owner's chat (typed here, never sent anywhere else),
#      makes a random secret for Claude's access and writes them to .env, readable by root only;
#   5. starts the bot and Claude's access (listening on 127.0.0.1 only);
#   6. turns on the automatic update from GitHub (every 2 minutes) and the daily backup.
set -euo pipefail

PUBLIC_REPO="https://github.com/maxseleznov/content-hub.git"
PRIVATE_REPO="git@github.com:maxseleznov/content-hub.git"
BASE=/opt/content-hub
APP="$BASE/app"
KEY="$BASE/deploy_key"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }

# Telegram knows the token: getMe answers ok only to a right one
token_works() { curl -fsS --max-time 10 "https://api.telegram.org/bot$1/getMe" 2>/dev/null | grep -q '"ok":true'; }

# The browser console of Hetzner may lose Shift on symbols: «:» arrives as «;» and «_» as «-».
# The token is digits, a colon and letters, digits, «-» and «_», so a typed token is repaired by
# trying «_» for each «-» until Telegram accepts one (at most 256 tries).
repair_token() {
  local typed="${1//;/:}"
  token_works "$typed" && { echo "$typed"; return 0; }
  local -a spots=()
  local i
  for ((i = 0; i < ${#typed}; i++)); do [ "${typed:i:1}" = "-" ] && spots+=("$i"); done
  local n=${#spots[@]}
  [ "$n" -gt 0 ] && [ "$n" -le 8 ] || return 1
  local mask try j
  for ((mask = 1; mask < (1 << n); mask++)); do
    try="$typed"
    for ((j = 0; j < n; j++)); do
      (( mask & (1 << j) )) && try="${try:0:${spots[j]}}_${try:$((spots[j] + 1))}"
    done
    token_works "$try" && { echo "$try"; return 0; }
  done
  return 1
}

main() {
  [ "$(id -u)" = 0 ] || { echo "Запустіть від імені root (sudo -i)."; exit 1; }
  # When piped from curl, questions must be read from the terminal, not from the script itself
  exec 3</dev/tty || { echo "Потрібен термінал, щоб відповісти на питання."; exit 1; }

  say "1/6 Програми"
  if ! command -v docker >/dev/null; then
    apt-get update -q && apt-get install -y -q docker.io
  fi
  if ! docker compose version >/dev/null 2>&1; then
    apt-get install -y -q docker-compose-v2 || apt-get install -y -q docker-compose-plugin
  fi
  command -v git >/dev/null && command -v sqlite3 >/dev/null && command -v openssl >/dev/null \
    || { apt-get update -q && apt-get install -y -q git sqlite3 openssl curl; }
  systemctl enable --now docker >/dev/null

  say "2/6 Доступ до коду (лише читання)"
  mkdir -p "$BASE" && chmod 700 "$BASE"
  local repo="$PUBLIC_REPO"
  if ! GIT_TERMINAL_PROMPT=0 git ls-remote "$repo" >/dev/null 2>&1; then
    repo="$PRIVATE_REPO"
    [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N '' -C "content-hub-deploy@$(hostname)" -f "$KEY"
    export GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
    if ! git ls-remote "$repo" >/dev/null 2>&1; then
      echo "Додайте цей ключ у GitHub: репозиторій content-hub → Settings → Deploy keys → Add deploy key"
      echo "(галочку «Allow write access» НЕ ставити). Або надішліть цей рядок Claude, він додасть сам:"
      echo
      cat "$KEY.pub"
      until git ls-remote "$repo" >/dev/null 2>&1; do
        read -r -u 3 -p $'\nКоли ключ додано, натисніть Enter… '
      done
    fi
  fi
  echo "Код доступний."

  say "3/6 Код"
  if [ -d "$APP/.git" ]; then
    git -C "$APP" pull -q --ff-only
  else
    git clone -q "$repo" "$APP"
  fi

  say "4/6 Налаштування"
  if [ -f "$APP/.env" ]; then
    echo "Налаштування вже є ($APP/.env), не чіпаю."
  else
    local bot chat host token
    local typed
    while true; do
      read -r -s -u 3 -p "Токен бота від @BotFather (під час введення не видно): " typed; echo
      [ -n "$typed" ] || { echo "Без токена бот не запуститься."; continue; }
      if bot="$(repair_token "$typed")"; then echo "Telegram прийняв токен."; break; fi
      echo "Telegram не прийняв цей токен. Перевірте його в @BotFather і введіть ще раз."
    done
    read -r -u 3 -p "Номер вашого чату в Telegram (Claude його підкаже): " chat
    [[ "$chat" =~ ^-?[0-9]+$ ]] || { echo "Номер чату — це лише цифри."; exit 1; }
    read -r -u 3 -p "Адреса для Claude, якщо вже є (наприклад ideas.example.com), або Enter: " host
    token="$(openssl rand -hex 24)"
    ( umask 077
      printf 'TELEGRAM_BOT_TOKEN=%s\nOWNER_CHAT_IDS=%s\nMCP_TOKEN=%s\nMCP_PUBLIC_HOSTS=%s\n' \
        "$bot" "$chat" "$token" "$host" > "$APP/.env" )
    echo "Записано в $APP/.env (читає лише root)."
  fi
  mkdir -p "$APP/data" "$BASE/backups"
  chown 10001:10001 "$APP/data" && chmod 700 "$APP/data" "$BASE/backups"

  say "5/6 Запуск"
  (cd "$APP" && docker compose up -d --build --remove-orphans)

  say "6/6 Автооновлення й резервні копії"
  install -m 644 "$APP"/deploy/systemd/content-hub-*.service "$APP"/deploy/systemd/content-hub-*.timer /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now content-hub-update.timer content-hub-backup.timer >/dev/null

  sleep 5
  say "Готово"
  (cd "$APP" && docker compose ps --format 'table {{.Service}}\t{{.State}}')
  local code
  code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $(sed -n 's/^MCP_TOKEN=//p' "$APP/.env")" \
    -H 'Accept: application/json, text/event-stream' -H 'Content-Type: application/json' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' http://127.0.0.1:8765/mcp || true)
  echo "Доступ для Claude на сервері: $([ "$code" = 200 ] && echo працює || echo "відповідає $code")"
  echo "Напишіть своєму боту /start у Telegram."
  echo "Секрет для Claude: sudo sed -n 's/^MCP_TOKEN=//p' $APP/.env  (не пересилайте його в чати)."
}

main "$@"
exit
