#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
everyone-api TOKEN CONSOLE
- Samples Prometheus /metrics from one or more OpenAI-compatible backends every 10s into SQLite.
- OpenAI-compatible reverse proxy with per-friend API keys, per-model tracking and monthly quotas.
- Dark dashboard + Telegram alerts to the owner and (optionally) each friend.

No Flask/FastAPI dependency (stdlib + requests).
"""
import csv
import hmac
import html
import io
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
import requests

HOST = "0.0.0.0"
PORT = int(os.environ.get("TOKEN_CONSOLE_PORT", "8002"))
BACKEND = os.environ.get("TOKEN_CONSOLE_BACKEND", "http://127.0.0.1:8000")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("TOKEN_CONSOLE_DATA_DIR", BASE_DIR)
DB_PATH = os.path.join(DATA_DIR, "token_dash.db")
CONFIG_PATH = os.path.join(DATA_DIR, "launch_config.json")
ADMIN_TOKEN_PATH = os.path.join(DATA_DIR, "admin_token.txt")
SAMPLE_SECONDS = 10
RETENTION_DAYS = 120
TZ = timezone(timedelta(hours=8))  # Asia/Hong_Kong (no DST)

LAST = {}
LAST_ERRORS = {}
LAST_ERROR = None
LAST_LOCK = threading.Lock()
INFO_CACHE = {}
DEFAULT_MODEL_KEY = os.environ.get("TOKEN_CONSOLE_DEFAULT_MODEL", "your-model")

LINE_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+([^\s]+)")
LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


# --------------------------------------------------------------------------
# SQLite
# --------------------------------------------------------------------------
def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def _default_model():
    key = DEFAULT_MODEL_KEY
    label = "Your Model"
    base = BACKEND
    context = 0
    note = "預設模型"
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        key = str(cfg.get("model") or key)
        label = str(cfg.get("label") or label)
        context = int(cfg.get("max_model_len") or 0)
        if cfg.get("served_on"):
            base = "http://" + str(cfg["served_on"]).strip().rstrip("/")
        note = "預設模型 · " + urlparse(base).netloc
    except Exception:
        pass
    return {
        "key": key,
        "label": label,
        "base_url": base,
        "served_model": key,
        "context": context,
        "note": note,
    }


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    default = _default_model()
    with connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS samples (
          ts INTEGER NOT NULL,
          model_key TEXT NOT NULL,
          prompt REAL, generation REAL,
          req_stop REAL, req_length REAL, req_abort REAL, req_error REAL, req_other REAL,
          running REAL, waiting REAL, kv_cache REAL,
          prefix_queries REAL, prefix_hits REAL,
          mtp_draft REAL, mtp_accepted REAL,
          ttft_buckets TEXT, e2e_buckets TEXT,
          uptime REAL, model TEXT,
          PRIMARY KEY (ts, model_key)
        );
        CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);

        CREATE TABLE IF NOT EXISTS models (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          key TEXT NOT NULL UNIQUE,
          label TEXT NOT NULL,
          base_url TEXT NOT NULL,
          api_key TEXT NOT NULL DEFAULT '',
          served_model TEXT NOT NULL DEFAULT '',
          context INTEGER NOT NULL DEFAULT 0,
          note TEXT NOT NULL DEFAULT '',
          enabled INTEGER NOT NULL DEFAULT 1,
          created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS friends (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT NOT NULL UNIQUE,
          api_key TEXT NOT NULL UNIQUE,
          quota INTEGER NOT NULL DEFAULT 1000000,
          enabled INTEGER NOT NULL DEFAULT 1,
          note TEXT NOT NULL DEFAULT '',
          reset_day INTEGER NOT NULL DEFAULT 1,
          reset_hour INTEGER NOT NULL DEFAULT 0,
          tg_chat_id TEXT NOT NULL DEFAULT '',
          created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS usage_period (
          friend_id INTEGER NOT NULL,
          period TEXT NOT NULL,
          used_tokens INTEGER NOT NULL DEFAULT 0,
          prompt_tokens INTEGER NOT NULL DEFAULT 0,
          completion_tokens INTEGER NOT NULL DEFAULT 0,
          requests INTEGER NOT NULL DEFAULT 0,
          alerted_near INTEGER NOT NULL DEFAULT 0,
          alerted_exhausted INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY (friend_id, period)
        );

        CREATE TABLE IF NOT EXISTS usage_period_model (
          friend_id INTEGER NOT NULL,
          period TEXT NOT NULL,
          model_key TEXT NOT NULL,
          used_tokens INTEGER NOT NULL DEFAULT 0,
          prompt_tokens INTEGER NOT NULL DEFAULT 0,
          completion_tokens INTEGER NOT NULL DEFAULT 0,
          requests INTEGER NOT NULL DEFAULT 0,
          alerted_near INTEGER NOT NULL DEFAULT 0,
          alerted_exhausted INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY (friend_id, period, model_key)
        );
        CREATE INDEX IF NOT EXISTS idx_upm_period ON usage_period_model(period, model_key);

        CREATE TABLE IF NOT EXISTS friend_model_quota (
          friend_id INTEGER NOT NULL,
          model_key TEXT NOT NULL,
          quota INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY (friend_id, model_key)
        );

        CREATE TABLE IF NOT EXISTS usage_log (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts INTEGER NOT NULL,
          period TEXT NOT NULL,
          friend_id INTEGER,
          endpoint TEXT,
          model TEXT,
          prompt_tokens INTEGER DEFAULT 0,
          completion_tokens INTEGER DEFAULT 0,
          total_tokens INTEGER DEFAULT 0,
          status INTEGER,
          latency_ms INTEGER,
          ttft_ms INTEGER,
          stream INTEGER DEFAULT 0,
          client_ip TEXT,
          quota_limit INTEGER,
          quota_after INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_usage_log_ts ON usage_log(ts);
        CREATE INDEX IF NOT EXISTS idx_usage_log_friend ON usage_log(friend_id, ts);
        CREATE INDEX IF NOT EXISTS idx_usage_log_model ON usage_log(model, ts);

        CREATE TABLE IF NOT EXISTS alerts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts INTEGER NOT NULL,
          friend_id INTEGER,
          period TEXT,
          model TEXT,
          kind TEXT,
          message TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts);

        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        """)

        # --- migration: single-model samples -> per-model samples ---
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(samples)").fetchall()}
        if cols and "model_key" not in cols:
            conn.executescript("""
            ALTER TABLE samples RENAME TO samples_legacy;
            CREATE TABLE samples (
              ts INTEGER NOT NULL,
              model_key TEXT NOT NULL,
              prompt REAL, generation REAL,
              req_stop REAL, req_length REAL, req_abort REAL, req_error REAL, req_other REAL,
              running REAL, waiting REAL, kv_cache REAL,
              prefix_queries REAL, prefix_hits REAL,
              mtp_draft REAL, mtp_accepted REAL,
              ttft_buckets TEXT, e2e_buckets TEXT,
              uptime REAL, model TEXT,
              PRIMARY KEY (ts, model_key)
            );
            """)
            conn.execute("""
            INSERT INTO samples
              (ts,model_key,prompt,generation,req_stop,req_length,req_abort,req_error,req_other,
               running,waiting,kv_cache,prefix_queries,prefix_hits,mtp_draft,mtp_accepted,
               ttft_buckets,e2e_buckets,uptime,model)
            SELECT ts,?,prompt,generation,req_stop,req_length,req_abort,req_error,req_other,
               running,waiting,kv_cache,prefix_queries,prefix_hits,mtp_draft,mtp_accepted,
               ttft_buckets,e2e_buckets,uptime,model
            FROM samples_legacy""", (default["key"],))
            conn.execute("DROP TABLE samples_legacy")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts)")

        # --- alerts.model for existing installs ---
        acols = {r["name"] for r in conn.execute("PRAGMA table_info(alerts)").fetchall()}
        if acols and "model" not in acols:
            conn.execute("ALTER TABLE alerts ADD COLUMN model TEXT")

        # --- per-friend monthly cycle for existing installs ---
        fcols = {r["name"] for r in conn.execute("PRAGMA table_info(friends)").fetchall()}
        if fcols and "reset_day" not in fcols:
            conn.execute("ALTER TABLE friends ADD COLUMN reset_day INTEGER NOT NULL DEFAULT 1")
        if fcols and "reset_hour" not in fcols:
            conn.execute("ALTER TABLE friends ADD COLUMN reset_hour INTEGER NOT NULL DEFAULT 0")
        if fcols and "tg_chat_id" not in fcols:
            conn.execute("ALTER TABLE friends ADD COLUMN tg_chat_id TEXT NOT NULL DEFAULT ''")

        # --- seed the model registry with the live deployment ---
        if conn.execute("SELECT COUNT(*) c FROM models").fetchone()["c"] == 0:
            conn.execute("""INSERT INTO models
                (key,label,base_url,api_key,served_model,context,note,enabled,created_at)
                VALUES(?,?,?,?,?,?,?,1,?)""", (
                default["key"], default["label"], default["base_url"], "",
                default["served_model"], default["context"], default["note"], int(time.time())))

        # --- migrate pre-model usage into the default model bucket ---
        if conn.execute("SELECT COUNT(*) c FROM usage_period_model").fetchone()["c"] == 0:
            first = conn.execute("SELECT key FROM models ORDER BY id LIMIT 1").fetchone()
            if first and conn.execute("SELECT COUNT(*) c FROM usage_period").fetchone()["c"] > 0:
                conn.execute("""INSERT INTO usage_period_model
                    (friend_id,period,model_key,used_tokens,prompt_tokens,completion_tokens,
                     requests,alerted_near,alerted_exhausted)
                    SELECT friend_id,period,?,used_tokens,prompt_tokens,completion_tokens,
                     requests,alerted_near,alerted_exhausted FROM usage_period""", (first["key"],))

        # --- migrate old YYYY-MM period keys to YYYY-MM-01 ---
        conn.execute("""UPDATE OR IGNORE usage_period SET period = period || '-01'
                        WHERE period GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'""")
        conn.execute("""UPDATE OR IGNORE usage_period_model SET period = period || '-01'
                        WHERE period GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'""")
        conn.execute("""UPDATE usage_log SET period = period || '-01'
                        WHERE period GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'""")
        conn.execute("""UPDATE alerts SET period = period || '-01'
                        WHERE period GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'""")

        for key, val in {
            "warn_pct": "80",
            "enforce_quota": "1",
            "telegram_enabled": "0",
            "telegram_bot_token": "",
            "telegram_chat_id": "",
            "backend_api_key": "",
            "owner_name": "Owner",
            "default_reset_day": "1",
            "default_reset_hour": "0",
            "monthly_reset_note": "每月 1 日 00:00 (HKT) 自動重置",
        }.items():
            conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (key, val))
        # admin token: env override > existing file > generated
        has_token = conn.execute("SELECT value FROM settings WHERE key='admin_token'").fetchone()
        if not has_token:
            token = os.environ.get("TOKEN_DASH_ADMIN", "").strip()
            if not token:
                token = "adm_" + secrets.token_urlsafe(24)
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('admin_token',?)", (token,))
        conn.commit()
    try:
        os.chmod(DB_PATH, 0o600)
    except Exception:
        pass
    token = get_setting("admin_token")
    if not os.path.exists(ADMIN_TOKEN_PATH):
        with open(ADMIN_TOKEN_PATH, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        try:
            os.chmod(ADMIN_TOKEN_PATH, 0o600)
        except Exception:
            pass


def get_setting(key, default=None):
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with connect() as conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, str(value)))
        conn.commit()


def get_settings_public():
    with connect() as conn:
        rows = conn.execute("SELECT key,value FROM settings").fetchall()
    d = {r["key"]: r["value"] for r in rows}
    bot = d.get("telegram_bot_token", "")
    key = d.get("backend_api_key", "")
    reset_day = _as_int(d.get("default_reset_day", "1"), 1, 1, 28)
    reset_hour = _as_int(d.get("default_reset_hour", "0"), 0, 0, 23)
    return {
        "warn_pct": int(float(d.get("warn_pct", "80") or 80)),
        "enforce_quota": d.get("enforce_quota", "1") == "1",
        "telegram_enabled": d.get("telegram_enabled", "0") == "1",
        "telegram_configured": bool(bot and d.get("telegram_chat_id")),
        "telegram_bot_token_masked": mask_secret(bot),
        "telegram_chat_id": d.get("telegram_chat_id", ""),
        "backend_api_key_set": bool(key),
        "backend_api_key_masked": mask_secret(key),
        "owner_name": d.get("owner_name", "Owner"),
        "default_reset_day": reset_day,
        "default_reset_hour": reset_hour,
        "monthly_reset_note": f"每月 {reset_day} 日 {reset_hour:02d}:00 (HKT) 自動重置",
    }


def mask_secret(s):
    if not s:
        return ""
    if len(s) <= 8:
        return "••••"
    return s[:4] + "••••" + s[-4:]


# --------------------------------------------------------------------------
# Model registry
# --------------------------------------------------------------------------
def normalize_base_url(url):
    url = str(url or "").strip().rstrip("/")
    if url.lower().endswith("/v1"):
        url = url[:-3].rstrip("/")
    return url


def list_models(enabled_only=False):
    sql = "SELECT * FROM models"
    if enabled_only:
        sql += " WHERE enabled=1"
    sql += " ORDER BY id ASC"
    with connect() as conn:
        rows = conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def get_model(model_id):
    with connect() as conn:
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
    return dict(row) if row else None


def find_model(key, enabled_only=False):
    if not key:
        return None
    sql = "SELECT * FROM models WHERE lower(key)=lower(?)"
    if enabled_only:
        sql += " AND enabled=1"
    with connect() as conn:
        row = conn.execute(sql, (str(key),)).fetchone()
    return dict(row) if row else None


def resolve_model(name):
    """Map a public model id / upstream id to a registry entry."""
    models = list_models(enabled_only=True)
    if not models:
        models = list_models()
    if not models:
        d = _default_model()
        d.update({"id": 0, "enabled": 1, "api_key": ""})
        return d
    wanted = str(name or "").strip().lower()
    if wanted in ("", "default", "auto"):
        for m in models:
            if m["key"].lower() == DEFAULT_MODEL_KEY.lower():
                return m
        return models[0]
    for m in models:
        if m["key"].lower() == wanted or (m.get("served_model") or "").lower() == wanted:
            return m
    return None


def health_for_model(key):
    with LAST_LOCK:
        snap = LAST.get(key)
        err = LAST_ERRORS.get(key)
    age = max(0, int(time.time() - snap["ts"])) if snap else None
    return {
        "up": bool(snap and age is not None and age <= 35 and not err),
        "last_scrape_age_s": age,
        "last_sample_ts": snap["ts"] if snap else None,
        "model": (snap or {}).get("model"),
        "error": err,
    }


def list_models_public():
    out = []
    for m in list_models():
        h = health_for_model(m["key"])
        out.append({
            "id": m["id"],
            "key": m["key"],
            "label": m["label"],
            "base_url": m["base_url"],
            "served_model": m["served_model"] or m["key"],
            "context": m["context"],
            "note": m["note"],
            "enabled": bool(m["enabled"]),
            "created_at": m["created_at"],
            "api_key_set": bool(m["api_key"]),
            "api_key_masked": mask_secret(m["api_key"]),
            "health": h,
        })
    return out


def ensure_unique_backend(base_url, enabled, exclude_id=None):
    if not enabled:
        return None
    with connect() as conn:
        rows = conn.execute("SELECT id,key FROM models WHERE enabled=1 AND base_url=?", (base_url,)).fetchall()
    for r in rows:
        if exclude_id is None or int(r["id"]) != int(exclude_id):
            return r["key"]
    return None


# --------------------------------------------------------------------------
# vLLM metrics sampler
# --------------------------------------------------------------------------
def parse_metrics(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = LINE_RE.match(line)
        if not m:
            continue
        name, labels, raw = m.groups()
        try:
            value = float(raw)
        except Exception:
            continue
        labs = dict(LABEL_RE.findall(labels or ""))
        out.setdefault(name, []).append((labs, value))
    return out


def first_value(data, name, **filters):
    for labs, val in data.get(name, []):
        if all(labs.get(k) == v for k, v in filters.items()):
            return val
    return 0.0


def model_name(data):
    for name in ("vllm:prompt_tokens_total", "vllm:generation_tokens_total", "vllm:kv_cache_usage_perc"):
        for labs, _ in data.get(name, []):
            if labs.get("model_name"):
                return labs["model_name"]
    return "unknown"


def buckets(data, name):
    arr = []
    for labs, val in data.get(name, []):
        le = labs.get("le")
        if le is None or le in ("+Inf", "Inf"):
            continue
        try:
            arr.append((float(le), float(val)))
        except Exception:
            continue
    arr.sort(key=lambda x: x[0])
    return arr


def hist_quantile(bucket_list, q):
    if not bucket_list:
        return None
    total = bucket_list[-1][1]
    if total <= 0:
        return None
    target = total * q
    prev_le, prev_count = 0.0, 0.0
    for le, count in bucket_list:
        if count >= target:
            if count == prev_count:
                return le
            frac = (target - prev_count) / (count - prev_count)
            return prev_le + (le - prev_le) * frac
        prev_le, prev_count = le, count
    return bucket_list[-1][0]


def snapshot(data, now, model_key):
    prompt = first_value(data, "vllm:prompt_tokens_total")
    generation = first_value(data, "vllm:generation_tokens_total")
    reasons = {}
    for labs, val in data.get("vllm:request_success_total", []):
        reasons[labs.get("finished_reason", "other")] = val
    req_stop = reasons.get("stop", 0.0)
    req_length = reasons.get("length", 0.0)
    req_abort = reasons.get("abort", 0.0)
    req_error = reasons.get("error", 0.0)
    req_other = sum(v for k, v in reasons.items() if k not in ("stop", "length", "abort", "error"))
    start = first_value(data, "process_start_time_seconds")
    return {
        "ts": int(now),
        "model_key": model_key,
        "prompt": prompt,
        "generation": generation,
        "req_stop": req_stop,
        "req_length": req_length,
        "req_abort": req_abort,
        "req_error": req_error,
        "req_other": req_other,
        "running": first_value(data, "vllm:num_requests_running"),
        "waiting": first_value(data, "vllm:num_requests_waiting"),
        "kv_cache": first_value(data, "vllm:kv_cache_usage_perc"),
        "prefix_queries": first_value(data, "vllm:prefix_cache_queries_total"),
        "prefix_hits": first_value(data, "vllm:prefix_cache_hits_total"),
        "mtp_draft": first_value(data, "vllm:spec_decode_num_draft_tokens_total"),
        "mtp_accepted": first_value(data, "vllm:spec_decode_num_accepted_tokens_total"),
        "ttft_buckets": buckets(data, "vllm:time_to_first_token_seconds_bucket"),
        "e2e_buckets": buckets(data, "vllm:e2e_request_latency_seconds_bucket"),
        "uptime": max(0.0, now - start) if start > 0 else None,
        "model": model_name(data),
    }


def save_sample(s):
    with connect() as conn:
        conn.execute("""
        INSERT OR REPLACE INTO samples
        (ts,model_key,prompt,generation,req_stop,req_length,req_abort,req_error,req_other,
         running,waiting,kv_cache,prefix_queries,prefix_hits,mtp_draft,mtp_accepted,
         ttft_buckets,e2e_buckets,uptime,model)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            s["ts"], s["model_key"], s["prompt"], s["generation"], s["req_stop"], s["req_length"],
            s["req_abort"], s["req_error"], s["req_other"], s["running"], s["waiting"],
            s["kv_cache"], s["prefix_queries"], s["prefix_hits"], s["mtp_draft"],
            s["mtp_accepted"], json.dumps(s["ttft_buckets"]), json.dumps(s["e2e_buckets"]),
            s["uptime"], s["model"],
        ))
        conn.commit()


def prune():
    cutoff = int(time.time()) - RETENTION_DAYS * 86400
    with connect() as conn:
        conn.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
        conn.execute("DELETE FROM usage_log WHERE ts < ?", (cutoff,))
        conn.commit()


def model_headers(m):
    key = (m.get("api_key") or "").strip() or get_setting("backend_api_key", "")
    return {"Authorization": "Bearer " + key} if key else {}


def poll_model(m):
    base = m["base_url"].rstrip("/")
    r = requests.get(base + "/metrics", timeout=8, headers=model_headers(m))
    r.raise_for_status()
    snap = snapshot(parse_metrics(r.text), time.time(), m["key"])
    if snap["model"] in ("", "unknown"):
        snap["model"] = m.get("served_model") or m["key"]
    save_sample(snap)
    return snap


def sampler():
    global LAST_ERROR
    last_prune = 0
    while True:
        models = list_models(enabled_only=True)
        errors = {}
        for m in models:
            try:
                snap = poll_model(m)
                with LAST_LOCK:
                    LAST[m["key"]] = snap
                    LAST_ERRORS.pop(m["key"], None)
            except Exception as e:
                errors[m["key"]] = f"{type(e).__name__}: {e}"
                with LAST_LOCK:
                    LAST_ERRORS[m["key"]] = errors[m["key"]]
                    LAST.pop(m["key"], None)
        if models:
            LAST_ERROR = "; ".join(f"{k}: {v}" for k, v in errors.items()) or None
        else:
            LAST_ERROR = "尚未啟用任何模型"
        if time.time() - last_prune > 3600:
            try:
                prune()
            except Exception:
                pass
            last_prune = time.time()
        time.sleep(SAMPLE_SECONDS)


def delta(a, b):
    if a is None or b is None:
        return 0.0
    return b - a if b >= a else b


def delta_buckets(prev_json, cur_json):
    try:
        prev = {float(le): float(c) for le, c in json.loads(prev_json or "[]")}
    except Exception:
        prev = {}
    try:
        cur = {float(le): float(c) for le, c in json.loads(cur_json or "[]")}
    except Exception:
        cur = {}
    out = []
    for le in sorted(set(prev) | set(cur)):
        out.append((le, delta(prev.get(le, 0.0), cur.get(le, 0.0))))
    return out


def row_delta(a, b, field):
    return delta(a[field], b[field])


def _model_scope(conn, key, hours, now):
    latest = conn.execute("SELECT * FROM samples WHERE model_key=? ORDER BY ts DESC LIMIT 1", (key,)).fetchone()
    if not latest:
        return None
    start_ts = now - int(hours * 3600)
    start = conn.execute("SELECT * FROM samples WHERE model_key=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                         (key, start_ts)).fetchone()
    if not start:
        start = conn.execute("SELECT * FROM samples WHERE model_key=? ORDER BY ts ASC LIMIT 1", (key,)).fetchone()
    rows = conn.execute("SELECT * FROM samples WHERE model_key=? AND ts>=? ORDER BY ts ASC",
                        (key, start["ts"])).fetchall()
    midnight = int(datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    day_start = conn.execute("SELECT * FROM samples WHERE model_key=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                             (key, midnight)).fetchone()
    if not day_start:
        day_start = start
    five_ago = latest["ts"] - 300
    base = conn.execute("SELECT * FROM samples WHERE model_key=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                        (key, five_ago)).fetchone()
    if not base:
        base = conn.execute("SELECT * FROM samples WHERE model_key=? ORDER BY ts ASC LIMIT 1", (key,)).fetchone()
    return {"key": key, "latest": latest, "start": start, "rows": rows,
            "day_start": day_start, "base": base}


def _merge_hist(scopes, field):
    combined = {}
    for s in scopes:
        for le, count in delta_buckets(s["start"][field], s["latest"][field]):
            combined[le] = combined.get(le, 0.0) + count
    return sorted(combined.items())


def _sum_delta(scopes, field):
    return sum(row_delta(s["start"], s["latest"], field) for s in scopes)


def build_summary(hours=24, model_key=None):
    now = int(time.time())
    models = list_models()
    by_key = {m["key"]: m for m in models}
    if model_key:
        keys = [model_key]
        selected = by_key.get(model_key)
    else:
        keys = [m["key"] for m in models if m["enabled"]]
        if not keys:
            keys = [m["key"] for m in models]
        selected = None
    with connect() as conn:
        scopes = [s for s in (_model_scope(conn, k, hours, now) for k in keys) if s]
        if scopes:
            marks = ",".join("?" for _ in scopes)
            db_rows = conn.execute(
                f"SELECT COUNT(*) c FROM samples WHERE model_key IN ({marks})",
                tuple(s["key"] for s in scopes)).fetchone()["c"]
        else:
            db_rows = 0
    if not scopes:
        return {"ok": False, "error": "no samples yet", "models": list_models_public(),
                "selected_model": model_key or "all", "health": {"target_up": False}}

    rng = {f: _sum_delta(scopes, f) for f in (
        "prompt", "generation", "req_stop", "req_length", "req_abort", "req_error", "req_other",
        "prefix_queries", "prefix_hits", "mtp_draft", "mtp_accepted")}
    rng["total"] = rng["prompt"] + rng["generation"]
    rng["requests"] = rng["req_stop"] + rng["req_length"] + rng["req_abort"] + rng["req_error"] + rng["req_other"]
    rng["success"] = rng["req_stop"] + rng["req_length"]
    rng["success_rate"] = round(100 * rng["success"] / rng["requests"], 1) if rng["requests"] else None
    rng["prefix_hit_rate"] = round(100 * rng["prefix_hits"] / rng["prefix_queries"], 1) if rng["prefix_queries"] else None
    rng["mtp_rate"] = round(100 * rng["mtp_accepted"] / rng["mtp_draft"], 1) if rng["mtp_draft"] else None
    ttft_delta = _merge_hist(scopes, "ttft_buckets")
    e2e_delta = _merge_hist(scopes, "e2e_buckets")
    q50 = hist_quantile(ttft_delta, 0.50)
    q95 = hist_quantile(ttft_delta, 0.95)
    rng["ttft_p50_ms"] = round(1000 * q50, 1) if q50 is not None else None
    rng["ttft_p95_ms"] = round(1000 * q95, 1) if q95 is not None else None
    e50 = hist_quantile(e2e_delta, 0.50)
    e95 = hist_quantile(e2e_delta, 0.95)
    rng["e2e_p50_s"] = round(e50, 3) if e50 is not None else None
    rng["e2e_p95_s"] = round(e95, 3) if e95 is not None else None
    latest_ts = max(s["latest"]["ts"] for s in scopes)
    from_ts = min(s["start"]["ts"] for s in scopes)
    rng["seconds"] = latest_ts - from_ts

    proc = {f: sum((s["latest"][f] or 0) for s in scopes) for f in (
        "prompt", "generation", "req_stop", "req_length", "req_abort", "req_error", "req_other")}
    proc["total"] = proc["prompt"] + proc["generation"]
    proc["requests"] = proc["req_stop"] + proc["req_length"] + proc["req_abort"] + proc["req_error"] + proc["req_other"]
    proc["stop"] = proc["req_stop"]
    proc["length"] = proc["req_length"]
    proc["abort"] = proc["req_abort"]
    proc["error"] = proc["req_error"]
    proc["prefix_hit_rate"] = rng["prefix_hit_rate"]
    proc["mtp_rate"] = rng["mtp_rate"]
    proc["ttft_p50_ms"] = rng["ttft_p50_ms"]

    rates = {"prompt_per_s": 0.0, "generation_per_s": 0.0, "requests_per_min": 0.0,
             "window_s": 1, "mtp_rate": None}
    mtp_draft = mtp_accepted = 0.0
    for s in scopes:
        secs = max(1, s["latest"]["ts"] - s["base"]["ts"])
        rates["window_s"] = max(rates["window_s"], secs)
        rates["prompt_per_s"] += row_delta(s["base"], s["latest"], "prompt") / secs
        rates["generation_per_s"] += row_delta(s["base"], s["latest"], "generation") / secs
        rates["requests_per_min"] += (row_delta(s["base"], s["latest"], "req_stop")
                                      + row_delta(s["base"], s["latest"], "req_length")
                                      + row_delta(s["base"], s["latest"], "req_abort")
                                      + row_delta(s["base"], s["latest"], "req_error")
                                      + row_delta(s["base"], s["latest"], "req_other")) / secs * 60
        mtp_draft += row_delta(s["base"], s["latest"], "mtp_draft")
        mtp_accepted += row_delta(s["base"], s["latest"], "mtp_accepted")
    for k in ("prompt_per_s", "generation_per_s", "requests_per_min"):
        rates[k] = round(rates[k], 2)
    rates["mtp_rate"] = round(100 * mtp_accepted / mtp_draft, 1) if mtp_draft else None

    today = {
        "prompt": sum(row_delta(s["day_start"], s["latest"], "prompt") for s in scopes),
        "generation": sum(row_delta(s["day_start"], s["latest"], "generation") for s in scopes),
    }
    today["total"] = today["prompt"] + today["generation"]
    today["requests"] = sum(
        row_delta(s["day_start"], s["latest"], "req_stop")
        + row_delta(s["day_start"], s["latest"], "req_length")
        + row_delta(s["day_start"], s["latest"], "req_abort")
        + row_delta(s["day_start"], s["latest"], "req_error")
        + row_delta(s["day_start"], s["latest"], "req_other") for s in scopes)

    # series buckets: zero-fill the whole selected window so the chart axis is stable
    bucket_seconds = max(300, int(hours * 3600 / 144))
    window_start = latest_ts - int(hours * 3600)
    first_key = int(window_start // bucket_seconds * bucket_seconds)
    last_key = int(latest_ts // bucket_seconds * bucket_seconds)
    buckets_map = {
        k: {"t": k, "prompt": 0.0, "generation": 0.0, "requests": 0.0}
        for k in range(first_key, last_key + bucket_seconds, bucket_seconds)
    }
    for s in scopes:
        prev = s["start"]
        for row in s["rows"]:
            key = int(row["ts"] // bucket_seconds * bucket_seconds)
            key = max(first_key, min(last_key, key))
            slot = buckets_map.setdefault(key, {"t": key, "prompt": 0.0, "generation": 0.0, "requests": 0.0})
            slot["prompt"] += row_delta(prev, row, "prompt")
            slot["generation"] += row_delta(prev, row, "generation")
            slot["requests"] += (row_delta(prev, row, "req_stop") + row_delta(prev, row, "req_length")
                                 + row_delta(prev, row, "req_abort") + row_delta(prev, row, "req_error")
                                 + row_delta(prev, row, "req_other"))
            prev = row
    series = [buckets_map[k] for k in sorted(buckets_map)]

    health_models = []
    for s in scopes:
        age = max(0, now - s["latest"]["ts"])
        label = (by_key.get(s["key"]) or {}).get("label") or s["key"]
        health_models.append({
            "key": s["key"],
            "label": label,
            "up": age <= 35 and not LAST_ERRORS.get(s["key"]),
            "last_scrape_age_s": age,
            "last_sample_ts": s["latest"]["ts"],
            "model": s["latest"]["model"] or label,
            "error": LAST_ERRORS.get(s["key"]),
        })
    ages = [h["last_scrape_age_s"] for h in health_models]
    errs = [f"{h['key']}: {h['error']}" for h in health_models if h["error"]]
    kv_values = [s["latest"]["kv_cache"] or 0 for s in scopes]
    one = len(scopes) == 1
    if model_key and selected:
        model_label = selected["label"]
    elif one:
        model_label = health_models[0]["label"]
    else:
        model_label = "全部模型"
    return {
        "ok": True,
        "now": now,
        "hours": hours,
        "from_ts": from_ts,
        "to_ts": latest_ts,
        "range": rng,
        "today": today,
        "process": proc,
        "gauges": {
            "kv_cache": (sum(kv_values) / len(kv_values)) if len(kv_values) > 1 else kv_values[0],
            "running": sum((s["latest"]["running"] or 0) for s in scopes),
            "waiting": sum((s["latest"]["waiting"] or 0) for s in scopes),
        },
        "rates": rates,
        "series": series,
        "selected_model": model_key or "all",
        "model_label": model_label,
        "health": {
            "target_up": all(h["up"] for h in health_models),
            "last_scrape_age_s": max(ages) if ages else None,
            "last_sample_ts": latest_ts,
            "samples": sum(len(s["rows"]) for s in scopes),
            "db_rows": db_rows,
            "uptime_s": max((s["latest"]["uptime"] or 0) for s in scopes) or None,
            "model": health_models[0]["model"] if one else "全部模型",
            "models": health_models,
            "error": "; ".join(errs) or None,
        },
    }


# --------------------------------------------------------------------------
# Quota / friends
# --------------------------------------------------------------------------
def _as_int(value, default, lo, hi):
    try:
        v = int(value)
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _friend_field(friend, key, default):
    if friend is None:
        return default
    try:
        v = friend[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if v is None else v


def _add_month(dt):
    if dt.month == 12:
        return dt.replace(year=dt.year + 1, month=1)
    return dt.replace(month=dt.month + 1)


def _cycle_start(dt, day, hour):
    day = _as_int(day, 1, 1, 28)
    hour = _as_int(hour, 0, 0, 23)
    start = dt.replace(day=day, hour=hour, minute=0, second=0, microsecond=0)
    if dt < start:
        if start.month == 1:
            start = start.replace(year=start.year - 1, month=12)
        else:
            start = start.replace(month=start.month - 1)
    return start


def friend_cycle(friend=None, now=None):
    """Return (period_key, cycle_start, next_reset) for one friend.

    Each friend can have their own monthly reset day/hour, so quota periods
    are keyed by the cycle start date (YYYY-MM-DD), not by calendar month.
    Day is limited to 1..28 so short months never need special handling.
    """
    now = now or datetime.now(TZ)
    if friend is None:
        day = get_setting("default_reset_day", "1")
        hour = get_setting("default_reset_hour", "0")
    else:
        day = _friend_field(friend, "reset_day", None)
        hour = _friend_field(friend, "reset_hour", None)
        if day is None:
            day = get_setting("default_reset_day", "1")
        if hour is None:
            hour = get_setting("default_reset_hour", "0")
    start = _cycle_start(now, day, hour)
    return start.strftime("%Y-%m-%d"), start, _add_month(start)


def period_now(friend=None):
    return friend_cycle(friend)[0]


def _parse_period(period):
    try:
        return datetime.strptime(period, "%Y-%m-%d").replace(tzinfo=TZ)
    except Exception:
        return datetime.strptime(str(period) + "-01", "%Y-%m-%d").replace(tzinfo=TZ)


def period_label(period, reset_hour=None):
    start = _parse_period(period)
    if start.day == 1 and _as_int(reset_hour, 0, 0, 23) == 0:
        return f"{start.year} 年 {start.month} 月"
    end = _add_month(start) - timedelta(days=1)
    return f"{start:%Y-%m-%d} ~ {end:%Y-%m-%d}"


def period_reset_ts(period, reset_hour=0):
    start = _parse_period(period)
    return int(_add_month(start).replace(hour=_as_int(reset_hour, 0, 0, 23)).timestamp())


def get_friend_by_key(api_key):
    if not api_key:
        return None
    with connect() as conn:
        row = conn.execute("SELECT * FROM friends WHERE api_key=?", (api_key,)).fetchone()
    return dict(row) if row else None


def get_usage(conn, friend_id, period):
    conn.execute("INSERT OR IGNORE INTO usage_period(friend_id,period) VALUES(?,?)", (friend_id, period))
    return conn.execute("SELECT * FROM usage_period WHERE friend_id=? AND period=?", (friend_id, period)).fetchone()


def get_model_usage(conn, friend_id, period, model_key):
    conn.execute("INSERT OR IGNORE INTO usage_period_model(friend_id,period,model_key) VALUES(?,?,?)",
                 (friend_id, period, model_key))
    return conn.execute("SELECT * FROM usage_period_model WHERE friend_id=? AND period=? AND model_key=?",
                        (friend_id, period, model_key)).fetchone()


def get_model_quota(conn, friend_id, model_key):
    row = conn.execute("SELECT quota FROM friend_model_quota WHERE friend_id=? AND model_key=?",
                       (friend_id, model_key)).fetchone()
    return int(row["quota"] or 0) if row else 0


def friend_status(used, quota, enabled):
    if not enabled:
        return "disabled"
    if quota and used >= quota:
        return "exhausted"
    warn_pct = int(float(get_setting("warn_pct", "80") or 80))
    if quota and used >= quota * warn_pct / 100:
        return "near"
    return "ok"


def worst_status(*statuses):
    rank = {"ok": 0, "near": 1, "exhausted": 2, "disabled": 3}
    return max(statuses, key=lambda s: rank.get(s, 0)) if statuses else "ok"


def record_usage(friend, period, pt, ct, total, status, latency_ms, ttft_ms, stream, endpoint, model_key, client_ip):
    if not friend:
        return None
    fid = friend["id"]
    quota = int(friend["quota"] or 0)
    with connect() as conn:
        row = get_usage(conn, fid, period)
        mrow = get_model_usage(conn, fid, period, model_key)
        conn.execute("""UPDATE usage_period SET
            used_tokens=used_tokens+?, prompt_tokens=prompt_tokens+?,
            completion_tokens=completion_tokens+?, requests=requests+1
            WHERE friend_id=? AND period=?""", (total, pt, ct, fid, period))
        conn.execute("""UPDATE usage_period_model SET
            used_tokens=used_tokens+?, prompt_tokens=prompt_tokens+?,
            completion_tokens=completion_tokens+?, requests=requests+1
            WHERE friend_id=? AND period=? AND model_key=?""", (total, pt, ct, fid, period, model_key))
        conn.execute("""INSERT INTO usage_log
            (ts,period,friend_id,endpoint,model,prompt_tokens,completion_tokens,total_tokens,
             status,latency_ms,ttft_ms,stream,client_ip,quota_limit,quota_after)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            int(time.time()), period, fid, endpoint, model_key, pt, ct, total, status,
            latency_ms, ttft_ms, 1 if stream else 0, client_ip, quota or None,
            int(row["used_tokens"] + total),
        ))
        conn.commit()
        updated = get_usage(conn, fid, period)
        mupdated = get_model_usage(conn, fid, period, model_key)
    maybe_alert(friend, updated, period)
    maybe_alert_model(friend, mupdated, model_key, period)
    return updated


def maybe_alert(friend, usage_row, period):
    quota = int(friend["quota"] or 0)
    if quota <= 0:
        return
    used = int(usage_row["used_tokens"] or 0)
    warn_pct = int(float(get_setting("warn_pct", "80") or 80))
    near = used >= quota * warn_pct / 100
    exhausted = used >= quota
    if exhausted:
        if claim_alert(friend["id"], period, "exhausted"):
            send_alert(friend, usage_row, period, "exhausted")
    elif near:
        if claim_alert(friend["id"], period, "near"):
            send_alert(friend, usage_row, period, "near")


def maybe_alert_model(friend, usage_row, model_key, period):
    with connect() as conn:
        quota = get_model_quota(conn, friend["id"], model_key)
    if quota <= 0:
        return
    used = int(usage_row["used_tokens"] or 0)
    warn_pct = int(float(get_setting("warn_pct", "80") or 80))
    near = used >= quota * warn_pct / 100
    exhausted = used >= quota
    if exhausted:
        if claim_alert(friend["id"], period, "exhausted", model_key):
            send_alert(friend, usage_row, period, "exhausted", model_key)
    elif near:
        if claim_alert(friend["id"], period, "near", model_key):
            send_alert(friend, usage_row, period, "near", model_key)


def claim_alert(friend_id, period, kind, model_key=None):
    col = "alerted_exhausted" if kind == "exhausted" else "alerted_near"
    table = "usage_period_model" if model_key else "usage_period"
    where = "friend_id=? AND period=?"
    args = [friend_id, period]
    if model_key:
        where += " AND model_key=?"
        args.append(model_key)
    with connect() as conn:
        if kind == "exhausted":
            cur = conn.execute(f"UPDATE {table} SET alerted_near=1, {col}=1 WHERE {where} AND {col}=0", tuple(args))
        else:
            cur = conn.execute(f"UPDATE {table} SET {col}=1 WHERE {where} AND {col}=0", tuple(args))
        conn.commit()
        return cur.rowcount > 0


def send_alert(friend, usage_row, period, kind, model_key=None):
    quota = int(usage_row["quota"] if "quota" in usage_row.keys() else 0)
    if model_key:
        with connect() as conn:
            quota = get_model_quota(conn, friend["id"], model_key)
        m = find_model(model_key)
        model_label = m["label"] if m else model_key
    else:
        quota = int(friend["quota"] or 0)
        model_label = None
    used = int(usage_row["used_tokens"] or 0)
    pct = round(100 * used / quota, 1) if quota else 0
    reset_at = friend_cycle(friend)[2].strftime("%Y-%m-%d %H:%M")
    friend_tg = str(friend.get("tg_chat_id") or "").strip()
    if kind == "exhausted":
        title = "🔴 API 配額已用完" if not model_key else "🔴 模型配額已用完"
        if friend_tg:
            tail = f"會同時 Telegram 通知朋友（Chat ID {friend_tg}）。"
        else:
            tail = "朋友未設 Telegram Chat ID；請自行通知朋友。"
    else:
        title = "🟠 API 配額接近上限" if not model_key else "🟠 模型配額接近上限"
        if friend_tg:
            tail = f"會同時 Telegram 通知朋友（Chat ID {friend_tg}）。"
        else:
            tail = f"朋友未設 Telegram Chat ID；請留意，用量已達 {pct}%。"
    lines = [f"<b>{title}</b>",
             f"朋友：{html.escape(friend['name'])}"]
    if model_label:
        lines.append(f"模型：{html.escape(model_label)}")
    lines += [f"本期：{period_label(period, friend.get('reset_hour'))}",
              f"用量：{used:,} / {quota:,} tokens（{pct}%）",
              f"請求：{int(usage_row['requests'] or 0):,}",
              f"下期重置：{reset_at} HKT",
              f"時間：{datetime.now(TZ).strftime('%Y-%m-%d %H:%M')} HKT",
              tail]
    text = "\n".join(lines)
    with connect() as conn:
        conn.execute("INSERT INTO alerts(ts,friend_id,period,model,kind,message) VALUES(?,?,?,?,?,?)",
                     (int(time.time()), friend["id"], period, model_key, kind, text))
        conn.commit()
    threading.Thread(target=_telegram_send, args=(text,), daemon=True).start()
    admin_chat = str(get_setting("telegram_chat_id", "") or "").strip()
    if friend_tg and friend_tg != admin_chat:
        if kind == "exhausted":
            friend_title = "🔴 你的 API 配額已用完" if not model_key else f"🔴 你的模型配額已用完（{html.escape(model_label or model_key)}）"
            friend_tail = "新請求已被暫停。下期會自動重置；如要提前加額，請聯絡管理員。"
        else:
            friend_title = "🟠 你的 API 用量接近上限" if not model_key else f"🟠 你的模型用量接近上限（{html.escape(model_label or model_key)}）"
            friend_tail = f"本期已使用 {pct}%，用完後新請求會被暫停。"
        friend_lines = [f"<b>{friend_title}</b>",
                        f"本期：{period_label(period, friend.get('reset_hour'))}",
                        f"用量：{used:,} / {quota:,} tokens（{pct}%）",
                        f"下期重置：{reset_at} HKT",
                        friend_tail]
        friend_text = "\n".join(friend_lines)
        threading.Thread(target=_telegram_send, args=(friend_text, friend_tg), daemon=True).start()


def _telegram_send(text, chat_override=None):
    try:
        token = get_setting("telegram_bot_token", "")
        chat = (chat_override or get_setting("telegram_chat_id", "") or "").strip()
        enabled = get_setting("telegram_enabled", "0") == "1"
        if not (enabled and token and chat):
            return False
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML",
                                "disable_web_page_preview": True}, timeout=12)
        return r.status_code == 200
    except Exception:
        return False


def list_friends(model_key=None, period=None):
    models = list_models()
    now = datetime.now(TZ)
    default_day = get_setting("default_reset_day", "1")
    default_hour = get_setting("default_reset_hour", "0")
    tg_enabled = get_setting("telegram_enabled", "0") == "1"
    with connect() as conn:
        rows = conn.execute("SELECT * FROM friends ORDER BY id ASC").fetchall()
        quotas = conn.execute("SELECT * FROM friend_model_quota").fetchall()
        last_used = {r["friend_id"]: r["ts"] for r in conn.execute(
            "SELECT friend_id, MAX(ts) ts FROM usage_log GROUP BY friend_id").fetchall()}
        usage_map = {}
        per_model_map = {}
        cycle_map = {}
        for r in rows:
            friend = dict(r)
            if period:
                p = period
            else:
                p = _cycle_start(now, _friend_field(friend, "reset_day", default_day),
                                 _friend_field(friend, "reset_hour", default_hour)).strftime("%Y-%m-%d")
            friend["period"] = p
            friend["period_label"] = period_label(p, friend.get("reset_hour"))
            friend["period_reset_ts"] = period_reset_ts(p, friend.get("reset_hour", default_hour))
            cycle_map[friend["id"]] = {"period": p, "period_label": friend["period_label"],
                                       "period_reset_ts": friend["period_reset_ts"]}
            u = conn.execute("SELECT * FROM usage_period WHERE friend_id=? AND period=?",
                             (friend["id"], p)).fetchone()
            usage_map[friend["id"]] = dict(u) if u else {}
            for mr in conn.execute("SELECT * FROM usage_period_model WHERE friend_id=? AND period=?",
                                   (friend["id"], p)).fetchall():
                per_model_map[(friend["id"], mr["model_key"])] = dict(mr)
    quota_map = {(r["friend_id"], r["model_key"]): int(r["quota"] or 0) for r in quotas}
    out = []
    for r in rows:
        d = dict(r)
        fid = d["id"]
        u = usage_map.get(fid, {})
        overall_quota = int(d["quota"] or 0)
        overall_used = int(u.get("used_tokens") or 0)
        d["reset_day"] = _as_int(d.get("reset_day"), 1, 1, 28)
        d["reset_hour"] = _as_int(d.get("reset_hour"), 0, 0, 23)
        d["tg_chat_id"] = str(d.get("tg_chat_id") or "")
        d["tg_notify"] = bool(d["tg_chat_id"] and tg_enabled)
        cyc = cycle_map.get(fid, {})
        d["period"] = cyc.get("period") or period_now()
        d["period_label"] = cyc.get("period_label") or period_label(d["period"], d.get("reset_hour"))
        d["period_reset_ts"] = cyc.get("period_reset_ts") or period_reset_ts(d["period"], d.get("reset_hour"))
        d["prompt_tokens"] = int(u.get("prompt_tokens") or 0)
        d["completion_tokens"] = int(u.get("completion_tokens") or 0)
        d["requests"] = int(u.get("requests") or 0)
        d["alerted_near"] = int(u.get("alerted_near") or 0)
        d["alerted_exhausted"] = int(u.get("alerted_exhausted") or 0)
        d["last_used"] = last_used.get(fid)
        d["overall_quota"] = overall_quota
        d["overall_used"] = overall_used
        d["overall_remaining"] = max(0, overall_quota - overall_used) if overall_quota else None
        d["overall_pct"] = round(100 * overall_used / overall_quota, 1) if overall_quota else 0
        d["overall_status"] = friend_status(overall_used, overall_quota, bool(d["enabled"]))
        model_rows = []
        for m in models:
            mu = per_model_map.get((fid, m["key"]), {})
            used = int(mu.get("used_tokens") or 0)
            q = quota_map.get((fid, m["key"]), 0)
            if not m["enabled"] and used == 0 and q == 0:
                continue
            st = friend_status(used, q, bool(d["enabled"])) if q else d["overall_status"]
            model_rows.append({
                "key": m["key"], "label": m["label"], "enabled": bool(m["enabled"]),
                "used_tokens": used,
                "prompt_tokens": int(mu.get("prompt_tokens") or 0),
                "completion_tokens": int(mu.get("completion_tokens") or 0),
                "requests": int(mu.get("requests") or 0),
                "quota": q,
                "remaining": max(0, q - used) if q else None,
                "pct": round(100 * used / q, 1) if q else 0,
                "status": st,
            })
        d["models"] = model_rows
        if model_key:
            mm = next((x for x in model_rows if x["key"] == model_key), None)
            if mm:
                effective_quota = mm["quota"] or overall_quota
                d["used_tokens"] = mm["used_tokens"]
                d["quota"] = effective_quota
                d["remaining"] = max(0, effective_quota - mm["used_tokens"]) if effective_quota else None
                d["pct"] = round(100 * mm["used_tokens"] / effective_quota, 1) if effective_quota else 0
                d["status"] = worst_status(d["overall_status"], mm["status"] if mm["quota"] else "ok")
                d["model_used"] = mm["used_tokens"]
                d["model_quota"] = mm["quota"]
                d["model_status"] = mm["status"]
            else:
                d["used_tokens"] = 0
                d["quota"] = overall_quota
                d["remaining"] = max(0, overall_quota) if overall_quota else None
                d["pct"] = 0
                d["model_used"] = 0
                d["model_quota"] = 0
                d["model_status"] = "ok"
        else:
            d["used_tokens"] = overall_used
            d["quota"] = overall_quota
            d["remaining"] = d["overall_remaining"]
            d["pct"] = d["overall_pct"]
            d["status"] = d["overall_status"]
            d["model_used"] = None
            d["model_quota"] = None
            d["model_status"] = None
        d["api_key_masked"] = (d["api_key"][:10] + "…" + d["api_key"][-4:]) if len(d["api_key"]) > 16 else "••••"
        d.pop("api_key", None)
        out.append(d)
    return out


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------
def json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def bearer(header):
    if not header:
        return None
    header = header.strip()
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return header


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TokenConsole/2.0"

    def log_message(self, fmt, *args):
        p = args[0] if args else ""
        if "/api/" not in str(p) and "/healthz" not in str(p):
            print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    # ---------- response helpers ----------
    def send_json(self, obj, status=200, extra_headers=None):
        body = json_bytes(obj)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, path):
        if not os.path.exists(path):
            self.send_error(404)
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except Exception:
            n = 0
        if n <= 0 or n > 4 * 1024 * 1024:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def admin_ok(self):
        token = self.headers.get("X-Admin-Token") or ""
        real = get_setting("admin_token", "")
        return bool(real and token and hmac.compare_digest(token, real))

    def require_admin(self):
        if self.admin_ok():
            return True
        self.send_json({"ok": False, "error": "需要管理員權限"}, 401)
        return False

    def client_ip(self):
        xff = self.headers.get("X-Forwarded-For", "")
        if xff:
            return xff.split(",")[0].strip()
        return self.client_address[0]

    # ---------- routing ----------
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Admin-Token, api-key")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path in ("/", "/index.html"):
                self.send_html(os.path.join(BASE_DIR, "dashboard.html"))
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/healthz":
                models = list_models_public()
                enabled = [m for m in models if m["enabled"]]
                ups = [m for m in enabled if m["health"]["up"]]
                ages = [m["health"]["last_scrape_age_s"] for m in ups
                        if m["health"]["last_scrape_age_s"] is not None]
                self.send_json({
                    "ok": bool(enabled) and len(ups) == len(enabled),
                    "service": "token-console",
                    "models_total": len(models),
                    "models_enabled": len(enabled),
                    "models_up": len(ups),
                    "last_scrape_age_s": min(ages) if ages else None,
                    "error": LAST_ERROR,
                    "models": [{"key": m["key"], "up": m["health"]["up"],
                                "age_s": m["health"]["last_scrape_age_s"],
                                "error": m["health"]["error"]} for m in models],
                })
                return
            if path == "/api/overview":
                if not self.require_admin():
                    return
                qs = parse_qs(parsed.query)
                hours = 24
                try:
                    hours = max(1, min(24 * 30, float(qs.get("hours", ["24"])[0])))
                except Exception:
                    pass
                model_param = (qs.get("model", ["all"])[0] or "all").strip()
                selected = None if model_param in ("", "all", "*") else model_param
                data = build_summary(hours, selected)
                friends = list_friends(selected)
                data["friends"] = friends
                data["models"] = list_models_public()
                data["selected_model"] = selected or "all"
                cycles = {(f["period"], f["period_reset_ts"]) for f in friends}
                if len(cycles) == 1:
                    period, reset_ts = next(iter(cycles))
                    data["period"] = period
                    data["period_label"] = period_label(period, friends[0].get("reset_hour"))
                    data["period_reset_ts"] = reset_ts
                else:
                    period = period_now()
                    data["period"] = "multi" if friends else period
                    data["period_label"] = ("各朋友獨立週期" if friends
                                            else period_label(period, get_setting("default_reset_hour", "0")))
                    data["period_reset_ts"] = period_reset_ts(period, get_setting("default_reset_hour", "0"))
                data["settings"] = get_settings_public()
                data["server"] = get_info(selected)
                if selected:
                    scope_used = sum(int(f.get("model_used") or 0) for f in friends)
                    scope_quota = sum(int(f.get("model_quota") or 0) for f in friends)
                    data["period_scope"] = {"scope": "model", "used": scope_used,
                                            "quota": scope_quota,
                                            "has_model_quota": scope_quota > 0,
                                            "friends": len(friends)}
                else:
                    scope_used = sum(int(f.get("overall_used") or 0) for f in friends)
                    scope_quota = sum(int(f.get("overall_quota") or 0) for f in friends)
                    data["period_scope"] = {"scope": "all", "used": scope_used,
                                            "quota": scope_quota,
                                            "has_model_quota": False,
                                            "friends": len(friends)}
                with connect() as conn:
                    if selected:
                        recent = conn.execute("""
                        SELECT l.*, f.name AS friend_name FROM usage_log l
                        LEFT JOIN friends f ON f.id=l.friend_id
                        WHERE l.model=? ORDER BY l.id DESC LIMIT 30""", (selected,)).fetchall()
                    else:
                        recent = conn.execute("""
                        SELECT l.*, f.name AS friend_name FROM usage_log l
                        LEFT JOIN friends f ON f.id=l.friend_id
                        ORDER BY l.id DESC LIMIT 30""").fetchall()
                    alerts = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT 10").fetchall()
                data["recent"] = [dict(r) for r in recent]
                data["alerts"] = [dict(r) for r in alerts]
                self.send_json(data)
                return
            if path == "/api/models":
                if not self.require_admin():
                    return
                self.send_json({"ok": True, "models": list_models_public()})
                return
            if path.startswith("/api/friends/") and path.endswith("/key"):
                if not self.require_admin():
                    return
                fid = path.split("/")[3]
                with connect() as conn:
                    row = conn.execute("SELECT id,name,api_key FROM friends WHERE id=?", (fid,)).fetchone()
                if not row:
                    self.send_json({"ok": False, "error": "找不到朋友"}, 404)
                    return
                self.send_json({"ok": True, "id": row["id"], "name": row["name"], "api_key": row["api_key"]})
                return
            if path == "/api/export.csv":
                if not self.require_admin():
                    return
                qs = parse_qs(parsed.query)
                period_param = (qs.get("period", [""])[0] or "").strip()
                if period_param and not re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", period_param):
                    self.send_json({"ok": False, "error": "period 格式應為 YYYY-MM 或 YYYY-MM-DD"}, 400)
                    return
                if re.fullmatch(r"\d{4}-\d{2}", period_param):
                    period_param += "-01"
                period = period_param or None
                model_param = (qs.get("model", ["all"])[0] or "all").strip()
                selected = None if model_param in ("", "all", "*") else model_param
                friends = list_friends(selected, period)
                sio = io.StringIO()
                w = csv.writer(sio)
                w.writerow(["period", "friend", "scope", "model", "quota", "used", "prompt",
                            "completion", "requests", "pct"])
                for f in friends:
                    if not selected:
                        q = int(f.get("overall_quota") or 0)
                        u = int(f.get("overall_used") or 0)
                        w.writerow([f["period"], f["name"], "overall", "all", q, u,
                                    int(f.get("prompt_tokens") or 0),
                                    int(f.get("completion_tokens") or 0),
                                    int(f.get("requests") or 0),
                                    round(100 * u / q, 1) if q else ""])
                    for m in f.get("models") or []:
                        if selected and m["key"] != selected:
                            continue
                        q = int(m.get("quota") or 0)
                        u = int(m.get("used_tokens") or 0)
                        w.writerow([f["period"], f["name"], "model", m["key"], q, u,
                                    int(m.get("prompt_tokens") or 0),
                                    int(m.get("completion_tokens") or 0),
                                    int(m.get("requests") or 0),
                                    round(100 * u / q, 1) if q else ""])
                body = ("\ufeff" + sio.getvalue()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                suffix = period or "current"
                self.send_header("Content-Disposition", f'attachment; filename="token-usage-{suffix}-{selected or "all"}.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/v1/models":
                self.openai_models()
                return
            if path.startswith("/v1/"):
                self.proxy("GET")
                return
            self.send_error(404)
        except BrokenPipeError:
            pass
        except Exception:
            traceback.print_exc()
            try:
                self.send_json({"ok": False, "error": "internal error"}, 500)
            except Exception:
                pass

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/login":
                data = self.read_json()
                real = get_setting("admin_token", "")
                if data.get("token") and real and hmac.compare_digest(str(data["token"]), real):
                    self.send_json({"ok": True})
                else:
                    self.send_json({"ok": False, "error": "管理員密碼不正確"}, 401)
                return
            if path == "/api/settings":
                if not self.require_admin():
                    return
                data = self.read_json()
                reset_day = _as_int(data.get("default_reset_day", get_setting("default_reset_day", "1")), 1, 1, 28)
                reset_hour = _as_int(data.get("default_reset_hour", get_setting("default_reset_hour", "0")), 0, 0, 23)
                mapping = {
                    "warn_pct": str(max(1, min(100, int(float(data.get("warn_pct", 80)))))),
                    "enforce_quota": "1" if data.get("enforce_quota", True) else "0",
                    "telegram_enabled": "1" if data.get("telegram_enabled", False) else "0",
                    "owner_name": str(data.get("owner_name", "Owner"))[:64],
                    "default_reset_day": str(reset_day),
                    "default_reset_hour": str(reset_hour),
                    "monthly_reset_note": f"每月 {reset_day} 日 {reset_hour:02d}:00 (HKT) 自動重置",
                }
                for k, v in mapping.items():
                    set_setting(k, v)
                if str(data.get("telegram_chat_id", "")).strip():
                    set_setting("telegram_chat_id", str(data["telegram_chat_id"]).strip())
                if str(data.get("telegram_bot_token", "")).strip():
                    set_setting("telegram_bot_token", str(data["telegram_bot_token"]).strip())
                if str(data.get("backend_api_key", "")).strip():
                    set_setting("backend_api_key", str(data["backend_api_key"]).strip())
                if data.get("clear_backend_api_key"):
                    set_setting("backend_api_key", "")
                self.send_json({"ok": True, "settings": get_settings_public()})
                return
            if path == "/api/telegram/test":
                if not self.require_admin():
                    return
                ok = _telegram_send("✅ TOKEN CONSOLE 測試訊息\n時間：" + datetime.now(TZ).strftime("%Y-%m-%d %H:%M HKT"))
                self.send_json({"ok": bool(ok), "error": None if ok else "發送失敗，請檢查 Bot Token / Chat ID / 已啟用"})
                return
            if path == "/api/models":
                if not self.require_admin():
                    return
                data = self.read_json()
                key = str(data.get("key", "")).strip()
                if not key or len(key) > 120 or any(c.isspace() for c in key):
                    self.send_json({"ok": False, "error": "模型 ID 不能空白，且不可含空格"}, 400)
                    return
                base_url = normalize_base_url(data.get("base_url", ""))
                if not base_url.startswith(("http://", "https://")):
                    self.send_json({"ok": False, "error": "Base URL 必須是 http:// 或 https://"}, 400)
                    return
                enabled = 1 if data.get("enabled", True) else 0
                dup = ensure_unique_backend(base_url, enabled)
                if dup:
                    self.send_json({"ok": False, "error": f"此後端已由 {dup} 使用；同一後端只能啟用一次，避免重複採樣。"}, 409)
                    return
                label = str(data.get("label") or key).strip()[:80]
                served = str(data.get("served_model") or key).strip()[:120]
                note = str(data.get("note", ""))[:200]
                try:
                    context = max(0, int(float(data.get("context", 0) or 0)))
                except Exception:
                    context = 0
                api_key = str(data.get("api_key", "")).strip()
                try:
                    with connect() as conn:
                        conn.execute("""INSERT INTO models
                            (key,label,base_url,api_key,served_model,context,note,enabled,created_at)
                            VALUES(?,?,?,?,?,?,?,?,?)""",
                            (key, label, base_url, api_key, served, context, note, enabled, int(time.time())))
                        conn.commit()
                except sqlite3.IntegrityError:
                    self.send_json({"ok": False, "error": "模型 ID 已存在"}, 409)
                    return
                self.send_json({"ok": True, "models": list_models_public()})
                return
            if path.startswith("/api/models/"):
                if not self.require_admin():
                    return
                mid = path.split("/")[3]
                row = get_model(mid)
                if not row:
                    self.send_json({"ok": False, "error": "找不到模型"}, 404)
                    return
                data = self.read_json()
                if data.get("action") == "delete":
                    with connect() as conn:
                        enabled_count = conn.execute("SELECT COUNT(*) c FROM models WHERE enabled=1").fetchone()["c"]
                        if row["enabled"] and enabled_count <= 1:
                            self.send_json({"ok": False, "error": "至少要保留一個啟用中的模型"}, 409)
                            return
                        conn.execute("DELETE FROM models WHERE id=?", (mid,))
                        conn.commit()
                    self.send_json({"ok": True, "models": list_models_public()})
                    return
                base_url = normalize_base_url(data.get("base_url", row["base_url"]))
                if not base_url.startswith(("http://", "https://")):
                    self.send_json({"ok": False, "error": "Base URL 必須是 http:// 或 https://"}, 400)
                    return
                enabled = 1 if data.get("enabled", bool(row["enabled"])) else 0
                dup = ensure_unique_backend(base_url, enabled, exclude_id=mid)
                if dup:
                    self.send_json({"ok": False, "error": f"此後端已由 {dup} 使用"}, 409)
                    return
                label = str(data.get("label", row["label"])).strip()[:80] or row["label"]
                served = str(data.get("served_model", row["served_model"])).strip()[:120] or row["key"]
                note = str(data.get("note", row["note"] or ""))[:200]
                try:
                    context = max(0, int(float(data.get("context", row["context"]) or 0)))
                except Exception:
                    context = int(row["context"] or 0)
                api_key = row["api_key"]
                if str(data.get("api_key", "")).strip():
                    api_key = str(data["api_key"]).strip()
                if data.get("clear_api_key"):
                    api_key = ""
                with connect() as conn:
                    conn.execute("""UPDATE models SET label=?,base_url=?,api_key=?,served_model=?,
                                    context=?,note=?,enabled=? WHERE id=?""",
                                 (label, base_url, api_key, served, context, note, enabled, mid))
                    conn.commit()
                self.send_json({"ok": True, "models": list_models_public()})
                return
            if path == "/api/friends":
                if not self.require_admin():
                    return
                data = self.read_json()
                name = str(data.get("name", "")).strip()
                if not name:
                    self.send_json({"ok": False, "error": "請輸入朋友名稱"}, 400)
                    return
                quota = max(0, int(float(data.get("quota", 1000000) or 0)))
                note = str(data.get("note", ""))[:200]
                reset_day = _as_int(data.get("reset_day", get_setting("default_reset_day", "1")), 1, 1, 28)
                reset_hour = _as_int(data.get("reset_hour", get_setting("default_reset_hour", "0")), 0, 0, 23)
                tg_chat_id = str(data.get("tg_chat_id", "") or "").strip()[:64]
                api_key = "sk-tc-" + secrets.token_urlsafe(24)
                try:
                    with connect() as conn:
                        cur = conn.execute("""INSERT INTO friends
                            (name,api_key,quota,enabled,note,reset_day,reset_hour,tg_chat_id,created_at)
                            VALUES(?,?,?,?,?,?,?,?,?)""",
                                     (name, api_key, quota, 1, note, reset_day, reset_hour, tg_chat_id, int(time.time())))
                        conn.commit()
                        new_id = cur.lastrowid
                except sqlite3.IntegrityError:
                    self.send_json({"ok": False, "error": "名稱已存在"}, 409)
                    return
                self.send_json({"ok": True, "id": new_id, "name": name, "api_key": api_key,
                                "reset_day": reset_day, "reset_hour": reset_hour,
                                "tg_chat_id": tg_chat_id})
                return
            if path.startswith("/api/friends/"):
                if not self.require_admin():
                    return
                parts = path.strip("/").split("/")
                if len(parts) < 4:
                    self.send_json({"ok": False, "error": "bad path"}, 400)
                    return
                fid = parts[2]
                action = parts[3]
                data = self.read_json()
                with connect() as conn:
                    row = conn.execute("SELECT * FROM friends WHERE id=?", (fid,)).fetchone()
                    if not row:
                        self.send_json({"ok": False, "error": "找不到朋友"}, 404)
                        return
                    if action == "model_quota":
                        model_key = str(data.get("model", "")).strip()
                        model_row = find_model(model_key)
                        if not model_row:
                            self.send_json({"ok": False, "error": "找不到模型"}, 404)
                            return
                        quota = max(0, int(float(data.get("quota", 0) or 0)))
                        conn.execute("""INSERT INTO friend_model_quota(friend_id,model_key,quota)
                                        VALUES(?,?,?)
                                        ON CONFLICT(friend_id,model_key) DO UPDATE SET quota=excluded.quota""",
                                     (fid, model_row["key"], quota))
                    elif action == "update":
                        name = str(data.get("name", row["name"])).strip() or row["name"]
                        quota = max(0, int(float(data.get("quota", row["quota"]) or 0)))
                        note = str(data.get("note", row["note"] or ""))[:200]
                        enabled = 1 if data.get("enabled", bool(row["enabled"])) else 0
                        reset_day = _as_int(data.get("reset_day", row["reset_day"]), 1, 1, 28)
                        reset_hour = _as_int(data.get("reset_hour", row["reset_hour"]), 0, 0, 23)
                        tg_chat_id = str(data.get("tg_chat_id", row["tg_chat_id"] or "") or "").strip()[:64]
                        try:
                            conn.execute("""UPDATE friends SET name=?, quota=?, note=?, enabled=?,
                                            reset_day=?, reset_hour=?, tg_chat_id=? WHERE id=?""",
                                         (name, quota, note, enabled, reset_day, reset_hour, tg_chat_id, fid))
                        except sqlite3.IntegrityError:
                            self.send_json({"ok": False, "error": "名稱已存在"}, 409)
                            return
                    elif action == "reset":
                        p = friend_cycle(dict(row))[0]
                        conn.execute("""UPDATE usage_period SET used_tokens=0,prompt_tokens=0,completion_tokens=0,
                                        requests=0,alerted_near=0,alerted_exhausted=0
                                        WHERE friend_id=? AND period=?""", (fid, p))
                        conn.execute("""UPDATE usage_period_model SET used_tokens=0,prompt_tokens=0,
                                        completion_tokens=0,requests=0,alerted_near=0,alerted_exhausted=0
                                        WHERE friend_id=? AND period=?""", (fid, p))
                    elif action == "rotate":
                        conn.execute("UPDATE friends SET api_key=? WHERE id=?",
                                     ("sk-tc-" + secrets.token_urlsafe(24), fid))
                    elif action == "delete":
                        conn.execute("DELETE FROM friend_model_quota WHERE friend_id=?", (fid,))
                        conn.execute("DELETE FROM friends WHERE id=?", (fid,))
                    else:
                        self.send_json({"ok": False, "error": "unknown action"}, 400)
                        return
                    conn.commit()
                self.send_json({"ok": True})
                return
            if path.startswith("/v1/"):
                self.proxy("POST")
                return
            self.send_error(404)
        except BrokenPipeError:
            pass
        except Exception:
            traceback.print_exc()
            try:
                self.send_json({"ok": False, "error": "internal error"}, 500)
            except Exception:
                pass

    # ---------- proxy ----------
    def _proxy_auth(self):
        key = (bearer(self.headers.get("Authorization"))
               or self.headers.get("api-key")
               or self.headers.get("X-Admin-Token")
               or "")
        if key and hmac.compare_digest(key, get_setting("admin_token", "")):
            return {"owner": True, "friend": None, "key": key}
        friend = get_friend_by_key(key)
        if not friend:
            return None
        if not friend["enabled"]:
            return {"error": "此 API Key 已停用", "status": 403, "code": "account_disabled"}
        return {"owner": False, "friend": friend, "key": key}

    def _quota_gate(self, friend, model_key=None):
        if not friend:
            return None
        quota = int(friend["quota"] or 0)
        period, _, next_reset = friend_cycle(friend)
        reset_ts = int(next_reset.timestamp())
        with connect() as conn:
            row = get_usage(conn, friend["id"], period)
            mrow = get_model_usage(conn, friend["id"], period, model_key) if model_key else None
            mquota = get_model_quota(conn, friend["id"], model_key) if model_key else 0
            conn.commit()
        used = int(row["used_tokens"] or 0)
        mused = int(mrow["used_tokens"] or 0) if mrow else 0
        enforce = get_setting("enforce_quota", "1") == "1"

        def err(scope, u, q):
            where = "本期總配額" if scope == "overall" else f"模型 {model_key} 的配額"
            reset_at = datetime.fromtimestamp(reset_ts, TZ).strftime("%Y-%m-%d %H:%M")
            return {"error": f"{where}已用完（{u:,} / {q:,} tokens）。下期 {reset_at} HKT 自動重置，或請管理員加額。",
                    "status": 429, "code": "insufficient_quota", "scope": scope,
                    "used": u, "quota": q, "period": period, "reset_ts": reset_ts, "model": model_key}

        if enforce and quota > 0 and used >= quota:
            return err("overall", used, quota)
        if enforce and mquota > 0 and mused >= mquota:
            return err("model", mused, mquota)
        return {"used": used, "quota": quota, "model": model_key,
                "model_used": mused, "model_quota": mquota, "period": period,
                "reset_ts": reset_ts}

    def _proxy_headers(self, stream, model_row=None):
        h = {
            "Content-Type": self.headers.get("Content-Type", "application/json"),
            "Accept": self.headers.get("Accept", "application/json"),
            "Accept-Encoding": "identity",
        }
        backend_key = (model_row or {}).get("api_key") or get_setting("backend_api_key", "")
        if backend_key:
            h["Authorization"] = "Bearer " + backend_key
        return h

    def proxy(self, method):
        path = urlparse(self.path).path
        auth = self._proxy_auth()
        if auth is None:
            self._openai_error(401, "缺少或無效的 API Key。請使用管理員發給你的 sk-... Key。", "invalid_api_key")
            return
        if auth.get("error"):
            self._openai_error(auth.get("status", 403), auth["error"], auth.get("code", "forbidden"))
            return
        friend = auth.get("friend")

        body = None
        if method == "POST":
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
            except Exception:
                n = 0
            if n > 64 * 1024 * 1024:
                self._openai_error(413, "Request body too large", "request_too_large")
                return
            body = self.rfile.read(n) if n else b""
            try:
                req_json = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                req_json = {}
        else:
            req_json = {}

        requested = str(req_json.get("model") or "").strip()
        model_row = resolve_model(requested)
        if not model_row:
            available = [m["key"] for m in list_models(enabled_only=True)]
            self._openai_error(404, f"找不到模型 {requested!r}；可用：{', '.join(available)}", "model_not_found",
                               {"available_models": available})
            return
        model_key = model_row["key"]
        served_model = model_row.get("served_model") or model_key

        gate = self._quota_gate(friend, model_key)
        if gate and gate.get("error"):
            extra = {"quota_limit": gate["quota"], "quota_used": gate["used"],
                     "period": gate["period"], "model": model_key, "scope": gate["scope"]}
            if gate.get("scope") == "model":
                extra["model_quota"] = gate["quota"]
            self._openai_error(429, gate["error"], "insufficient_quota", extra)
            return

        stream = bool(req_json.get("stream")) if method == "POST" else False
        if method == "POST" and isinstance(req_json, dict):
            req_json["model"] = served_model
            if stream:
                # vLLM only reports usage in SSE when include_usage is set. Force it
                # so every proxied stream is billed to the friend who sent it.
                so = req_json.get("stream_options")
                if not isinstance(so, dict):
                    so = {}
                so["include_usage"] = True
                req_json["stream_options"] = so
            body = json.dumps(req_json, ensure_ascii=False).encode("utf-8")

        backend = normalize_base_url(model_row.get("base_url") or BACKEND)
        period = friend_cycle(friend)[0] if friend else period_now()
        t0 = time.perf_counter()
        ttft_ms = None

        try:
            resp = requests.request(method, backend + self.path,
                                    headers=self._proxy_headers(stream, model_row),
                                    data=body, stream=True, timeout=(15, 900))
        except Exception as e:
            self._openai_error(502, f"上游模型 {model_key} 無法連線：{e}", "upstream_error")
            return

        ct = resp.headers.get("Content-Type", "application/json")
        status = resp.status_code
        usage = {}
        sse_buf = b""
        try:
            if stream and status == 200:
                self.send_response(status)
                self.send_header("Content-Type", ct)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Access-Control-Allow-Origin", "*")
                if gate:
                    self.send_header("X-Quota-Limit", str(gate["quota"]))
                    self.send_header("X-Quota-Used", str(gate["used"]))
                    self.send_header("X-Quota-Reset", str(gate.get("reset_ts") or ""))
                    self.send_header("X-Model", model_key)
                    if gate.get("model_quota"):
                        self.send_header("X-Model-Quota-Limit", str(gate["model_quota"]))
                        self.send_header("X-Model-Quota-Used", str(gate["model_used"]))
                use_chunked = self.request_version == "HTTP/1.1"
                if use_chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                else:
                    self.send_header("Connection", "close")
                self.end_headers()
                for chunk in resp.iter_content(chunk_size=2048):
                    if not chunk:
                        continue
                    if ttft_ms is None and (b'"content"' in chunk or b'"reasoning"' in chunk or b'"tool_calls"' in chunk):
                        ttft_ms = int((time.perf_counter() - t0) * 1000)
                    sse_buf += chunk
                    while b"\n" in sse_buf:
                        line, sse_buf = sse_buf.split(b"\n", 1)
                        self._parse_sse_line(line, usage)
                    if use_chunked:
                        self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
                    else:
                        self.wfile.write(chunk)
                    self.wfile.flush()
                if sse_buf:
                    self._parse_sse_line(sse_buf, usage)
                if use_chunked:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
            elif status == 200:
                raw = resp.content
                if ct.startswith("application/json"):
                    try:
                        obj = json.loads(raw.decode("utf-8"))
                        usage = obj.get("usage") or {}
                    except Exception:
                        pass
                self.send_response(status)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                if gate:
                    self.send_header("X-Quota-Limit", str(gate["quota"]))
                    self.send_header("X-Quota-Used", str(gate["used"]))
                    self.send_header("X-Quota-Reset", str(gate.get("reset_ts") or ""))
                    self.send_header("X-Model", model_key)
                    if gate.get("model_quota"):
                        self.send_header("X-Model-Quota-Limit", str(gate["model_quota"]))
                        self.send_header("X-Model-Quota-Used", str(gate["model_used"]))
                self.end_headers()
                self.wfile.write(raw)
            else:
                raw = resp.content
                self.send_response(status)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(raw)
        except BrokenPipeError:
            pass
        finally:
            try:
                resp.close()
            except Exception:
                pass
            pt = int(usage.get("prompt_tokens") or 0)
            ctp = int(usage.get("completion_tokens") or 0)
            total = int(usage.get("total_tokens") or (pt + ctp))
            latency = int((time.perf_counter() - t0) * 1000)
            if status == 200 and path.startswith("/v1/chat/completions"):
                record_usage(friend, period, pt, ctp, total, status, latency, ttft_ms, stream, path, model_key, self.client_ip())
            elif friend:
                with connect() as conn:
                    get_usage(conn, friend["id"], period)
                    conn.execute("""INSERT INTO usage_log
                        (ts,period,friend_id,endpoint,model,prompt_tokens,completion_tokens,total_tokens,
                         status,latency_ms,ttft_ms,stream,client_ip,quota_limit,quota_after)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                        int(time.time()), period, friend["id"], path, model_key, pt, ctp, total, status,
                        latency, ttft_ms, 1 if stream else 0, self.client_ip(), int(friend["quota"] or 0) or None, None))
                    conn.commit()

    @staticmethod
    def _parse_sse_line(line, usage):
        line = line.strip()
        if not line.startswith(b"data: "):
            return
        payload = line[6:]
        if payload.strip() == b"[DONE]":
            return
        try:
            obj = json.loads(payload.decode("utf-8"))
        except Exception:
            return
        u = obj.get("usage")
        if u:
            usage.update(u)

    def openai_models(self):
        auth = self._proxy_auth()
        if auth is None:
            self._openai_error(401, "缺少 API Key。請使用管理員發給你的 sk-... Key。", "invalid_api_key")
            return
        if auth.get("error"):
            self._openai_error(auth.get("status", 403), auth["error"], auth.get("code", "forbidden"))
            return
        data = []
        for m in list_models(enabled_only=True):
            item = {
                "id": m["key"],
                "object": "model",
                "created": int(m["created_at"] or 0),
                "owned_by": "token-console",
            }
            if m["context"]:
                item["context_length"] = int(m["context"])
            data.append(item)
        self.send_json({"object": "list", "data": data})

    def _openai_error(self, status, message, code, extra=None):
        # The request body may not have been read yet; close instead of keeping
        # the connection alive with a desynchronised body.
        self.close_connection = True
        obj = {"error": {"message": message, "type": code, "code": code, "param": None}}
        if extra:
            obj["error"].update(extra)
        self.send_json(obj, status)


def _probe_model(m):
    base = normalize_base_url(m.get("base_url") or BACKEND)
    headers = {}
    key = m.get("api_key") or get_setting("backend_api_key", "")
    if key:
        headers["Authorization"] = "Bearer " + key
    out = {
        "key": m.get("key"),
        "label": m.get("label"),
        "base_url": base,
        "model": None,
        "max_model_len": None,
        "version": None,
    }
    try:
        resp = requests.get(base + "/v1/models", timeout=5, headers=headers).json()
        item = (resp.get("data") or [{}])[0]
        out["model"] = item.get("id")
        out["max_model_len"] = item.get("max_model_len")
    except Exception as e:
        out["models_error"] = str(e)
    try:
        v = requests.get(base + "/version", timeout=5, headers=headers).json()
        out["version"] = v.get("version")
    except Exception as e:
        out["version_error"] = str(e)
    return out


def get_info(model_key=None):
    now = time.time()
    cache_key = model_key or "__all__"
    ent = INFO_CACHE.get(cache_key)
    if ent and now - ent["ts"] < 60 and ent.get("data"):
        return ent["data"]
    out = {"static": {}, "api": {}, "ts": int(now), "model_key": model_key, "models": []}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            out["static"] = json.load(f)
    except Exception:
        pass

    models = list_models(enabled_only=True)
    if not models:
        models = list_models()
    if model_key:
        chosen = [m for m in models if m["key"] == model_key]
    else:
        chosen = models
    probes = [_probe_model(m) for m in chosen]
    out["models"] = probes
    if probes:
        out["api"] = dict(probes[0])
        out["api"].pop("key", None)
        # keep the friendly label for the dashboard
        out["api"]["label"] = probes[0].get("label")
    INFO_CACHE[cache_key] = {"ts": now, "data": out}
    return out


def main():
    init_db()
    threading.Thread(target=sampler, daemon=True).start()
    print(f"TOKEN CONSOLE on http://0.0.0.0:{PORT}", flush=True)
    print(f"DB={DB_PATH}", flush=True)
    print(f"Admin token file={ADMIN_TOKEN_PATH}", flush=True)
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    httpd.daemon_threads = True
    httpd.serve_forever()


if __name__ == "__main__":
    main()
