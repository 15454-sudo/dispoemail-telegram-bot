#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Установка ключей Token Harbor в OpenCode через официальный HTTP API.

Используется ботом лимитов: когда приходит новый аккаунт, он кладётся в
хранилище учётных данных OpenCode (таблица credential), после чего
account-rotator подхватывает его автоматически.

API: POST /api/credential  {integrationID,label,value:{type:"key",key},activate}
Авторизация: HTTP Basic, логин "opencode", пароль из service.json.
"""

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("OPENCODE_API", "http://127.0.0.1:49374").rstrip("/")
SERVICE_JSON = os.environ.get(
    "OPENCODE_SERVICE_JSON", "/root/.config/opencode/service.json"
)
INTEGRATION = "tokenharbor"


def _password():
    pw = (os.environ.get("OPENCODE_PASSWORD") or "").strip()
    if pw:
        return pw
    try:
        with open(SERVICE_JSON, "r", encoding="utf-8") as f:
            return (json.load(f).get("password") or "").strip()
    except Exception:
        return ""


def _request(method, path, body=None, timeout=25):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    pw = _password()
    if pw:
        token = base64.b64encode(("opencode:" + pw).encode("utf-8")).decode("ascii")
        req.add_header("Authorization", "Basic " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return e.code, raw[:400]
    except Exception as e:
        return 0, str(e)


def list_accounts():
    """Список ключевых учёток tokenharbor: [{id,label,key,active}]. None при ошибке."""
    status, data = _request("GET", "/api/credential")
    if status != 200 or not isinstance(data, dict):
        return None, "HTTP %s: %s" % (status, data)
    out = []
    for entry in data.get("data") or []:
        if entry.get("integrationID") != INTEGRATION:
            continue
        value = entry.get("value") or {}
        if value.get("type") != "key":
            continue
        out.append(
            {
                "id": entry.get("id"),
                "label": entry.get("label") or "",
                "key": value.get("key") or "",
                "active": bool(entry.get("active")),
            }
        )
    return out, None


def find_by_key(key):
    accounts, err = list_accounts()
    if accounts is None:
        return None
    for a in accounts:
        if a["key"] == key:
            return a
    return None


def next_label():
    accounts, _ = list_accounts()
    used = 0
    for a in accounts or []:
        m = re.search(r"(\d+)\s*$", a.get("label") or "")
        used = max(used, int(m.group(1)) if m else 1)
    n = used + 1
    return "Token Harbor" if n == 1 else "Token Harbor %d" % n


def install(key, label=None, activate=False):
    """Добавить ключ. Возвращает (ok, message, entry|None)."""
    key = (key or "").strip()
    label = (label or "").strip() or None
    if len(key) < 12:
        return False, "ключ слишком короткий", None

    existing = find_by_key(key)
    if existing:
        return (
            True,
            "уже был добавлен как «%s»" % (existing["label"] or existing["id"]),
            existing,
        )

    accounts, err = list_accounts()
    if accounts is None:
        return False, "OpenCode API недоступен (%s)" % err, None

    label = label or next_label()
    status, data = _request(
        "POST",
        "/api/credential",
        {
            "integrationID": INTEGRATION,
            "label": label,
            "value": {"type": "key", "key": key},
            "activate": bool(activate),
        },
    )
    if status in (200, 201) and isinstance(data, dict):
        entry = data.get("data") or {}
        return True, "добавлен как «%s»" % (entry.get("label") or label), entry
    return False, "HTTP %s: %s" % (status, data), None


def remove(credential_id=None, key=None):
    if not credential_id and key:
        found = find_by_key(key)
        if found:
            credential_id = found.get("id")
    if not credential_id:
        return False, "нет id"
    status, data = _request(
        "DELETE", "/api/credential/" + urllib.parse.quote(str(credential_id), safe="")
    )
    if status in (200, 204):
        return True, "удалён"
    return False, "HTTP %s: %s" % (status, data)
