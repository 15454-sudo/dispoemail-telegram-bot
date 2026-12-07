#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
РћС‚РґРµР»СЊРЅС‹Р№ Telegram-Р±РѕС‚: СЂР°Р· РІ С‡Р°СЃ РїСЂРёСЃС‹Р»Р°РµС‚ РѕСЃС‚Р°С‚РѕРє Р»РёРјРёС‚РѕРІ.

Р§С‚Рѕ СѓРјРµРµС‚:
  вЂў РїРѕРєР°Р·С‹РІР°РµС‚ РѕСЃС‚Р°С‚РѕРє РЅРµРґРµР»СЊРЅРѕРіРѕ Р»РёРјРёС‚Р° Token Harbor РїРѕ РєР°Р¶РґРѕРјСѓ Р°РєРєР°СѓРЅС‚Сѓ;
  вЂў РїРѕРєР°Р·С‹РІР°РµС‚ РёР·СЂР°СЃС…РѕРґРѕРІР°РЅРЅС‹Рµ РјРёРЅСѓС‚С‹ GitHub Actions Р·Р° РјРµСЃСЏС†;
  вЂў РїРѕР·РІРѕР»СЏРµС‚ РґРѕР±Р°РІР»СЏС‚СЊ/СѓРґР°Р»СЏС‚СЊ Р°РєРєР°СѓРЅС‚С‹ РїСЂСЏРјРѕ РІ Telegram;
  вЂў РїРѕРјРµС‡Р°РµС‚ Р°РєРєР°СѓРЅС‚С‹ РїРѕ РјР°С€РёРЅРµ (рџ“± С‚РµР»РµС„РѕРЅ / рџ’» РџРљ), С‡С‚РѕР±С‹ РѕРґРёРЅ Р±РѕС‚
    РѕР±СЃР»СѓР¶РёРІР°Р» СЃСЂР°Р·Сѓ РґРІРµ СѓСЃС‚Р°РЅРѕРІРєРё OpenCode;
  вЂў С€Р»С‘С‚ РѕС‚С‡С‘С‚ Р°РІС‚РѕРјР°С‚РёС‡РµСЃРєРё РєР°Р¶РґС‹Р№ С‡Р°СЃ.

Р—Р°РІРёСЃРёРјРѕСЃС‚РµР№ РЅРµС‚ вЂ” С‚РѕР»СЊРєРѕ СЃС‚Р°РЅРґР°СЂС‚РЅР°СЏ Р±РёР±Р»РёРѕС‚РµРєР° Python 3.8+.

Р—Р°РїСѓСЃРє:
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
from datetime import datetime, timezone

import oc_api

# --------------------------------------------------------------------------- #
#  РќР°СЃС‚СЂРѕР№РєРё
# --------------------------------------------------------------------------- #
TG_API = "https://api.telegram.org"
TH_API = "https://tokenharbor.ai/api/cli/free-tier"
GH_API = "https://api.github.com"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.environ.get("STATE_FILE", os.path.join(BASE_DIR, "limits_state.json"))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME", "0"))  # 0 вЂ” Р±РµР· РѕРіСЂР°РЅРёС‡РµРЅРёСЏ
REPORT_INTERVAL = int(os.environ.get("REPORT_INTERVAL", "3600"))  # СЂР°Р· РІ С‡Р°СЃ
POLL_TIMEOUT = 25
START_TIME = time.time()
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"

STATE_LOCK = __import__("threading").RLock()
STATE = {"offset": 0, "subscribers": [], "accounts": [], "gh_repo": ""}


# --------------------------------------------------------------------------- #
#  РЎРѕСЃС‚РѕСЏРЅРёРµ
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
                    }
                )
        except Exception as e:
            print("[state] РѕС€РёР±РєР° С‡С‚РµРЅРёСЏ:", e)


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
#  Р”Р°РЅРЅС‹Рµ Р»РёРјРёС‚РѕРІ
# --------------------------------------------------------------------------- #
def th_fetch(key):
    """Р’РѕР·РІСЂР°С‰Р°РµС‚ dict РїРѕ Р°РєРєР°СѓРЅС‚Сѓ Token Harbor РёР»Рё None."""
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
    """РЎСѓРјРјР°СЂРЅС‹Рµ РјРёРЅСѓС‚С‹ GitHub Actions Р·Р° С‚РµРєСѓС‰РёР№ РјРµСЃСЏС† (СЃРїСЂР°РІРѕС‡РЅРѕ)."""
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
        return "вљЄ"
    if p <= 0:
        return "в›”"
    if p < 10:
        return "рџ”ґ"
    if p < 50:
        return "рџџЎ"
    return "рџџў"


# --------------------------------------------------------------------------- #
#  РћС‚С‡С‘С‚
# --------------------------------------------------------------------------- #
def build_report():
    accs = STATE.get("accounts", [])
    now = datetime.now().strftime("%d.%m.%Y %H:%M")
    lines = ["рџ“Љ <b>РћСЃС‚Р°С‚РѕРє Р»РёРјРёС‚РѕРІ</b>", "рџ•’ " + now, ""]

    if not accs:
        lines.append("РђРєРєР°СѓРЅС‚РѕРІ РїРѕРєР° РЅРµС‚. Р”РѕР±Р°РІСЊС‚Рµ: <code>/add</code>")
    else:
        groups = {}
        for a in accs:
            groups.setdefault(a.get("machine") or "РїСЂРѕС‡РµРµ", []).append(a)
        for mach in sorted(groups.keys()):
            icon = {"phone": "рџ“±", "С‚РµР»РµС„РѕРЅ": "рџ“±", "pc": "рџ’»", "РїРє": "рџ’»"}.get(
                mach.lower(), "рџ”§"
            )
            lines.append("<b>%s %s</b>" % (icon, esc(mach)))
            for a in groups[mach]:
                d = th_fetch(a["key"])
                label = esc(a.get("label") or "Р°РєРєР°СѓРЅС‚")
                if d["used"] < 0:
                    lines.append("вЂў %s вЂ” вљЄ %s" % (label, esc(d.get("status"))))
                    continue
                left = d["left"]
                extra = " В· РёСЃС‡РµСЂРїР°РЅ" if d["exhausted"] and left <= 0 else ""
                reset = (" В· СЃР±СЂРѕСЃ " + esc(d["reset"])) if d.get("reset") else ""
                lines.append(
                    "вЂў %s вЂ” %s <b>%d%%</b> (РёСЃРї. %d%%)%s%s"
                    % (label, pct_icon(left), left, d["used"], extra, reset)
                )
            lines.append("")

    # GitHub Actions
    mins = gh_minutes(STATE.get("gh_repo", ""))
    lines.append("в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ")
    lines.append("вљ™пёЏ <b>GitHub Actions</b>")
    if mins is None:
        lines.append(
            "Р—Р° РјРµСЃСЏС†: РЅ/Рґ (РїСѓР±Р»РёС‡РЅС‹Р№ СЂРµРїРѕР·РёС‚РѕСЂРёР№ вЂ” Р±РµСЃРїР»Р°С‚РЅРѕ, Р»РёРјРёС‚ РЅРµ РїСЂРёРјРµРЅСЏРµС‚СЃСЏ)"
        )
    else:
        lines.append(
            "Р—Р° РјРµСЃСЏС†: ~<b>%s</b> РјРёРЅ В· РїСѓР±Р»РёС‡РЅС‹Р№ СЂРµРїРѕР·РёС‚РѕСЂРёР№ вЂ” Р»РёРјРёС‚ РЅРµ РїСЂРёРјРµРЅСЏРµС‚СЃСЏ"
            % mins
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
#  РљР»Р°РІРёР°С‚СѓСЂС‹
# --------------------------------------------------------------------------- #
def machine_markup():
    return {
        "inline_keyboard": [
            [
                {"text": "рџ“± РўРµР»РµС„РѕРЅ", "callback_data": "machine:phone"},
                {"text": "рџ’» РџРљ", "callback_data": "machine:pc"},
                {"text": "РћР±Рµ РјР°С€РёРЅС‹", "callback_data": "machine:both"},
            ]
        ]
    }


def help_text():
    return (
        "рџ¤– <b>Р‘РѕС‚ Р»РёРјРёС‚РѕРІ</b>\n\n"
        "/report вЂ” РїСЂРёСЃР»Р°С‚СЊ РѕС‚С‡С‘С‚ СЃРµР№С‡Р°СЃ\n"
        "/list вЂ” СЃРїРёСЃРѕРє Р°РєРєР°СѓРЅС‚РѕРІ\n"
        "/add вЂ” РґРѕР±Р°РІРёС‚СЊ Р°РєРєР°СѓРЅС‚ (РїРѕ С€Р°РіР°Рј)\n"
        "/add <code>РєР»СЋС‡|РЅР°Р·РІР°РЅРёРµ|РјР°С€РёРЅР°</code> вЂ” РґРѕР±Р°РІРёС‚СЊ РѕРґРЅРѕР№ СЃС‚СЂРѕРєРѕР№\n"
        "  РјР°С€РёРЅР°: phone / pc / both (РєР»СЋС‡ СЃСЂР°Р·Сѓ СЃС‚Р°РІРёС‚СЃСЏ РІ OpenCode)\n"
        "/del &lt;РЅРѕРјРµСЂ&gt; вЂ” СѓРґР°Р»РёС‚СЊ Р°РєРєР°СѓРЅС‚\n"
        "/machine &lt;РЅРѕРјРµСЂ&gt; вЂ” СЃРјРµРЅРёС‚СЊ РјР°С€РёРЅСѓ\n"
        "/stop вЂ” РѕС‚РєР»СЋС‡РёС‚СЊ РµР¶РµС‡Р°СЃРЅСѓСЋ СЂР°СЃСЃС‹Р»РєСѓ\n"
        "/help вЂ” СЌС‚Р° СЃРїСЂР°РІРєР°\n\n"
        "РћС‚С‡С‘С‚ РїСЂРёС…РѕРґРёС‚ Р°РІС‚РѕРјР°С‚РёС‡РµСЃРєРё РєР°Р¶РґС‹Р№ С‡Р°СЃ."
    )


def account_list_text():
    accs = STATE.get("accounts", [])
    if not accs:
        return "РђРєРєР°СѓРЅС‚РѕРІ РЅРµС‚. Р”РѕР±Р°РІСЊС‚Рµ: /add"
    out = ["рџ“‡ <b>РђРєРєР°СѓРЅС‚С‹</b>"]
    for i, a in enumerate(accs, 1):
        key = a.get("key", "")
        masked = (key[:6] + "вЂ¦" + key[-4:]) if len(key) > 12 else "вЂ¦"
        out.append(
            "%d. %s В· %s В· <code>%s</code>"
            % (i, esc(a.get("label") or "вЂ”"), esc(a.get("machine") or "вЂ”"), masked)
        )
    return "\n".join(out)


# --------------------------------------------------------------------------- #
#  РљРѕРјР°РЅРґС‹
# --------------------------------------------------------------------------- #
def subscribe(chat_id):
    if chat_id not in STATE["subscribers"]:
        STATE["subscribers"].append(chat_id)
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
    if m in ("pc", "РїРє", "РєРѕРјРї", "computer"):
        return "pc"
    if m in ("both", "РѕР±Рµ", "РѕР±Р°", "РІСЃРµ", "С‚РµР»РµС„РѕРЅ+РїРє", "РїРє+С‚РµР»РµС„РѕРЅ"):
        return "both"
    return "phone"


def _store_account(key, label, machine):
    """Р”РѕР±Р°РІР»СЏРµС‚ Р°РєРєР°СѓРЅС‚ РІ СЃРѕСЃС‚РѕСЏРЅРёРµ Рё РІ OpenCode. Р’РѕР·РІСЂР°С‰Р°РµС‚ (ok, message)."""
    key = (key or "").strip()
    machine = _norm_machine(machine)
    label = (label or "").strip() or "Р°РєРєР°СѓРЅС‚"
    if len(key) < 12:
        return False, "РєР»СЋС‡ СЃР»РёС€РєРѕРј РєРѕСЂРѕС‚РєРёР№"
    for a in STATE.get("accounts", []):
        if a.get("key") == key:
            a["machine"] = machine
            return True, "СѓР¶Рµ Р±С‹Р» РІ СЃРїРёСЃРєРµ"
    ok, msg, entry = oc_api.install(key, label)
    item = {"key": key, "label": label, "machine": machine}
    if entry:
        item["oc_id"] = entry.get("id")
        if entry.get("label"):
            item["label"] = entry.get("label")
    STATE["accounts"].append(item)
    return ok, msg


def import_accounts(chat_id, payload):
    """РРјРїРѕСЂС‚ РёР· JSON: {"machine":"pc","accounts":[{"key","label"}]} РёР»Рё СЃРїРёСЃРѕРє."""
    if isinstance(payload, dict):
        default_machine = str(payload.get("machine") or "pc")
        items = payload.get("accounts") or []
    elif isinstance(payload, list):
        default_machine = "pc"
        items = payload
    else:
        tg_send(chat_id, "вљ пёЏ РќРµРІРµСЂРЅС‹Р№ С„РѕСЂРјР°С‚ JSON.")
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
        label = str(it.get("label") or "Р°РєРєР°СѓРЅС‚")
        machine = str(it.get("machine") or default_machine)
        ok, msg = _store_account(key, label, machine)
        added += 1
        if ok:
            installed += 1
        else:
            failed.append("%s: %s" % (label, msg))
    save_state()
    text = (
        "вњ… РРјРїРѕСЂС‚РёСЂРѕРІР°РЅРѕ: <b>%d</b>, РёР· РЅРёС… РІ OpenCode: <b>%d</b>\n"
        "Р’СЃРµРіРѕ РІ СЃРїРёСЃРєРµ: %d" % (added, installed, len(STATE["accounts"]))
    )
    if failed:
        text += "\n\nвљ пёЏ РќРµ СѓСЃС‚Р°РЅРѕРІР»РµРЅС‹:\n" + "\n".join(
            "вЂў " + esc(x) for x in failed[:10]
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

    elif cmd == "/report":
        send_report(chat_id)

    elif cmd == "/list":
        tg_send(chat_id, account_list_text())

    elif cmd == "/import":
        if arg:
            try:
                import_accounts(chat_id, json.loads(arg))
            except Exception:
                tg_send(chat_id, "вљ пёЏ РќРµ СѓРґР°Р»РѕСЃСЊ СЂР°Р·РѕР±СЂР°С‚СЊ JSON РІ РєРѕРјР°РЅРґРµ.")
        else:
            tg_send(
                chat_id,
                "РџСЂРёС€Р»РёС‚Рµ JSON-С„Р°Р№Р» (РёР»Рё С‚РµРєСЃС‚) РІРёРґР°:\n"
                '<code>{"machine":"pc","accounts":[{"key":"thk_вЂ¦","label":"Token Harbor PC"}]}</code>',
            )

    elif cmd == "/add":
        if arg:
            bits = [b.strip() for b in arg.split("|")]
            key = bits[0] if bits else ""
            label = bits[1] if len(bits) > 1 and bits[1] else "Р°РєРєР°СѓРЅС‚"
            machine = bits[2] if len(bits) > 2 and bits[2] else "phone"
            add_account(chat_id, key, label, machine)
        else:
            STATE.setdefault("pending", {})[str(chat_id)] = {"step": "key"}
            save_state()
            tg_send(
                chat_id,
                "рџ”‘ РџСЂРёС€Р»РёС‚Рµ РєР»СЋС‡ Token Harbor (РІРёРґР° <code>thk_вЂ¦</code>):",
                {"force_reply": True},
            )

    elif cmd == "/del":
        try:
            n = int(arg)
        except ValueError:
            tg_send(chat_id, "РСЃРїРѕР»СЊР·РѕРІР°РЅРёРµ: /del &lt;РЅРѕРјРµСЂ&gt;")
            return
        accs = STATE.get("accounts", [])
        if 1 <= n <= len(accs):
            removed = accs.pop(n - 1)
            save_state()
            note = ""
            if removed.get("oc_id") or removed.get("key"):
                ok, msg = oc_api.remove(removed.get("oc_id"), removed.get("key"))
                note = "\nOpenCode: " + esc(msg)
            tg_send(chat_id, "рџ—‘ РЈРґР°Р»С‘РЅ: " + esc(removed.get("label")) + note)
        else:
            tg_send(chat_id, "РќРµС‚ Р°РєРєР°СѓРЅС‚Р° СЃ С‚Р°РєРёРј РЅРѕРјРµСЂРѕРј. /list")

    elif cmd == "/machine":
        try:
            n = int(arg)
        except ValueError:
            tg_send(chat_id, "РСЃРїРѕР»СЊР·РѕРІР°РЅРёРµ: /machine &lt;РЅРѕРјРµСЂ&gt;")
            return
        accs = STATE.get("accounts", [])
        if 1 <= n <= len(accs):
            STATE.setdefault("pending", {})[str(chat_id)] = {
                "step": "machine",
                "index": n - 1,
            }
            save_state()
            tg_send(
                chat_id,
                "РљСѓРґР° РѕС‚РЅРµСЃС‚Рё В«%sВ»?" % esc(accs[n - 1].get("label")),
                machine_markup(),
            )
        else:
            tg_send(chat_id, "РќРµС‚ Р°РєРєР°СѓРЅС‚Р° СЃ С‚Р°РєРёРј РЅРѕРјРµСЂРѕРј. /list")

    elif cmd == "/stop":
        unsubscribe(chat_id)
        tg_send(chat_id, "рџ”• Р•Р¶РµС‡Р°СЃРЅР°СЏ СЂР°СЃСЃС‹Р»РєР° РѕС‚РєР»СЋС‡РµРЅР°. Р’РµСЂРЅСѓС‚СЊ: /start")

    else:
        tg_send(chat_id, "РќРµРёР·РІРµСЃС‚РЅР°СЏ РєРѕРјР°РЅРґР°. /help")


def add_account(chat_id, key, label, machine):
    ok, msg = _store_account(key, label, machine)
    save_state()
    if not ok:
        tg_send(chat_id, "вљ пёЏ РќРµ СѓРґР°Р»РѕСЃСЊ РґРѕР±Р°РІРёС‚СЊ РІ OpenCode: " + esc(msg))
        return
    machine = _norm_machine(machine)
    d = th_fetch(key)
    left = ""
    if d.get("used", -1) >= 0:
        left = " В· РѕСЃС‚Р°С‚РѕРє %s <b>%d%%</b>" % (pct_icon(d["left"]), d["left"])
    tag = {"phone": "рџ“± С‚РµР»РµС„РѕРЅ", "pc": "рџ’» РџРљ", "both": "рџ“±+рџ’» РѕР±Рµ"}.get(
        machine, machine
    )
    tg_send(
        chat_id,
        "вњ… В«%sВ» вЂ” %s\nOpenCode: %s%s" % (esc(label), tag, esc(msg), left),
    )


def handle_text(chat_id, text):
    pend = STATE.get("pending", {}).get(str(chat_id))
    if pend and pend.get("step") == "key":
        STATE["pending"][str(chat_id)] = {"step": "label", "key": text.strip()}
        save_state()
        tg_send(
            chat_id,
            "вњЏпёЏ Р’РІРµРґРёС‚Рµ РЅР°Р·РІР°РЅРёРµ Р°РєРєР°СѓРЅС‚Р° (РЅР°РїСЂРёРјРµСЂ В«Token Harbor PCВ»):",
            {"force_reply": True},
        )
        return
    if pend and pend.get("step") == "label":
        STATE["pending"][str(chat_id)] = {
            "step": "machine",
            "key": pend["key"],
            "label": text.strip(),
        }
        save_state()
        tg_send(chat_id, "РљСѓРґР° РѕС‚РЅРµСЃС‚Рё Р°РєРєР°СѓРЅС‚?", machine_markup())
        return
    if try_import_text(chat_id, text):
        return
    tg_send(chat_id, "РџРѕР»СЊР·СѓР№С‚РµСЃСЊ РєРѕРјР°РЅРґР°РјРё (/help).")


def handle_callback(cb):
    chat_id = cb["message"]["chat"]["id"]
    data = cb.get("data", "")
    server_id = cb["id"]
    pend = STATE.get("pending", {}).get(str(chat_id))

    if data.startswith("machine:"):
        machine = data.split(":", 1)[1]
        if pend and pend.get("step") == "machine":
            if "index" in pend:
                STATE["accounts"][pend["index"]]["machine"] = _norm_machine(machine)
                save_state()
                tg(
                    "answerCallbackQuery",
                    {"callback_query_id": server_id, "text": "Р“РѕС‚РѕРІРѕ"},
                )
                tg_send(
                    chat_id,
                    "вњ… РњР°С€РёРЅР° РёР·РјРµРЅРµРЅР° РЅР° <b>%s</b>." % esc(_norm_machine(machine)),
                )
            else:
                add_account(chat_id, pend["key"], pend.get("label", "Р°РєРєР°СѓРЅС‚"), machine)
                STATE.get("pending", {}).pop(str(chat_id), None)
                save_state()
                tg(
                    "answerCallbackQuery",
                    {"callback_query_id": server_id, "text": "Р”РѕР±Р°РІР»РµРЅРѕ"},
                )
        else:
            tg(
                "answerCallbackQuery",
                {"callback_query_id": server_id, "text": "РќРµР°РєС‚СѓР°Р»СЊРЅРѕ"},
            )


# --------------------------------------------------------------------------- #
#  Р¦РёРєР»С‹
# --------------------------------------------------------------------------- #
def report_loop():
    """РљР°Р¶РґС‹Р№ С‡Р°СЃ СЂР°СЃСЃС‹Р»Р°РµС‚ РѕС‚С‡С‘С‚."""
    while True:
        time.sleep(REPORT_INTERVAL)
        with STATE_LOCK:
            subs = list(STATE["subscribers"])
        for chat in subs:
            try:
                send_report(chat)
            except Exception as e:
                print("[report] РѕС€РёР±РєР°:", e)


def updates_loop():
    print("[limits-bot] Р·Р°РїСѓС‰РµРЅ, СЃР»СѓС€Р°СЋ TelegramвЂ¦")
    while True:
        if MAX_RUNTIME and time.time() - START_TIME >= MAX_RUNTIME:
            print("[limits-bot] Р»РёРјРёС‚ РІСЂРµРјРµРЅРё, Р·Р°РІРµСЂС€Р°СЋСЃСЊ С€С‚Р°С‚РЅРѕ")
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
                        handle_callback(upd["callback_query"])
                    elif "message" in upd:
                        m = upd["message"]
                        cid = m["chat"]["id"]
                        if m.get("document"):
                            doc = m["document"]
                            name = (doc.get("file_name") or "").lower()
                            blob = tg_download(doc["file_id"])
                            if blob is None:
                                tg_send(cid, "вљ пёЏ РќРµ СѓРґР°Р»РѕСЃСЊ СЃРєР°С‡Р°С‚СЊ С„Р°Р№Р».")
                            elif name.endswith(".json") or blob.strip().startswith(
                                (b"[", b"{")
                            ):
                                try:
                                    import_accounts(
                                        cid, json.loads(blob.decode("utf-8", "replace"))
                                    )
                                except Exception:
                                    tg_send(cid, "вљ пёЏ РќРµ СЃРјРѕРі СЂР°Р·РѕР±СЂР°С‚СЊ JSON РІ С„Р°Р№Р»Рµ.")
                            else:
                                tg_send(
                                    cid, "РџСЂРёС€Р»РёС‚Рµ .json-С„Р°Р№Р» СЃРѕ СЃРїРёСЃРєРѕРј Р°РєРєР°СѓРЅС‚РѕРІ."
                                )
                            continue
                        txt = m.get("text", "")
                        if txt.startswith("/"):
                            handle_command(cid, txt)
                        elif txt:
                            handle_text(cid, txt)
                except Exception as e:
                    print("[update] РѕС€РёР±РєР°:", e)
        except Exception as e:
            print("[updates] РѕС€РёР±РєР°:", e)
            time.sleep(3)


def _graceful(signum, frame):
    print("[limits-bot] СЃРёРіРЅР°Р» %s, СЃРѕС…СЂР°РЅСЏСЋ СЃРѕСЃС‚РѕСЏРЅРёРµ" % signum)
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
        print("РћРЁРР‘РљРђ: РЅРµ Р·Р°РґР°РЅ С‚РѕРєРµРЅ Р±РѕС‚Р° Р»РёРјРёС‚РѕРІ (LIMITS_BOT_TOKEN).")
        sys.exit(1)
    load_state()
    import threading

    threading.Thread(target=report_loop, daemon=True).start()
    updates_loop()


if __name__ == "__main__":
    main()
