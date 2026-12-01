#!/usr/bin/env python3
"""Ясень: приём ответов прототипа и выгрузка в CSV.
Только стандартная библиотека Python 3, без внешних пакетов.

POST /api/results          — принимает JSON с ответами, дописывает строку в results.jsonl
GET  /api/health           — проверка, что сервис жив
GET  /api/export.csv?key=  — все ответы одной таблицей (UTF-8 с BOM, открывается в Excel)
GET  /api/export.jsonl?key=— сырые ответы
GET  /api/stats?key=       — сколько ответов и как распределились варианты порядка

IP-адреса и другие данные о респондентах не сохраняются.
"""
import csv
import hmac
import io
import json
import os
import secrets
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DATA_DIR = os.environ.get("YASEN_DATA", "/var/lib/yasen")
EXPORT_KEY = os.environ.get("YASEN_EXPORT_KEY", "")
PORT = int(os.environ.get("YASEN_PORT", "8080"))
MAX_BODY = 64 * 1024
RESULTS = os.path.join(DATA_DIR, "results.jsonl")
LOCK = threading.Lock()


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_records():
    if not os.path.exists(RESULTS):
        return []
    out = []
    with open(RESULTS, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    # Страница сохраняет ответы по ходу прохождения: после анкеты и после каждой оценки.
    # Для одного прохождения (sid) оставляем самую свежую запись, в месте первой.
    latest, order = {}, []
    for i, r in enumerate(out):
        key = r.get("sid") or f"_{i}"
        if key not in latest:
            order.append(key)
        latest[key] = r
    return [latest[k] for k in order]


# Порядок вопросов анкеты: в выгрузке столбцы называются номерами 1–16
SURVEY_ORDER = ["sex", "age", "city", "nets", "do", "open", "post", "places", "placeKinds",
                "buys", "buyKinds", "buyWhat", "barriers", "audience", "split", "splitTools"]
# Сценарии прототипа: код -> русское название для заголовков
SCENARIOS = [("feed", "Лента друзей"), ("core", "Публикация истории"), ("split", "Разделить счёт"),
             ("loans", "Дружеский займ"), ("charity", "Публичные сборы"), ("events", "Мероприятия"),
             ("plan", "Совместные планы")]


# Что фиксируем по каждому созданному плану (если планов несколько — через « | »)
PLAN_FIELDS = [("type", "тип"), ("what", "что выбрал"), ("when", "когда"), ("friends", "позвал друзей"),
               ("done", "купил или забронировал"), ("ticket", "билет"), ("tutuAdded", "добавил вариантов с ТуТу"),
               ("sawStay", "открывал «Жильё»"), ("stay", "жильё"), ("sawBudget", "открывал «Бюджет»"),
               ("cost", "сумма, ₽"), ("post", "пост")]


def build_csv(records):
    survey_ids = list(SURVEY_ORDER)
    for r in records:
        for k in (r.get("survey") or {}):
            if k not in survey_ids:
                survey_ids.append(k)
    round_ids = [c for c, _ in SCENARIOS]
    names = dict(SCENARIOS)
    for r in records:
        for x in (r.get("ratings") or []):
            rid = x.get("round")
            if rid and rid not in round_ids:
                round_ids.append(rid)
    header = ["id", "Получено (UTC)", "Завершено (UTC)", "Прошёл до конца", "Оценено функций", "Вариант порядка", "Порядок сценариев"]
    header += [str(i + 1) if k in SURVEY_ORDER else k for i, k in enumerate(survey_ids)]
    for rid in round_ids:
        n = names.get(rid, rid)
        header += [f"{n}: место", f"{n}: оценка", f"{n}: затрудняюсь", f"{n}: комментарий"]
    header += ["Планы: какие типы открывал", "Планы: сколько создано"] + [f"Планы: {t}" for _, t in PLAN_FIELDS]
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(header)
    for r in records:
        survey = r.get("survey") or {}
        done = r.get("completed")
        row = [r.get("sid") or r.get("id", ""), r.get("receivedAt", ""), r.get("finishedAt", ""),
               "да" if done or (done is None and len(r.get("ratings") or []) >= 7) else "нет",
               len(r.get("ratings") or []), r.get("orderVariant", ""), " > ".join(names.get(c, c) for c in (r.get("order") or []))]
        for k in survey_ids:
            v = survey.get(k)
            row.append(v.get("answer", "") if isinstance(v, dict) else (v or ""))
        ratings = {x.get("round"): (i + 1, x) for i, x in enumerate(r.get("ratings") or [])}
        for rid in round_ids:
            pos, x = ratings.get(rid, ("", {}))
            score = x.get("score")
            row += [pos, "" if score is None else score,
                    "да" if x.get("hardToSay") else "", x.get("comment", "")]
        plans = [p for p in (r.get("plans") or []) if isinstance(p, dict)]
        row += [" > ".join(r.get("planPicks") or []), len(plans) if r.get("plans") is not None else ""]
        for key, _ in PLAN_FIELDS:
            vals = []
            for p in plans:
                v = p.get(key, "")
                if isinstance(v, bool):
                    v = "да" if v else "нет"
                vals.append(str(v))
            row.append(" | ".join(vals))
        w.writerow(row)
    return "\ufeff" + buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    server_version = "yasen"

    def log_message(self, fmt, *args):  # без IP в логах
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def authorized(self, qs):
        key = (qs.get("key") or [""])[0]
        return bool(EXPORT_KEY) and hmac.compare_digest(key, EXPORT_KEY)

    def do_POST(self):
        if urlparse(self.path).path != "/api/results":
            return self.send(404, '{"error":"not found"}')
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return self.send(413, '{"error":"bad size"}')
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self.send(400, '{"error":"bad json"}')
        if not isinstance(data, dict) or not isinstance(data.get("ratings"), list):
            return self.send(400, '{"error":"no ratings"}')
        record = {"id": secrets.token_hex(6), "receivedAt": now_iso()}
        record.update({k: data.get(k) for k in ("sid", "completed", "finishedAt", "orderVariant", "order", "survey", "ratings", "planPicks", "plans")})
        line = json.dumps(record, ensure_ascii=False)
        with LOCK:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(RESULTS, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        return self.send(201, '{"ok":true}')

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if u.path == "/api/health":
            return self.send(200, '{"ok":true}')
        if u.path in ("/api/export.csv", "/api/export.jsonl", "/api/stats"):
            if not self.authorized(qs):
                return self.send(403, '{"error":"forbidden"}')
            records = read_records()
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
            if u.path == "/api/export.csv":
                return self.send(200, build_csv(records), "text/csv; charset=utf-8",
                                 {"Content-Disposition": f'attachment; filename="yasen_{stamp}.csv"'})
            if u.path == "/api/export.jsonl":
                body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
                return self.send(200, body, "application/x-ndjson; charset=utf-8",
                                 {"Content-Disposition": f'attachment; filename="yasen_{stamp}.jsonl"'})
            variants = {}
            for r in records:
                v = str(r.get("orderVariant", "?"))
                variants[v] = variants.get(v, 0) + 1
            full = sum(1 for r in records if r.get("completed") or (r.get("completed") is None and len(r.get("ratings") or []) >= 7))
            return self.send(200, json.dumps({"total": len(records), "completed": full, "partial": len(records) - full,
                                              "orderVariants": variants}, ensure_ascii=False))
        return self.send(404, '{"error":"not found"}')


if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    print(f"yasen api on 127.0.0.1:{PORT}, data in {RESULTS}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
