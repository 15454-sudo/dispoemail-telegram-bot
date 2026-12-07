#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Экспорт аккаунтов Token Harbor из локальной установки OpenCode.

Запускать НА ТОЙ МАШИНЕ, чьи аккаунты нужно добавить в бота (обычно на ПК).
Скрипт сам находит opencode.db / creds.json, вытаскивает все ключи
Token Harbor и сохраняет файл tokenharbor_accounts.json — его нужно
просто отправить боту @Limitsopencode_bot как документ.

Использование:
    python3 export_accounts.py            # машина pc
    python3 export_accounts.py phone      # пометить как телефон
"""

import json
import os
import sqlite3
import sys

MACHINE = (sys.argv[1] if len(sys.argv) > 1 else "pc").strip().lower()
OUT = "tokenharbor_accounts.json"


def find_dbs():
    home = os.path.expanduser("~")
    cands = [
        os.path.join(home, ".local", "share", "opencode", "opencode.db"),
        os.path.join(home, "opencode.db"),
        os.path.join(home, ".opencode", "opencode.db"),
    ]
    # XDG_DATA_HOME и Windows/macOS на всякий случай
    data_home = os.environ.get("XDG_DATA_HOME")
    if data_home:
        cands.append(os.path.join(data_home, "opencode", "opencode.db"))
    appdata = os.environ.get("APPDATA")
    if appdata:
        cands.append(os.path.join(appdata, "opencode", "opencode.db"))
    cands.append(os.path.join(home, "Library", "Application Support", "opencode", "opencode.db"))
    return [p for p in dict.fromkeys(cands) if os.path.exists(p)]


def from_sqlite(path):
    out = []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        rows = con.execute(
            "select label, value from credential where integration_id='tokenharbor'"
        ).fetchall()
        for label, value in rows:
            try:
                v = json.loads(value)
                key = v.get("key") if isinstance(v, dict) else None
            except Exception:
                key = None
            if key and str(key).startswith("thk_"):
                out.append({"key": key, "label": label or "Token Harbor"})
    except Exception as e:
        print("  ! не смог прочитать %s: %s" % (path, e), file=sys.stderr)
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


def from_creds(path):
    out = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print("  ! не смог прочитать %s: %s" % (path, e), file=sys.stderr)
        return out
    items = data if isinstance(data, list) else data.get("credentials", [])
    for c in items:
        if c.get("integration_id") != "tokenharbor":
            continue
        raw = c.get("value")
        key = None
        if isinstance(raw, str):
            try:
                key = json.loads(raw).get("key")
            except Exception:
                key = raw if raw.startswith("thk_") else None
        elif isinstance(raw, dict):
            key = raw.get("key")
        if key and str(key).startswith("thk_"):
            out.append({"key": key, "label": c.get("label") or "Token Harbor"})
    return out


def main():
    accounts = []
    seen = set()

    def add(items, src):
        for a in items:
            if a["key"] in seen:
                continue
            seen.add(a["key"])
            accounts.append(a)
            print("  + %s (%s) из %s" % (a["label"], a["key"][:12] + "…", src))

    for db in find_dbs():
        print("• база:", db)
        add(from_sqlite(db), db)

    home = os.path.expanduser("~")
    for cf in [os.path.join(home, "creds.json"),
               os.path.join(home, ".local", "share", "opencode", "creds.json")]:
        if os.path.exists(cf):
            print("• creds:", cf)
            add(from_creds(cf), cf)

    if not accounts:
        print("Аккаунты Token Harbor не найдены.")
        sys.exit(1)

    doc = {"machine": MACHINE, "accounts": accounts}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    print("\nГотово: %s — %d аккаунт(ов), машина «%s»." % (OUT, len(accounts), MACHINE))
    print("Отправьте этот файл боту @Limitsopencode_bot как документ.")


if __name__ == "__main__":
    main()
