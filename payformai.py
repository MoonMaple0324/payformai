import os
import secrets
import sqlite3
import time
import traceback
import re
from datetime import datetime, timedelta, timezone
from functools import wraps


from flask import (
    Flask,
    Response,
    jsonify,
    make_response,
    render_template_string,
    request,
)
from werkzeug.security import check_password_hash, generate_password_hash

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_PG = bool(DATABASE_URL)

psycopg2 = None
psycopg2_extras = None
PG_IMPORT_ERROR = ""

if USE_PG:
    try:
        import psycopg2
        import psycopg2.extras as psycopg2_extras
    except Exception as e:
        PG_IMPORT_ERROR = str(e)
        USE_PG = False

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "NDHU_SECRET")

DB_PATH = os.environ.get("DB_PATH", "NDHU_MAI.db")
ADMIN_USERNAMES = {"admin", "MoonMaple"}
ADMIN_KEY = os.environ.get("ADMIN_KEY", "MAI_ADMIN")
COST_PER_CREDIT = int(os.environ.get("COST_PER_CREDIT", "10"))
MACHINE_ONLINE_TIMEOUT = int(os.environ.get("MACHINE_ONLINE_TIMEOUT", "90"))

DEFAULT_CODES = {
    "IAMNEWBIE": 30,
}

LAST_DB_ERROR = ""


class DBConnection:
    def __init__(self):
        global LAST_DB_ERROR
        if USE_PG and psycopg2 is not None:
            pg_url = DATABASE_URL
            if pg_url.startswith("postgres://"):
                pg_url = pg_url.replace("postgres://", "postgresql://", 1)
            try:
                self.conn = psycopg2.connect(
                    pg_url,
                    cursor_factory=psycopg2_extras.RealDictCursor,
                    connect_timeout=8,
                )
                self.is_pg = True
                LAST_DB_ERROR = ""
                return
            except Exception as e:
                LAST_DB_ERROR = f"PG連線失敗: {e}"
                print("[DB Error]", LAST_DB_ERROR)

        self.conn = sqlite3.connect(DB_PATH)
        self.conn.row_factory = sqlite3.Row
        self.is_pg = False

    def _sql(self, query: str) -> str:
        return query.replace("?", "%s") if self.is_pg else query

    def execute(self, query: str, params=()):
        cur = self.conn.cursor()
        cur.execute(self._sql(query), params)
        return cur

    def commit(self):
        self.conn.commit()

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


TZ_TW = timezone(timedelta(hours=8))

def normalize_card_id(raw: str) -> str:
    return re.sub(r"[\s\-]+", "", (raw or "").strip()).upper()

def normalize_gmail(raw: str) -> str:
    return (raw or "").strip().lower()

def now_str() -> str:
    return datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M:%S")

def format_tw_time(ts: float) -> str:
    if not ts or ts <= 0:
        return "未連線"
    return datetime.fromtimestamp(ts, tz=TZ_TW).strftime("%H:%M:%S")

def safe_alter(db: DBConnection, sql: str):
    try:
        db.execute(sql)
        db.commit()
    except Exception:
        try:
            db.conn.rollback()
        except Exception:
            pass


def ensure_binding_schema(db):
    # 1. 為 users 補齊 card_id、gmail、card_bound_at 欄位
    if getattr(db, "is_pg", False):
        alter_cmds = [
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS card_id TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS gmail TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS card_bound_at TEXT",
        ]
    else:
        alter_cmds = [
            "ALTER TABLE users ADD COLUMN card_id TEXT",
            "ALTER TABLE users ADD COLUMN gmail TEXT",
            "ALTER TABLE users ADD COLUMN card_bound_at TEXT",
        ]

    for sql in alter_cmds:
        try:
            db.execute(sql)
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass

    # 2. 避免同一張卡號被重複綁定（允許 NULL）
    try:
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_card_id_unique ON users(card_id) WHERE card_id IS NOT NULL"
        )
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass

    # 3. 註冊防刷紀錄表
    try:
        if getattr(db, "is_pg", False):
            db.execute("""
                CREATE TABLE IF NOT EXISTS register_logs (
                    id SERIAL PRIMARY KEY,
                    ip TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
        else:
            db.execute("""
                CREATE TABLE IF NOT EXISTS register_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ip TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


def init_db():
    db = DBConnection()
    try:
        if db.is_pg:
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    balance INTEGER NOT NULL DEFAULT 50,
                    bonus INTEGER NOT NULL DEFAULT 0,
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    expires_at DOUBLE PRECISION NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    amount INTEGER NOT NULL,
                    detail TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS coin_queue (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    credits INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    pulled_at TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS redeem_codes (
                    code TEXT PRIMARY KEY,
                    points INTEGER NOT NULL,
                    used_by INTEGER,
                    used_at TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS machine_heartbeat (
                    id INTEGER PRIMARY KEY,
                    machine_name TEXT NOT NULL,
                    game_running INTEGER NOT NULL DEFAULT 0,
                    last_seen DOUBLE PRECISION NOT NULL DEFAULT 0
                )
            """)
            db.commit()
            # 相容舊版資料表自動補欄位
            safe_alter(db, "ALTER TABLE users ADD COLUMN IF NOT EXISTS balance INTEGER NOT NULL DEFAULT 50")
            safe_alter(db, "ALTER TABLE users ADD COLUMN IF NOT EXISTS bonus INTEGER NOT NULL DEFAULT 0")
            safe_alter(db, "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin INTEGER NOT NULL DEFAULT 0")
            safe_alter(db, "ALTER TABLE users ADD COLUMN IF NOT EXISTS created_at TEXT NOT NULL DEFAULT ''")
        else:
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    balance INTEGER NOT NULL DEFAULT 50,
                    bonus INTEGER NOT NULL DEFAULT 0,
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    expires_at REAL NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    amount INTEGER NOT NULL,
                    detail TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS coin_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    credits INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    pulled_at TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS redeem_codes (
                    code TEXT PRIMARY KEY,
                    points INTEGER NOT NULL,
                    used_by INTEGER,
                    used_at TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS machine_heartbeat (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    machine_name TEXT NOT NULL,
                    game_running INTEGER NOT NULL DEFAULT 0,
                    last_seen REAL NOT NULL DEFAULT 0
                )
            """)
            db.commit()
            safe_alter(db, "ALTER TABLE users ADD COLUMN bonus INTEGER NOT NULL DEFAULT 0")
            safe_alter(db, "ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")

        db.execute(
            """
            INSERT INTO machine_heartbeat (id, machine_name, game_running, last_seen)
            VALUES (1, 'NDHU 手台 #1', 0, 0)
            ON CONFLICT (id) DO NOTHING
            """
        )

        for code, pts in DEFAULT_CODES.items():
            db.execute(
                """
                INSERT INTO redeem_codes (code, points)
                VALUES (?, ?)
                ON CONFLICT (code) DO NOTHING
                """,
                (code, pts),
            )

        cur = db.execute("SELECT COUNT(*) AS cnt FROM users")
        row = cur.fetchone()
        cnt = int(row["cnt"] if row else 0)
        if cnt == 0:
            ts = now_str()
            db.execute(
                """
                INSERT INTO users (username, password_hash, balance, bonus, is_admin, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("admin", generate_password_hash("123456"), 100, 0, 1, ts),
            )

        db.commit()
    except Exception:
        traceback.print_exc()
    finally:
        db.close()


@app.errorhandler(Exception)
def handle_unexpected_error(err):
    traceback.print_exc()
    return jsonify({"ok": False, "error": f"伺服器內部錯誤: {err}"}), 500


def get_current_user():
    token = request.cookies.get("x50_session") or request.headers.get("X-Session-Token")
    if not token:
        return None
    db = DBConnection()
    try:
        try:
            ensure_binding_schema(db)
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass

        cur = db.execute(
            """
            SELECT u.*
            FROM sessions s
            JOIN users u ON s.user_id = u.id
            WHERE s.token = ? AND s.expires_at > ?
            """,
            (token, time.time()),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        db.close()

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({"ok": False, "error": "請先登入帳號"}), 401
        request.current_user = user
        return fn(*args, **kwargs)

    return wrapper


def get_machine_status_payload():
    db = DBConnection()
    try:
        cur = db.execute("SELECT * FROM machine_heartbeat WHERE id = 1")
        row = cur.fetchone()
        cur_q = db.execute("SELECT COALESCE(SUM(credits), 0) AS q FROM coin_queue WHERE status = 'pending'")
        q_row = cur_q.fetchone()
        pending_queue = int((q_row["q"] if q_row else 0) or 0)
    finally:
        db.close()

    last_seen = float(row["last_seen"]) if row and row["last_seen"] else 0.0
    game_running = bool(row["game_running"]) if row else False
    machine_name = row["machine_name"] if row else "NDHU 手台 #1"
    online = (time.time() - last_seen) <= MACHINE_ONLINE_TIMEOUT and last_seen > 0

    return {
        "ok": True,
        "online": online,
        "game_running": game_running,
        "machine_name": machine_name,
        "pending_queue": pending_queue,
        "last_seen": last_seen,
        "last_seen_text": format_tw_time(last_seen),
    }


NDHU_PAY_HTML = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <link rel="manifest" href="/manifest.json" />
  <meta name="theme-color" content="#f8eff2" />
  <meta name="mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="default" />
  <meta name="apple-mobile-web-app-title" content="NDHU Pay" />
  <link rel="apple-touch-icon" href="https://encrypted-tbn0.gstatic.com/images?q=tbn:ANd9GcSI92KFitzYJ4antc0nnLPIJe8suN2kXx3o-ZNa_t33LA&s=10" />
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>海星呸 · MAIMAI</title>
  <style>
    :root {
      --glass-surface: rgba(255, 255, 255, 0.56);
      --glass-surface-strong: rgba(255, 255, 255, 0.72);
      --glass-tile: rgba(255, 255, 255, 0.48);
      --glass-tile-hover: rgba(255, 255, 255, 0.76);
      --glass-border: rgba(255, 255, 255, 0.8);
      --glass-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.85), inset 0 -1px 0 rgba(255, 255, 255, 0.25);
      --ink: #141824;
      --muted: #374151;
      --brand: #0284c7;
      --ok: #15803d;
      --err: #dc2626;
      --radius-lg: 24px;
      --radius-md: 16px;
      --shadow-glass: 0 10px 28px rgba(15, 23, 42, 0.12);
    }

    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      -webkit-tap-highlight-color: transparent;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Microsoft JhengHei", sans-serif;
    }

    body {
      background: #f3e8ee;
      color: var(--ink);
      min-height: 100vh;
      display: flex;
      justify-content: center;
      overflow-x: hidden;
    }

    .shell {
      width: 100%;
      max-width: 430px;
      min-height: 100vh;
      position: relative;
      padding: 16px 16px 98px;
      background: #f8eff2;
      overflow: hidden;
    }

    .moe-bg {
      position: absolute;
      inset: 0;
      background-image:
        linear-gradient(
          180deg,
          rgba(255, 255, 255, 0.12) 0%,
          rgba(255, 255, 255, 0.22) 55%,
          rgba(255, 245, 248, 0.72) 100%
        ),
        url("https://pbs.twimg.com/media/HSYZd-Xb0AAgL8q?format=webp&name=large");
      background-size: cover;
      background-position: center 18%;
      z-index: 0;
      pointer-events: none;
    }

    .content {
      position: relative;
      z-index: 1;
    }

    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 14px;
    }

    .brand-tag {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: var(--glass-surface-strong);
      backdrop-filter: blur(16px);
      -webkit-backdrop-filter: blur(16px);
      border: 1px solid var(--glass-border);
      box-shadow: var(--glass-highlight), var(--shadow-glass);
      padding: 7px 14px;
      border-radius: 999px;
      font-weight: 800;
      font-size: 13.5px;
    }

    .brand-badge {
      background: rgba(20, 24, 36, 0.88);
      color: #fff;
      font-size: 10.5px;
      padding: 2px 7px;
      border-radius: 999px;
      letter-spacing: 0.5px;
    }

    .admin-chip {
      background: rgba(2, 132, 199, 0.14);
      color: var(--brand);
      border: 1px solid rgba(2, 132, 199, 0.35);
      font-size: 10.5px;
      font-weight: 800;
      padding: 2px 7px;
      border-radius: 999px;
      margin-left: 6px;
    }

    .sync-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      background: var(--glass-surface-strong);
      backdrop-filter: blur(16px);
      -webkit-backdrop-filter: blur(16px);
      border: 1px solid var(--glass-border);
      box-shadow: var(--glass-highlight), var(--shadow-glass);
      padding: 7px 12px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      color: var(--ink);
      cursor: pointer;
    }

    .dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #9ca3af;
    }
    .dot.on { background: #22c55e; box-shadow: 0 0 8px rgba(34, 197, 94, 0.7); }
    .dot.off { background: #ef4444; box-shadow: 0 0 8px rgba(239, 68, 68, 0.6); }

    .coin-rules-box {
    margin-top: 14px;
    margin-bottom: 84px; /* 留出底部導覽列高度，避免被遮住 */
    padding: 12px;
    border-radius: 16px;
    background: rgba(255, 255, 255, 0.85);
    border: 1px solid rgba(17, 17, 17, 0.12);
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.06);
  }
  .coin-rules-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 8px;
    font-size: 13px;
    font-weight: 800;
    color: #111;
  }
  .coin-rules-zoom-btn {
    border: 1px solid rgba(17, 17, 17, 0.2);
    background: #fff;
    color: #111;
    border-radius: 999px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
    cursor: pointer;
  }
  .coin-rules-img {
    display: block;
    width: 100%;
    height: auto;
    border-radius: 12px;
    cursor: zoom-in;
  }

  .rules-modal {
    display: none;
    position: fixed;
    inset: 0;
    z-index: 9999;
    background: rgba(0, 0, 0, 0.82);
    padding: 16px;
    overflow: auto;
    align-items: center;
    justify-content: center;
  }
  .rules-modal.active {
    display: flex;
  }
  .rules-modal-inner {
    position: relative;
    max-width: 720px;
    width: 100%;
  }
  .rules-modal-img {
    display: block;
    width: 100%;
    height: auto;
    border-radius: 12px;
  }
  .rules-modal-close {
    position: fixed;
    top: 14px;
    right: 14px;
    width: 36px;
    height: 36px;
    border: none;
    border-radius: 999px;
    background: #fff;
    color: #111;
    font-size: 18px;
    font-weight: 800;
    cursor: pointer;
  }

    .glass-card {
      background: var(--glass-surface);
      backdrop-filter: blur(18px) saturate(135%);
      -webkit-backdrop-filter: blur(18px) saturate(135%);
      border: 1px solid var(--glass-border);
      box-shadow: var(--glass-highlight), var(--shadow-glass);
      border-radius: var(--radius-lg);
      padding: 18px;
      margin-bottom: 14px;
    }

    .user-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
      font-size: 13px;
      color: var(--muted);
    }

    .user-name {
      font-weight: 800;
      color: var(--ink);
      font-size: 15.5px;
    }

    .link-btn {
      background: rgba(255, 255, 255, 0.65);
      border: 1px solid rgba(255, 255, 255, 0.85);
      color: var(--brand);
      font-weight: 700;
      font-size: 12px;
      padding: 4px 10px;
      border-radius: 999px;
      cursor: pointer;
    }

    .balance-big {
      display: flex;
      align-items: baseline;
      gap: 8px;
      margin-bottom: 8px;
    }

    .balance-num {
      font-size: 38px;
      font-weight: 900;
      letter-spacing: -0.5px;
      color: var(--ink);
    }

    .balance-unit {
      font-size: 14.5px;
      font-weight: 800;
      color: var(--muted);
    }

    .sub-info {
      display: flex;
      justify-content: space-between;
      font-size: 12.5px;
      font-weight: 600;
      color: var(--muted);
      padding-top: 10px;
      border-top: 1px solid rgba(255, 255, 255, 0.65);
    }

    .section-title {
      font-size: 14px;
      font-weight: 800;
      margin-bottom: 12px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }

    .coin-grid {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 10px;
    }

    .coin-btn {
      border: 1px solid rgba(255, 255, 255, 0.85);
      background: var(--glass-tile);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.9), 0 4px 12px rgba(15, 23, 42, 0.06);
      border-radius: var(--radius-md);
      padding: 14px 8px;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 4px;
      cursor: pointer;
      transition: transform 0.12s ease, background 0.12s ease;
    }

    .coin-btn:hover:not(:disabled) {
      background: var(--glass-tile-hover);
      transform: translateY(-1px);
    }

    .coin-btn:active:not(:disabled) {
      transform: scale(0.96);
    }

    .coin-btn:disabled {
      opacity: 0.45;
      cursor: not-allowed;
    }

    .coin-btn strong {
      font-size: 16px;
      color: var(--ink);
    }

    .coin-btn span {
      font-size: 11.5px;
      font-weight: 700;
      color: var(--muted);
    }

    .field {
      margin-bottom: 11px;
    }
    .field label {
      display: block;
      font-size: 12px;
      font-weight: 700;
      color: var(--muted);
      margin-bottom: 4px;
    }
    .field input, .glass-input {
      width: 100%;
      padding: 10px 12px;
      border-radius: 12px;
      border: 1px solid rgba(255, 255, 255, 0.85);
      background: rgba(255, 255, 255, 0.72);
      font-size: 14px;
      color: var(--ink);
      outline: none;
    }
    .field input:focus, .glass-input:focus {
      background: rgba(255, 255, 255, 0.92);
      border-color: var(--brand);
    }

    .btn-primary {
      width: 100%;
      padding: 11px 16px;
      border: 1px solid rgba(255, 255, 255, 0.45);
      border-radius: 12px;
      background: rgba(20, 24, 36, 0.9);
      color: #fff;
      font-weight: 700;
      font-size: 13.5px;
      cursor: pointer;
    }

    .btn-row {
      display: flex;
      gap: 8px;
    }

    .btn-ghost {
      flex: 1;
      padding: 10px 12px;
      border-radius: 12px;
      border: 1px solid rgba(255, 255, 255, 0.85);
      background: rgba(255, 255, 255, 0.65);
      color: var(--ink);
      font-weight: 700;
      font-size: 13px;
      cursor: pointer;
    }

    .btn-danger {
      flex: 1;
      padding: 10px 12px;
      border-radius: 12px;
      border: 1px solid rgba(220, 38, 38, 0.3);
      background: rgba(254, 226, 226, 0.75);
      color: var(--err);
      font-weight: 700;
      font-size: 13px;
      cursor: pointer;
    }

    .tx-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 10px 0;
      border-bottom: 1px solid rgba(255, 255, 255, 0.6);
      font-size: 13px;
    }
    .tx-row:last-child { border-bottom: none; }

    .page { display: none; }
    .page.active { display: block; }
    .admin-only { display: none; }

    .dock-wrap {
      position: fixed;
      bottom: 14px;
      left: 50%;
      transform: translateX(-50%);
      width: calc(100% - 32px);
      max-width: 398px;
      z-index: 40;
    }

    .dock {
      background: rgba(255, 255, 255, 0.78);
      backdrop-filter: blur(18px) saturate(140%);
      -webkit-backdrop-filter: blur(18px) saturate(140%);
      border: 1px solid rgba(255, 255, 255, 0.9);
      border-radius: 999px;
      height: 56px;
      padding: 0 10px;
      display: flex;
      align-items: center;
      justify-content: space-around;
      box-shadow: var(--glass-highlight), 0 12px 28px rgba(15, 23, 42, 0.16);
    }

    .dock-btn {
      background: none;
      border: none;
      font-size: 12.5px;
      font-weight: 700;
      color: var(--muted);
      padding: 8px 13px;
      border-radius: 999px;
      cursor: pointer;
    }

    .dock-btn.active {
      background: rgba(20, 24, 36, 0.9);
      color: #fff;
    }

    .toast {
      position: fixed;
      top: 64px;
      left: 50%;
      transform: translateX(-50%);
      background: rgba(20, 24, 36, 0.92);
      color: #fff;
      padding: 10px 18px;
      border-radius: 999px;
      font-size: 12.5px;
      font-weight: 700;
      z-index: 99;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s ease;
      max-width: 90%;
      text-align: center;
    }
    .toast.show { opacity: 1; }
  </style>
</head>
<body>
  <div class="shell">
    <div class="moe-bg"></div>

    <div class="content">
      <div class="topbar">
        <div class="brand-tag">
          <span>NDHU PAY</span>
          <span class="brand-badge">MAIMAI</span>
        </div>
        <button class="sync-pill" onclick="refreshState()">
          <span class="dot" id="machineDot"></span>
          <span id="machineLabel">同步中...</span>
        </button>
      </div>

      <!-- 首頁 -->
      <div id="page-home" class="page active">
        <div class="glass-card">
          <div class="user-row">
            <div>
              <span class="user-name" id="uName">未登入</span>
              <span id="uId" style="margin-left:6px; font-size:11.5px;"></span>
              <span id="uAdminBadge" class="admin-chip" style="display:none;">管理員</span>
            </div>
            <button class="link-btn" onclick="openPage('account')" id="authActionBtn">登入 / 註冊</button>
          </div>
          <div class="balance-big">
            <span class="balance-num" id="uBalance">0</span>
            <span class="balance-unit">PTS</span>
          </div>
          <div class="sub-info">
            <span>可投：<strong id="canCredits">0</strong> 道（__COST__ PTS/道）</span>
            <span>佇列：<strong id="qCount">0</strong> 道</span>
          </div>
        </div>

        <div class="glass-card">
          <div class="section-title">
            <span>投幣系統</span>
            <span style="font-size:12px; color:var(--muted);" id="lastSeenText">回報：--:--:--</span>
          </div>
          <div class="coin-grid" id="coinGrid">
            <button class="coin-btn" onclick="sendCoin(1)">
              <strong>+1 道</strong>
              <span>-__C1__ PTS</span>
            </button>
            <button class="coin-btn" onclick="sendCoin(2)">
              <strong>+2 道</strong>
              <span>-__C2__ PTS</span>
            </button>
            <button class="coin-btn" onclick="sendKeyO()">
              <strong>1P 功能鍵</strong>
              <span>就那顆紅色三角形</span>
            </button>
          </div>
        </div>

        <!-- 放在投幣區塊下方 -->
        <div id="coinRulesBanner" class="coin-rules-box">
          <div class="coin-rules-head">
            <span>手台使用規則</span>
            <button type="button" class="coin-rules-zoom-btn" onclick="openRulesModal()">放大查看</button>
          </div>
          <img
            src="/static/NDHU_MGC.png"
            alt="東華音遊社舞萌手台使用規則"
            class="coin-rules-img"
            onclick="openRulesModal()"
          />
        </div>
        
        <!-- 點擊放大燈箱 -->
        <div id="rulesModal" class="rules-modal" onclick="closeRulesModal(event)">
          <div class="rules-modal-inner">
            <button type="button" class="rules-modal-close" onclick="closeRulesModal(event, true)">✕</button>
            <img src="/static/NDHU_MGC.png" alt="東華音遊社舞萌手台使用規則" class="rules-modal-img" />
          </div>
        </div>
      </div>

      <!-- 個人明細 -->
      <div id="page-logs" class="page">
        <div class="glass-card">
          <div class="section-title"><span>我的點數明細</span></div>
          <div id="logsBox"><div style="color:var(--muted); font-size:13px;">請先登入</div></div>
        </div>
      </div>

      <!-- 管理員專屬：操控台 + 加值區 + 全站近期明細 -->
      <div id="page-admin" class="page">
        <div class="glass-card">
          <div class="section-title">
            <span>機台操控台</span>
            <span style="font-size:11.5px; color:var(--muted);" id="admMachineInfo">檢查中</span>
          </div>
          <div class="btn-row">
            <button class="btn-ghost" onclick="adminControl('test_coin')">免扣點測試 +1 道</button>
            <button class="btn-danger" onclick="adminControl('clear_queue')">清空待投佇列</button>
          </div>
        </div>

        <div class="glass-card">
          <div class="section-title">
            <span>所有人員名冊</span>
            <span style="font-size:11.5px; color:var(--muted);" id="memberRosterSummary">共 0 人</span>
          </div>
    
          <div id="adminMemberList">
            <div style="color:var(--muted); font-size:13px;">載入中...</div>
          </div>
    
          <div class="btn-row" style="align-items:center; margin-top:12px;">
            <button type="button" class="btn-ghost" id="memberPrevBtn" onclick="changeMemberPage(-1)">上一組</button>
            <span id="memberPageInfo" style="font-size:12px; font-weight:700; color:var(--muted); text-align:center;">第 1 / 1 組</span>
            <button type="button" class="btn-ghost" id="memberNextBtn" onclick="changeMemberPage(1)">下一組</button>
          </div>
        </div>

        <div class="glass-card">
          <div class="section-title"><span>查詢社員點數與明細</span></div>
          <div class="btn-row" style="margin-bottom:10px;">
            <input type="text" id="lookupUser" class="glass-input" placeholder="輸入要查詢的帳號" style="flex:1;" />
            <button class="btn-primary" style="width:auto; white-space:nowrap;" onclick="adminLookupUser()">查詢</button>
          </div>
          <div id="lookupResult" style="font-size:13px; color:var(--muted);">輸入帳號後按查詢，即可查看點數與近期明細</div>
        </div>

        <div class="glass-card">
          <div class="section-title"><span>管理員加值區</span></div>
          <div class="field">
            <label>目標帳號</label>
            <input type="text" id="admUser" placeholder="輸入社員帳號" />
          </div>
          <div class="field">
            <label> 調整點數（正數加點、負數扣點）</label>
            <input type="number" id="admPts" value="50" />
          </div>
          <button class="btn-primary" onclick="adminGrant()">送出調整</button>
        </div>

        <div id="adminBindingControlBar" style="display:flex; flex-wrap:wrap; align-items:center; gap:8px; padding:10px 12px; margin-bottom:10px; border-radius:12px; background:rgba(255,255,255,.55); border:1px solid rgba(17,17,17,.08);">
          <strong style="font-size:13px; white-space:nowrap;">綁定管理</strong>
        
          <select id="adminClearBindingSelect" onchange="syncClearBindingInputFromSelect()" style="padding:6px 10px; border-radius:8px; border:1px solid rgba(17,17,17,.16); background:#fff; font-size:13px;">
            <option value="">— 選擇已註冊成員 —</option>
          </select>
        
          <input
            id="adminClearBindingInput"
            type="text"
            placeholder="輸入或貼上帳號 (username)"
            style="padding:6px 10px; border-radius:8px; border:1px solid rgba(17,17,17,.16); background:#fff; font-size:13px; min-width:180px;"
          />
        
          <button
            type="button"
            onclick="submitAdminClearBinding()"
            style="padding:6px 12px; border-radius:8px; border:1px solid rgba(220,38,38,.35); background:rgba(220,38,38,.1); color:var(--err, #dc2626); font-size:13px; font-weight:700; cursor:pointer;"
          >
            清空卡號與信箱
          </button>
        
          <span id="adminClearBindingMsg" style="font-size:12px; color:var(--muted);"></span>
        </div>

        <div class="glass-card">
          <div class="section-title">
            <span>近期全站點數明細</span>
            <button class="link-btn" onclick="loadAdminLogs()">重新整理</button>
          </div>
          <div id="adminLogsBox" style="max-height:560px;overflow-y:auto;padding-right:4px;-webkit-overflow-scrolling:touch; "><div style="color:var(--muted); font-size:13px;">載入中...</div></div>
        </div>
      </div>

      <!-- 帳號 -->
      <div id="page-account" class="page">
        <div class="glass-card">
          <div class="section-title"><span>社員帳號</span></div>
          <div class="field">
            <label>帳號</label>
            <input type="text" id="accUser" placeholder="輸入帳號" autocomplete="username" />
          </div>
          <div class="field">
            <label>密碼</label>
            <input type="password" id="accPass" placeholder="輸入密碼" autocomplete="current-password" />
          </div>
          <div class="field">
            <label>［註冊再填］卡號 </label>
            <input id="regCardId" class="input" placeholder="綁定卡號（可填可不填）" autocomplete="off" />
          </div>
          <div class="field">
            <label>［註冊再填］學校電子信箱 </label>
            <input id="regGmail" class="input" type="email" placeholder="綁定學校信箱（必填，例：191981067@gms.ndhu.edu.tw）" autocomplete="email" />
          </div>
          <div class="btn-row" style="margin-bottom:8px;">
            <button class="btn-primary" onclick="authRequest('/api/login')">登入</button>
            <button class="btn-ghost" onclick="authRequest('/api/register')">註冊</button>
          </div>
          <button class="btn-ghost" style="width:100%;" onclick="logoutRequest()">登出</button>
        </div>
      </div>
    </div>
  </div>

  <div class="dock-wrap">
    <div class="dock">
      <button class="dock-btn active" id="nav-home" onclick="openPage('home')">投幣</button>
      <button class="dock-btn" id="nav-logs" onclick="openPage('logs')">明細</button>
      <button class="dock-btn admin-only" id="nav-admin" onclick="openPage('admin')">管理</button>
      <button class="dock-btn" id="nav-account" onclick="openPage('account')">帳號</button>
    </div>
  </div>

  <div id="forceBindModal" style="display:none; position:fixed; inset:0; z-index:9999; background:rgba(0,0,0,.55); backdrop-filter:blur(8px); align-items:center; justify-content:center; padding:16px;">
    <div class="card" style="width:100%; max-width:420px; margin:0;">
      <h3 style="margin:0 0 6px 0;">請先完成卡號與學校信箱綁定</h3>
      <p style="margin:0 0 12px 0; font-size:13px; color:var(--muted);">
        煩請您綁定卡號［非必填］及學校電子信箱［必填］，以解鎖更多功能！
      </p>
      <div style="display:flex; flex-direction:column; gap:10px;">
        <input id="bindCardId" class="input" placeholder="輸入二十碼卡號（非必填）" autocomplete="off" />
        <input id="bindGmail" class="input" type="email" placeholder="輸入 @gms.ndhu.edu.tw 信箱（必填）" autocomplete="email" />
        <button type="button" class="btn" onclick="submitForceBind()">確認綁定並繼續</button>
      </div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    let deferredInstallPrompt = null;
    let isCurrentAdmin = false;

    window.addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      deferredInstallPrompt = e;
      const banner = document.getElementById("installBanner");
      if (banner) banner.classList.add("show");
    });

    async function triggerInstall() {
      if (!deferredInstallPrompt) return;
      deferredInstallPrompt.prompt();
      await deferredInstallPrompt.userChoice;
      deferredInstallPrompt = null;
      const banner = document.getElementById("installBanner");
      if (banner) banner.classList.remove("show");
    }

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }

    const COST = __COST__;

    function toast(msg) {
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.classList.add("show");
      setTimeout(() => el.classList.remove("show"), 2600);
    }

    async function safeJsonFetch(url, options = {}) {
      const res = await fetch(url, { cache: "no-store", ...options });
      const text = await res.text();
      let data = {};
      try {
        data = JSON.parse(text);
      } catch (e) {
        throw new Error(`HTTP ${res.status} 非JSON回應`);
      }
      if (!res.ok && !data.error) {
        data.error = `HTTP ${res.status}`;
      }
      return { res, data };
    }

    function applyAdminUI(isAdmin) {
      isCurrentAdmin = Boolean(isAdmin);
      document.getElementById("nav-admin").style.display = isCurrentAdmin ? "inline-block" : "none";
      document.getElementById("uAdminBadge").style.display = isCurrentAdmin ? "inline-block" : "none";
      if (!isCurrentAdmin && document.getElementById("page-admin").classList.contains("active")) {
        openPage("home");
      }
    }

    function openPage(name) {
      if (name === "admin" && !isCurrentAdmin) {
        toast("僅限管理員進入");
        return;
      }
      document.querySelectorAll(".page").forEach(p => p.classList.remove("active"));
      document.querySelectorAll(".dock-btn").forEach(b => b.classList.remove("active"));
      document.getElementById("page-" + name).classList.add("active");
      const nav = document.getElementById("nav-" + name);
      if (nav) nav.classList.add("active");
      if (name === "logs") loadLogs();
      if (name === "admin") loadAdminLogs();
    }

    async function refreshState() {
      try {
        const { res, data: s } = await safeJsonFetch("/api/machine/status");
        if (!res.ok) throw new Error(s.error || "狀態錯誤");
        const online = Boolean(s.online);
        document.getElementById("machineDot").className = "dot " + (online ? "on" : "off");
        document.getElementById("machineLabel").textContent = online
          ? (s.game_running ? "遊戲在線" : "電腦開機")
          : "機台離線";
        document.getElementById("lastSeenText").textContent = "回報：" + (s.last_seen_text || "--:--:--");
        document.getElementById("qCount").textContent = s.pending_queue ?? 0;
        document.getElementById("admMachineInfo").textContent =
          `${s.machine_name || "手台"} · 佇列 ${s.pending_queue ?? 0} 道`;
        document.querySelectorAll("#coinGrid .coin-btn").forEach(btn => {
          btn.disabled = !online;
        });
      } catch (e) {
        document.getElementById("machineDot").className = "dot off";
        document.getElementById("machineLabel").textContent = "機台離線";
      }

      try {
        const { data: m } = await safeJsonFetch("/api/me");
        if (m.ok && m.user) {
          const bal = Number(m.user.balance || 0);
          document.getElementById("uName").textContent = m.user.username;
          document.getElementById("uId").textContent = "#" + m.user.id;
          document.getElementById("authActionBtn").textContent = "切換帳號";
          document.getElementById("uBalance").textContent = bal;
          document.getElementById("canCredits").textContent = Math.floor(bal / COST);
          applyAdminUI(m.user.is_admin);
          if (typeof updateForceBindingGate === "function") {
            updateForceBindingGate(m.user);
          }
        } else {
          document.getElementById("uName").textContent = "未登入";
          document.getElementById("uId").textContent = "";
          document.getElementById("authActionBtn").textContent = "登入 / 註冊";
          document.getElementById("uBalance").textContent = "0";
          document.getElementById("canCredits").textContent = "0";
          applyAdminUI(false);
          if (typeof updateForceBindingGate === "function") {
            updateForceBindingGate(null);
          }
        }
      } catch (e) {
        applyAdminUI(false);
        if (typeof updateForceBindingGate === "function") {
          updateForceBindingGate(null);
        }
      }
    }

    async function sendCoin(credits) {
      try {
        const { res, data } = await safeJsonFetch("/api/insert_coin", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ credits })
        });
        if (res.ok && data.ok) {
          toast(`已投 ${credits} 道（-${data.cost} PTS）`);
          refreshState();
        } else {
          toast(data.error || "投幣失敗");
        }
      } catch (e) {
        toast(e.message || "連線錯誤");
      }
    }

    async function sendKeyO() {
      try {
        const res = await fetch("/api/queue/key-o", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "key_o", key: "o" }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          showToast(data.error || "送出 O 鍵任務失敗");
          return;
        }
        showToast(data.message || "已將 O 鍵指令加入佇列");
      } catch (err) {
        showToast("連線失敗，無法送出 O 鍵指令");
      }
    }

    function openRulesModal() {
    const m = document.getElementById("rulesModal");
    if (m) m.classList.add("active");
  }
  function closeRulesModal(e, force = false) {
    const m = document.getElementById("rulesModal");
    if (!m) return;
    if (force || e.target === m) {
      m.classList.remove("active");
    }
  }

      async function authRequest(url) {
  const userEl = document.getElementById("accUser");
  const passEl = document.getElementById("accPass");
  const cardEl = document.getElementById("regCardId");
  const gmailEl = document.getElementById("regGmail");

  const username = (userEl ? userEl.value : "").trim();
  const password = passEl ? passEl.value : "";
  const isRegister = String(url || "").includes("register");

  if (!username || !password) {
    toast("請輸入帳號與密碼");
    return;
  }

  const payload = { username, password };

  if (isRegister) {
    const card_id = (cardEl ? cardEl.value : "").trim();
    const gmail = (gmailEl ? gmailEl.value : "").trim().toLowerCase();

    if (card_id && !/^\d{20}$/.test(card_id)) {
      toast("卡號若填寫，必須為剛好 20 碼數字");
      if (cardEl) cardEl.focus();
      return;
    }

    if (!/^[0-9]{9}@gms\.ndhu\.edu\.tw$/i.test(gmail)) {
      toast("請填寫純數字 9 碼的 @gms.ndhu.edu.tw 信箱");
      if (gmailEl) gmailEl.focus();
      return;
    }

    payload.card_id = card_id || null;
    payload.gmail = gmail;
  }

  try {
    const { res, data } = await safeJsonFetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok || !data.ok) {
      toast(data.error || "操作失敗");
      return;
    }

    toast(data.message || "成功");
    if (passEl) passEl.value = "";
    if (isRegister) {
      if (cardEl) cardEl.value = "";
      if (gmailEl) gmailEl.value = "";
    }

    await refreshState();
    openPage("home");
  } catch (e) {
    toast(e.message || "發生錯誤");
  }
}

    async function logoutRequest() {
      await fetch("/api/logout", { method: "POST" });
      toast("已登出");
      applyAdminUI(false);
      openPage("home");
      refreshState();
    }

    async function redeemCode(inputId) {
      const code = document.getElementById(inputId).value.trim().toUpperCase();
      try {
        const { res, data } = await safeJsonFetch("/api/redeem", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code })
        });
        if (res.ok && data.ok) {
          toast(`兌換成功 +${data.points} PTS`);
          document.getElementById(inputId).value = "";
          refreshState();
        } else {
          toast(data.error || "兌換失敗");
        }
      } catch (e) {
        toast(e.message || "兌換失敗");
      }
    }

    async function adminGrant() {
      const username = document.getElementById("admUser").value.trim();
      const points = parseInt(document.getElementById("admPts").value, 10);
      try {
        const { res, data } = await safeJsonFetch("/api/admin/grant", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username, points })
        });
        if (res.ok && data.ok) {
          toast("已更新點數");
          refreshState();
          loadAdminLogs();
        } else {
          toast(data.error || "調整失敗");
        }
      } catch (e) {
        toast(e.message || "送出失敗");
      }
    }

    async function adminControl(action) {
      try {
        const { res, data } = await safeJsonFetch("/api/admin/control", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action })
        });
        if (res.ok && data.ok) {
          toast(data.message || "已執行");
          refreshState();
          loadAdminLogs();
        } else {
          toast(data.error || "操作失敗");
        }
      } catch (e) {
        toast(e.message || "操作失敗");
      }
    }

    async function loadLogs() {
      const box = document.getElementById("logsBox");
      try {
        const { res, data } = await safeJsonFetch("/api/logs");
        if (!res.ok || !data.ok) {
          box.innerHTML = `<div style="color:var(--muted); font-size:13px;">${data.error || "請先登入"}</div>`;
          return;
        }
        if (!data.logs.length) {
          box.innerHTML = `<div style="color:var(--muted); font-size:13px;">尚無紀錄</div>`;
          return;
        }
        box.innerHTML = data.logs.map(r => `
          <div class="tx-row">
            <div>
              <div style="font-weight:700;">${r.action} · ${r.detail}</div>
              <div style="font-size:11px; color:var(--muted);">${r.created_at}</div>
            </div>
            <div style="font-weight:800; color:${r.amount >= 0 ? "var(--ok)" : "var(--err)"};">
              ${r.amount >= 0 ? "+" : ""}${r.amount}
            </div>
          </div>
        `).join("");
      } catch (e) {
        box.innerHTML = `<div style="color:var(--muted); font-size:13px;">${e.message}</div>`;
      }
    }
    
    let adminMembers = [];
let adminMemberPage = 1;
const MEMBER_PAGE_SIZE = 10;

function escHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function selectMemberToTopup(username, cardId = "") {
  const targetVal = username || cardId || "";
  if (!targetVal) return;

  const candidateIds = ["topupTarget", "adminTopupTarget", "topupUsername", "topupUser", "adminGrantUser"];
  let targetInput = null;
  for (const id of candidateIds) {
    const el = document.getElementById(id);
    if (el) {
      targetInput = el;
      break;
    }
  }

  if (targetInput) {
    targetInput.value = targetVal;
    targetInput.dispatchEvent(new Event("input", { bubbles: true }));
    targetInput.dispatchEvent(new Event("change", { bubbles: true }));

    const section = targetInput.closest("form, section, .card, .panel, [data-topup-section]") || targetInput;
    section.scrollIntoView({ behavior: "smooth", block: "nearest" });
    targetInput.focus();
  }

  if (typeof selectMemberToLookup === "function") {
    selectMemberToLookup(username);
  }
}

function selectMemberToLookup(username) {
  const lookupInput = document.getElementById("adminLookupUser") || document.getElementById("targetUser");
  if (lookupInput) {
    lookupInput.value = username;
    lookupInput.focus();
    if (typeof toast === "function") {
      toast(`已帶入帳號：${username}`);
    }
  }
}

function changeMemberPage(delta) {
  const totalPages = Math.max(1, Math.ceil(adminMembers.length / MEMBER_PAGE_SIZE));
  adminMemberPage = Math.min(totalPages, Math.max(1, adminMemberPage + delta));
  renderAdminMembers();
}

async function loadAdminMembers() {
  const memberBox = document.getElementById("adminMemberList");
  if (!memberBox) return;

  if (!isCurrentAdmin) {
    memberBox.innerHTML = `<div style="color:var(--muted); font-size:13px;">僅管理員可查看人員名冊</div>`;
    return;
  }

  memberBox.innerHTML = `<div style="color:var(--muted); font-size:13px;">正在讀取人員名冊...</div>`;
  try {
    const { res, data } = await safeJsonFetch("/api/admin/members");
    if (!res.ok || !data.ok) {
      memberBox.innerHTML = `<div style="color:var(--err); font-size:13px;">${escHtml(data.error || "讀取人員名冊失敗")}</div>`;
      return;
    }
    adminMembers = Array.isArray(data.members) ? data.members : [];
    adminMemberPage = 1;
    if (typeof populateClearBindingSelect === "function") {
      populateClearBindingSelect();
    }
    renderAdminMembers();
  } catch (e) {
    memberBox.innerHTML = `<div style="color:var(--err); font-size:13px;">${escHtml(e.message || "讀取人員名冊發生錯誤")}</div>`;
  }
}

function renderAdminMembers() {
  const memberBox = document.getElementById("adminMemberList");
  const summaryEl = document.getElementById("memberRosterSummary");
  const pageInfoEl = document.getElementById("memberPageInfo");
  const prevBtn = document.getElementById("memberPrevBtn");
  const nextBtn = document.getElementById("memberNextBtn");
  if (!memberBox) return;

  const total = adminMembers.length;
  const totalPages = Math.max(1, Math.ceil(total / MEMBER_PAGE_SIZE));
  if (adminMemberPage > totalPages) adminMemberPage = totalPages;

  const startIdx = (adminMemberPage - 1) * MEMBER_PAGE_SIZE;
  const slice = adminMembers.slice(startIdx, startIdx + MEMBER_PAGE_SIZE);

  if (summaryEl) {
    const rangeText = total === 0 ? "0" : `${startIdx + 1}-${startIdx + slice.length}`;
    summaryEl.textContent = `共 ${total} 人・第 ${rangeText} 位`;
  }
  if (pageInfoEl) pageInfoEl.textContent = `第 ${adminMemberPage} / ${totalPages} 組`;
  if (prevBtn) prevBtn.disabled = adminMemberPage <= 1;
  if (nextBtn) nextBtn.disabled = adminMemberPage >= totalPages;

  memberBox.style.display = "grid";
  memberBox.style.gridTemplateColumns = window.innerWidth <= 900 ? "repeat(2, minmax(0, 1fr))" : "repeat(5, minmax(0, 1fr))";
  memberBox.style.gap = "10px";

  if (!slice.length) {
    memberBox.innerHTML = `<div style="grid-column:1 / -1; color:var(--muted); font-size:13px;">目前尚無已註冊成員</div>`;
    return;
  }

  memberBox.innerHTML = slice.map((m, idx) => {
    const rank = startIdx + idx + 1;
    const roleBadge = m.is_admin
      ? `<span style="font-size:10px; font-weight:700; padding:1px 6px; border-radius:999px; background:#111; color:#fff;">管理員</span>`
      : `<span style="font-size:10px; font-weight:700; padding:1px 6px; border-radius:999px; background:rgba(17,17,17,.08); color:#111;">一般</span>`;

    const bindStatusBadge = (m.card_id && m.gmail)
      ? `<span style="font-size:10px; font-weight:700; padding:1px 6px; border-radius:999px; background:rgba(22,163,74,.14); color:var(--ok);">已綁定</span>`
      : `<span style="font-size:10px; font-weight:700; padding:1px 6px; border-radius:999px; background:rgba(220,38,38,.12); color:var(--err);">未綁定</span>`;

    const cardText = m.card_id ? escHtml(m.card_id) : `<span style="color:var(--err);">未綁定</span>`;
    const gmailText = m.gmail ? escHtml(m.gmail) : `<span style="color:var(--err);">未綁定</span>`;

    return `
      <div
        onclick="selectMemberToTopup('${escHtml(m.username)}', '${escHtml(m.card_id || "")}')"
        title="點擊帶入加值區：${escHtml(m.username)}"
        style="padding:10px; border-radius:12px; background:rgba(255,255,255,.72); border:1px solid rgba(17,17,17,.1); cursor:pointer; min-width:0; display:flex; flex-direction:column; gap:6px;"
      >
        <div style="display:flex; justify-content:space-between; align-items:center; gap:4px;">
          <span style="font-size:11px; font-weight:800; padding:1px 6px; border-radius:999px; background:#111; color:#fff;">#${rank}</span>
          <strong style="font-size:13px; font-weight:800; white-space:nowrap;">${escHtml(m.balance)} PTS</strong>
        </div>

        <div style="font-size:14px; font-weight:800; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
          ${escHtml(m.username)}
        </div>

        <div style="display:flex; gap:4px; flex-wrap:wrap;">
          ${roleBadge}
          ${bindStatusBadge}
        </div>

        <div style="font-size:11px; color:var(--muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
          卡號：${cardText}
        </div>
        <div style="font-size:11px; color:var(--muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
          信箱：${gmailText}
        </div>
      </div>
    `;
  }).join("");
}

async function loadAdminLogs() {
  if (!isCurrentAdmin) return;

  if (typeof loadAdminMembers === "function") {
    loadAdminMembers();
  }

  const logsBox = document.getElementById("adminLogsBox");
  if (!logsBox) return;

  logsBox.innerHTML = `<div style="color:var(--muted); font-size:13px;">正在讀取點數明細...</div>`;
  try {
    const { res, data } = await safeJsonFetch("/api/admin/logs");
    if (!res.ok || !data.ok) {
      logsBox.innerHTML = `<div style="color:var(--err); font-size:13px;">${escHtml(data.error || "讀取失敗")}</div>`;
      return;
    }
    const logs = Array.isArray(data.logs) ? data.logs : [];
    if (!logs.length) {
      logsBox.innerHTML = `<div style="color:var(--muted); font-size:13px;">近期無點數異動</div>`;
      return;
    }

    const groups = [];
    const groupMap = new Map();

    for (const r of logs) {
      const rawTime = String(r.created_at || "").trim();
      const dateMatch = rawTime.match(/\d{4}[-/]\d{2}[-/]\d{2}/);
      const dateKey = dateMatch ? dateMatch[0].replace(/\//g, "-") : (rawTime.slice(0, 10) || "未知日期");

      if (!groupMap.has(dateKey)) {
        const g = { date: dateKey, items: [] };
        groupMap.set(dateKey, g);
        groups.push(g);
      }
      groupMap.get(dateKey).items.push(r);
    }

    logsBox.innerHTML = groups.map(g => {
      const rowsHtml = g.items.map(r => {
        const amt = Number(r.amount || 0);
        return `
          <div class="tx-row">
            <div>
              <div style="font-weight:700;">[${escHtml(r.username || ("#" + r.user_id))}] ${escHtml(r.action)} · ${escHtml(r.detail)}</div>
              <div style="font-size:11px; color:var(--muted);">${escHtml(r.created_at)}</div>
            </div>
            <div style="font-weight:800; color:${amt >= 0 ? "var(--ok)" : "var(--err)"};">
              ${amt >= 0 ? "+" : ""}${amt}
            </div>
          </div>
        `;
      }).join("");

      return `
        <div style="margin-bottom:10px;">
          <div style="position:sticky; top:0; z-index:2; display:flex; justify-content:space-between; align-items:center; padding:6px 12px; margin-bottom:6px; border-radius:999px; background:#111; color:#fff; font-size:12px; font-weight:700;">
            <span>${escHtml(g.date)}</span>
            <span>${g.items.length} 筆</span>
          </div>
          ${rowsHtml}
        </div>
      `;
    }).join("");
  } catch (e) {
    logsBox.innerHTML = `<div style="color:var(--err); font-size:13px;">${escHtml(e.message || "讀取失敗")}</div>`;
  }
}
    
function selectMemberToLookup(username) {
  const input = document.getElementById("adminLookupUser") || document.getElementById("targetUser");
  if (input) {
    input.value = username;
    input.focus();
    toast(`已帶入帳號：${username}`);
  }
}

    async function adminLookupUser() {
       const box = document.getElementById("lookupResult");
       const username = document.getElementById("lookupUser").value.trim();
       if (!username) {
         toast("請輸入帳號");
         return;
       }
   box.innerHTML = `<div style="color:var(--muted); font-size:13px;">查詢中...</div>`;
   try {
     const { res, data } = await safeJsonFetch("/api/admin/user_lookup?username=" + encodeURIComponent(username));
     if (!res.ok || !data.ok) {
       box.innerHTML = `<div style="color:var(--err); font-size:13px;">${data.error || "查詢失敗"}</div>`;
       return;
     }
     const u = data.user;
     const logsHtml = data.logs.length
       ? data.logs.map(r => `
           <div class="tx-row">
             <div>
               <div style="font-weight:700;">${r.action} · ${r.detail}</div>
               <div style="font-size:11px; color:var(--muted);">${r.created_at}</div>
             </div>
             <div style="font-weight:800; color:${r.amount >= 0 ? "var(--ok)" : "var(--err)"};">
               ${r.amount >= 0 ? "+" : ""}${r.amount}
             </div>
           </div>
         `).join("")
       : `<div style="color:var(--muted); font-size:12.5px; padding-top:6px;">該帳號尚無點數異動紀錄</div>`;

     box.innerHTML = `
       <div style="padding:10px 12px; border-radius:12px; background:rgba(255,255,255,0.62); margin-bottom:10px; display:flex; justify-content:space-between; align-items:center;">
         <div>
           <div style="font-weight:800; color:var(--ink); font-size:14px;">${u.username} <span style="font-size:11.5px; color:var(--muted);">#${u.id}</span></div>
           <div style="font-size:11px; color:var(--muted);">${u.is_admin ? "管理員" : "一般社員"} · 註冊：${u.created_at || "無紀錄"}</div>
         </div>
         <div style="text-align:right;">
           <div style="font-size:20px; font-weight:900; color:var(--ink);">${u.balance} <span style="font-size:12px;">PTS</span></div>
           <div style="font-size:11px; color:var(--muted);">可投 ${Math.floor(u.balance / COST)} 道</div>
         </div>
       </div>
       ${logsHtml}
     `;
   } catch (e) {
     box.innerHTML = `<div style="color:var(--err); font-size:13px;">${e.message}</div>`;
   }
 }

 function populateClearBindingSelect() {
      const selectEl = document.getElementById("adminClearBindingSelect");
      if (!selectEl || !Array.isArray(adminMembers)) return;
    
      const currentVal = selectEl.value;
      selectEl.innerHTML = `<option value="">— 選擇已註冊成員 —</option>` + adminMembers.map((m) => {
        const boundTag = (m.card_id || m.gmail) ? "已綁定" : "未綁定";
        return `<option value="${escHtml(m.username)}">${escHtml(m.username)}（${boundTag}）</option>`;
      }).join("");
    
      if (currentVal) {
        selectEl.value = currentVal;
      }
    }
    
    function syncClearBindingInputFromSelect() {
      const selectEl = document.getElementById("adminClearBindingSelect");
      const inputEl = document.getElementById("adminClearBindingInput");
      if (selectEl && inputEl && selectEl.value) {
        inputEl.value = selectEl.value;
      }
    }
    
    function setClearBindingTarget(username) {
      const inputEl = document.getElementById("adminClearBindingInput");
      const selectEl = document.getElementById("adminClearBindingSelect");
      if (inputEl) inputEl.value = username || "";
      if (selectEl && username) {
        const exists = Array.from(selectEl.options).some((opt) => opt.value === username);
        selectEl.value = exists ? username : "";
      }
    }
    
    async function submitAdminClearBinding() {
      const inputEl = document.getElementById("adminClearBindingInput");
      const msgEl = document.getElementById("adminClearBindingMsg");
      const username = String((inputEl && inputEl.value) || "").trim();
    
      if (!username) {
        if (msgEl) msgEl.textContent = "請先選擇或輸入要清空的帳號";
        return;
      }
    
      const ok = confirm(`確定要清空「${username}」的卡號與 @gms.ndhu.edu.tw 信箱嗎？`);
      if (!ok) return;
    
      try {
        const { res, data } = await safeJsonFetch("/api/admin/users/clear-binding", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username }),
        });
    
        if (!res.ok || !data.ok) {
          if (msgEl) msgEl.textContent = data.error || "清空失敗";
          alert(data.error || "清空失敗");
          return;
        }
    
        if (msgEl) msgEl.textContent = data.message || `已清空 ${username}`;
        if (inputEl) inputEl.value = "";
        const selectEl = document.getElementById("adminClearBindingSelect");
        if (selectEl) selectEl.value = "";
    
        if (typeof loadAdminMembers === "function") await loadAdminMembers();
        if (typeof refreshState === "function") await refreshState();
      } catch (err) {
        if (msgEl) msgEl.textContent = err.message || "發生錯誤";
        alert(err.message || "發生錯誤");
      }
    }

 async function adminClearUserBinding(username) {
  if (!username) return;
  const ok = confirm(`確定要清空「${username}」的卡號與 @gms.ndhu.edu.tw 信箱嗎？清空後該使用者將需重新綁定。`);
  if (!ok) return;

  try {
    const { res, data } = await safeJsonFetch("/api/admin/users/clear-binding", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username }),
    });

    if (!res.ok || !data.ok) {
      alert(data.error || "清空綁定失敗");
      return;
    }

    alert(data.message || `已清空 ${username} 的綁定資料`);
    if (typeof loadAdminMembers === "function") {
      await loadAdminMembers();
    }
    if (typeof refreshState === "function") {
      await refreshState();
    }
  } catch (err) {
    alert(err.message || "發生錯誤");
  }
}

 let isSubmittingBind = false;

const CARD_20_RE = /^\d{20}$/;
const NDHU_GMS_RE = /^[0-9]{9}@gms\.ndhu\.edu\.tw$/i;

function hasValidBinding(userObj) {
  if (!userObj) return true;
  const card = String(userObj.card_id || "").trim();
  const gmail = String(userObj.gmail || "").trim().toLowerCase();

  const cardOk = card === "" || CARD_20_RE.test(card);
  const gmailOk = NDHU_GMS_RE.test(gmail);
  return cardOk && gmailOk;
}

function updateForceBindingGate(userObj) {
  const modal = document.getElementById("forceBindModal");
  if (!userObj) {
    mustBindAccount = false;
    if (modal) modal.style.display = "none";
    return;
  }

  mustBindAccount = !hasValidBinding(userObj);
  if (modal) {
    modal.style.display = mustBindAccount ? "flex" : "none";
  }
}

async function submitForceBind(event) {
  if (event && typeof event.preventDefault === "function") {
    event.preventDefault();
  }
  if (isSubmittingBind) return;

  const cardEl = document.getElementById("bindCardId");
  const gmailEl = document.getElementById("bindGmail");
  const card_id = (cardEl ? cardEl.value : "").trim();
  const gmail = (gmailEl ? gmailEl.value : "").trim();

  if (card_id && !/^\d{20}$/.test(card_id)) {
      toast("卡號若填寫，必須為剛好 20 碼數字");
      if (cardEl) cardEl.focus();
      return;
    }

  if (!/^[0-9]{9}@gms\.ndhu\.edu\.tw$/i.test(gmail)) {
      toast("請填寫純數字 9 碼的 @gms.ndhu.edu.tw 信箱");
      if (gmailEl) gmailEl.focus();
      return;
    }

  isSubmittingBind = true;
  try {
    const { res, data } = await safeJsonFetch("/api/account/bind", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ card_id, gmail }),
    });
    if (!res.ok || !data.ok) {
      toast(data.error || "綁定失敗");
      return;
    }

    toast(data.message || "綁定成功");
    if (cardEl) cardEl.value = "";
    if (gmailEl) gmailEl.value = "";

    mustBindAccount = false;
    const modal = document.getElementById("forceBindModal");
    if (modal) modal.style.display = "none";

    if (typeof refreshState === "function") {
      await refreshState();
    }
  } catch (e) {
    toast(e.message || "連線失敗");
  } finally {
    isSubmittingBind = false;
  }
}

    refreshState();
    setInterval(refreshState, 10000);
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    html = (
        NDHU_PAY_HTML.replace("__COST__", str(COST_PER_CREDIT))
        .replace("__C1__", str(COST_PER_CREDIT))
        .replace("__C2__", str(COST_PER_CREDIT * 2))
        .replace("__C3__", str(COST_PER_CREDIT * 3))
    )
    return render_template_string(html)


@app.route("/manifest.json")
def pwa_manifest():
    return jsonify({
        "name": "海星呸",
        "short_name": "海星呸",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#f8eff2",
        "theme_color": "#f8eff2",
        "icons": [
            {
                "src": "https://encrypted-tbn0.gstatic.com/images?q=tbn:ANd9GcSI92KFitzYJ4antc0nnLPIJe8suN2kXx3o-ZNa_t33LA&s=10",
                "sizes": "413x413",
                "type": "image/jpeg",
                "purpose": "any maskable",
            }
        ],
    })


@app.route("/sw.js")
def pwa_sw():
    sw_code = """
const CACHE_NAME = 'ndhu-x50-pwa-v1';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});
self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.pathname.startsWith('/api/')) return;
  event.respondWith(fetch(req).catch(() => caches.match(req)));
});
"""
    return Response(sw_code, mimetype="application/javascript", headers={"Cache-Control": "no-cache"})


@app.route("/icon.svg")
def pwa_icon():
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <rect width="512" height="512" rx="120" fill="#ff5e99"/>
  <text x="256" y="245" text-anchor="middle" fill="#ffffff" font-size="84" font-weight="900" font-family="sans-serif">NDHU</text>
  <text x="256" y="325" text-anchor="middle" fill="#ffffff" font-size="56" font-weight="800" font-family="sans-serif">PAY</text>
</svg>"""
    return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


@app.route("/health")
@app.route("/api/health")
def health():
    return jsonify({
        "ok": True,
        "db": "postgres" if USE_PG else "sqlite",
        "pg_import_error": PG_IMPORT_ERROR,
        "last_db_error": LAST_DB_ERROR,
    })

def _client_ip() -> str:
    xff = request.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",")[0].strip()
    return (request.remote_addr or "unknown").strip()

CARD_20_RE = re.compile(r"^\d{20}$")

def _norm_card_id(val) -> str:
    if val is None:
        return None
    s = str(val or "").strip()
    return s if s else None
    
def _norm_gmail(raw: str) -> str:
    if raw is None:
        return ""
    return str(raw).strip().lower()
    
@app.route("/api/register", methods=["POST"])
def api_register():
    data = request.get_json(silent=True) or request.form or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    raw_card = data.get("card_id") if data.get("card_id") is not None else data.get("regCardId")
    raw_gmail = data.get("gmail") if data.get("gmail") is not None else data.get("regGmail")

    card_id = _norm_card_id(raw_card or "")
    gmail = _norm_gmail(raw_gmail or "")

    if len(username) < 2 or len(password) < 4:
        return jsonify({"ok": False, "error": "帳號至少 2 字元、密碼至少 4 字元"}), 400
    if card_id and not re.match(r"^\d{20}$", str(card_id).strip()):
        return jsonify({"ok": False, "error": "卡號若填寫，必須為剛好 20 碼數字"}), 400
    gmail_norm = str(gmail or "").strip().lower()
    if not gmail_norm or not re.match(r"^[0-9]{9}@gms\.ndhu\.edu\.tw$", gmail_norm):
        return jsonify({"ok": False, "error": "註冊時必須填寫純數字 9 碼的 @gms.ndhu.edu.tw 信箱"}), 400

    db = DBConnection()
    try:
        ensure_binding_schema(db)

        # 防刷：同一 IP 24 小時內註冊次數上限
        ip = _client_ip()
        cutoff = (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
        row = db.execute(
            "SELECT COUNT(*) AS cnt FROM register_logs WHERE ip = ? AND created_at >= ?",
            (ip, cutoff),
        ).fetchone()
        cnt = int((row["cnt"] if isinstance(row, dict) else row[0]) or 0)
        if cnt >= 4:
            return jsonify({"ok": False, "error": "此網路 24 小時內註冊次數已達上限，請稍後再試"}), 429

        # 檢查帳號、20 碼卡號、Gmail 是否已被其他帳號使用
        if db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
            return jsonify({"ok": False, "error": "帳號已存在"}), 409

        if db.execute("SELECT id FROM users WHERE card_id = ?", (card_id,)).fetchone():
            return jsonify({"ok": False, "error": "此卡號已被其他帳號綁定"}), 409

        if db.execute(
            "SELECT id FROM users WHERE LOWER(TRIM(gmail)) = ?",
            (gmail,),
        ).fetchone():
            return jsonify({"ok": False, "error": "此 Gmail 已被其他帳號綁定"}), 409

        ts = now_str()
        init_pts = 0
        is_adm = 1 if username in ADMIN_USERNAMES else 0

        if db.is_pg:
            cur = db.execute(
                """
                INSERT INTO users (username, password_hash, balance, bonus, is_admin, card_id, gmail, card_bound_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (username, generate_password_hash(password), init_pts, init_pts, is_adm, card_id, gmail, ts, ts),
            )
            uid_row = cur.fetchone()
            uid = uid_row["id"] if isinstance(uid_row, dict) else uid_row[0]
        else:
            cur = db.execute(
                """
                INSERT INTO users (username, password_hash, balance, bonus, is_admin, card_id, gmail, card_bound_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (username, generate_password_hash(password), init_pts, init_pts, is_adm, card_id, gmail, ts, ts),
            )
            uid = cur.lastrowid

        db.execute(
            """
            INSERT INTO transactions (user_id, action, amount, detail, created_at)
            VALUES (?, '註冊禮\', ?, ?, ?)
            """,
            (uid, init_pts, f"新帳號贈送（卡號:{card_id}）", ts),
        )
        db.execute(
            "INSERT INTO register_logs (ip, created_at) VALUES (?, ?)",
            (ip, ts),
        )
        db.commit()
        return jsonify({"ok": True, "message": f"註冊成功，已綁定卡號並贈送 {init_pts} PTS"})

    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        msg = str(e).lower()
        if "unique" in msg or "duplicate" in msg:
            return jsonify({"ok": False, "error": "帳號、卡號或 Gmail 已被其他帳號使用"}), 409
        return jsonify({"ok": False, "error": "註冊失敗，請稍後再試"}), 500
    finally:
        db.close()


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or request.form or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not username or not password:
        return jsonify({"ok": False, "error": "請輸入帳號與密碼"}), 400

    db = DBConnection()
    try:
        cur = db.execute("SELECT * FROM users WHERE username = ?", (username,))
        raw_user = cur.fetchone()
        if not raw_user:
            return jsonify({"ok": False, "error": "帳號或密碼錯誤"}), 401

        user = dict(raw_user) if not isinstance(raw_user, dict) else raw_user
        stored = user.get("password_hash") or ""
        valid = False
        try:
            valid = check_password_hash(stored, password)
        except Exception:
            valid = False

        if not valid and stored == password:
            valid = True
            db.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (generate_password_hash(password), user["id"]),
            )

        if not valid:
            db.commit()
            return jsonify({"ok": False, "error": "帳號或密碼錯誤"}), 401

        if username in ADMIN_USERNAMES and not bool(user.get("is_admin", 0)):
            db.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (user["id"],))

        token = secrets.token_hex(24)
        expires_at = time.time() + 86400 * 14
        db.execute(
            "INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)",
            (token, user["id"], expires_at),
        )
        db.commit()

        resp = make_response(jsonify({"ok": True, "message": f"歡迎 {username}"}))
        resp.set_cookie("x50_session", token, max_age=86400 * 14, httponly=True, samesite="Lax")
        return resp
    finally:
        db.close()
        

@app.route("/api/logout", methods=["POST"])
def api_logout():
    token = request.cookies.get("x50_session")
    if token:
        db = DBConnection()
        try:
            db.execute("DELETE FROM sessions WHERE token = ?", (token,))
            db.commit()
        finally:
            db.close()
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie("x50_session")
    return resp


@app.route("/api/me")
def api_me():
    user = get_current_user()
    if not user:
        return jsonify({"ok": False, "user": None})

    card_id = str(user.get("card_id") or "").strip()
    gmail = str(user.get("gmail") or "").strip()
    needs_binding = not bool(card_id and gmail)

    return jsonify({
        "ok": True,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "balance": int(user.get("balance", 0)),
            "bonus": int(user.get("bonus", 0)),
            "is_admin": bool(user.get("is_admin", 0)),
            "card_id": card_id,
            "gmail": gmail,
            "needs_binding": needs_binding,
        },
    })


NDHU_9DIGIT_GMAIL_RE = re.compile(r"^[0-9]{9}@gms\.ndhu\.edu\.tw$", re.IGNORECASE)

@app.route("/api/account/bind", methods=["POST"])
def api_account_bind():
    user = get_current_user()
    if not user:
        return jsonify({"ok": False, "error": "請先登入"}), 401

    data = request.get_json(silent=True) or request.form or {}
    raw_card = _norm_card_id(data.get("card_id") or "")
    card_id = str(raw_card).strip() if raw_card else None

    raw_gmail = _norm_gmail(data.get("gmail") or "")
    gmail = str(raw_gmail or "").strip().lower()

    # 卡號改為選填：有填才檢查是否為 20 碼數字，沒填則存 None (NULL)
    if card_id is not None and not re.match(r"^\d{20}$", card_id):
        return jsonify({"ok": False, "error": "卡號若填寫，必須為剛好 20 碼數字"}), 400

    # 信箱嚴格限定純數字 9 碼 + @gms.ndhu.edu.tw
    if not gmail or not NDHU_9DIGIT_GMAIL_RE.match(gmail):
        return jsonify({"ok": False, "error": "請輸入純數字 9 碼的 @gms.ndhu.edu.tw 信箱"}), 400

    db = DBConnection()
    try:
        ensure_binding_schema(db)

        # 只有當 card_id 有填寫時才檢查重複
        if card_id is not None:
            dup_card = db.execute(
                "SELECT id FROM users WHERE card_id = ? AND id != ?",
                (card_id, user["id"]),
            ).fetchone()
            if dup_card:
                return jsonify({"ok": False, "error": "此卡號已被其他帳號綁定"}), 409

        # 檢查信箱是否已被「其他」帳號綁定
        dup_gmail = db.execute(
            "SELECT id FROM users WHERE LOWER(TRIM(gmail)) = ? AND id != ?",
            (gmail, user["id"]),
        ).fetchone()
        if dup_gmail:
            return jsonify({"ok": False, "error": "此信箱已被其他帳號綁定"}), 409

        ts = now_str()
        db.execute(
            """
            UPDATE users
            SET card_id = ?, gmail = ?, card_bound_at = COALESCE(card_bound_at, ?)
            WHERE id = ?
            """,
            (card_id, gmail, ts, user["id"]),
        )
        db.commit()
        return jsonify({
            "ok": True,
            "message": "卡號與 NDHU 信箱綁定完成",
            "card_id": card_id,
            "gmail": gmail,
            "needs_binding": False,
        })
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        msg = str(e).lower()
        if "unique" in msg or "duplicate" in msg:
            return jsonify({"ok": False, "error": "卡號或信箱已被其他帳號使用"}), 409
        return jsonify({"ok": False, "error": f"綁定失敗：{e}"}), 500
    finally:
        db.close()
        

@app.route("/api/insert_coin", methods=["POST"])
@login_required
def api_insert_coin():
    data = request.get_json(silent=True) or {}
    try:
        credits = int(data.get("credits", 1))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "道數錯誤"}), 400

    if credits < 1 or credits > 10:
        return jsonify({"ok": False, "error": "道數需介於 1～10"}), 400

    st = get_machine_status_payload()
    if not st["online"]:
        return jsonify({"ok": False, "error": "機台目前離線"}), 400

    cost = credits * COST_PER_CREDIT
    user = request.current_user
    ts = now_str()

    db = DBConnection()
    try:
        cur = db.execute("SELECT balance FROM users WHERE id = ?", (user["id"],))
        row = cur.fetchone()
        bal = int(row["balance"] if row else 0)
        if bal < cost:
            return jsonify({"ok": False, "error": f"點數不足（需 {cost}，現有 {bal}）"}), 400

        new_bal = bal - cost
        db.execute("UPDATE users SET balance = ? WHERE id = ?", (new_bal, user["id"]))
        db.execute(
            "INSERT INTO coin_queue (user_id, credits, status, created_at) VALUES (?, ?, 'pending', ?)",
            (user["id"], credits, ts),
        )
        db.execute(
            "INSERT INTO transactions (user_id, action, amount, detail, created_at) VALUES (?, '投幣', ?, ?, ?)",
            (user["id"], -cost, f"{credits} 道", ts),
        )
        db.commit()
        return jsonify({"ok": True, "credits": credits, "cost": cost, "balance": new_bal})
    finally:
        db.close()


@app.route("/api/queue/key-o", methods=["POST"])
@login_required
def api_queue_key_o():
    st = get_machine_status_payload()
    if not st.get("online"):
        return jsonify({"ok": False, "error": "機台目前離線"}), 400

    user = request.current_user
    ts = now_str()

    db = DBConnection()
    try:
        cur = db.execute("SELECT balance FROM users WHERE id = ?", (user["id"],))
        row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "error": "找不到使用者資料"}), 404

        bal = int(row["balance"] if isinstance(row, dict) else row[0])

        db.execute(
            "INSERT INTO coin_queue (user_id, credits, status, created_at) VALUES (?, ?, 'pending', ?)",
            (user["id"], 0, ts),
        )
        db.execute(
            "INSERT INTO transactions (user_id, action, amount, detail, created_at) VALUES (?, ?, ?, ?, ?)",
            (user["id"], "功能鍵", 0, "輸出 O 鍵 (key_o)", ts),
        )
        db.commit()
        return jsonify({"ok": True, "message": "已送出輸出 O 鍵指令", "balance": bal})
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"寫入指令失敗：{type(e).__name__}: {e}"}), 500
    finally:
        db.close()


@app.route("/api/queue/key-o/pending", methods=["GET"])
def api_queue_key_o_pending():
    db = DBConnection()
    try:
        cur = db.execute(
            "SELECT id FROM coin_queue WHERE status = 'pending' AND credits = 0 ORDER BY id ASC"
        )
        rows = cur.fetchall() or []
        count = len(rows)
        if count > 0:
            ids = [r["id"] if isinstance(r, dict) else r[0] for r in rows]
            placeholders = ",".join(["?"] * len(ids))
            db.execute(
                f"UPDATE coin_queue SET status = 'done' WHERE id IN ({placeholders})",
                tuple(ids),
            )
            db.commit()
        return jsonify({"ok": True, "count": count})
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 500
    finally:
        db.close()


@app.route("/api/redeem", methods=["POST"])
@login_required
def api_redeem():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    if not code:
        return jsonify({"ok": False, "error": "請輸入序號"}), 400

    user = request.current_user
    ts = now_str()
    db = DBConnection()
    try:
        cur = db.execute("SELECT * FROM redeem_codes WHERE code = ?", (code,))
        rc = cur.fetchone()
        if not rc:
            return jsonify({"ok": False, "error": "序號不存在"}), 404
        if rc["used_by"] is not None:
            return jsonify({"ok": False, "error": "序號已使用"}), 400

        pts = int(rc["points"])
        db.execute("UPDATE redeem_codes SET used_by = ?, used_at = ? WHERE code = ?", (user["id"], ts, code))
        db.execute("UPDATE users SET balance = balance + ?, bonus = bonus + ? WHERE id = ?", (pts, pts, user["id"]))
        db.execute(
            "INSERT INTO transactions (user_id, action, amount, detail, created_at) VALUES (?, '序號兌換', ?, ?, ?)",
            (user["id"], pts, code, ts),
        )
        db.commit()
        return jsonify({"ok": True, "points": pts})
    finally:
        db.close()


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({"ok": False, "error": "請先登入帳號"}), 401
        if not bool(user.get("is_admin", 0)):
            return jsonify({"ok": False, "error": "權限不足，僅限管理員操作"}), 403
        request.current_user = user
        return fn(*args, **kwargs)

    return wrapper


@app.route("/api/admin/grant", methods=["POST"])
@admin_required
def api_admin_grant():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    try:
        points = int(data.get("points", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "點數必須為整數"}), 400

    if not username or points == 0:
        return jsonify({"ok": False, "error": "請填寫帳號與非零點數"}), 400

    admin_name = request.current_user["username"]
    ts = now_str()
    db = DBConnection()
    try:
        cur = db.execute("SELECT id FROM users WHERE username = ?", (username,))
        u = cur.fetchone()
        if not u:
            return jsonify({"ok": False, "error": "找不到帳號"}), 404

        db.execute("UPDATE users SET balance = balance + ? WHERE id = ?", (points, u["id"]))
        db.execute(
            "INSERT INTO transactions (user_id, action, amount, detail, created_at) VALUES (?, '管理員加點', ?, ?, ?)",
            (u["id"], points, f"由 {admin_name} 調整", ts),
        )
        db.commit()
        return jsonify({"ok": True})
    finally:
        db.close()


@app.route("/api/admin/logs")
@admin_required
def api_admin_logs():
    db = DBConnection()
    try:
        cur = db.execute(
            """
            SELECT t.id, t.user_id, u.username, t.action, t.amount, t.detail, t.created_at
            FROM transactions t
            LEFT JOIN users u ON t.user_id = u.id
            ORDER BY t.id DESC
            LIMIT 50
            """
        )
        rows = [dict(r) for r in cur.fetchall()]
        return jsonify({"ok": True, "logs": rows})
    finally:
        db.close()


@app.route("/api/admin/control", methods=["POST"])
@admin_required
def api_admin_control():
    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "").strip()
    admin_user = request.current_user
    ts = now_str()
    db = DBConnection()
    try:
        if action == "test_coin":
            db.execute(
                "INSERT INTO coin_queue (user_id, credits, status, created_at) VALUES (?, 1, 'pending', ?)",
                (admin_user["id"], ts),
            )
            db.execute(
                "INSERT INTO transactions (user_id, action, amount, detail, created_at) VALUES (?, '管理員測試', 0, '測試投幣 1 道', ?)",
                (admin_user["id"], ts),
            )
            db.commit()
            return jsonify({"ok": True, "message": "已送出測試投幣 1 道"})
        elif action == "clear_queue":
            db.execute("UPDATE coin_queue SET status = 'cancelled', pulled_at = ? WHERE status = 'pending'", (ts,))
            db.commit()
            return jsonify({"ok": True, "message": "已清空待投佇列"})
        return jsonify({"ok": False, "error": "未知的操作指令"}), 400
    finally:
        db.close()


def _is_admin_user(user: dict) -> bool:
    if not user:
        return False
    username = str(user.get("username") or "").strip()
    return bool(int(user.get("is_admin") or 0) == 1 or username in ADMIN_USERNAMES)


@app.route("/api/admin/users/clear-binding", methods=["POST"])
@login_required
def api_admin_clear_binding():
    actor = request.current_user
    if not _is_admin_user(actor):
        return jsonify({"ok": False, "error": "需要管理員權限"}), 403

    data = request.get_json(silent=True) or request.form or {}
    target_username = str(data.get("username") or "").strip()
    target_user_id = data.get("user_id")

    if not target_username and not target_user_id:
        return jsonify({"ok": False, "error": "請指定要清空綁定的使用者帳號或 ID"}), 400

    db = DBConnection()
    try:
        ensure_binding_schema(db)

        if target_username:
            row = db.execute(
                "SELECT id, username, card_id, gmail FROM users WHERE username = ?",
                (target_username,),
            ).fetchone()
        else:
            row = db.execute(
                "SELECT id, username, card_id, gmail FROM users WHERE id = ?",
                (int(target_user_id),),
            ).fetchone()

        if not row:
            return jsonify({"ok": False, "error": "找不到指定使用者"}), 404

        target = dict(row)
        old_card = target.get("card_id") or "無"
        old_gmail = target.get("gmail") or "無"

        # 清空卡號、信箱與綁定時間，讓該卡號與信箱可重新被綁定
        db.execute(
            """
            UPDATE users
            SET card_id = NULL, gmail = NULL, card_bound_at = NULL
            WHERE id = ?
            """,
            (target["id"],),
        )

        # 寫入操作紀錄（若 transactions 欄位為 user_id, action, amount, detail, created_at）
        db.execute(
            """
            INSERT INTO transactions (user_id, action, amount, detail, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                target["id"],
                "admin_clear_binding",
                0,
                f"管理員 {actor.get('username')} 清空卡號與信箱（原卡號: {old_card}，原信箱: {old_gmail}）",
                now_str(),
            ),
        )

        db.commit()
        return jsonify({
            "ok": True,
            "message": f"已清空 {target['username']} 的卡號與信箱",
            "user_id": target["id"],
            "username": target["username"],
            "card_id": None,
            "gmail": None,
        })
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"清空綁定失敗：{e}"}), 500
    finally:
        db.close()


def _row_to_dict(row):
    if row is None:
        return {}
    if isinstance(row, dict):
        return row
    if hasattr(row, "keys"):
        return {k: row[k] for k in row.keys()}
    return {}


@app.route("/api/admin/members", methods=["GET"])
def api_admin_members():
    user = get_current_user()
    if not user or not bool(user.get("is_admin", 0)):
        return jsonify({"ok": False, "error": "無管理員權限"}), 403

    db = DBConnection()
    try:
        ensure_binding_schema(db)
        rows = db.execute(
            """
            SELECT id, username, balance, bonus, is_admin, card_id, gmail, card_bound_at, created_at
            FROM users
            ORDER BY id ASC
            """
        ).fetchall()

        members = []
        for r in rows:
            d = _row_to_dict(r)
            members.append({
                "id": int(d.get("id") or 0),
                "username": d.get("username") or "",
                "balance": int(d.get("balance") or 0),
                "bonus": int(d.get("bonus") or 0),
                "is_admin": bool(d.get("is_admin", 0)),
                "card_id": (d.get("card_id") or "").strip(),
                "gmail": (d.get("gmail") or "").strip(),
                "card_bound_at": str(d.get("card_bound_at") or "").strip(),
                "created_at": str(d.get("created_at") or "").strip(),
            })

        return jsonify({"ok": True, "members": members, "total": len(members)})
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"伺服器內部錯誤: {e}"}), 500
    finally:
        db.close()


@app.route("/api/admin/user_lookup")
@admin_required
def api_admin_user_lookup():
    username = (request.args.get("username") or "").strip()
    if not username:
        return jsonify({"ok": False, "error": "請輸入社員帳號"}), 400

    db = DBConnection()
    try:
        cur = db.execute(
            "SELECT id, username, balance, bonus, is_admin, created_at FROM users WHERE username = ?",
            (username,),
        )
        u = cur.fetchone()
        if not u:
            return jsonify({"ok": False, "error": "找不到該社員帳號"}), 404

        user_dict = dict(u)
        cur_logs = db.execute(
            """
            SELECT action, amount, detail, created_at
            FROM transactions
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT 20
            """,
            (user_dict["id"],),
        )
        logs = [dict(r) for r in cur_logs.fetchall()]
        return jsonify({
            "ok": True,
            "user": {
                "id": user_dict["id"],
                "username": user_dict["username"],
                "balance": int(user_dict.get("balance", 0)),
                "bonus": int(user_dict.get("bonus", 0)),
                "is_admin": bool(user_dict.get("is_admin", 0)),
                "created_at": user_dict.get("created_at", ""),
            },
            "logs": logs,
        })
    finally:
        db.close()


@app.route("/api/logs")
@login_required
def api_logs():
    user = request.current_user
    db = DBConnection()
    try:
        cur = db.execute(
            "SELECT action, amount, detail, created_at FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 30",
            (user["id"],),
        )
        rows = [dict(r) for r in cur.fetchall()]
        return jsonify({"ok": True, "logs": rows})
    finally:
        db.close()


@app.route("/api/machine/heartbeat", methods=["GET", "POST"])
@app.route("/api/heartbeat", methods=["GET", "POST"])
def api_heartbeat():
    data = request.get_json(silent=True) or request.args or {}
    machine_name = str(data.get("machine_name") or "NDHU 手台 #1").strip()
    raw_running = data.get("game_running", True)
    if isinstance(raw_running, str):
        game_running = 1 if raw_running.lower() in ("1", "true", "yes", "on") else 0
    else:
        game_running = 1 if bool(raw_running) else 0

    ts_now = time.time()
    db = DBConnection()
    try:
        db.execute(
            "UPDATE machine_heartbeat SET machine_name = ?, game_running = ?, last_seen = ? WHERE id = 1",
            (machine_name, game_running, ts_now),
        )
        db.commit()
    finally:
        db.close()

    return jsonify({"ok": True, "online": True, "server_time": ts_now})


@app.route("/api/machine/status", methods=["GET", "POST"])
@app.route("/api/status", methods=["GET", "POST"])
def api_status():
    return jsonify(get_machine_status_payload())


@app.route("/api/pull_credits", methods=["GET", "POST"])
@app.route("/api/poll", methods=["GET", "POST"])
def api_pull_credits():
    ts = now_str()
    db = DBConnection()
    try:
        cur = db.execute("SELECT id, credits FROM coin_queue WHERE status = 'pending' ORDER BY id ASC")
        rows = cur.fetchall()
        total_credits = sum(int(r["credits"]) for r in rows)
        ids = [int(r["id"]) for r in rows]

        if ids:
            placeholders = ",".join("?" for _ in ids)
            db.execute(
                f"UPDATE coin_queue SET status = 'pulled', pulled_at = ? WHERE id IN ({placeholders})",
                [ts, *ids],
            )
            db.commit()

        return jsonify({
            "ok": True,
            "credits": total_credits,
            "count": len(ids),
        })
    finally:
        db.close()


@app.route("/favicon.ico")
def favicon():
    return ("", 204)


init_db()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
