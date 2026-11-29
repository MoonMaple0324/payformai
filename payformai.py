import hashlib
import os
import secrets
import sqlite3
from flask import Flask, jsonify, render_template_string, request

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    RealDictCursor = None

app = Flask(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SQLITE_PATH = os.environ.get("SQLITE_PATH", "x50_pay_cloud.db")
UNIT_PRICE = 10
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "ndhu_admin_2026")

USE_PG = bool(DATABASE_URL and psycopg2 is not None)


def hash_password(password: str, salt: str | None = None) -> str:
    if salt is None:
        salt = secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, expected_hex = stored_hash.split("$", 1)
    except ValueError:
        return False
    actual_hash = hash_password(password, salt).split("$", 1)[1]
    return secrets.compare_digest(actual_hash, expected_hex)


class DBWrapper:
    def __init__(self, conn, is_pg: bool):
        self.conn = conn
        self.is_pg = is_pg
        self.cur = conn.cursor(cursor_factory=RealDictCursor) if is_pg else conn.cursor()

    def _sql(self, query: str) -> str:
        return query.replace("?", "%s") if self.is_pg else query

    def execute(self, query: str, params: tuple = ()):
        self.cur.execute(self._sql(query), params)
        return self.cur

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        try:
            self.cur.close()
        finally:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            self.rollback()
        self.close()


def get_db() -> DBWrapper:
    if USE_PG:
        conn = psycopg2.connect(DATABASE_URL, sslmode="require")
        return DBWrapper(conn, True)
    conn = sqlite3.connect(SQLITE_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return DBWrapper(conn, False)


def row_to_dict(row) -> dict:
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    return {k: row[k] for k in row.keys()}


def init_db():
    with get_db() as db:
        if USE_PG:
            db.execute("""
                CREATE TABLE IF NOT EXISTS coin_queue (
                    id SERIAL PRIMARY KEY,
                    credits INTEGER NOT NULL,
                    claimed INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    nickname TEXT NOT NULL,
                    gender TEXT NOT NULL DEFAULT '未設定',
                    password_hash TEXT NOT NULL,
                    balance INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS logs (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    delta INTEGER NOT NULL,
                    note TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            db.execute("""
                INSERT INTO settings (key, value) VALUES ('machine_online', '0')
                ON CONFLICT (key) DO NOTHING
            """)
            db.execute("""
                INSERT INTO users (user_id, nickname, gender, password_hash, balance)
                VALUES (%s, %s, %s, %s, 0)
                ON CONFLICT (user_id) DO NOTHING
            """, ("ndhu01", "測試社員", "未設定", hash_password("1234")))
        else:
            db.execute("""
                CREATE TABLE IF NOT EXISTS coin_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    credits INTEGER NOT NULL,
                    claimed INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    nickname TEXT NOT NULL,
                    gender TEXT NOT NULL DEFAULT '未設定',
                    password_hash TEXT NOT NULL,
                    balance INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    delta INTEGER NOT NULL,
                    note TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            db.execute("""
                INSERT OR IGNORE INTO settings (key, value) VALUES ('machine_online', '0')
            """)
            db.execute("""
                INSERT OR IGNORE INTO users (user_id, nickname, gender, password_hash, balance)
                VALUES (?, ?, ?, ?, 0)
            """, ("ndhu01", "測試社員", "未設定", hash_password("1234")))
        db.commit()


def is_machine_online() -> bool:
    with get_db() as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'machine_online'").fetchone()
        data = row_to_dict(row)
        return str(data.get("value", "0")) == "1"


def set_machine_online(online: bool):
    val = "1" if online else "0"
    with get_db() as db:
        if USE_PG:
            db.execute("""
                INSERT INTO settings (key, value) VALUES ('machine_online', %s)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """, (val,))
        else:
            db.execute("""
                INSERT OR REPLACE INTO settings (key, value) VALUES ('machine_online', ?)
            """, (val,))
        db.commit()


def is_admin(req) -> bool:
    token = (
        req.headers.get("X-Admin-Token")
        or req.args.get("admin_token")
        or (req.get_json(silent=True) or {}).get("admin_token")
        or ""
    )
    return str(token).strip() == ADMIN_TOKEN


def get_logged_in_user(req):
    auth_token = (
        req.headers.get("X-Session-Token")
        or (req.get_json(silent=True) or {}).get("session_token")
        or ""
    ).strip()
    if not auth_token:
        return None
    with get_db() as db:
        row = db.execute("""
            SELECT u.user_id, u.nickname, u.gender, u.balance
            FROM sessions s
            JOIN users u ON s.user_id = u.user_id
            WHERE s.token = ?
        """, (auth_token,)).fetchone()
        return row_to_dict(row) if row else None


HTML_PAGE = """
<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>NDHU PIYAN研究社 · 社員點數與投幣系統</title>
  <style>
    :root {
      --bg-base: #f6f7fb;
      --glass-bg: rgba(255, 255, 255, 0.74);
      --glass-border: rgba(255, 255, 255, 0.85);
      --card-bg: #ffffff;
      --text-main: #22252a;
      --text-sub: #6c727f;
      --accent-green: #22c55e;
      --accent-pink: #ff1e6e;
      --accent-blue: #2563eb;
      --accent-amber: #f59e0b;
      --shadow-soft: 0 10px 28px rgba(31, 38, 66, 0.08);
      --shadow-pill: 0 12px 30px rgba(31, 38, 66, 0.14);
    }

    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      -webkit-tap-highlight-color: transparent;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Microsoft JhengHei", sans-serif;
    }

    body {
      background-color: var(--bg-base);
      color: var(--text-main);
      min-height: 100vh;
      display: flex;
      justify-content: center;
      overflow-x: hidden;
    }

    /* 手機版型置中容器 */
    .app-shell {
      width: 100%;
      max-width: 440px;
      min-height: 100vh;
      position: relative;
      background: var(--bg-base);
      padding-bottom: 108px;
      overflow: hidden;
    }

    /* 上半部二次元氛圍背景圖 + 底部白霧漸層融合 */
    .hero-artwork {
      position: absolute;
      top: 0;
      left: 0;
      right: 0;
      height: 450px;
      background-image:
        linear-gradient(to bottom, rgba(255,255,255,0.18) 0%, rgba(255,255,255,0.05) 55%, rgba(246,247,251,0.92) 88%, #f6f7fb 100%),
        url('https://images.unsplash.com/photo-1578632767115-351597cf2477?auto=format&fit=crop&w=900&q=80');
      background-size: cover;
      background-position: center top;
      z-index: 0;
      pointer-events: none;
    }

    .content-wrap {
      position: relative;
      z-index: 1;
      padding: 16px 16px 24px;
    }

    /* 頂部圓形浮動工具列 */
    .top-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 18px;
    }

    .circle-btn {
      width: 44px;
      height: 44px;
      border-radius: 50%;
      background: rgba(255, 255, 255, 0.92);
      border: 1px solid rgba(255, 255, 255, 0.95);
      box-shadow: 0 6px 16px rgba(0, 0, 0, 0.08);
      display: flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      color: #2d3139;
      font-size: 18px;
      transition: transform 0.15s ease;
    }
    .circle-btn:active {
      transform: scale(0.93);
    }

    .top-right-group {
      display: flex;
      gap: 10px;
    }

    .status-dot {
      width: 11px;
      height: 11px;
      border-radius: 50%;
      background: #9ca3af;
      box-shadow: 0 0 0 3px rgba(156, 163, 175, 0.25);
    }
    .status-dot.online {
      background: var(--accent-green);
      box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.25);
    }
    .status-dot.offline {
      background: #ef4444;
      box-shadow: 0 0 0 3px rgba(239, 68, 68, 0.22);
    }

    /* 上半部：左頭像ID + 右毛玻璃名片 */
    .profile-row {
      display: flex;
      gap: 14px;
      align-items: flex-start;
      margin-bottom: 16px;
    }

    .avatar-col {
      display: flex;
      flex-direction: column;
      align-items: center;
      width: 88px;
      flex-shrink: 0;
    }

    .avatar-ring {
      width: 78px;
      height: 78px;
      border-radius: 50%;
      padding: 3px;
      background: linear-gradient(135deg, #ffffff 0%, #dbeafe 100%);
      box-shadow: 0 8px 20px rgba(0, 0, 0, 0.12);
      margin-bottom: 8px;
      overflow: hidden;
    }

    .avatar-ring img {
      width: 100%;
      height: 100%;
      object-fit: cover;
      border-radius: 50%;
      display: block;
    }

    .id-badge {
      background: var(--accent-green);
      color: #ffffff;
      font-size: 12px;
      font-weight: 700;
      padding: 4px 12px;
      border-radius: 999px;
      box-shadow: 0 4px 10px rgba(34, 197, 94, 0.32);
      letter-spacing: 0.3px;
      white-space: nowrap;
    }

    /* 毛玻璃資訊卡 */
    .glass-profile-card {
      flex: 1;
      background: var(--glass-bg);
      backdrop-filter: blur(14px);
      -webkit-backdrop-filter: blur(14px);
      border: 1px solid var(--glass-border);
      border-radius: 22px;
      padding: 14px 16px;
      box-shadow: var(--shadow-soft);
      position: relative;
    }

    .qr-corner-icon {
      position: absolute;
      top: 14px;
      right: 14px;
      width: 30px;
      height: 30px;
      border-radius: 8px;
      background: rgba(255, 255, 255, 0.65);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 16px;
      color: #1f2937;
      cursor: pointer;
    }

    .user-title-line {
      font-size: 17px;
      font-weight: 700;
      color: #18181b;
      margin-top: 2px;
      margin-bottom: 4px;
      padding-right: 34px;
      word-break: break-all;
    }

    .verify-link {
      display: inline-block;
      font-size: 13px;
      color: var(--accent-blue);
      text-decoration: underline;
      margin-bottom: 10px;
      cursor: pointer;
    }

    .wallet-line {
      display: flex;
      align-items: center;
      gap: 6px;
      font-size: 16px;
      font-weight: 700;
      color: #18181b;
      margin-bottom: 6px;
    }

    .wallet-bonus {
      color: var(--accent-amber);
      font-weight: 700;
    }

    .ticket-line {
      font-size: 13px;
      color: #374151;
      line-height: 1.45;
    }

    .ticket-line a {
      color: var(--accent-blue);
      text-decoration: underline;
      cursor: pointer;
    }

    /* 中間：半透明網格投幣控制面板（仿圖中 4x3 毛玻璃格柵） */
    .glass-grid-panel {
      background: rgba(255, 255, 255, 0.56);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      border: 1px solid rgba(255, 255, 255, 0.78);
      border-radius: 24px;
      padding: 14px;
      box-shadow: var(--shadow-soft);
      margin-bottom: 10px;
    }

    .panel-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 12px;
      padding: 0 4px;
    }

    .panel-title {
      font-size: 14px;
      font-weight: 700;
      color: #1f2937;
    }

    .machine-pill {
      font-size: 12px;
      font-weight: 600;
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.85);
      color: #374151;
    }
    .machine-pill.online {
      color: #15803d;
      background: rgba(220, 252, 231, 0.9);
    }
    .machine-pill.offline {
      color: #b91c1c;
      background: rgba(254, 226, 226, 0.9);
    }

    .coin-grid {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 10px;
    }

    .coin-slot-btn {
      aspect-ratio: 1.15 / 1;
      border-radius: 20px;
      border: 1.5px solid rgba(255, 255, 255, 0.9);
      background: linear-gradient(145deg, rgba(255,255,255,0.78), rgba(244,240,255,0.52));
      box-shadow: inset 0 2px 6px rgba(255,255,255,0.8), 0 4px 12px rgba(31, 38, 66, 0.06);
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      transition: all 0.16s ease;
      padding: 8px 4px;
      color: #1f2937;
    }

    .coin-slot-btn:hover:not(:disabled) {
      transform: translateY(-2px);
      background: rgba(255, 255, 255, 0.92);
    }

    .coin-slot-btn:active:not(:disabled) {
      transform: scale(0.95);
    }

    .coin-slot-btn:disabled {
      opacity: 0.45;
      cursor: not-allowed;
    }

    .slot-main {
      font-size: 16px;
      font-weight: 800;
      color: #111827;
    }

    .slot-sub {
      font-size: 11px;
      color: #6b7280;
      margin-top: 3px;
      font-weight: 600;
    }

    /* 輪播指示點裝飾 */
    .pager-dots {
      display: flex;
      justify-content: center;
      align-items: center;
      gap: 6px;
      margin: 8px 0 14px;
    }
    .pager-dots span {
      width: 6px;
      height: 6px;
      border-radius: 999px;
      background: #cbd5e1;
    }
    .pager-dots span.active {
      width: 16px;
      background: #475569;
    }

    /* 下半部：白色圓角看板卡（仿立繪 + 進度條） */
    .board-card {
      background: var(--card-bg);
      border-radius: 26px;
      padding: 16px;
      box-shadow: var(--shadow-soft);
      display: flex;
      gap: 12px;
      align-items: center;
      margin-bottom: 14px;
    }

    .chibi-box {
      width: 112px;
      flex-shrink: 0;
      display: flex;
      justify-content: center;
      align-items: flex-end;
    }

    .chibi-box img {
      width: 108px;
      height: 156px;
      object-fit: cover;
      border-radius: 18px;
      background: #fdf2f8;
    }

    .stats-col {
      flex: 1;
      min-width: 0;
    }

    .heart-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 14px;
      font-weight: 700;
      margin-bottom: 6px;
    }

    .progress-track {
      width: 100%;
      height: 7px;
      border-radius: 999px;
      background: #e5e7eb;
      overflow: hidden;
      margin-bottom: 12px;
    }

    .progress-fill {
      height: 100%;
      border-radius: 999px;
      background: linear-gradient(90deg, #94a3b8, #64748b);
      transition: width 0.3s ease;
    }

    .sub-stat-box {
      background: #f8fafc;
      border: 1px solid #eef2f6;
      border-radius: 16px;
      padding: 10px 12px;
      margin-bottom: 10px;
    }

    .sub-stat-line {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 12.5px;
      font-weight: 700;
      color: #334155;
      margin-bottom: 4px;
    }

    .meta-list {
      font-size: 12px;
      color: #4b5563;
      line-height: 1.65;
    }

    /* 分頁區塊切換 */
    .tab-section {
      display: none;
    }
    .tab-section.active {
      display: block;
    }

    /* 一般白底卡片（紀錄 / 儲值 / 登入表單） */
    .white-card {
      background: #ffffff;
      border-radius: 22px;
      padding: 18px;
      box-shadow: var(--shadow-soft);
      margin-bottom: 14px;
    }

    .white-card h3 {
      font-size: 16px;
      margin-bottom: 12px;
      color: #111827;
    }

    .input-group {
      margin-bottom: 12px;
    }
    .input-group label {
      display: block;
      font-size: 12.5px;
      font-weight: 600;
      color: #4b5563;
      margin-bottom: 5px;
    }
    .input-group input, .input-group select {
      width: 100%;
      padding: 11px 14px;
      border-radius: 14px;
      border: 1px solid #e2e8f0;
      background: #f8fafc;
      font-size: 14px;
      outline: none;
    }
    .input-group input:focus {
      border-color: var(--accent-pink);
      background: #ffffff;
    }

    .primary-btn {
      width: 100%;
      padding: 12px;
      border: none;
      border-radius: 14px;
      background: linear-gradient(135deg, #ff2a7a 0%, #ff5e99 100%);
      color: #ffffff;
      font-size: 15px;
      font-weight: 700;
      cursor: pointer;
      box-shadow: 0 6px 16px rgba(255, 30, 110, 0.28);
    }
    .primary-btn:active {
      transform: scale(0.98);
    }

    .log-item {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 10px 0;
      border-bottom: 1px solid #f1f5f9;
      font-size: 13px;
    }
    .log-item:last-child {
      border-bottom: none;
    }

    /* 底部懸浮膠囊導航列（仿圖中底部設計） */
    .bottom-nav-wrap {
      position: fixed;
      bottom: 16px;
      left: 50%;
      transform: translateX(-50%);
      width: calc(100% - 32px);
      max-width: 408px;
      z-index: 50;
    }

    .bottom-pill {
      background: rgba(255, 255, 255, 0.95);
      backdrop-filter: blur(14px);
      -webkit-backdrop-filter: blur(14px);
      border-radius: 999px;
      height: 62px;
      padding: 0 14px;
      box-shadow: var(--shadow-pill);
      border: 1px solid rgba(255, 255, 255, 0.9);
      display: flex;
      align-items: center;
      justify-content: space-around;
      position: relative;
    }

    .nav-btn {
      background: none;
      border: none;
      width: 44px;
      height: 44px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 20px;
      color: #374151;
      cursor: pointer;
      transition: transform 0.15s ease, color 0.15s ease;
    }

    .nav-btn.active {
      color: var(--accent-pink);
    }

    .nav-center-fab {
      width: 58px;
      height: 58px;
      border-radius: 50%;
      background: #f1f5f9;
      border: 4px solid #ffffff;
      box-shadow: 0 6px 18px rgba(0, 0, 0, 0.12);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 24px;
      color: var(--accent-pink);
      cursor: pointer;
      margin-top: -8px;
      transition: transform 0.15s ease;
    }
    .nav-center-fab:active {
      transform: scale(0.92);
    }

    /* Toast 提示 */
    .toast {
      position: fixed;
      top: 72px;
      left: 50%;
      transform: translateX(-50%);
      background: rgba(24, 24, 27, 0.88);
      color: #fff;
      padding: 10px 18px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      z-index: 100;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.25s ease;
    }
    .toast.show {
      opacity: 1;
    }
  </style>
</head>
<body>
  <div class="app-shell">
    <!-- 上半部柔和二次元背景 -->
    <div class="hero-artwork"></div>

    <div class="content-wrap">
      <!-- 頂部浮動圓形按鈕 -->
      <div class="top-bar">
        <button class="circle-btn" onclick="refreshAll()" title="機台狀態">
          <span id="topStatusDot" class="status-dot"></span>
        </button>
        <div class="top-right-group">
          <button class="circle-btn" onclick="switchTab('topup')" title="點數儲值">✏️</button>
          <button class="circle-btn" onclick="switchTab('account')" title="帳號與設定">⚙️</button>
        </div>
      </div>

      <!-- 主分頁：首頁總覽 + 快捷投幣 -->
      <div id="tab-home" class="tab-section active">
        <!-- 個人毛玻璃名片區 -->
        <div class="profile-row">
          <div class="avatar-col">
            <div class="avatar-ring">
              <img src="https://images.unsplash.com/photo-1618336753974-aae8e04506aa?auto=format&fit=crop&w=300&q=80" alt="Avatar" />
            </div>
            <div class="id-badge" id="userIdBadge">ID --</div>
          </div>

          <div class="glass-profile-card">
            <div class="qr-corner-icon" onclick="refreshAll()" title="重新整理">⊞</div>
            <div style="font-size: 12px; color: #4b5563;">👤</div>
            <div class="user-title-line" id="displayUsername">未登入社員</div>
            <a class="verify-link" id="verifyStatusLink" onclick="switchTab('account')">(點擊登入 / 切換帳號)</a>

            <div class="wallet-line">
              <span>💳</span>
              <span id="walletBalance">0</span>
              <span class="wallet-bonus">+0</span>
              <span>P</span>
            </div>

            <div class="ticket-line">
              🎟️ 可投 <strong id="availableCredits">0</strong> 道，NDHU PIYAN研究社 (<a onclick="switchTab('topup')">儲值</a>)
            </div>
          </div>
        </div>

        <!-- 中間毛玻璃格柵投幣面板 -->
        <div class="glass-grid-panel">
          <div class="panel-header">
            <span class="panel-title">🎮 手台快捷投幣</span>
            <span class="machine-pill" id="machineStatusPill">偵測機台中...</span>
          </div>

          <div class="coin-grid" id="coinGrid">
            <button class="coin-slot-btn" onclick="insertCredit(1)">
              <span class="slot-main">投 1 道</span>
              <span class="slot-sub">-10 P</span>
            </button>
            <button class="coin-slot-btn" onclick="insertCredit(2)">
              <span class="slot-main">投 2 道</span>
              <span class="slot-sub">-20 P</span>
            </button>
            <button class="coin-slot-btn" onclick="insertCredit(3)">
              <span class="slot-main">投 3 道</span>
              <span class="slot-sub">-30 P</span>
            </button>
            <button class="coin-slot-btn" onclick="switchTab('topup')">
              <span class="slot-main">➕ 儲值</span>
              <span class="slot-sub">補充點數</span>
            </button>
            <button class="coin-slot-btn" onclick="switchTab('logs')">
              <span class="slot-main">📜 紀錄</span>
              <span class="slot-sub">扣點明細</span>
            </button>
            <button class="coin-slot-btn" onclick="refreshAll()">
              <span class="slot-main">🔄 同步</span>
              <span class="slot-sub">刷新狀態</span>
            </button>
          </div>
        </div>

        <div class="pager-dots">
          <span class="active"></span>
          <span></span>
        </div>

        <!-- 下半部白色圓角進度卡（仿圖中立繪 + 進度條） -->
        <div class="board-card">
          <div class="chibi-box">
            <img src="https://images.unsplash.com/photo-1580477667995-2b94f01c9516?auto=format&fit=crop&w=320&q=80" alt="Mascot" />
          </div>
          <div class="stats-col">
            <div class="heart-row">
              <span>❤️ 機台在線度</span>
              <span style="color: #facc15;">⚡</span>
            </div>
            <div class="progress-track">
              <div class="progress-fill" id="onlineBar" style="width: 15%;"></div>
            </div>

            <div class="sub-stat-box">
              <div class="sub-stat-line">
                <span>🎮 剩餘可用點數</span>
                <span style="color: #eab308;" id="miniPointText">0 P</span>
              </div>
              <div class="progress-track" style="margin-bottom: 8px;">
                <div class="progress-fill" id="pointBar" style="width: 30%; background: #60a5fa;"></div>
              </div>
              <div class="sub-stat-line" style="margin-bottom: 0;">
                <span>🎁 本次投幣佇列</span>
                <span style="color: #f59e0b;" id="queueStatText">0 道待發</span>
              </div>
            </div>

            <div class="meta-list">
              <div>🎁 每道消耗：<strong>10 P</strong>（開機預設前 2 道社團福利）</div>
              <div>📅 機台狀態：<span id="machineLastSeen">等待回報中</span></div>
              <div>🔄 社團據點：NDHU PIYAN研究社</div>
            </div>
          </div>
        </div>
      </div>

      <!-- 分頁：交易與投幣紀錄 -->
      <div id="tab-logs" class="tab-section">
        <div class="white-card">
          <h3>📜 最近點數與投幣紀錄</h3>
          <div id="logListContainer">
            <div style="color:#6b7280; font-size:13px;">載入紀錄中...</div>
          </div>
        </div>
      </div>

      <!-- 分頁：儲值 / 兌換點數 -->
      <div id="tab-topup" class="tab-section">
        <div class="white-card">
          <h3>💳 社員點數儲值 / 序號兌換</h3>
          <div class="input-group">
            <label>輸入儲值序號或管理員加點代碼</label>
            <input type="text" id="redeemCodeInput" placeholder="請輸入代碼或聯絡幹部儲值" />
          </div>
          <button class="primary-btn" onclick="submitRedeem()">確認兌換點數</button>
        </div>
      </div>

      <!-- 分頁：帳號登入 / 註冊 / 登出 -->
      <div id="tab-account" class="tab-section">
        <div class="white-card">
          <h3>👤 社員帳號登入 / 註冊</h3>
          <div class="input-group">
            <label>社員帳號（學號或暱稱）</label>
            <input type="text" id="authUsername" placeholder="例如：MoonMaple0324" />
          </div>
          <div class="input-group">
            <label>密碼</label>
            <input type="password" id="authPassword" placeholder="請輸入密碼" />
          </div>
          <div style="display:flex; gap:10px;">
            <button class="primary-btn" onclick="doAuth('/api/login')">登入帳號</button>
            <button class="primary-btn" style="background:#3b82f6; box-shadow:none;" onclick="doAuth('/api/register')">快速註冊</button>
          </div>
          <button class="primary-btn" style="margin-top:10px; background:#e2e8f0; color:#334155; box-shadow:none;" onclick="doLogout()">登出目前帳號</button>
        </div>
      </div>
    </div>

    <!-- 底部懸浮膠囊導航列 -->
    <div class="bottom-nav-wrap">
      <div class="bottom-pill">
        <button class="nav-btn" onclick="switchTab('home')" title="機台與投幣">🎮</button>
        <button class="nav-btn" onclick="switchTab('logs')" title="交易紀錄">📅</button>
        <button class="nav-center-fab" onclick="switchTab('home')" title="首頁">🏠</button>
        <button class="nav-btn" onclick="switchTab('topup')" title="點數儲值">🎁</button>
        <button class="nav-btn" onclick="switchTab('account')" title="帳號設定">🖼️</button>
      </div>
    </div>
  </div>

  <div id="toast" class="toast"></div>

  <script>
    const COST_PER_CREDIT = 10;

    function showToast(msg) {
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.classList.add("show");
      setTimeout(() => el.classList.remove("show"), 2400);
    }

    function switchTab(name) {
      document.querySelectorAll(".tab-section").forEach(el => el.classList.remove("active"));
      const target = document.getElementById("tab-" + name);
      if (target) target.classList.add("active");
      if (name === "logs") loadLogs();
    }

    async function refreshAll() {
      try {
        // 1. 取得機台在線狀態
        const stRes = await fetch("/api/machine/status");
        const stData = await stRes.json();
        const isOnline = Boolean(stData.online);

        const dot = document.getElementById("topStatusDot");
        const pill = document.getElementById("machineStatusPill");
        const onlineBar = document.getElementById("onlineBar");
        const lastSeen = document.getElementById("machineLastSeen");

        dot.className = "status-dot " + (isOnline ? "online" : "offline");
        pill.className = "machine-pill " + (isOnline ? "online" : "offline");
        pill.textContent = isOnline ? "● 舞萌在線中" : "○ 機台離線";
        onlineBar.style.width = isOnline ? "100%" : "15%";
        onlineBar.style.background = isOnline ? "linear-gradient(90deg, #4ade80, #22c55e)" : "#cbd5e1";
        lastSeen.textContent = isOnline ? "連線正常（可投幣）" : "目前未開啟遊戲";

        // 離線時停用前三個投幣格
        const slotBtns = document.querySelectorAll("#coinGrid .coin-slot-btn");
        [0, 1, 2].forEach(idx => {
          if (slotBtns[idx]) slotBtns[idx].disabled = !isOnline;
        });
      } catch (e) {
        console.error(e);
      }

      try {
        // 2. 取得目前使用者資料（相容 /api/me 或 /api/user）
        const meRes = await fetch("/api/me");
        if (meRes.ok) {
          const me = await meRes.json();
          if (me.user || me.username) {
            const u = me.user || me;
            const bal = Number(u.balance ?? u.points ?? 0);
            document.getElementById("displayUsername").textContent = u.username || "社員";
            document.getElementById("userIdBadge").textContent = "ID " + (u.id || "1001");
            document.getElementById("verifyStatusLink").textContent = "(已登入 · 點擊管理)";
            document.getElementById("walletBalance").textContent = bal;
            document.getElementById("miniPointText").textContent = bal + " P";
            document.getElementById("availableCredits").textContent = Math.floor(bal / COST_PER_CREDIT);
            document.getElementById("pointBar").style.width = Math.min(100, (bal / 360) * 100) + "%";
          }
        }
      } catch (e) {
        console.error(e);
      }
    }

    async function insertCredit(count) {
      try {
        const res = await fetch("/api/insert_coin", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ credits: count })
        });
        const data = await res.json();
        if (res.ok && (data.ok || data.success)) {
          showToast(`✅ 已送出投幣 ${count} 道！請稍候機台加道`);
          refreshAll();
        } else {
          showToast(data.error || data.message || "❌ 投幣失敗，請確認點數或登入狀態");
        }
      } catch (e) {
        showToast("❌ 網路連線異常");
      }
    }

    async function doAuth(endpoint) {
      const username = document.getElementById("authUsername").value.trim();
      const password = document.getElementById("authPassword").value.trim();
      if (!username || !password) {
        showToast("請輸入帳號與密碼");
        return;
      }
      try {
        const res = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username, password })
        });
        const data = await res.json();
        if (res.ok && (data.ok || data.success)) {
          showToast("✅ 成功！");
          switchTab("home");
          refreshAll();
        } else {
          showToast(data.error || data.message || "❌ 操作失敗");
        }
      } catch (e) {
        showToast("❌ 無法連線至伺服器");
      }
    }

    async function doLogout() {
      await fetch("/api/logout", { method: "POST" });
      showToast("已登出帳號");
      document.getElementById("displayUsername").textContent = "未登入社員";
      document.getElementById("userIdBadge").textContent = "ID --";
      document.getElementById("walletBalance").textContent = "0";
      switchTab("home");
    }

    async function loadLogs() {
      const box = document.getElementById("logListContainer");
      try {
        const res = await fetch("/api/logs");
        const data = await res.json();
        const items = data.logs || data.records || [];
        if (!items.length) {
          box.innerHTML = '<div style="color:#6b7280; font-size:13px;">目前尚無紀錄</div>';
          return;
        }
        box.innerHTML = items.map(it => `
          <div class="log-item">
            <div>
              <div style="font-weight:700;">${it.action || it.type || "點數變動"}</div>
              <div style="font-size:11px; color:#9ca3af;">${it.created_at || it.time || ""}</div>
            </div>
            <div style="font-weight:700; color:${(it.amount || 0) >= 0 ? '#16a34a' : '#ef4444'};">
              ${(it.amount || 0) >= 0 ? '+' : ''}${it.amount || 0} P
            </div>
          </div>
        `).join("");
      } catch (e) {
        box.innerHTML = '<div style="color:#6b7280; font-size:13px;">無法讀取紀錄</div>';
      }
    }

    async function submitRedeem() {
      const code = document.getElementById("redeemCodeInput").value.trim();
      if (!code) return showToast("請輸入儲值代碼");
      try {
        const res = await fetch("/api/redeem", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code })
        });
        const data = await res.json();
        if (res.ok && (data.ok || data.success)) {
          showToast("🎉 儲值成功！");
          document.getElementById("redeemCodeInput").value = "";
          switchTab("home");
          refreshAll();
        } else {
          showToast(data.error || "序號無效或已使用");
        }
      } catch (e) {
        showToast("連線失敗");
      }
    }

    refreshAll();
    setInterval(refreshAll, 15000);
  </script>
</body>
</html>
"""

init_db()


@app.route("/")
def index():
    return render_template_string(HTML_PAGE)


@app.route("/api/machine/status", methods=["GET", "POST"])
def machine_status():
    if request.method == "POST":
        if not is_admin(request):
            return jsonify({"ok": False, "error": "管理員權限驗證失敗"}), 403
        data = request.get_json(silent=True) or {}
        set_machine_online(bool(data.get("online", False)))
    return jsonify({"ok": True, "online": is_machine_online()})


@app.route("/api/auth/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    uid = str(data.get("user_id", "")).strip()
    nick = str(data.get("nickname", "")).strip() or uid
    gender = str(data.get("gender", "未設定")).strip()
    if gender not in ("男", "女", "其他", "不透露", "未設定"):
        gender = "未設定"
    pw = str(data.get("password", ""))
    if len(uid) < 2 or len(pw) < 4:
        return jsonify({"ok": False, "error": "帳號至少 2 碼、密碼至少 4 碼"}), 400

    tok = secrets.token_urlsafe(24)
    with get_db() as db:
        exists = db.execute("SELECT 1 FROM users WHERE user_id = ?", (uid,)).fetchone()
        if exists:
            return jsonify({"ok": False, "error": "帳號已存在"}), 409
        db.execute(
            "INSERT INTO users (user_id, nickname, gender, password_hash, balance) VALUES (?, ?, ?, ?, 0)",
            (uid, nick, gender, hash_password(pw))
        )
        db.execute("INSERT INTO sessions (token, user_id) VALUES (?, ?)", (tok, uid))
        db.execute(
            "INSERT INTO logs (user_id, action, delta, note) VALUES (?, 'REGISTER', 0, '註冊新帳號')",
            (uid,)
        )
        db.commit()
    return jsonify({"ok": True, "session_token": tok})


@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    uid = str(data.get("user_id", "")).strip()
    pw = str(data.get("password", ""))
    with get_db() as db:
        row = db.execute("SELECT user_id, password_hash FROM users WHERE user_id = ?", (uid,)).fetchone()
        user = row_to_dict(row)
        if not user or not verify_password(pw, user["password_hash"]):
            return jsonify({"ok": False, "error": "帳號或密碼錯誤"}), 401
        tok = secrets.token_urlsafe(24)
        db.execute("INSERT INTO sessions (token, user_id) VALUES (?, ?)", (tok, uid))
        db.commit()
    return jsonify({"ok": True, "session_token": tok})


@app.route("/api/pull_credits", methods=["POST", "GET"])
def pull_credits():
    if not is_admin(request):
        return jsonify({"ok": False, "error": "管理員權限驗證失敗"}), 403
    with get_db() as db:
        if not USE_PG:
            db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT id, credits FROM coin_queue WHERE claimed = 0 ORDER BY id ASC").fetchall()
        items = [row_to_dict(r) for r in rows]
        total = sum(int(r["credits"]) for r in items)
        if items:
            ids = ",".join(str(int(r["id"])) for r in items)
            db.execute(f"UPDATE coin_queue SET claimed = 1 WHERE id IN ({ids})")
        db.commit()
    return jsonify({"ok": True, "credits": total})


@app.route("/api/me")
def me():
    user = get_logged_in_user(request)
    if not user:
        return jsonify({"ok": False, "error": "未登入"}), 401
    with get_db() as db:
        rows = db.execute(
            "SELECT user_id, action, delta, note, created_at FROM logs WHERE user_id = ? ORDER BY id DESC LIMIT 20",
            (user["user_id"],)
        ).fetchall()
        logs = [row_to_dict(r) for r in rows]
    return jsonify({"ok": True, **user, "logs": logs})


@app.route("/api/spend", methods=["POST"])
def spend():
    if not is_machine_online():
        return jsonify({"ok": False, "error": "舞萌目前未開機，暫停投幣"}), 400

    user = get_logged_in_user(request)
    if not user:
        return jsonify({"ok": False, "error": "未登入"}), 401

    credits = int((request.get_json(silent=True) or {}).get("credits", 1))
    if credits <= 0 or credits > 10:
        return jsonify({"ok": False, "error": "道數需介於 1~10"}), 400

    cost = credits * UNIT_PRICE
    uid = user["user_id"]

    with get_db() as db:
        if not USE_PG:
            db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT balance FROM users WHERE user_id = ?", (uid,)).fetchone()
        u = row_to_dict(row)
        if not u or int(u["balance"]) < cost:
            db.rollback()
            return jsonify({"ok": False, "error": "點數不足"}), 400

        new_bal = int(u["balance"]) - cost
        db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, uid))
        db.execute(
            "INSERT INTO logs (user_id, action, delta, note) VALUES (?, 'SPEND', ?, ?)",
            (uid, -cost, f"投幣 {credits} 道")
        )
        db.execute("INSERT INTO coin_queue (credits, claimed) VALUES (?, 0)", (credits,))
        db.commit()

    return jsonify({"ok": True, "credits": credits, "cost": cost, "balance": new_bal})


@app.route("/api/topup", methods=["POST", "GET"])
def topup():
    if not is_admin(request):
        return jsonify({"ok": False, "error": "管理員權限驗證失敗"}), 403
    data = request.get_json(silent=True) or request.args
    uid = str(data.get("user_id", "")).strip()
    try:
        points = int(data.get("points", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "點數必須為整數"}), 400
    note = str(data.get("note", "社員加值")).strip() or "社員加值"

    with get_db() as db:
        row = db.execute("SELECT balance FROM users WHERE user_id = ?", (uid,)).fetchone()
        u = row_to_dict(row)
        if not u:
            return jsonify({"ok": False, "error": "查無此社員帳號"}), 404
        new_bal = int(u["balance"]) + points
        if new_bal < 0:
            return jsonify({"ok": False, "error": "調整後餘額不可小於 0"}), 400
        db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, uid))
        db.execute(
            "INSERT INTO logs (user_id, action, delta, note) VALUES (?, 'TOPUP', ?, ?)",
            (uid, points, note)
        )
        db.commit()

    return jsonify({"ok": True, "user_id": uid, "balance": new_bal})


@app.route("/api/admin/overview")
def admin_overview():
    if not is_admin(request):
        return jsonify({"ok": False, "error": "管理員權限驗證失敗"}), 403
    with get_db() as db:
        rows = db.execute(
            "SELECT user_id, nickname, gender, balance, created_at FROM users ORDER BY created_at DESC"
        ).fetchall()
        users = [row_to_dict(r) for r in rows]
    return jsonify({"ok": True, "machine_online": is_machine_online(), "users": users})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
