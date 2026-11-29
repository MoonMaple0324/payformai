import os
import secrets
import sqlite3
import time
from datetime import datetime
from functools import wraps

from flask import (
    Flask,
    jsonify,
    make_response,
    render_template_string,
    request,
)
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "ndhu-piyan-secret-key-2026")

# 若要使用持久化儲存，可在 Render 設定 DISK_PATH 或直接放同目錄
DB_PATH = os.environ.get("DB_PATH", "maimai_wallet.db")
ADMIN_KEY = os.environ.get("ADMIN_KEY", "piyan-admin-2026")
COST_PER_CREDIT = int(os.environ.get("COST_PER_CREDIT", "10"))
MACHINE_ONLINE_TIMEOUT = int(os.environ.get("MACHINE_ONLINE_TIMEOUT", "120"))

# 預設初始兌換碼（可透過環境變數或管理員後台新增）
DEFAULT_REDEEM_CODES = {
    "PIYAN50": 50,
    "WELCOME30": 30,
    "MAIMAI100": 100,
}

# 機台最新回報狀態（記憶體快取 + 資料庫同步）
machine_state = {
    "online": False,
    "last_seen": 0.0,
    "machine_name": "NDHU PIYAN 手台 #1",
    "game_running": False,
}


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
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

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            expires_at REAL NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            amount INTEGER NOT NULL,
            detail TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS coin_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            credits INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            pulled_at TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS redeem_codes (
            code TEXT PRIMARY KEY,
            points INTEGER NOT NULL,
            used_by INTEGER,
            used_at TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS machine_heartbeat (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            machine_name TEXT NOT NULL,
            game_running INTEGER NOT NULL DEFAULT 0,
            last_seen REAL NOT NULL DEFAULT 0
        )
    """)

    cur.execute("""
        INSERT OR IGNORE INTO machine_heartbeat (id, machine_name, game_running, last_seen)
        VALUES (1, 'NDHU PIYAN 手台 #1', 0, 0)
    """)

    for code, pts in DEFAULT_REDEEM_CODES.items():
        cur.execute(
            "INSERT OR IGNORE INTO redeem_codes (code, points) VALUES (?, ?)",
            (code, pts),
        )

    # 若尚無任何帳號，建立預設測試/管理員帳號
    cur.execute("SELECT COUNT(*) AS cnt FROM users")
    if cur.fetchone()["cnt"] == 0:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur.execute(
            """
            INSERT INTO users (username, password_hash, balance, bonus, is_admin, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("MoonMaple0324", generate_password_hash("123456"), 150, 0, 1, now_str),
        )

    conn.commit()
    conn.close()


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_current_user():
    token = request.cookies.get("session_token") or request.headers.get("X-Session-Token")
    if not token:
        return None
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT u.*
        FROM sessions s
        JOIN users u ON s.user_id = u.id
        WHERE s.token = ? AND s.expires_at > ?
        """,
        (token, time.time()),
    )
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({"ok": False, "error": "請先登入社員帳號"}), 401
        request.current_user = user
        return fn(*args, **kwargs)

    return wrapper


def get_machine_status():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM machine_heartbeat WHERE id = 1")
    row = cur.fetchone()
    conn.close()

    last_seen = float(row["last_seen"]) if row and row["last_seen"] else 0.0
    game_running = bool(row["game_running"]) if row else False
    machine_name = row["machine_name"] if row else "NDHU PIYAN 手台 #1"
    is_online = (time.time() - last_seen) <= MACHINE_ONLINE_TIMEOUT and last_seen > 0

    return {
        "ok": True,
        "online": is_online,
        "game_running": game_running,
        "machine_name": machine_name,
        "last_seen": last_seen,
        "last_seen_text": (
            datetime.fromtimestamp(last_seen).strftime("%Y-%m-%d %H:%M:%S")
            if last_seen > 0
            else "尚未回報"
        ),
    }


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>NDHU PIYAN研究社 · 點數錢包與手台投幣</title>
  <style>
    :root {
      --bg-base: #f6f7fb;
      --glass-bg: rgba(255, 255, 255, 0.74);
      --glass-border: rgba(255, 255, 255, 0.88);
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

    .app-shell {
      width: 100%;
      max-width: 440px;
      min-height: 100vh;
      position: relative;
      background: var(--bg-base);
      padding-bottom: 108px;
      overflow: hidden;
    }

    /* 上半部二次元氛圍背景 + 底部白霧漸層融合（可替換為你的圖片網址或 /static/bg.jpg） */
    .hero-artwork {
      position: absolute;
      top: 0;
      left: 0;
      right: 0;
      height: 450px;
      background-image:
        linear-gradient(to bottom, rgba(255,255,255,0.16) 0%, rgba(255,255,255,0.06) 55%, rgba(246,247,251,0.92) 88%, #f6f7fb 100%),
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

    /* 頂部圓形浮動按鈕列 */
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
      border: 1px solid rgba(255, 255, 255, 0.96);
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
      background: rgba(255, 255, 255, 0.68);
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

    /* 中間毛玻璃網格投幣面板 */
    .glass-grid-panel {
      background: rgba(255, 255, 255, 0.58);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      border: 1px solid rgba(255, 255, 255, 0.8);
      border-radius: 24px;
      padding: 14px;
      box-shadow: var(--shadow-soft);
      margin-bottom: 8px;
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
      background: rgba(255, 255, 255, 0.88);
      color: #374151;
    }
    .machine-pill.online {
      color: #15803d;
      background: rgba(220, 252, 231, 0.92);
    }
    .machine-pill.offline {
      color: #b91c1c;
      background: rgba(254, 226, 226, 0.92);
    }

    .coin-grid {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 10px;
    }

    .coin-slot-btn {
      aspect-ratio: 1.15 / 1;
      border-radius: 20px;
      border: 1.5px solid rgba(255, 255, 255, 0.92);
      background: linear-gradient(145deg, rgba(255,255,255,0.8), rgba(244,240,255,0.55));
      box-shadow: inset 0 2px 6px rgba(255,255,255,0.85), 0 4px 12px rgba(31, 38, 66, 0.06);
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
      background: rgba(255, 255, 255, 0.95);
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

    /* 下半部白色圓角看板卡 */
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

    .tab-section {
      display: none;
    }
    .tab-section.active {
      display: block;
    }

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

    /* 底部懸浮膠囊導航列 */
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
      border: 1px solid rgba(255, 255, 255, 0.92);
      display: flex;
      align-items: center;
      justify-content: space-around;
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
      max-width: 90%;
      text-align: center;
    }
    .toast.show {
      opacity: 1;
    }
  </style>
</head>
<body>
  <div class="app-shell">
    <div class="hero-artwork"></div>

    <div class="content-wrap">
      <!-- 頂部浮動圓形按鈕 -->
      <div class="top-bar">
        <button class="circle-btn" onclick="refreshAll()" title="重新整理機台狀態">
          <span id="topStatusDot" class="status-dot"></span>
        </button>
        <div class="top-right-group">
          <button class="circle-btn" onclick="switchTab('topup')" title="點數儲值">✏️</button>
          <button class="circle-btn" onclick="switchTab('account')" title="帳號與管理">⚙️</button>
        </div>
      </div>

      <!-- 主分頁：首頁 -->
      <div id="tab-home" class="tab-section active">
        <div class="profile-row">
          <div class="avatar-col">
            <div class="avatar-ring">
              <img src="https://images.unsplash.com/photo-1618336753974-aae8e04506aa?auto=format&fit=crop&w=300&q=80" alt="Avatar" />
            </div>
            <div class="id-badge" id="userIdBadge">ID --</div>
          </div>

          <div class="glass-profile-card">
            <div class="qr-corner-icon" onclick="refreshAll()" title="同步狀態">⊞</div>
            <div style="font-size: 12px; color: #4b5563;">👤</div>
            <div class="user-title-line" id="displayUsername">未登入社員</div>
            <a class="verify-link" id="verifyStatusLink" onclick="switchTab('account')">(點擊登入 / 註冊帳號)</a>

            <div class="wallet-line">
              <span>💳</span>
              <span id="walletBalance">0</span>
              <span class="wallet-bonus" id="walletBonus">+0</span>
              <span>P</span>
            </div>

            <div class="ticket-line">
              🎟️ 可投 <strong id="availableCredits">0</strong> 道，NDHU PIYAN研究社 (<a onclick="switchTab('topup')">儲值</a>)
            </div>
          </div>
        </div>

        <!-- 中間毛玻璃網格投幣面板 -->
        <div class="glass-grid-panel">
          <div class="panel-header">
            <span class="panel-title">🎮 手台快捷投幣</span>
            <span class="machine-pill" id="machineStatusPill">偵測機台中...</span>
          </div>

          <div class="coin-grid" id="coinGrid">
            <button class="coin-slot-btn" onclick="insertCredit(1)">
              <span class="slot-main">投 1 道</span>
              <span class="slot-sub">-__COST__ P</span>
            </button>
            <button class="coin-slot-btn" onclick="insertCredit(2)">
              <span class="slot-main">投 2 道</span>
              <span class="slot-sub">-__COST2__ P</span>
            </button>
            <button class="coin-slot-btn" onclick="insertCredit(3)">
              <span class="slot-main">投 3 道</span>
              <span class="slot-sub">-__COST3__ P</span>
            </button>
            <button class="coin-slot-btn" onclick="switchTab('topup')">
              <span class="slot-main">➕ 儲值</span>
              <span class="slot-sub">兌換點數</span>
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

        <!-- 下半部白色圓角看板卡 -->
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
                <div class="progress-fill" id="pointBar" style="width: 20%; background: #60a5fa;"></div>
              </div>
              <div class="sub-stat-line" style="margin-bottom: 0;">
                <span>🎁 待發送投幣佇列</span>
                <span style="color: #f59e0b;" id="queueStatText">0 道</span>
              </div>
            </div>

            <div class="meta-list">
              <div>🎁 單價：<strong>__COST__ P / 道</strong>（開機前 2 道社團福利）</div>
              <div>📅 回報：<span id="machineLastSeen">尚未回報</span></div>
              <div>🔄 據點：NDHU PIYAN研究社</div>
            </div>
          </div>
        </div>
      </div>

      <!-- 分頁：交易紀錄 -->
      <div id="tab-logs" class="tab-section">
        <div class="white-card">
          <h3>📜 點數與投幣紀錄</h3>
          <div id="logListContainer">
            <div style="color:#6b7280; font-size:13px;">請先登入以查看個人紀錄</div>
          </div>
        </div>
      </div>

      <!-- 分頁：儲值 / 兌換 -->
      <div id="tab-topup" class="tab-section">
        <div class="white-card">
          <h3>💳 兌換點數序號</h3>
          <div class="input-group">
            <label>輸入序號（例如：PIYAN50、WELCOME30、MAIMAI100）</label>
            <input type="text" id="redeemCodeInput" placeholder="輸入兌換碼" />
          </div>
          <button class="primary-btn" onclick="submitRedeem()">確認兌換</button>
        </div>

        <div class="white-card">
          <h3>🛠️ 幹部快速加點 / 產生序號</h3>
          <div class="input-group">
            <label>管理員密鑰（ADMIN_KEY）</label>
            <input type="password" id="adminKeyInput" placeholder="輸入管理員密鑰" />
          </div>
          <div class="input-group">
            <label>目標社員帳號</label>
            <input type="text" id="adminTargetUser" placeholder="例如：MoonMaple0324" />
          </div>
          <div class="input-group">
            <label>加點數量（可填負數扣點）</label>
            <input type="number" id="adminPointsInput" value="50" />
          </div>
          <button class="primary-btn" style="background: linear-gradient(135deg, #2563eb, #38bdf8); box-shadow: 0 6px 16px rgba(37, 99, 235, 0.25);" onclick="submitAdminGrant()">執行加點</button>
        </div>
      </div>

      <!-- 分頁：帳號 -->
      <div id="tab-account" class="tab-section">
        <div class="white-card">
          <h3>👤 社員帳號登入 / 註冊</h3>
          <div class="input-group">
            <label>社員帳號</label>
            <input type="text" id="authUsername" placeholder="輸入帳號" />
          </div>
          <div class="input-group">
            <label>密碼</label>
            <input type="password" id="authPassword" placeholder="輸入密碼" />
          </div>
          <div style="display:flex; gap:10px;">
            <button class="primary-btn" onclick="doAuth('/api/login')">登入</button>
            <button class="primary-btn" style="background: linear-gradient(135deg, #2563eb, #60a5fa); box-shadow:none;" onclick="doAuth('/api/register')">註冊</button>
          </div>
          <button class="primary-btn" style="margin-top:10px; background:#e2e8f0; color:#334155; box-shadow:none;" onclick="doLogout()">登出帳號</button>
        </div>
      </div>
    </div>

    <!-- 底部懸浮膠囊導航列 -->
    <div class="bottom-nav-wrap">
      <div class="bottom-pill">
        <button class="nav-btn" onclick="switchTab('home')" title="首頁與投幣">🎮</button>
        <button class="nav-btn" onclick="switchTab('logs')" title="交易紀錄">📅</button>
        <button class="nav-center-fab" onclick="switchTab('home')" title="首頁">🏠</button>
        <button class="nav-btn" onclick="switchTab('topup')" title="儲值與加點">🎁</button>
        <button class="nav-btn" onclick="switchTab('account')" title="帳號">🖼️</button>
      </div>
    </div>
  </div>

  <div id="toast" class="toast"></div>

  <script>
    const COST_PER_CREDIT = __COST__;

    function showToast(msg) {
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.classList.add("show");
      setTimeout(() => el.classList.remove("show"), 2500);
    }

    function switchTab(name) {
      document.querySelectorAll(".tab-section").forEach(el => el.classList.remove("active"));
      const target = document.getElementById("tab-" + name);
      if (target) target.classList.add("active");
      if (name === "logs") loadLogs();
    }

    async function refreshAll() {
      try {
        const stRes = await fetch("/api/machine/status");
        const stData = await stRes.json();
        const isOnline = Boolean(stData.online);

        const dot = document.getElementById("topStatusDot");
        const pill = document.getElementById("machineStatusPill");
        const onlineBar = document.getElementById("onlineBar");
        const lastSeen = document.getElementById("machineLastSeen");

        dot.className = "status-dot " + (isOnline ? "online" : "offline");
        pill.className = "machine-pill " + (isOnline ? "online" : "offline");
        pill.textContent = isOnline
          ? (stData.game_running ? "● 舞萌運行中" : "● 橋接在線中")
          : "○ 機台離線";
        onlineBar.style.width = isOnline ? (stData.game_running ? "100%" : "65%") : "15%";
        onlineBar.style.background = isOnline
          ? "linear-gradient(90deg, #4ade80, #22c55e)"
          : "#cbd5e1";
        lastSeen.textContent = stData.last_seen_text || "尚未回報";

        const slotBtns = document.querySelectorAll("#coinGrid .coin-slot-btn");
        [0, 1, 2].forEach(idx => {
          if (slotBtns[idx]) slotBtns[idx].disabled = !isOnline;
        });
      } catch (e) {
        console.error(e);
      }

      try {
        const meRes = await fetch("/api/me");
        const meData = await meRes.json();
        if (meData.ok && meData.user) {
          const u = meData.user;
          const bal = Number(u.balance || 0);
          const bonus = Number(u.bonus || 0);
          document.getElementById("displayUsername").textContent = u.username;
          document.getElementById("userIdBadge").textContent = "ID " + u.id;
          document.getElementById("verifyStatusLink").textContent = "(已登入 · 點擊切換帳號)";
          document.getElementById("walletBalance").textContent = bal;
          document.getElementById("walletBonus").textContent = (bonus >= 0 ? "+" : "") + bonus;
          document.getElementById("miniPointText").textContent = bal + " P";
          document.getElementById("availableCredits").textContent = Math.floor(bal / COST_PER_CREDIT);
          document.getElementById("pointBar").style.width = Math.min(100, (bal / 300) * 100) + "%";
          document.getElementById("queueStatText").textContent = (meData.pending_credits || 0) + " 道";
        } else {
          document.getElementById("displayUsername").textContent = "未登入社員";
          document.getElementById("userIdBadge").textContent = "ID --";
          document.getElementById("verifyStatusLink").textContent = "(點擊登入 / 註冊帳號)";
          document.getElementById("walletBalance").textContent = "0";
          document.getElementById("walletBonus").textContent = "+0";
          document.getElementById("miniPointText").textContent = "0 P";
          document.getElementById("availableCredits").textContent = "0";
          document.getElementById("queueStatText").textContent = "0 道";
        }
      } catch (e) {
        console.error(e);
      }
    }

    async function insertCredit(credits) {
      const needPts = credits * COST_PER_CREDIT;
      try {
        const res = await fetch("/api/insert_coin", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ credits })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          showToast(`✅ 已投 ${credits} 道（扣除 ${needPts} P），等待手台送出 F1！`);
          refreshAll();
        } else {
          showToast("❌ " + (data.error || "投幣失敗"));
        }
      } catch (e) {
        showToast("❌ 網路連線失敗");
      }
    }

    async function doAuth(endpoint) {
      const username = document.getElementById("authUsername").value.trim();
      const password = document.getElementById("authPassword").value.trim();
      if (!username || !password) return showToast("請填寫帳號與密碼");
      try {
        const res = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username, password })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          showToast("✅ " + (data.message || "操作成功"));
          document.getElementById("authPassword").value = "";
          switchTab("home");
          refreshAll();
        } else {
          showToast("❌ " + (data.error || "操作失敗"));
        }
      } catch (e) {
        showToast("❌ 連線失敗");
      }
    }

    async function doLogout() {
      await fetch("/api/logout", { method: "POST" });
      showToast("已登出帳號");
      switchTab("home");
      refreshAll();
    }

    async function submitRedeem() {
      const code = document.getElementById("redeemCodeInput").value.trim().toUpperCase();
      if (!code) return showToast("請輸入兌換碼");
      try {
        const res = await fetch("/api/redeem", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          showToast(`🎉 兌換成功！獲得 +${data.points} P`);
          document.getElementById("redeemCodeInput").value = "";
          switchTab("home");
          refreshAll();
        } else {
          showToast("❌ " + (data.error || "兌換失敗"));
        }
      } catch (e) {
        showToast("❌ 連線失敗");
      }
    }

    async function submitAdminGrant() {
      const admin_key = document.getElementById("adminKeyInput").value.trim();
      const username = document.getElementById("adminTargetUser").value.trim();
      const points = parseInt(document.getElementById("adminPointsInput").value, 10);
      if (!admin_key || !username || isNaN(points)) {
        return showToast("請完整填寫管理員密鑰、帳號與點數");
      }
      try {
        const res = await fetch("/api/admin/grant", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ admin_key, username, points })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          showToast(`✅ 已為 ${username} 調整 ${points >= 0 ? "+" : ""}${points} P`);
          refreshAll();
        } else {
          showToast("❌ " + (data.error || "加點失敗"));
        }
      } catch (e) {
        showToast("❌ 連線失敗");
      }
    }

    async function loadLogs() {
      const box = document.getElementById("logListContainer");
      try {
        const res = await fetch("/api/logs");
        const data = await res.json();
        if (!res.ok || !data.ok) {
          box.innerHTML = `<div style="color:#6b7280; font-size:13px;">${data.error || "請先登入以查看紀錄"}</div>`;
          return;
        }
        const rows = data.logs || [];
        if (!rows.length) {
          box.innerHTML = `<div style="color:#6b7280; font-size:13px;">目前尚無交易紀錄</div>`;
          return;
        }
        box.innerHTML = rows.map(r => `
          <div class="log-item">
            <div>
              <div style="font-weight:700;">${r.action} · ${r.detail}</div>
              <div style="font-size:11px; color:#9ca3af;">${r.created_at}</div>
            </div>
            <div style="font-weight:700; color:${r.amount >= 0 ? "#16a34a" : "#ef4444"};">
              ${r.amount >= 0 ? "+" : ""}${r.amount} P
            </div>
          </div>
        `).join("");
      } catch (e) {
        box.innerHTML = `<div style="color:#6b7280; font-size:13px;">讀取紀錄失敗</div>`;
      }
    }

    refreshAll();
    setInterval(refreshAll, 15000);
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    html = (
        INDEX_HTML.replace("__COST__", str(COST_PER_CREDIT))
        .replace("__COST2__", str(COST_PER_CREDIT * 2))
        .replace("__COST3__", str(COST_PER_CREDIT * 3))
    )
    return render_template_string(html)


@app.route("/api/register", methods=["POST"])
def api_register():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    if len(username) < 2 or len(password) < 4:
        return jsonify({"ok": False, "error": "帳號至少 2 字元、密碼至少 4 字元"}), 400

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE username = ?", (username,))
    if cur.fetchone():
        conn.close()
        return jsonify({"ok": False, "error": "此帳號已被註冊"}), 409

    ts = now_str()
    init_bonus = 30
    cur.execute(
        """
        INSERT INTO users (username, password_hash, balance, bonus, is_admin, created_at)
        VALUES (?, ?, ?, ?, 0, ?)
        """,
        (username, generate_password_hash(password), init_bonus, init_bonus, ts),
    )
    user_id = cur.lastrowid
    cur.execute(
        """
        INSERT INTO transactions (user_id, action, amount, detail, created_at)
        VALUES (?, '新社員註冊禮', ?, '註冊贈送初始點數', ?)
        """,
        (user_id, init_bonus, ts),
    )
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "message": f"註冊成功，已贈送 {init_bonus} P！"})


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE username = ?", (username,))
    user = cur.fetchone()
    if not user or not check_password_hash(user["password_hash"], password):
        conn.close()
        return jsonify({"ok": False, "error": "帳號或密碼錯誤"}), 401

    token = secrets.token_hex(24)
    expires_at = time.time() + 86400 * 14
    cur.execute(
        "INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)",
        (token, user["id"], expires_at),
    )
    conn.commit()
    conn.close()

    resp = make_response(jsonify({"ok": True, "message": f"歡迎回來，{username}！"}))
    resp.set_cookie("session_token", token, max_age=86400 * 14, httponly=True, samesite="Lax")
    return resp


@app.route("/api/logout", methods=["POST"])
def api_logout():
    token = request.cookies.get("session_token")
    if token:
        conn = get_db()
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
        conn.close()
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie("session_token")
    return resp


@app.route("/api/me")
def api_me():
    user = get_current_user()
    if not user:
        return jsonify({"ok": False, "user": None})

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT COALESCE(SUM(credits), 0) AS pending FROM coin_queue WHERE user_id = ? AND status = 'pending'",
        (user["id"],),
    )
    pending = int(cur.fetchone()["pending"] or 0)
    conn.close()

    return jsonify({
        "ok": True,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "balance": user["balance"],
            "bonus": user["bonus"],
            "is_admin": bool(user["is_admin"]),
        },
        "pending_credits": pending,
    })


@app.route("/api/insert_coin", methods=["POST"])
@login_required
def api_insert_coin():
    data = request.get_json(silent=True) or {}
    try:
        credits = int(data.get("credits", 1))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "道數格式錯誤"}), 400

    if credits < 1 or credits > 10:
        return jsonify({"ok": False, "error": "單次投幣道數需介於 1～10 道"}), 400

    st = get_machine_status()
    if not st["online"]:
        return jsonify({"ok": False, "error": "機台目前離線，無法投幣"}), 400

    cost = credits * COST_PER_CREDIT
    user = request.current_user
    ts = now_str()

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT balance FROM users WHERE id = ?", (user["id"],))
    row = cur.fetchone()
    current_bal = int(row["balance"] if row else 0)

    if current_bal < cost:
        conn.close()
        return jsonify({"ok": False, "error": f"點數不足（需要 {cost} P，目前 {current_bal} P）"}), 400

    new_bal = current_bal - cost
    cur.execute("UPDATE users SET balance = ? WHERE id = ?", (new_bal, user["id"]))
    cur.execute(
        """
        INSERT INTO coin_queue (user_id, credits, status, created_at)
        VALUES (?, ?, 'pending', ?)
        """,
        (user["id"], credits, ts),
    )
    cur.execute(
        """
        INSERT INTO transactions (user_id, action, amount, detail, created_at)
        VALUES (?, '手台投幣', ?, ?, ?)
        """,
        (user["id"], -cost, f"投幣 {credits} 道", ts),
    )
    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "credits": credits,
        "cost": cost,
        "balance": new_bal,
    })


@app.route("/api/redeem", methods=["POST"])
@login_required
def api_redeem():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    if not code:
        return jsonify({"ok": False, "error": "請輸入兌換碼"}), 400

    user = request.current_user
    ts = now_str()

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM redeem_codes WHERE code = ?", (code,))
    rc = cur.fetchone()
    if not rc:
        conn.close()
        return jsonify({"ok": False, "error": "找不到此兌換碼"}), 404
    if rc["used_by"] is not None:
        conn.close()
        return jsonify({"ok": False, "error": "此兌換碼已被使用"}), 400

    pts = int(rc["points"])
    cur.execute(
        "UPDATE redeem_codes SET used_by = ?, used_at = ? WHERE code = ?",
        (user["id"], ts, code),
    )
    cur.execute(
        "UPDATE users SET balance = balance + ?, bonus = bonus + ? WHERE id = ?",
        (pts, pts, user["id"]),
    )
    cur.execute(
        """
        INSERT INTO transactions (user_id, action, amount, detail, created_at)
        VALUES (?, '序號儲值', ?, ?, ?)
        """,
        (user["id"], pts, f"兌換碼 {code}", ts),
    )
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "points": pts})


@app.route("/api/admin/grant", methods=["POST"])
def api_admin_grant():
    data = request.get_json(silent=True) or {}
    admin_key = (data.get("admin_key") or "").strip()
    username = (data.get("username") or "").strip()
    try:
        points = int(data.get("points", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "點數必須為整數"}), 400

    if admin_key != ADMIN_KEY:
        return jsonify({"ok": False, "error": "管理員密鑰錯誤"}), 403
    if not username or points == 0:
        return jsonify({"ok": False, "error": "請輸入有效帳號與非零點數"}), 400

    ts = now_str()
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE username = ?", (username,))
    target = cur.fetchone()
    if not target:
        conn.close()
        return jsonify({"ok": False, "error": "找不到目標社員"}), 404

    cur.execute("UPDATE users SET balance = balance + ? WHERE id = ?", (points, target["id"]))
    cur.execute(
        """
        INSERT INTO transactions (user_id, action, amount, detail, created_at)
        VALUES (?, '幹部調點', ?, '管理員後台調整點數', ?)
        """,
        (target["id"], points, ts),
    )
    conn.commit()
    conn.close()

    return jsonify({"ok": True})


@app.route("/api/logs")
@login_required
def api_logs():
    user = request.current_user
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT action, amount, detail, created_at
        FROM transactions
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT 30
        """,
        (user["id"],),
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return jsonify({"ok": True, "logs": rows})


# ============================
# 給本機 mai_bridge.py 呼叫的介面
# ============================

@app.route("/api/machine/heartbeat", methods=["POST"])
def api_machine_heartbeat():
    data = request.get_json(silent=True) or {}
    machine_name = (data.get("machine_name") or "NDHU PIYAN 手台 #1").strip()
    game_running = 1 if data.get("game_running", True) else 0
    ts_now = time.time()

    conn = get_db()
    conn.execute(
        """
        UPDATE machine_heartbeat
        SET machine_name = ?, game_running = ?, last_seen = ?
        WHERE id = 1
        """,
        (machine_name, game_running, ts_now),
    )
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "server_time": ts_now})


@app.route("/api/machine/status")
def api_machine_status():
    return jsonify(get_machine_status())


@app.route("/api/pull_credits", methods=["GET", "POST"])
def api_pull_credits():
    """本機橋接程式定時拉取待投幣道數"""
    ts = now_str()
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, credits FROM coin_queue WHERE status = 'pending' ORDER BY id ASC")
    rows = cur.fetchall()
    total_credits = sum(int(r["credits"]) for r in rows)
    ids = [int(r["id"]) for r in rows]

    if ids:
        placeholders = ",".join("?" for _ in ids)
        cur.execute(
            f"UPDATE coin_queue SET status = 'pulled', pulled_at = ? WHERE id IN ({placeholders})",
            [ts, *ids],
        )
        conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "credits": total_credits,
        "pulled_count": len(ids),
    })


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
