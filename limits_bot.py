#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Отдельный Telegram-бот: раз в час присылает остаток лимитов.

Что умеет:
  • показывает остаток недельного лимита Token Harbor по каждому аккаунту;
  • показывает израсходованные минуты GitHub Actions за месяц;
  • позволяет добавлять/удалять аккаунты прямо в Telegram;
  • помечает аккаунты по машине (📱 телефон / 💻 ПК), чтобы один бот
    обслуживал сразу две установки OpenCode;
  • шлёт отчёт автоматически каждый час.

Зависимостей нет — только стандартная библиотека Python 3.8+.

Запуск:
  LIMITS_BOT_TOKEN="123:ABC..." python3 limits_bot.py
"""

import os
import re
import sys
import json
import time
import html
import uuid
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone

import oc_api

# --------------------------------------------------------------------------- #
#  Настройки
# --------------------------------------------------------------------------- #
TG_API = "https://api.telegram.org"
TH_API = "https://tokenharbor.ai/api/cli/free-tier"
GH_API = "https://api.github.com"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.environ.get("STATE_FILE", os.path.join(BASE_DIR, "limits_state.json"))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME", "0"))  # 0 — без ограничения
REPORT_INTERVAL = int(os.environ.get("REPORT_INTERVAL", "3600"))  # раз в час
POLL_TIMEOUT = 25
START_TIME = time.time()
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"

STATE_LOCK = __import__("threading").RLock()
STATE = {"offset": 0, "subscribers": [], "accounts": [], "gh_repo": "", "owners": []}


# --------------------------------------------------------------------------- #
#  Состояние
# --------------------------------------------------------------------------- #
def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                STATE.update(
                    {
                        "offset": d.get("offset", 0),
                        "subscribers": d.get("subscribers", []) or [],
                        "accounts": d.get("accounts", []) or [],
                        "gh_repo": d.get("gh_repo", "") or "",
                        "owners": d.get("owners", []) or [],
                    }
                )
        except Exception as e:
            print("[state] ошибка чтения:", e)

    # Владельцы: один раз сеются из подписчиков и больше не уменьшаются,
    # чтобы /stop не открывал бота посторонним.
    if not STATE.get("owners") and STATE.get("subscribers"):
        STATE["owners"] = list(STATE["subscribers"])


def save_state():
    with STATE_LOCK:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(STATE, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)


# --------------------------------------------------------------------------- #
#  HTTP
# --------------------------------------------------------------------------- #
def http_json(url, method="GET", body=None, headers=None, timeout=30):
    hdrs = {"Accept": "application/json", "User-Agent": UA}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"error": raw[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


# --------------------------------------------------------------------------- #
#  Telegram
# --------------------------------------------------------------------------- #
def load_token():
    tok = (os.environ.get("LIMITS_BOT_TOKEN") or "").strip()
    if tok:
        return tok
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return (json.load(f).get("limits_bot_token") or "").strip()
        except Exception:
            pass
    return ""


TOKEN = load_token()


def tg(method, params=None, timeout=60):
    return http_json(
        "%s/bot%s/%s" % (TG_API, TOKEN, method),
        method="POST",
        body=params or {},
        timeout=timeout,
    )[1]


def tg_send(chat_id, text, markup=None):
    p = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if markup:
        p["reply_markup"] = markup
    return tg("sendMessage", p)


def esc(t):
    return html.escape(str(t if t is not None else ""))


# --------------------------------------------------------------------------- #
#  Доступ (владелец). Чужие чаты игнорируются полностью.
# --------------------------------------------------------------------------- #
def allowed_ids():
    """Кому разрешено пользоваться ботом: ALLOWED_CHAT_IDS (через запятую)
    или список владельцев (не путать с подписчиками — владелец не удаляется)."""
    raw = (os.environ.get("ALLOWED_CHAT_IDS") or "").strip()
    if raw:
        return {x.strip() for x in raw.split(",") if x.strip()}
    ids = {str(x) for x in STATE.get("owners", [])}
    if not ids:
        ids = {str(x) for x in STATE.get("subscribers", [])}
    return ids


def is_allowed(chat_id):
    allow = allowed_ids()
    return (not allow) or (str(chat_id) in allow)


# --------------------------------------------------------------------------- #
#  Данные лимитов
# --------------------------------------------------------------------------- #
def th_fetch(key):
    """Возвращает dict по аккаунту Token Harbor или None."""
    status, d = http_json(TH_API, headers={"Authorization": "Bearer " + key})
    if status != 200 or not isinstance(d, dict):
        return {"status": "HTTP %s" % status, "used": -1}
    used = d.get("used_pct")
    used = used if isinstance(used, (int, float)) else -1
    reset = d.get("reset_at") or ""
    if reset:
        reset = str(reset).replace("T", " ")[:16]
    return {
        "used": used,
        "left": max(0, 100 - used) if used >= 0 else -1,
        "exhausted": bool(d.get("exhausted")),
        "reset": reset,
        "plan": d.get("plan_name"),
        "rpm": d.get("rpm_limit"),
        "status": "ok",
    }


def gh_minutes(repo):
    """Суммарные минуты GitHub Actions за текущий месяц (справочно)."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        try:
            import subprocess

            token = subprocess.check_output(
                ["gh", "auth", "token"], text=True, timeout=15
            ).strip()
        except Exception:
            token = ""
    if not token or not repo:
        return None
    since = datetime.now(timezone.utc).strftime("%Y-%m-01T00:00:00Z")
    total_ms = 0
    page = 1
    try:
        while page <= 3:
            url = "%s/repos/%s/actions/runs?per_page=100&page=%d&created=>=%s" % (
                GH_API,
                repo,
                page,
                urllib.parse.quote(since),
            )
            status, d = http_json(
                url,
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            if status != 200:
                return None
            runs = d.get("workflow_runs") or []
            for r in runs:
                total_ms += int(r.get("run_duration_ms") or 0)
            if len(runs) < 100:
                break
            page += 1
        return round(total_ms / 60000.0, 1)
    except Exception:
        return None


def pct_icon(p):
    if p < 0:
        return "⚪"
    if p <= 0:
        return "⛔"
    if p < 10:
        return "🔴"
    if p < 50:
        return "🟡"
    return "🟢"


# --------------------------------------------------------------------------- #
#  Отчёт
# --------------------------------------------------------------------------- #
def mask_key(key):
    key = str(key or "")
    return (key[:14] + "…" + key[-4:]) if len(key) > 20 else "…"


def approx_reset(a):
    """Примерная дата сброса недельного лимита: +7 дней от добавления ключа."""
    ts = (a or {}).get("added_at")
    if not ts:
        return ""
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return "~" + (dt + timedelta(days=7)).strftime("%d.%m")


def build_report():
    accs = STATE.get("accounts", [])
    id2num = {id(a): i + 1 for i, a in enumerate(accs)}
    now = datetime.now().strftime("%d.%m.%Y %H:%M")
    lines = ["📊 <b>Остаток лимитов</b>", "🕒 " + now, ""]

    if not accs:
        lines.append("Аккаунтов пока нет. Добавьте: <code>/add</code>")
    else:
        groups = {}
        for a in accs:
            groups.setdefault(a.get("machine") or "прочее", []).append(a)
        for mach in sorted(groups.keys()):
            icon = {"phone": "📱", "телефон": "📱", "pc": "💻", "пк": "💻"}.get(
                mach.lower(), "🔧"
            )
            lines.append("<b>%s %s</b>" % (icon, esc(mach)))
            for a in groups[mach]:
                d = th_fetch(a["key"])
                label = esc(a.get("label") or "аккаунт")
                num = id2num.get(id(a), 0)
                lines.append("<b>%d. %s</b>" % (num, label))
                if d["used"] < 0:
                    lines.append("   ⚪ %s" % esc(d.get("status")))
                    continue
                left = d["left"]
                extra = " · исчерпан" if d["exhausted"] and left <= 0 else ""
                reset_txt = d.get("reset") or approx_reset(a)
                reset = (" · сброс " + esc(reset_txt)) if reset_txt else ""
                lines.append(
                    "   %s <b>%d%%</b> (исп. %d%%)%s%s"
                    % (pct_icon(left), left, d["used"], extra, reset)
                )
            lines.append("")

    # GitHub Actions
    mins = gh_minutes(STATE.get("gh_repo", ""))
    lines.append("────────────")
    lines.append("⚙️ <b>GitHub Actions</b>")
    if mins is None:
        lines.append(
            "За месяц: н/д (публичный репозиторий — бесплатно, лимит не применяется)"
        )
    else:
        lines.append(
            "За месяц: ~<b>%s</b> мин · публичный репозиторий — лимит не применяется"
            % mins
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
#  Клавиатуры
# --------------------------------------------------------------------------- #
def machine_markup():
    return {
        "inline_keyboard": [
            [
                {"text": "📱 Телефон", "callback_data": "machine:phone"},
                {"text": "💻 ПК", "callback_data": "machine:pc"},
                {"text": "Обе машины", "callback_data": "machine:both"},
            ]
        ]
    }


def label_suggestions():
    """Варианты названий: следующие свободные «Token Harbor N»."""
    used = 0
    for a in STATE.get("accounts", []):
        m = re.search(r"(\d+)\s*$", str(a.get("label") or ""))
        if m:
            used = max(used, int(m.group(1)))
        else:
            used = max(used, 1)
    out = []
    for n in range(used + 1, used + 4):
        out.append("Token Harbor" if n == 1 else "Token Harbor %d" % n)
    return out


def label_markup():
    rows = [[{"text": s, "callback_data": "label:" + s}] for s in label_suggestions()]
    rows.append([{"text": "✏️ Своё название", "callback_data": "label:__custom__"}])
    return {"inline_keyboard": rows}


def accounts_markup(prefix, title="Выберите аккаунт"):
    accs = STATE.get("accounts", [])
    rows = []
    for i, a in enumerate(accs):
        label = a.get("label") or ("аккаунт %d" % (i + 1))
        tag = {"phone": "📱", "pc": "💻", "both": "📱+💻"}.get(
            a.get("machine") or "", a.get("machine") or "—"
        )
        rows.append(
            [
                {
                    "text": "%d. %s %s" % (i + 1, label, tag),
                    "callback_data": "%s:%d" % (prefix, i),
                }
            ]
        )
    return {"inline_keyboard": rows}


def help_text():
    return (
        "🤖 <b>Бот лимитов</b>\n\n"
        "/report — прислать отчёт сейчас\n"
        "/limits — то же, что /report\n"
        "/list — список аккаунтов\n"
        "/add — добавить аккаунт (по шагам)\n"
        "/add <code>ключ|название</code> — добавить одной строкой\n"
        "  ключ сразу ставится в OpenCode — обе машины (телефон и ПК)\n"
        "/del — удалить аккаунт (выбор кнопками)\n"
        "/machine — сменить машину (выбор кнопками)\n"
        "/stop — отключить ежечасную рассылку\n"
        "/help — эта справка\n\n"
        "Отчёт приходит автоматически каждый час."
    )


def account_list_text():
    accs = STATE.get("accounts", [])
    if not accs:
        return "Аккаунтов нет. Добавьте: /add"
    out = ["📇 <b>Аккаунты</b>"]
    for i, a in enumerate(accs, 1):
        out.append(
            "%d. %s · %s"
            % (i, esc(a.get("label") or "—"), esc(a.get("machine") or "—"))
        )
    return "\n".join(out)


# --------------------------------------------------------------------------- #
#  Команды
# --------------------------------------------------------------------------- #
def subscribe(chat_id):
    if chat_id not in STATE["subscribers"]:
        STATE["subscribers"].append(chat_id)
    if not STATE.get("owners"):
        STATE["owners"] = [chat_id]
    save_state()


def unsubscribe(chat_id):
    if chat_id in STATE["subscribers"]:
        STATE["subscribers"].remove(chat_id)
        save_state()


def send_report(chat_id):
    tg_send(chat_id, build_report())


def tg_download(file_id):
    res = tg("getFile", {"file_id": file_id})
    if not res.get("ok"):
        return None
    path = res["result"].get("file_path")
    url = "%s/file/bot%s/%s" % (TG_API, TOKEN, path)
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return r.read()
    except Exception:
        return None


def _norm_machine(machine):
    m = str(machine or "").strip().lower()
    if m in ("pc", "пк", "комп", "computer"):
        return "pc"
    if m in ("both", "обе", "оба", "все", "телефон+пк", "пк+телефон"):
        return "both"
    return "phone"


def _store_account(key, label, machine):
    """Добавляет аккаунт в состояние и в OpenCode. Возвращает (ok, message)."""
    key = (key or "").strip()
    machine = _norm_machine(machine)
    label = (label or "").strip() or "аккаунт"
    if len(key) < 12:
        return False, "ключ слишком короткий"
    for a in STATE.get("accounts", []):
        if a.get("key") == key:
            a["machine"] = machine
            return True, "уже был в списке"
    ok, msg, entry = oc_api.install(key, label)
    item = {"key": key, "label": label, "machine": machine,
            "added_at": datetime.now(timezone.utc).isoformat()}
    if entry:
        item["oc_id"] = entry.get("id")
        if entry.get("label"):
            item["label"] = entry.get("label")
    STATE["accounts"].append(item)
    return ok, msg


def import_accounts(chat_id, payload):
    """Импорт из JSON: {"machine":"pc","accounts":[{"key","label"}]} или список."""
    if isinstance(payload, dict):
        default_machine = str(payload.get("machine") or "pc")
        items = payload.get("accounts") or []
    elif isinstance(payload, list):
        default_machine = "pc"
        items = payload
    else:
        tg_send(chat_id, "⚠️ Неверный формат JSON.")
        return
    added = 0
    installed = 0
    failed = []
    for it in items:
        if not isinstance(it, dict):
            continue
        key = str(it.get("key") or "").strip()
        if len(key) < 12:
            continue
        label = str(it.get("label") or "аккаунт")
        machine = str(it.get("machine") or default_machine)
        ok, msg = _store_account(key, label, machine)
        added += 1
        if ok:
            installed += 1
        else:
            failed.append("%s: %s" % (label, msg))
    save_state()
    text = (
        "✅ Импортировано: <b>%d</b>, из них в OpenCode: <b>%d</b>\n"
        "Всего в списке: %d" % (added, installed, len(STATE["accounts"]))
    )
    if failed:
        text += "\n\n⚠️ Не установлены:\n" + "\n".join(
            "• " + esc(x) for x in failed[:10]
        )
    tg_send(chat_id, text)


def try_import_text(chat_id, text):
    t = text.strip()
    if not (t.startswith("[") or t.startswith("{")):
        return False
    try:
        payload = json.loads(t)
    except Exception:
        return False
    import_accounts(chat_id, payload)
    return True


def handle_command(chat_id, text):
    parts = text.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/start", "/help"):
        subscribe(chat_id)
        tg_send(chat_id, help_text())
        if cmd == "/start":
            send_report(chat_id)

    elif cmd in ("/report", "/limits"):
        send_report(chat_id)

    elif cmd == "/list":
        tg_send(chat_id, account_list_text())

    elif cmd == "/import":
        if arg:
            try:
                import_accounts(chat_id, json.loads(arg))
            except Exception:
                tg_send(chat_id, "⚠️ Не удалось разобрать JSON в команде.")
        else:
            tg_send(
                chat_id,
                "Пришлите JSON-файл (или текст) вида:\n"
                '<code>{"machine":"pc","accounts":[{"key":"thk_…","label":"Token Harbor PC"}]}</code>',
            )

    elif cmd == "/add":
        if arg:
            bits = [b.strip() for b in arg.split("|")]
            key = bits[0] if bits else ""
            label = bits[1] if len(bits) > 1 and bits[1] else "аккаунт"
            machine = bits[2] if len(bits) > 2 and bits[2] else "both"
            add_account(chat_id, key, label, machine)
        else:
            STATE.setdefault("pending", {})[str(chat_id)] = {"step": "key"}
            save_state()
            tg_send(
                chat_id,
                "🔑 Пришлите ключ Token Harbor (вида <code>thk_…</code>):",
                {"force_reply": True},
            )

    elif cmd == "/del":
        accs = STATE.get("accounts", [])
        if not accs:
            tg_send(chat_id, "Аккаунтов нет. /add")
            return
        if not arg:
            tg_send(chat_id, "🗑 Выберите аккаунт для удаления:", accounts_markup("del"))
            return
        try:
            n = int(arg)
        except ValueError:
            tg_send(chat_id, "Использование: /del &lt;номер&gt;")
            return
        if 1 <= n <= len(accs):
            removed = accs.pop(n - 1)
            save_state()
            note = ""
            if removed.get("oc_id") or removed.get("key"):
                ok, msg = oc_api.remove(removed.get("oc_id"), removed.get("key"))
                note = "\nOpenCode: " + esc(msg)
            tg_send(chat_id, "🗑 Удалён: " + esc(removed.get("label")) + note)
        else:
            tg_send(chat_id, "Нет аккаунта с таким номером. /list")

    elif cmd == "/machine":
        accs = STATE.get("accounts", [])
        if not accs:
            tg_send(chat_id, "Аккаунтов нет. /add")
            return
        if not arg:
            tg_send(
                chat_id,
                "Выберите аккаунт, которому сменить машину:",
                accounts_markup("pickmach"),
            )
            return
        try:
            n = int(arg)
        except ValueError:
            tg_send(chat_id, "Использование: /machine &lt;номер&gt;")
            return
        if 1 <= n <= len(accs):
            STATE.setdefault("pending", {})[str(chat_id)] = {
                "step": "machine",
                "index": n - 1,
            }
            save_state()
            tg_send(
                chat_id,
                "Куда отнести «%s»?" % esc(accs[n - 1].get("label")),
                machine_markup(),
            )
        else:
            tg_send(chat_id, "Нет аккаунта с таким номером. /list")

    elif cmd == "/stop":
        unsubscribe(chat_id)
        tg_send(chat_id, "🔕 Ежечасная рассылка отключена. Вернуть: /start")

    else:
        tg_send(chat_id, "Неизвестная команда. /help")


def add_account(chat_id, key, label, machine):
    ok, msg = _store_account(key, label, machine)
    save_state()
    if not ok:
        tg_send(chat_id, "⚠️ Не удалось добавить в OpenCode: " + esc(msg))
        return
    machine = _norm_machine(machine)
    d = th_fetch(key)
    left = ""
    if d.get("used", -1) >= 0:
        left = " · остаток %s <b>%d%%</b>" % (pct_icon(d["left"]), d["left"])
    tag = {"phone": "📱 телефон", "pc": "💻 ПК", "both": "📱+💻 обе"}.get(
        machine, machine
    )
    tg_send(
        chat_id,
        "✅ «%s» — %s\nOpenCode: %s%s" % (esc(label), tag, esc(msg), left),
    )


def handle_text(chat_id, text):
    pend = STATE.get("pending", {}).get(str(chat_id))
    if pend and pend.get("step") == "key":
        STATE["pending"][str(chat_id)] = {"step": "label", "key": text.strip()}
        save_state()
        tg_send(
            chat_id,
            "✏️ Выберите название аккаунта:",
            label_markup(),
        )
        return
    if pend and pend.get("step") == "label":
        STATE.get("pending", {}).pop(str(chat_id), None)
        save_state()
        add_account(chat_id, pend["key"], text.strip(), "both")
        return
    if try_import_text(chat_id, text):
        return
    tg_send(chat_id, "Пользуйтесь командами (/help).")


def handle_callback(cb):
    chat_id = cb["message"]["chat"]["id"]
    data = cb.get("data", "")
    server_id = cb["id"]
    pend = STATE.get("pending", {}).get(str(chat_id))

    if data.startswith("label:"):
        name = data.split(":", 1)[1]
        if pend and pend.get("step") == "label":
            if name == "__custom__":
                tg(
                    "answerCallbackQuery",
                    {"callback_query_id": server_id, "text": "Введите название"},
                )
                tg_send(
                    chat_id,
                    "✏️ Введите название аккаунта:",
                    {"force_reply": True},
                )
                return
            STATE.get("pending", {}).pop(str(chat_id), None)
            save_state()
            tg(
                "answerCallbackQuery",
                {"callback_query_id": server_id, "text": "Добавляю"},
            )
            add_account(chat_id, pend["key"], name, "both")
        else:
            tg(
                "answerCallbackQuery",
                {"callback_query_id": server_id, "text": "Неактуально"},
            )
        return

    if data.startswith("del:"):
        accs = STATE.get("accounts", [])
        try:
            idx = int(data.split(":", 1)[1])
        except ValueError:
            idx = -1
        if 0 <= idx < len(accs):
            removed = accs.pop(idx)
            save_state()
            note = ""
            if removed.get("oc_id") or removed.get("key"):
                ok, msg = oc_api.remove(removed.get("oc_id"), removed.get("key"))
                note = "\nOpenCode: " + esc(msg)
            tg(
                "answerCallbackQuery",
                {"callback_query_id": server_id, "text": "Удалено"},
            )
            tg_send(chat_id, "🗑 Удалён: " + esc(removed.get("label")) + note)
        else:
            tg(
                "answerCallbackQuery",
                {"callback_query_id": server_id, "text": "Неактуально"},
            )
        return

    if data.startswith("pickmach:"):
        accs = STATE.get("accounts", [])
        try:
            idx = int(data.split(":", 1)[1])
        except ValueError:
            idx = -1
        if 0 <= idx < len(accs):
            STATE.setdefault("pending", {})[str(chat_id)] = {
                "step": "machine",
                "index": idx,
            }
            save_state()
            tg(
                "answerCallbackQuery",
                {"callback_query_id": server_id, "text": "Выберите машину"},
            )
            tg_send(
                chat_id,
                "Куда отнести «%s»?" % esc(accs[idx].get("label")),
                machine_markup(),
            )
        else:
            tg(
                "answerCallbackQuery",
                {"callback_query_id": server_id, "text": "Неактуально"},
            )
        return

    if data.startswith("machine:"):
        machine = data.split(":", 1)[1]
        if pend and pend.get("step") == "machine":
            if "index" in pend:
                STATE["accounts"][pend["index"]]["machine"] = _norm_machine(machine)
                save_state()
                tg(
                    "answerCallbackQuery",
                    {"callback_query_id": server_id, "text": "Готово"},
                )
                tg_send(
                    chat_id,
                    "✅ Машина изменена на <b>%s</b>." % esc(_norm_machine(machine)),
                )
            else:
                add_account(chat_id, pend["key"], pend.get("label", "аккаунт"), machine)
                STATE.get("pending", {}).pop(str(chat_id), None)
                save_state()
                tg(
                    "answerCallbackQuery",
                    {"callback_query_id": server_id, "text": "Добавлено"},
                )
        else:
            tg(
                "answerCallbackQuery",
                {"callback_query_id": server_id, "text": "Неактуально"},
            )


# --------------------------------------------------------------------------- #
#  Циклы
# --------------------------------------------------------------------------- #
def report_loop():
    """Каждый час рассылает отчёт."""
    while True:
        time.sleep(REPORT_INTERVAL)
        with STATE_LOCK:
            subs = list(STATE["subscribers"])
        for chat in subs:
            try:
                send_report(chat)
            except Exception as e:
                print("[report] ошибка:", e)


def updates_loop():
    print("[limits-bot] запущен, слушаю Telegram…")
    while True:
        if MAX_RUNTIME and time.time() - START_TIME >= MAX_RUNTIME:
            print("[limits-bot] лимит времени, завершаюсь штатно")
            save_state()
            return
        try:
            res = tg(
                "getUpdates",
                {
                    "timeout": POLL_TIMEOUT,
                    "offset": STATE["offset"],
                    "allowed_updates": ["message", "callback_query"],
                },
                timeout=40,
            )
            if not res.get("ok"):
                time.sleep(3)
                continue
            for upd in res["result"]:
                STATE["offset"] = upd["update_id"] + 1
                save_state()
                try:
                    if "callback_query" in upd:
                        cb = upd["callback_query"]
                        if is_allowed(cb.get("message", {}).get("chat", {}).get("id")):
                            handle_callback(cb)
                    elif "message" in upd:
                        m = upd["message"]
                        cid = m["chat"]["id"]
                        if not is_allowed(cid):
                            continue
                        if m.get("document"):
                            doc = m["document"]
                            name = (doc.get("file_name") or "").lower()
                            blob = tg_download(doc["file_id"])
                            if blob is None:
                                tg_send(cid, "⚠️ Не удалось скачать файл.")
                            elif name.endswith(".json") or blob.strip().startswith(
                                (b"[", b"{")
                            ):
                                try:
                                    import_accounts(
                                        cid, json.loads(blob.decode("utf-8", "replace"))
                                    )
                                except Exception:
                                    tg_send(cid, "⚠️ Не смог разобрать JSON в файле.")
                            else:
                                tg_send(
                                    cid, "Пришлите .json-файл со списком аккаунтов."
                                )
                            continue
                        txt = m.get("text", "")
                        if txt.startswith("/"):
                            handle_command(cid, txt)
                        elif txt:
                            handle_text(cid, txt)
                except Exception as e:
                    print("[update] ошибка:", e)
        except Exception as e:
            print("[updates] ошибка:", e)
            time.sleep(3)


def _graceful(signum, frame):
    print("[limits-bot] сигнал %s, сохраняю состояние" % signum)
    try:
        save_state()
    finally:
        os._exit(0)


def selftest():
    print(build_report())


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        load_state()
        selftest()
        return
    import signal

    signal.signal(signal.SIGTERM, _graceful)
    signal.signal(signal.SIGINT, _graceful)
    if not TOKEN:
        print("ОШИБКА: не задан токен бота лимитов (LIMITS_BOT_TOKEN).")
        sys.exit(1)
    load_state()
    import threading

    threading.Thread(target=report_loop, daemon=True).start()
    updates_loop()


if __name__ == "__main__":
    main()
