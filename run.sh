#!/usr/bin/env bash
# Запуск DispoEmail Telegram-бота.
# Токен берётся из переменной TG_BOT_TOKEN или из config.json рядом со скриптом.
set -e
cd "$(dirname "$0")"

# Локальный секрет (не коммитится): env.sh с export TG_BOT_TOKEN=...
[ -f env.sh ] && . ./env.sh

if [ -z "$TG_BOT_TOKEN" ] && [ ! -f config.json ]; then
  echo "Нет токена. Задайте TG_BOT_TOKEN или создайте config.json (см. config.json.example)."
  exit 1
fi

exec python3 -u dispoemail_bot.py
