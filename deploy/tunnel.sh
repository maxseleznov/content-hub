#!/usr/bin/env bash
# Opens Claude's door to the internet through a Cloudflare tunnel, run once as root:
#   bash /opt/content-hub/app/deploy/tunnel.sh
#
# The server dials out to Cloudflare, so no port opens on it. Cloudflare sends
# https://hub.seleznov-partners.com.ua to 127.0.0.1:8765, where Claude's access still asks for
# the secret on every request. The tunnel's own key is made here and stays here: the script
# prints a link, the owner opens it where he is signed in to Cloudflare and allows it.
# Safe to run again: each step skips what is done. If this server already runs another
# Cloudflare tunnel, the script stops and changes nothing.
set -euo pipefail

HOST=hub.seleznov-partners.com.ua
ZONE=seleznov-partners.com.ua
NAME=content-hub
APP=/opt/content-hub/app
ETC=/etc/cloudflared

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }

main() {
  [ "$(id -u)" = 0 ] || { echo "Запустіть від імені root."; exit 1; }

  say "1/5 Програма тунелю"
  if ! command -v cloudflared >/dev/null; then
    local arch deb
    arch=$(dpkg --print-architecture)
    deb=$(mktemp --suffix=.deb)
    curl -fsSL -o "$deb" "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$arch.deb"
    dpkg -i "$deb" >/dev/null
    rm -f "$deb"
  fi
  cloudflared --version | head -1

  if [ -f "$ETC/config.yml" ] && ! grep -q "hostname: $HOST" "$ETC/config.yml"; then
    echo "На цьому сервері вже працює інший тунель Cloudflare ($ETC/config.yml):"
    grep -E 'hostname:' "$ETC/config.yml" || true
    echo "Нічого не змінено. Надішліть цей текст Claude, він допише нашу адресу до наявного тунелю."
    exit 1
  fi

  say "2/5 Дозвіл від Cloudflare"
  if [ ! -f /root/.cloudflared/cert.pem ]; then
    echo "Зараз з'явиться посилання. Відкрийте його в браузері, де ви увійшли в Cloudflare,"
    echo "оберіть домен $ZONE і натисніть Authorize. Скрипт продовжить сам."
    cloudflared tunnel login
  fi
  echo "Дозвіл є."

  say "3/5 Тунель $NAME"
  cloudflared tunnel info "$NAME" >/dev/null 2>&1 || cloudflared tunnel create "$NAME" >/dev/null
  local id
  id=$(cloudflared tunnel list --name "$NAME" --output json \
    | python3 -c 'import json,sys; t=json.load(sys.stdin); print(t[0]["id"] if t else "")')
  [ -n "$id" ] || { echo "Не вдалося знайти тунель $NAME."; exit 1; }
  install -d -m 700 "$ETC"
  [ -f "$ETC/$id.json" ] || install -m 600 "/root/.cloudflared/$id.json" "$ETC/$id.json"
  cat > "$ETC/config.yml" <<EOF
tunnel: $id
credentials-file: $ETC/$id.json
ingress:
  - hostname: $HOST
    service: http://127.0.0.1:8765
  - service: http_status:404
EOF
  cloudflared tunnel route dns --overwrite-dns "$NAME" "$HOST" 2>&1 | tail -1

  say "4/5 Тунель як служба сервера"
  if systemctl list-unit-files cloudflared.service >/dev/null 2>&1 && systemctl cat cloudflared >/dev/null 2>&1; then
    systemctl restart cloudflared
  else
    cloudflared service install >/dev/null 2>&1
  fi
  systemctl enable --now cloudflared >/dev/null 2>&1 || true

  say "5/5 Адреса в налаштуваннях доступу для Claude"
  if grep -q '^MCP_PUBLIC_HOSTS=' "$APP/.env"; then
    sed -i "s/^MCP_PUBLIC_HOSTS=.*/MCP_PUBLIC_HOSTS=$HOST/" "$APP/.env"
  else
    echo "MCP_PUBLIC_HOSTS=$HOST" >> "$APP/.env"
  fi
  (cd "$APP" && docker compose up -d --force-recreate mcp >/dev/null 2>&1)

  local token code bad
  token=$(sed -n 's/^MCP_TOKEN=//p' "$APP/.env")
  echo "Чекаю, поки адреса запрацює (до 2 хвилин)…"
  for _ in $(seq 1 24); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 \
      -H 'Accept: application/json, text/event-stream' -H 'Content-Type: application/json' \
      -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "https://$HOST/$token/mcp" || true)
    [ "$code" = 200 ] && break
    sleep 5
  done
  bad=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "https://$HOST/mcp" || true)

  say "Готово"
  echo "Адреса з секретом: $([ "$code" = 200 ] && echo працює || echo "відповідає $code")"
  echo "Адреса без секрету: $([ "$bad" = 404 ] && echo "закрита, як і має бути" || echo "відповідає $bad")"
  echo
  echo "Адреса для підключення в Claude (це секрет: не пересилайте її в чати, вставте лише в налаштування Claude):"
  echo
  echo "  https://$HOST/$token/mcp"
}

main "$@"
exit
