#!/usr/bin/env bash
# Держит DispoEmail-бота живым: перезапускает при падении.
cd "$(dirname "$0")"

# Локальный секрет (не коммитится): env.sh с export TG_BOT_TOKEN=...
[ -f env.sh ] && . ./env.sh

echo "[supervisor] старт $(date '+%F %T')" >>bot.log
while true; do
  python3 -u dispoemail_bot.py >>bot.log 2>&1
  code=$?
  echo "[supervisor] бот завершился (код $code), перезапуск через 5с $(date '+%F %T')" >>bot.log
  sleep 5
done
