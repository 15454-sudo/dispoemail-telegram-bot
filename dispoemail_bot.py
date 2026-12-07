#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram-бот для сервиса одноразовой почты DispoEmail (https://dispoemail.org/ru/).

Что делает:
  • создаёт временный почтовый ящик прямо в боте;
  • показывает сам адрес, оставшееся время и список писем;
  • открывает письмо целиком (текст + при желании исходный HTML и вложения);
  • сам следит за ящиком и присылает новые письма в чат;
  • позволяет переименовать адрес, сменить домен и удалить ящик.

Зависимостей нет — только стандартная библиотека Python 3.8+.

Запуск:
  TG_BOT_TOKEN="123456:ABC..." python3 dispoemail_bot.py
или положите токен в config.json рядом со скриптом: {"bot_token": "123456:ABC..."}
"""

import os
import re
import sys
import json
import time
import html
import uuid
import mimetypes
import threading
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone

# --------------------------------------------------------------------------- #
#  Настройки
# --------------------------------------------------------------------------- #
SITE = "https://dispoemail.org"
TG_API = "https://api.telegram.org"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "state.json")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

# Как часто (в секундах) бот проверяет ящики на новые письма
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "8"))

# Ограничение времени работы (секунды). 0 — без ограничения.
# Нужно для GitHub Actions, где задание живёт максимум ~6 часов.
MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME", "0"))
START_TIME = time.time()
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")

# --------------------------------------------------------------------------- #
#  Глобальное состояние
# --------------------------------------------------------------------------- #
STATE_LOCK = threading.RLock()
STATE = {"users": {}, "offset": 0}


def load_state():
    global STATE
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                DATA = json.load(f)
            if isinstance(DATA, dict):
                STATE["users"] = DATA.get("users", {}) or {}
                STATE["offset"] = DATA.get("offset", 0) or 0
        except Exception as e:
            print("[state] не удалось прочитать state.json:", e)


def save_state():
    with STATE_LOCK:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(STATE, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)


def get_user(chat_id):
    """Возвращает (и при необходимости создаёт) словарь состояния пользователя."""
    key = str(chat_id)
    with STATE_LOCK:
        if key not in STATE["users"]:
            STATE["users"][key] = {}
        return STATE["users"][key]


def load_token():
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    if tok:
        return tok
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return (json.load(f).get("bot_token") or "").strip()
        except Exception:
            pass
    return ""


TOKEN = load_token()

# --------------------------------------------------------------------------- #
#  HTTP-хелперы
# --------------------------------------------------------------------------- #

def http_json(url, method="GET", body=None, headers=None, cookie=None, timeout=30):
    """Простой JSON-запрос. Возвращает (status, json_or_dict, set_cookie_list)."""
    hdrs = {"Accept": "application/json", "User-Agent": UA}
    if headers:
        hdrs.update(headers)
    if cookie:
        hdrs["Cookie"] = cookie
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            status = r.status
            setc = r.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status = e.code
        setc = e.headers.get_all("Set-Cookie") or []
    except Exception as e:
        return 0, {"error": str(e)}, []
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {"error": raw[:500]}
    return status, payload, setc


def cookie_from_setcookie(setc_list, current=None):
    """Достаёт значение cookie astro-session из заголовков Set-Cookie."""
    cookie = current or ""
    for sc in setc_list:
        first = sc.split(";", 1)[0]
        if first.startswith("astro-session="):
            cookie = "astro-session=" + first.split("=", 1)[1]
    return cookie


# --------------------------------------------------------------------------- #
#  Клиент DispoEmail
# --------------------------------------------------------------------------- #

def pe_get_domains():
    status, j, _ = http_json(SITE + "/api/active-domains")
    doms = j.get("domains") if isinstance(j, dict) else None
    return [d for d in (doms or []) if isinstance(d, str)]


def pe_create(chat_id, domain, name=None, replace=None):
    """
    Создаёт (или заменяет) ящик. Возвращает (cookie, addr, token) либо None.
    """
    st = get_user(chat_id)
    cookie = st.get("cookie", "")
    body = {"domain": domain}
    headers = {}
    if name:
        body["mailbox"] = name
    if replace:
        body["replace"] = replace
        if st.get("token"):
            headers["X-Mailbox-Token"] = st["token"]

    status, j, setc = http_json(SITE + "/api/session/mailboxes", method="POST",
                                body=body, headers=headers, cookie=cookie)
    cookie = cookie_from_setcookie(setc, cookie)
    if status != 200 or not isinstance(j, dict):
        return None
    tokens = j.get("tokens") or {}
    if not tokens:
        return None
    addr, token = next(iter(tokens.items()))
    return cookie, addr, token


def pe_list(chat_id):
    """
    Запрашивает входящие. Возвращает dict {mailbox, domain, ttlMs, messages}.
    """
    st = get_user(chat_id)
    if not st.get("mailbox") or not st.get("cookie"):
        return None
    url = (SITE + "/api/inboxes/" + urllib.parse.quote(st["mailbox"], safe="")
           + "?domain=" + urllib.parse.quote(st["domain"], safe=""))
    headers = {"X-Mailbox-Token": st.get("token", "")}
    status, j, setc = http_json(url, headers=headers, cookie=st.get("cookie", ""))
    if setc:
        st["cookie"] = cookie_from_setcookie(setc, st.get("cookie"))
    if status != 200 or not isinstance(j, dict):
        return None
    return j


def pe_message(chat_id, msg_id):
    """Полное письмо по id."""
    st = get_user(chat_id)
    url = (SITE + "/api/messages/" + urllib.parse.quote(str(msg_id), safe="")
           + "?mailbox=" + urllib.parse.quote(st.get("mailbox", ""), safe="")
           + "&domain=" + urllib.parse.quote(st.get("domain", ""), safe=""))
    headers = {"X-Mailbox-Token": st.get("token", "")}
    status, j, _ = http_json(url, headers=headers, cookie=st.get("cookie", ""))
    if status == 200 and isinstance(j, dict):
        return j.get("message")
    return None


def pe_delete(chat_id):
    st = get_user(chat_id)
    if not st.get("mailbox"):
        return True
    url = (SITE + "/api/inboxes/" + urllib.parse.quote(st["mailbox"], safe="")
           + "?domain=" + urllib.parse.quote(st["domain"], safe=""))
    headers = {"X-Mailbox-Token": st.get("token", "")}
    status, _, setc = http_json(url, method="DELETE", headers=headers,
                                cookie=st.get("cookie", ""))
    return status in (200, 204, 404)


def pe_download(chat_id, url):
    st = get_user(chat_id)
    if url.startswith("/"):
        url = SITE + url
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Cookie": st.get("cookie", "")})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except Exception:
        return None


# --------------------------------------------------------------------------- #
#  Telegram API
# --------------------------------------------------------------------------- #

def tg(method, params=None, timeout=60):
    url = "%s/bot%s/%s" % (TG_API, TOKEN, method)
    data = json.dumps(params or {}).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return {"ok": False}
    except Exception:
        return {"ok": False}


def tg_send(chat_id, text, markup=None, parse_mode="HTML"):
    p = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if parse_mode:
        p["parse_mode"] = parse_mode
    if markup:
        p["reply_markup"] = markup
    return tg("sendMessage", p)


def tg_edit(chat_id, message_id, text, markup=None, parse_mode="HTML"):
    p = {"chat_id": chat_id, "message_id": message_id, "text": text,
         "disable_web_page_preview": True}
    if parse_mode:
        p["parse_mode"] = parse_mode
    if markup:
        p["reply_markup"] = markup
    res = tg("editMessageText", p)
    return res


def tg_document(chat_id, filename, content, caption=None):
    boundary = "----dispo" + uuid.uuid4().hex
    chunks = []

    def add_field(name, value):
        chunks.append(
            ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
             % (boundary, name, value)).encode("utf-8"))

    add_field("chat_id", str(chat_id))
    if caption:
        add_field("caption", caption)
    ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    chunks.append(
        ("--%s\r\nContent-Disposition: form-data; name=\"document\"; "
         "filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
         % (boundary, filename, ctype)).encode("utf-8"))
    chunks.append(content)
    chunks.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    body = b"".join(chunks)
    req = urllib.request.Request(
        "%s/bot%s/sendDocument" % (TG_API, TOKEN), data=body,
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return {"ok": False}


# --------------------------------------------------------------------------- #
#  Утилиты отображения
# --------------------------------------------------------------------------- #

def esc(t):
    return html.escape(t or "")


def short_addr(addr):
    return addr or "—"


def fmt_dt(iso_str):
    if not iso_str:
        return ""
    s = iso_str.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%d.%m.%Y %H:%M")
    except Exception:
        return iso_str


def human_left(sec):
    if sec is None or sec < 0:
        return "—"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return "%02d:%02d:%02d" % (h, m, s)


def html_to_text(raw):
    if not raw:
        return ""
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", raw)
    t = re.sub(r"(?i)<br\s*/?>", "\n", t)
    t = re.sub(r"(?i)</p>", "\n\n", t)
    t = re.sub(r"(?s)<[^>]+>", "", t)
    t = html.unescape(t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def sender_str(msg):
    frm = msg.get("from") or {}
    if isinstance(frm, dict):
        name = frm.get("name")
        addr = frm.get("address")
        if name and addr:
            return "%s <%s>" % (name, addr)
        return addr or name or "неизвестный отправитель"
    return str(frm)


def uid_for(chat_id, msg_id):
    """Короткий стабильный идентификатор письма для callback_data."""
    st = get_user(chat_id)
    uids = st.setdefault("uids", {})
    for u, mid in uids.items():
        if mid == msg_id:
            return u
    u = str(uuid.uuid4().hex[:12])
    uids[u] = msg_id
    # ограничим размер
    if len(uids) > 200:
        for k in list(uids.keys())[:-150]:
            uids.pop(k, None)
    return u


def extract_attachments(detail):
    atts = detail.get("attachments")
    if not isinstance(atts, list):
        return []
    out = []
    for a in atts:
        if isinstance(a, dict):
            url = a.get("url") or a.get("href") or a.get("downloadUrl") or a.get("link")
            name = a.get("filename") or a.get("name") or a.get("fileName") or "file.bin"
            out.append({"url": url, "name": str(name), "size": a.get("size")})
    return out


# --------------------------------------------------------------------------- #
#  Клавиатуры
# --------------------------------------------------------------------------- #

def panel_text(chat_id, unread=0):
    st = get_user(chat_id)
    addr = st.get("addr") or "—"
    total = len(st.get("messages_cache", []) or [])
    left = human_left((st.get("expires_at") or 0) - time.time()) \
        if st.get("expires_at") else "—"
    lines = [
        "📮 <b>Временная почта DispoEmail</b>",
        "",
        "┌ Адрес: <code>%s</code>" % esc(addr),
        "├ Писем: <b>%d</b>" % total,
        "├ Непрочитанных: <b>%d</b>" % unread,
        "└ Действует ещё: <b>%s</b>" % left,
        "",
        "Новые письма приходят автоматически — обновлять не нужно.",
    ]
    return "\n".join(lines)


def panel_markup(chat_id):
    st = get_user(chat_id)
    rows = [
        [{"text": "📥 Обновить", "callback_data": "refresh"},
         {"text": "🔄 Новый адрес", "callback_data": "new"}],
        [{"text": "✏️ Изменить имя", "callback_data": "rename"},
         {"text": "🌐 Домен", "callback_data": "domains"},
         {"text": "🗑 Удалить", "callback_data": "delete"}],
    ]
    return {"inline_keyboard": rows}


def msg_markup(chat_id, msg):
    u = uid_for(chat_id, msg.get("id"))
    row = [{"text": "📖 Открыть", "callback_data": "read:" + u},
           {"text": "🌐 HTML", "callback_data": "html:" + u}]
    return {"inline_keyboard": [row]}


def notify_text(msg):
    subj = msg.get("subject") or "(без темы)"
    return ("📬 <b>Новое письмо</b>\n"
            "👤 %s\n"
            "✉️ <b>%s</b>\n"
            "🕒 %s\n\n%s"
            % (esc(sender_str(msg)), esc(subj), fmt_dt(msg.get("receivedAt")),
               esc((msg.get("preview") or "")[:300])))


# --------------------------------------------------------------------------- #
#  Логика ящика
# --------------------------------------------------------------------------- #

def ensure_mailbox(chat_id, domain=None, name=None):
    """Создаёт ящик, если его нет. Возвращает (ok, message)."""
    st = get_user(chat_id)
    if domain is None:
        doms = pe_get_domains()
        if not doms:
            return False, "Не удалось получить список доменов сервиса."
        domain = doms[0]
    res = pe_create(chat_id, domain, name=name)
    if not res:
        return False, "Сервис не выдал адрес. Попробуйте ещё раз."
    cookie, addr, token = res
    mailbox, _, dom = addr.partition("@")
    st.update({
        "cookie": cookie, "addr": addr, "mailbox": mailbox,
        "domain": dom, "token": token,
        "created_at": time.time(), "expires_at": time.time() + 86400,
        "seen": [], "uids": {}, "messages_cache": [],
    })
    save_state()
    return True, ""


def new_address(chat_id):
    st = get_user(chat_id)
    domain = st.get("domain") or None
    if st.get("mailbox"):
        pe_delete(chat_id)
    return ensure_mailbox(chat_id, domain=domain)


def refresh(chat_id, notify=False):
    """Обновляет входящие. Возвращает список новых писем."""
    st = get_user(chat_id)
    if not st.get("mailbox"):
        return []
    data = pe_list(chat_id)
    if not data:
        return []
    ttl = data.get("ttlMs")
    if isinstance(ttl, (int, float)) and ttl > 0:
        st["expires_at"] = time.time() + ttl / 1000.0
    msgs = data.get("messages") or []
    st["messages_cache"] = msgs
    seen = set(st.get("seen") or [])
    new = [m for m in msgs if m.get("id") and m.get("id") not in seen]
    for m in new:
        seen.add(m.get("id"))
    st["seen"] = list(seen)[-500:]
    save_state()
    return new


def build_full_text(chat_id, msg):
    """Готовит текст полного письма (по возможности HTML)."""
    detail = pe_message(chat_id, msg.get("id")) or msg
    body = detail.get("text")
    if not body and detail.get("html"):
        body = html_to_text(detail["html"])
    if not body:
        body = "(письмо пустое)"
    to = detail.get("to")
    if isinstance(to, list):
        to = ", ".join(str(x) for x in to)
    head = [
        "📧 <b>%s</b>" % esc(detail.get("subject") or "(без темы)"),
        "",
        "👤 От: %s" % esc(sender_str(detail)),
        "➡️ Кому: %s" % esc(str(to or "")) if to else "",
        "🕒 %s" % fmt_dt(detail.get("receivedAt")),
        "",
        "────────────────────",
        "",
    ]
    head = [h for h in head if h != ""] or [""]
    text = "\n".join(head) + esc(body)
    return detail, text


def send_full_message(chat_id, msg):
    detail, text = build_full_text(chat_id, msg)
    # Telegram ограничивает 4096 символов — режем аккуратно
    chunks = []
    while len(text) > 3500:
        cut = text.rfind("\n", 0, 3500)
        if cut < 500:
            cut = 3500
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    chunks.append(text)
    for i, ch in enumerate(chunks):
        tg_send(chat_id, ch)

    # вложения
    atts = extract_attachments(detail)
    if atts:
        names = ", ".join(esc(a["name"]) for a in atts)
        tg_send(chat_id, "📎 Вложения: " + names)
        for a in atts:
            if not a.get("url"):
                continue
            blob = pe_download(chat_id, a["url"])
            if blob:
                tg_document(chat_id, a["name"], blob)
    return detail


# --------------------------------------------------------------------------- #
#  Обработчики
# --------------------------------------------------------------------------- #

def show_panel(chat_id, edit_message_id=None):
    st = get_user(chat_id)
    unread = st.get("unread", 0)
    text = panel_text(chat_id, unread)
    markup = panel_markup(chat_id)
    if edit_message_id:
        res = tg_edit(chat_id, edit_message_id, text, markup)
        if res.get("ok"):
            return
    res = tg_send(chat_id, text, markup)
    if res.get("ok"):
        st["panel_msg_id"] = res["result"]["message_id"]
        save_state()


def handle_start(chat_id):
    st = get_user(chat_id)
    ok, err = (True, "") if st.get("mailbox") else ensure_mailbox(chat_id)
    if not ok:
        tg_send(chat_id, "⚠️ " + esc(err))
        return
    st["unread"] = st.get("unread", 0)
    save_state()
    tg_send(chat_id,
            "👋 <b>Добро пожаловать!</b>\n\n"
            "Я создаю одноразовую почту на DispoEmail и показываю письма прямо здесь.\n\n"
            "Ваш адрес:\n<code>%s</code>\n\n"
            "Копируйте его при регистрациях, а письма будут появляться тут автоматически."
            % esc(st.get("addr", "")))
    show_panel(chat_id)
    # сразу подтянем входящие
    threading.Thread(target=refresh, args=(chat_id,), daemon=True).start()


def handle_read(chat_id, u, reply_to=None):
    st = get_user(chat_id)
    mid = (st.get("uids") or {}).get(u)
    if not mid:
        tg_send(chat_id, "⚠️ Письмо не найдено (возможно, устарело).")
        return
    msg = next((m for m in (st.get("messages_cache") or []) if m.get("id") == mid), None)
    if not msg:
        msg = {"id": mid}
    send_full_message(chat_id, msg)
    # помечаем прочитанным
    st["unread"] = max(0, st.get("unread", 0) - 1)
    save_state()


def handle_html(chat_id, u):
    st = get_user(chat_id)
    mid = (st.get("uids") or {}).get(u)
    if not mid:
        tg_send(chat_id, "⚠️ Письмо не найдено.")
        return
    detail = pe_message(chat_id, mid)
    raw = (detail or {}).get("html")
    if not raw:
        tg_send(chat_id, "У этого письма нет HTML-версии.")
        return
    filename = "mail_%s.html" % str(mid)[:8].replace("/", "_")
    tg_document(chat_id, filename, raw.encode("utf-8", "replace"),
                caption="🌐 HTML-версия письма (откройте файл).")


def handle_callback(cb):
    chat_id = cb["message"]["chat"]["id"]
    message_id = cb["message"]["message_id"]
    data = cb.get("data", "")
    st = get_user(chat_id)

    if data == "refresh":
        new = refresh(chat_id)
        tg("answerCallbackQuery", {"callback_query_id": cb["id"],
                                   "text": "Обновлено"})
        show_panel(chat_id, message_id)
        for m in new:
            deliver_new(chat_id, m)

    elif data == "new":
        tg("answerCallbackQuery", {"callback_query_id": cb["id"],
                                   "text": "Создаю новый адрес…"})
        ok, err = new_address(chat_id)
        if ok:
            show_panel(chat_id, message_id)
            tg_send(chat_id, "🆕 Новый адрес:\n<code>%s</code>" % esc(st.get("addr")))
        else:
            tg_send(chat_id, "⚠️ " + esc(err))

    elif data == "rename":
        st["pending"] = "rename"
        save_state()
        tg("answerCallbackQuery", {"callback_query_id": cb["id"]})
        tg_send(chat_id,
                "✏️ Введите новое имя почтового ящика "
                "(3–64 символа: латиница, цифры, точка, дефис, подчёркивание).\n"
                "Например: <code>mybox123</code>",
                {"force_reply": True, "input_field_placeholder": "mybox123"})

    elif data == "delete":
        tg("answerCallbackQuery", {"callback_query_id": cb["id"]})
        tg_send(chat_id, "🗑 Удалить текущий ящик? Письма восстановить будет нельзя.",
                {"inline_keyboard": [[
                    {"text": "✅ Да, удалить", "callback_data": "delete_yes"},
                    {"text": "↩️ Отмена", "callback_data": "delete_no"}]]})

    elif data == "delete_yes":
        pe_delete(chat_id)
        st.update({"addr": None, "mailbox": None, "token": None,
                   "seen": [], "uids": {}, "messages_cache": [], "unread": 0})
        save_state()
        tg("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Ящик удалён"})
        ok, err = ensure_mailbox(chat_id, domain=st.get("domain"))
        show_panel(chat_id)
        if ok:
            tg_send(chat_id, "✅ Создан новый ящик:\n<code>%s</code>" % esc(st.get("addr")))

    elif data == "delete_no":
        tg("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Отменено"})

    elif data == "domains":
        tg("answerCallbackQuery", {"callback_query_id": cb["id"]})
        doms = pe_get_domains()
        rows = [[{"text": ("✅ " if d == st.get("domain") else "") + d,
                  "callback_data": "setdomain:" + str(i)}]
                for i, d in enumerate(doms)]
        st["domains_cache"] = doms
        save_state()
        tg_send(chat_id, "🌐 Выберите домен:", {"inline_keyboard": rows})

    elif data.startswith("setdomain:"):
        idx = int(data.split(":", 1)[1])
        doms = st.get("domains_cache") or pe_get_domains()
        if 0 <= idx < len(doms):
            ok, err = ensure_mailbox(chat_id, domain=doms[idx], name=None)
            tg("answerCallbackQuery", {"callback_query_id": cb["id"],
                                       "text": "Домен изменён"})
            if ok:
                show_panel(chat_id)
                tg_send(chat_id, "✅ Новый адрес:\n<code>%s</code>" % esc(st.get("addr")))
            else:
                tg_send(chat_id, "⚠️ " + esc(err))

    elif data.startswith("read:"):
        tg("answerCallbackQuery", {"callback_query_id": cb["id"]})
        handle_read(chat_id, data.split(":", 1)[1])

    elif data.startswith("html:"):
        tg("answerCallbackQuery", {"callback_query_id": cb["id"]})
        handle_html(chat_id, data.split(":", 1)[1])


def deliver_new(chat_id, msg):
    st = get_user(chat_id)
    st["unread"] = st.get("unread", 0) + 1
    save_state()
    tg_send(chat_id, notify_text(msg), msg_markup(chat_id, msg))


def handle_text_message(chat_id, text):
    st = get_user(chat_id)
    pending = st.get("pending")
    if pending == "rename":
        st["pending"] = None
        name = text.strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9._-]{2,63}$", name):
            save_state()
            tg_send(chat_id, "⚠️ Некорректное имя. Нужно 3–64 символа: латиница, "
                             "цифры, точка, дефис или подчёркивание.")
            return
        ok, err = ensure_mailbox(chat_id, domain=st.get("domain"), name=name)
        if ok:
            show_panel(chat_id)
            tg_send(chat_id, "✅ Адрес изменён:\n<code>%s</code>" % esc(st.get("addr")))
        else:
            tg_send(chat_id, "⚠️ Не удалось изменить имя (возможно, занято).")
        return
    # простое эхо-меню
    tg_send(chat_id, "Используйте кнопки ниже 👇")
    show_panel(chat_id)


def handle_command(chat_id, text):
    cmd = text.strip().split()[0].lower()
    if cmd in ("/start", "/help", "/mail"):
        if cmd == "/help":
            tg_send(chat_id,
                    "📖 <b>Команды</b>\n"
                    "/start — создать ящик и показать панель\n"
                    "/mail — показать адрес\n"
                    "/new — новый адрес\n"
                    "/inbox — обновить входящие\n"
                    "/name &lt;имя&gt; — задать имя ящика\n"
                    "/delete — удалить ящик\n\n"
                    "Письма приходят автоматически в этот чат.")
            return
        handle_start(chat_id)
    elif cmd == "/new":
        ok, err = new_address(chat_id)
        if ok:
            show_panel(chat_id)
            tg_send(chat_id, "🆕 Новый адрес:\n<code>%s</code>" % esc(get_user(chat_id).get("addr")))
        else:
            tg_send(chat_id, "⚠️ " + esc(err))
    elif cmd == "/inbox":
        new = refresh(chat_id)
        show_panel(chat_id)
        for m in new:
            deliver_new(chat_id, m)
        if not new:
            tg_send(chat_id, "Пока новых писем нет.")
    elif cmd == "/name":
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            get_user(chat_id)["pending"] = "rename"
            save_state()
            tg_send(chat_id, "✏️ Введите имя ящика:")
            return
        handle_text_message(chat_id, parts[1])
    elif cmd == "/delete":
        pe_delete(chat_id)
        st = get_user(chat_id)
        st.update({"addr": None, "mailbox": None, "token": None,
                   "seen": [], "uids": {}, "messages_cache": [], "unread": 0})
        save_state()
        ensure_mailbox(chat_id, domain=st.get("domain"))
        show_panel(chat_id)
        tg_send(chat_id, "✅ Создан новый ящик:\n<code>%s</code>" % esc(st.get("addr")))
    else:
        tg_send(chat_id, "Неизвестная команда. Нажмите /help.")


# --------------------------------------------------------------------------- #
#  Циклы
# --------------------------------------------------------------------------- #

def poller_loop():
    """Фоновый обход ящиков: присылает новые письма."""
    while True:
        try:
            with STATE_LOCK:
                users = list(STATE["users"].keys())
            for chat_id in users:
                st = get_user(chat_id)
                if not st.get("mailbox"):
                    continue
                new = refresh(chat_id, notify=True)
                for m in new:
                    deliver_new(chat_id, m)
                # обновим панель, если она есть
                if new and st.get("panel_msg_id"):
                    try:
                        show_panel(chat_id, st["panel_msg_id"])
                    except Exception:
                        pass
        except Exception as e:
            print("[poller] ошибка:", e)
        time.sleep(POLL_INTERVAL)


def updates_loop():
    print("[bot] запущен, слушаю Telegram…")
    while True:
        if MAX_RUNTIME and time.time() - START_TIME >= MAX_RUNTIME:
            print("[bot] достигнут лимит времени (MAX_RUNTIME), завершаюсь штатно")
            save_state()
            return
        try:
            params = {"timeout": 25, "offset": STATE["offset"],
                      "allowed_updates": ["message", "callback_query"]}
            res = tg("getUpdates", params, timeout=40)
            if not res.get("ok"):
                time.sleep(3)
                continue
            for upd in res["result"]:
                STATE["offset"] = upd["update_id"] + 1
                save_state()
                try:
                    if "callback_query" in upd:
                        handle_callback(upd["callback_query"])
                    elif "message" in upd:
                        m = upd["message"]
                        chat_id = m["chat"]["id"]
                        if "text" in m:
                            txt = m["text"]
                            if txt.startswith("/"):
                                handle_command(chat_id, txt)
                            else:
                                handle_text_message(chat_id, txt)
                except Exception as e:
                    print("[update] ошибка обработки:", e)
        except Exception as e:
            print("[updates] ошибка:", e)
            time.sleep(3)


def selftest():
    """Быстрая проверка доступа к API сервиса (без Telegram)."""
    doms = pe_get_domains()
    print("Домены:", doms)
    if not doms:
        print("НЕ УДАЛОСЬ получить домены")
        return
    fake_chat = "selftest"
    st = get_user(fake_chat)
    res = pe_create(fake_chat, doms[0])
    if not res:
        print("НЕ УДАЛОСЬ создать ящик")
        return
    cookie, addr, token = res
    mailbox, _, dom = addr.partition("@")
    st.update({"cookie": cookie, "addr": addr, "mailbox": mailbox,
               "domain": dom, "token": token})
    print("Создан ящик:", addr)
    data = pe_list(fake_chat)
    print("Входящие:", json.dumps(data, ensure_ascii=False)[:400])
    print("Удаляю тестовый ящик…", pe_delete(fake_chat))


# --------------------------------------------------------------------------- #
#  Точка входа
# --------------------------------------------------------------------------- #

def _graceful_exit(signum, frame):
    """При SIGTERM/SIGINT сохраняем состояние и выходим (важно для CI)."""
    print("[bot] получен сигнал %s, сохраняю состояние" % signum)
    try:
        save_state()
    finally:
        os._exit(0)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        selftest()
        return
    import signal
    signal.signal(signal.SIGTERM, _graceful_exit)
    signal.signal(signal.SIGINT, _graceful_exit)
    if not TOKEN:
        print("ОШИБКА: не задан токен Telegram-бота.\n"
              "  Вариант 1: export TG_BOT_TOKEN=\"123456:ABC...\"\n"
              "  Вариант 2: создайте config.json: {\"bot_token\": \"123456:ABC...\"}")
        sys.exit(1)
    load_state()
    threading.Thread(target=poller_loop, daemon=True).start()
    updates_loop()


if __name__ == "__main__":
    main()
