import ctypes
import hashlib
import os
import secrets
import sqlite3
import threading
import time
from flask import Flask, Response, jsonify, render_template_string, request

app = Flask(__name__)

# ==================== 核心設定 ====================
DB_PATH = os.environ.get("DB_PATH", "x50_pay_accounts.db")
UNIT_PRICE = 10  # 一道十元：10 點 = 1 次 F1
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "ndhu_admin_2026")  # 管理員後台與加值金鑰（建議改掉）
PAY_TOKEN = os.environ.get("PAY_TOKEN", "my_secret_token_123")  # 相容舊 /pay 端點金鑰
KEY_COOLDOWN = 0.15  # 連投多道時每次 F1 間隔（秒）

# Windows 專屬鍵盤按鍵設定（僅在 Windows 載入 user32，Linux / Render 會安全略過）
IS_WINDOWS = os.name == "nt"
VK_F1 = 0x70
KEYEVENTF_KEYUP = 0x0002
user32 = ctypes.WinDLL("user32", use_last_error=True) if IS_WINDOWS else None
key_lock = threading.Lock()


def press_f1_once():
    if not IS_WINDOWS or user32 is None:
        return
    user32.keybd_event(VK_F1, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_F1, 0, KEYEVENTF_KEYUP, 0)


def trigger_credits(credits_count: int) -> bool:
    count = max(0, int(credits_count))
    if count == 0:
        return True
    if not IS_WINDOWS or user32 is None:
        # 雲端 Linux 環境無法直接模擬本機 Windows F1
        return False
    with key_lock:
        for _ in range(count):
            press_f1_once()
            time.sleep(KEY_COOLDOWN)
    return True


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


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                nickname TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                balance INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                action TEXT NOT NULL,
                delta INTEGER NOT NULL,
                note TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # 預設測試帳號：帳號 ndhu01，密碼 1234，初始點數 0
        conn.execute("""
            INSERT OR IGNORE INTO users (user_id, nickname, password_hash, balance)
            VALUES (?, ?, ?, 0)
        """, ("ndhu01", "測試社員", hash_password("1234")))
        conn.commit()


# 確保 Gunicorn（Render）或直接執行時都會先建立資料表
init_db()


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
    with get_db() as conn:
        row = conn.execute("""
            SELECT u.user_id, u.nickname, u.balance
            FROM sessions s
            JOIN users u ON s.user_id = u.user_id
            WHERE s.token = ?
        """, (auth_token,)).fetchone()
        return dict(row) if row else None


# ==================== PWA 支援 ====================
MANIFEST_JSON = """{
  "name": "NDHU 舞萌點數錢包",
  "short_name": "舞萌Pay",
  "start_url": "/",
  "display": "standalone",
  "background_color": "#0f1117",
  "theme_color": "#00b894",
  "icons": [
    {
      "src": "/icon.svg",
      "sizes": "any",
      "type": "image/svg+xml"
    }
  ]
}"""

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <rect width="128" height="128" rx="28" fill="#00b894"/>
  <circle cx="64" cy="64" r="38" fill="#0f1117"/>
  <text x="64" y="75" font-size="36" font-family="sans-serif" font-weight="bold" fill="#55efc4" text-anchor="middle">PAY</text>
</svg>"""


@app.route("/manifest.json")
def manifest():
    return Response(MANIFEST_JSON, mimetype="application/manifest+json")


@app.route("/icon.svg")
def icon():
    return Response(ICON_SVG, mimetype="image/svg+xml")


# ==================== 前端介面 ====================
MAIN_HTML = """
<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
  <meta name="theme-color" content="#00b894">
  <link rel="manifest" href="/manifest.json">
  <link rel="icon" href="/icon.svg">
  <title>NDHU 舞萌點數帳號系統</title>
  <style>
    :root {
      --bg: #0f1117;
      --card: #191d27;
      --card2: #222836;
      --accent: #00b894;
      --accent-hover: #00a383;
      --blue: #3b82f6;
      --warn: #f59e0b;
      --danger: #ef4444;
      --text: #f3f4f6;
      --muted: #9ca3af;
      --border: #2d3548;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans TC", sans-serif;
      background: var(--bg);
      color: var(--text);
      padding-bottom: 56px;
    }
    .app-wrap {
      max-width: 520px;
      margin: 0 auto;
      padding: 16px;
    }
    .topbar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 14px;
    }
    .brand { font-size: 19px; font-weight: 800; }
    .badge {
      font-size: 12px;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(0, 184, 148, 0.15);
      color: #55efc4;
      border: 1px solid rgba(0, 184, 148, 0.35);
    }
    .tabs {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
      background: var(--card);
      padding: 6px;
      border-radius: 14px;
      border: 1px solid var(--border);
      margin-bottom: 16px;
    }
    .tab-btn {
      padding: 10px;
      border: none;
      border-radius: 10px;
      background: transparent;
      color: var(--muted);
      font-weight: 700;
      font-size: 15px;
      cursor: pointer;
    }
    .tab-btn.active { background: var(--accent); color: #071310; }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 18px;
      margin-bottom: 14px;
    }
    .card-title {
      font-size: 15px;
      font-weight: 700;
      color: var(--muted);
      margin-bottom: 10px;
    }
    .auth-switch {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
      margin-bottom: 10px;
    }
    .auth-mode-btn {
      padding: 9px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--card2);
      color: var(--muted);
      font-weight: 700;
      cursor: pointer;
    }
    .auth-mode-btn.active {
      border-color: var(--blue);
      color: #fff;
      background: rgba(59, 130, 246, 0.22);
    }
    .balance-box {
      background: linear-gradient(135deg, rgba(0,184,148,0.18), rgba(59,130,246,0.14));
      border: 1px solid rgba(85,239,196,0.25);
      border-radius: 14px;
      padding: 16px;
      margin: 12px 0;
    }
    .balance-num {
      font-size: 36px;
      font-weight: 900;
      color: #55efc4;
      line-height: 1.1;
    }
    .sub-text { font-size: 13px; color: var(--muted); margin-top: 6px; }
    label {
      display: block;
      font-size: 13px;
      color: var(--muted);
      margin-top: 10px;
      margin-bottom: 4px;
    }
    input, select, button.action-btn {
      width: 100%;
      padding: 12px 14px;
      border-radius: 11px;
      border: 1px solid var(--border);
      font-size: 15px;
    }
    input, select { background: var(--card2); color: var(--text); }
    button.action-btn {
      border: none;
      font-weight: 800;
      cursor: pointer;
      margin-top: 10px;
      color: #fff;
      background: var(--accent);
    }
    button.action-btn:hover { background: var(--accent-hover); }
    .btn-blue { background: var(--blue) !important; }
    .btn-gray { background: #374151 !important; }
    .grid-3 {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
      margin-top: 8px;
    }
    .grid-3 button.action-btn { margin-top: 0; padding: 12px 6px; font-size: 14px; }
    .toast {
      margin-top: 12px;
      padding: 12px;
      border-radius: 11px;
      background: var(--card2);
      border-left: 4px solid var(--accent);
      font-size: 14px;
      white-space: pre-line;
      display: none;
    }
    .log-item {
      display: flex;
      justify-content: space-between;
      padding: 10px 0;
      border-bottom: 1px solid var(--border);
      font-size: 13px;
    }
    .log-item:last-child { border-bottom: none; }
    .pos { color: #55efc4; font-weight: 700; }
    .neg { color: #fca5a5; font-weight: 700; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
    th, td { padding: 8px 6px; border-bottom: 1px solid var(--border); text-align: left; }
    th { color: var(--muted); }
    .hidden { display: none; }
    .qr-box {
      display: flex;
      flex-direction: column;
      align-items: center;
      background: #fff;
      color: #111827;
      padding: 16px;
      border-radius: 14px;
      margin-top: 12px;
    }
  </style>
</head>
<body>
<div class="app-wrap">
  <div class="topbar">
    <div class="brand">NDHU 舞萌 Pay</div>
    <div class="badge">一道 10 點 = F1</div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" id="tabClientBtn" onclick="switchTab('client')">社員帳號與投幣</button>
    <button class="tab-btn" id="tabAdminBtn" onclick="switchTab('admin')">管理員與共用 QR</button>
  </div>

  <!-- ==================== 客戶端 ==================== -->
  <div id="clientView">
    <!-- 未登入：登入 / 註冊 -->
    <div class="card" id="authCard">
      <div class="card-title">社員帳號登入 / 註冊</div>
      <div class="auth-switch">
        <button type="button" class="auth-mode-btn active" id="modeLoginBtn" onclick="setAuthMode('login')">登入帳號</button>
        <button type="button" class="auth-mode-btn" id="modeRegisterBtn" onclick="setAuthMode('register')">註冊新帳號</button>
      </div>

      <label>帳號 ID（英數或學號，例如 ndhu01）</label>
      <input id="authUid" placeholder="輸入帳號 ID" />

      <div id="registerFields" class="hidden">
        <label>社團暱稱</label>
        <input id="authNickname" placeholder="例如 小明" />
      </div>

      <label>密碼</label>
      <input id="authPassword" type="password" placeholder="輸入密碼" />

      <button class="action-btn btn-blue" id="authSubmitBtn" onclick="submitAuth()">登入</button>
      <div class="sub-text">測試帳號：<code>ndhu01</code> / 密碼：<code>1234</code>（初始 0 點）</div>
      <div id="authToast" class="toast"></div>
    </div>

    <!-- 已登入：錢包與投幣 -->
    <div id="walletSection" class="hidden">
      <div class="card">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <div class="card-title" style="margin-bottom:0;">我的點數錢包</div>
          <button class="action-btn btn-gray" style="width:auto; margin-top:0; padding:6px 12px; font-size:12px;" onclick="logout()">登出</button>
        </div>

        <div class="balance-box">
          <div id="walletUserInfo" style="font-size:14px; color:#d1fae5;">--</div>
          <div class="balance-num" id="walletBalance">-- 點</div>
          <div class="sub-text" id="walletMaxPlay">可投道數：-- 道</div>
        </div>

        <div class="card-title" style="margin-top:12px;">選擇投幣道數（立即送出 F1）</div>
        <div class="grid-3">
          <button class="action-btn" onclick="spendCredits(1)">投 1 道<br><span style="font-size:11px;font-weight:500;">-10 點</span></button>
          <button class="action-btn" onclick="spendCredits(2)">投 2 道<br><span style="font-size:11px;font-weight:500;">-20 點</span></button>
          <button class="action-btn btn-blue" onclick="spendCredits(3)">投 3 道<br><span style="font-size:11px;font-weight:500;">-30 點</span></button>
        </div>

        <button class="action-btn btn-gray" onclick="refreshWallet(true)">重新整理餘額</button>
        <div id="walletToast" class="toast"></div>
      </div>

      <div class="card">
        <div class="card-title">我的點數紀錄</div>
        <div id="walletLogs"><div class="sub-text">尚無紀錄</div></div>
      </div>
    </div>
  </div>

  <!-- ==================== 管理員端 ==================== -->
  <div id="adminView" class="hidden">
    <div class="card">
      <div class="card-title">共用掃碼入口 QR Code</div>
      <label>掃碼後開啟的網址（可改為 Tailscale IP 或公開網址）</label>
      <input id="qrTargetUrl" />
      <button class="action-btn btn-blue" onclick="renderQrCode()">更新共用 QR Code</button>
      <div class="qr-box">
        <canvas id="qrCanvas" width="220" height="220"></canvas>
        <div id="qrUrlLabel" style="font-size:12px; margin-top:8px; word-break:break-all; text-align:center;"></div>
      </div>
    </div>

    <div class="card">
      <div class="card-title">管理員登入</div>
      <label>管理員金鑰（ADMIN_TOKEN）</label>
      <input id="adminToken" type="password" placeholder="輸入管理員金鑰" />
      <button class="action-btn btn-blue" onclick="loadAdminDashboard()">載入後台</button>
      <div id="adminToast" class="toast"></div>
    </div>

    <div class="card">
      <div class="card-title">幫社員加值／扣點</div>
      <label>社員帳號 ID</label>
      <input id="topupUid" placeholder="例如 ndhu01" />
      <label>調整點數（例如 100 或 -10）</label>
      <input id="topupPoints" type="number" value="100" />
      <label>備註</label>
      <input id="topupNote" placeholder="例如 街口／悠遊付轉帳 100 元" />
      <button class="action-btn" onclick="submitTopup()">送出點數調整</button>
    </div>

    <div class="card">
      <div class="card-title">社員名單與餘額</div>
      <div id="adminUsers"><div class="sub-text">登入後顯示</div></div>
    </div>

    <div class="card">
      <div class="card-title">全體交易明細</div>
      <div id="adminLogs"><div class="sub-text">登入後顯示</div></div>
    </div>
  </div>
</div>

<!-- 輕量純前端 QR 產生器（零外部依賴，離線／校網皆可用） -->
<script>
function drawQrToCanvas(canvas, text) {
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  const matrix = buildSimpleQrMatrix(text);
  const n = matrix.length;
  const pad = 12;
  const cell = Math.max(2, Math.floor((Math.min(canvas.width, canvas.height) - pad * 2) / n));
  const offsetX = Math.floor((canvas.width - n * cell) / 2);
  const offsetY = Math.floor((canvas.height - n * cell) / 2);

  ctx.fillStyle = "#000000";
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (matrix[r][c]) {
        ctx.fillRect(offsetX + c * cell, offsetY + r * cell, cell, cell);
      }
    }
  }
}

function buildSimpleQrMatrix(text) {
  const bytes = new TextEncoder().encode(text || "http://100.81.180.13:5000");
  const size = 29;
  const totalDataCodewords = 55;
  const ecCodewords = 15;

  const bits = [];
  const pushBits = (val, len) => {
    for (let i = len - 1; i >= 0; i--) bits.push((val >> i) & 1);
  };

  pushBits(0b0100, 4);
  pushBits(bytes.length, 8);
  for (const b of bytes) pushBits(b, 8);

  const maxDataBits = totalDataCodewords * 8;
  const rem = Math.min(4, maxDataBits - bits.length);
  if (rem > 0) pushBits(0, rem);
  while (bits.length % 8 !== 0) bits.push(0);

  const dataCw = [];
  for (let i = 0; i < bits.length; i += 8) {
    let cw = 0;
    for (let j = 0; j < 8; j++) cw = (cw << 1) | bits[i + j];
    dataCw.push(cw);
  }
  const padBytes = [0xEC, 0x11];
  let pIdx = 0;
  while (dataCw.length < totalDataCodewords) {
    dataCw.push(padBytes[pIdx % 2]);
    pIdx++;
  }

  const rs = rsEncode(dataCw.slice(0, totalDataCodewords), ecCodewords);
  const allCw = dataCw.slice(0, totalDataCodewords).concat(rs);

  const grid = Array.from({ length: size }, () => Array(size).fill(null));
  const reserved = Array.from({ length: size }, () => Array(size).fill(false));

  const placeFinder = (topR, leftC) => {
    for (let r = -1; r <= 7; r++) {
      for (let c = -1; c <= 7; c++) {
        const rr = topR + r, cc = leftC + c;
        if (rr < 0 || rr >= size || cc < 0 || cc >= size) continue;
        reserved[rr][cc] = true;
        const inBox = r >= 0 && r <= 6 && c >= 0 && c <= 6;
        const border = r === 0 || r === 6 || c === 0 || c === 6;
        const center = r >= 2 && r <= 4 && c >= 2 && c <= 4;
        grid[rr][cc] = inBox && (border || center) ? 1 : 0;
      }
    }
  };

  placeFinder(0, 0);
  placeFinder(0, size - 7);
  placeFinder(size - 7, 0);

  for (let r = 20; r <= 24; r++) {
    for (let c = 20; c <= 24; c++) {
      reserved[r][c] = true;
      const dist = Math.max(Math.abs(r - 22), Math.abs(c - 22));
      grid[r][c] = (dist === 2 || dist === 0) ? 1 : 0;
    }
  }

  for (let i = 8; i < size - 8; i++) {
    reserved[6][i] = reserved[i][6] = true;
    grid[6][i] = (i % 2 === 0) ? 1 : 0;
    grid[i][6] = (i % 2 === 0) ? 1 : 0;
  }

  reserved[size - 8][8] = true;
  grid[size - 8][8] = 1;

  for (let i = 0; i < 9; i++) {
    if (i < size) { reserved[8][i] = true; reserved[i][8] = true; }
  }
  for (let i = 0; i < 8; i++) {
    reserved[8][size - 1 - i] = true;
    reserved[size - 1 - i][8] = true;
  }

  const outBits = [];
  for (const cw of allCw) {
    for (let b = 7; b >= 0; b--) outBits.push((cw >> b) & 1);
  }

  let bitPtr = 0;
  let upward = true;
  for (let col = size - 1; col >= 1; col -= 2) {
    if (col === 6) col = 5;
    for (let count = 0; count < size; count++) {
      const r = upward ? (size - 1 - count) : count;
      for (let dc = 0; dc >= -1; dc--) {
        const c = col + dc;
        if (!reserved[r][c]) {
          let val = bitPtr < outBits.length ? outBits[bitPtr++] : 0;
          if ((r + c) % 2 === 0) val ^= 1;
          grid[r][c] = val;
        }
      }
    }
    upward = !upward;
  }

  const fmtBits = calcFormatBits(0b01, 0);
  for (let i = 0; i < 15; i++) {
    const bit = (fmtBits >> (14 - i)) & 1;
    if (i < 6) grid[8][i] = bit;
    else if (i === 6) grid[8][7] = bit;
    else if (i === 7) grid[8][8] = bit;
    else if (i === 8) grid[7][8] = bit;
    else grid[14 - i][8] = bit;

    if (i < 8) grid[8][size - 1 - i] = bit;
    else grid[size - 15 + i][8] = bit;
  }

  return grid.map(row => row.map(v => Boolean(v)));
}

function gfMul(a, b) {
  let res = 0;
  while (b > 0) {
    if (b & 1) res ^= a;
    a <<= 1;
    if (a & 0x100) a ^= 0x11d;
    b >>= 1;
  }
  return res;
}

function rsEncode(data, ecLen) {
  let gen = [1];
  for (let i = 0; i < ecLen; i++) {
    let alpha = 1;
    for (let k = 0; k < i; k++) {
      alpha <<= 1;
      if (alpha & 0x100) alpha ^= 0x11d;
    }
    const nextGen = new Array(gen.length + 1).fill(0);
    for (let r = 0; r < gen.length; r++) {
      nextGen[r] ^= gen[r];
      nextGen[r + 1] ^= gfMul(gen[r], alpha);
    }
    gen = nextGen;
  }
  const msg = data.concat(new Array(ecLen).fill(0));
  for (let i = 0; i < data.length; i++) {
    const coef = msg[i];
    if (coef !== 0) {
      for (let j = 0; j < gen.length; j++) {
        msg[i + j] ^= gfMul(gen[j], coef);
      }
    }
  }
  return msg.slice(data.length);
}

function calcFormatBits(ecLevel, mask) {
  let data = (ecLevel << 3) | mask;
  let rem = data << 10;
  const poly = 0x537;
  for (let i = 14; i >= 10; i--) {
    if ((rem >> i) & 1) rem ^= poly << (i - 10);
  }
  return ((data << 10) | rem) ^ 0x5412;
}
</script>

<script>
const KEY_SESSION = "ndhu_x50_session";
const KEY_ADMIN = "ndhu_x50_admin";
const KEY_QR_URL = "ndhu_x50_qr_url";
let authMode = "login";

function setAuthMode(mode) {
  authMode = mode;
  document.getElementById("modeLoginBtn").classList.toggle("active", mode === "login");
  document.getElementById("modeRegisterBtn").classList.toggle("active", mode === "register");
  document.getElementById("registerFields").classList.toggle("hidden", mode !== "register");
  document.getElementById("authSubmitBtn").textContent = mode === "login" ? "登入" : "註冊並登入";
}

function switchTab(tab) {
  const isClient = tab === "client";
  document.getElementById("clientView").classList.toggle("hidden", !isClient);
  document.getElementById("adminView").classList.toggle("hidden", isClient);
  document.getElementById("tabClientBtn").classList.toggle("active", isClient);
  document.getElementById("tabAdminBtn").classList.toggle("active", !isClient);
  if (!isClient) {
    renderQrCode();
    if (document.getElementById("adminToken").value.trim()) loadAdminDashboard();
  }
}

function showToast(elId, msg, isError = false) {
  const el = document.getElementById(elId);
  el.style.display = "block";
  el.style.borderLeftColor = isError ? "#ef4444" : "#00b894";
  el.textContent = msg;
}

function renderLogs(containerId, logs) {
  const el = document.getElementById(containerId);
  if (!logs || logs.length === 0) {
    el.innerHTML = '<div class="sub-text">尚無紀錄</div>';
    return;
  }
  el.innerHTML = logs.map(l => {
    const sign = l.delta >= 0 ? "+" : "";
    const cls = l.delta >= 0 ? "pos" : "neg";
    return `<div class="log-item"><div><strong>${l.user_id}</strong> · ${l.note || l.action}<div class="sub-text">${l.created_at}</div></div><div class="${cls}">${sign}${l.delta} 點</div></div>`;
  }).join("");
}

async function submitAuth() {
  const uid = document.getElementById("authUid").value.trim();
  const pw = document.getElementById("authPassword").value;
  const nick = document.getElementById("authNickname").value.trim();
  const endpoint = authMode === "login" ? "/api/auth/login" : "/api/auth/register";
  const payload = authMode === "login"
    ? { user_id: uid, password: pw }
    : { user_id: uid, password: pw, nickname: nick };

  const res = await fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
  const data = await res.json();
  if (!res.ok) return showToast("authToast", data.error || "操作失敗", true);

  localStorage.setItem(KEY_SESSION, data.session_token);
  document.getElementById("authPassword").value = "";
  await refreshWallet(false);
}

function logout() {
  localStorage.removeItem(KEY_SESSION);
  document.getElementById("walletSection").classList.add("hidden");
  document.getElementById("authCard").classList.remove("hidden");
}

async function refreshWallet(showFeedback = false) {
  const token = localStorage.getItem(KEY_SESSION);
  if (!token) return;

  const res = await fetch("/api/me", {
    headers: { "X-Session-Token": token }
  });
  const data = await res.json();
  if (!res.ok) {
    logout();
    return;
  }

  document.getElementById("authCard").classList.add("hidden");
  document.getElementById("walletSection").classList.remove("hidden");
  document.getElementById("walletUserInfo").textContent = `${data.nickname}（帳號：${data.user_id}）`;
  document.getElementById("walletBalance").textContent = `${data.balance} 點`;
  document.getElementById("walletMaxPlay").textContent = `可投道數：${Math.floor(data.balance / 10)} 道`;
  renderLogs("walletLogs", data.logs || []);
  if (showFeedback) showToast("walletToast", `目前餘額：${data.balance} 點`);
}

async function spendCredits(credits) {
  const token = localStorage.getItem(KEY_SESSION);
  if (!token) return logout();

  const res = await fetch("/api/spend", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Session-Token": token
    },
    body: JSON.stringify({ credits })
  });
  const data = await res.json();
  if (!res.ok) return showToast("walletToast", data.error || "投幣失敗", true);

  await refreshWallet(false);
  const f1Note = data.f1_triggered ? `已送出 ${data.credits} 次 F1` : "（雲端模式未直接觸發本機 F1）";
  showToast("walletToast", `扣點成功！${f1Note}（扣 ${data.cost} 點，剩餘 ${data.balance} 點）`);
}

function renderQrCode() {
  const input = document.getElementById("qrTargetUrl");
  const url = input.value.trim() || window.location.origin;
  localStorage.setItem(KEY_QR_URL, url);
  drawQrToCanvas(document.getElementById("qrCanvas"), url);
  document.getElementById("qrUrlLabel").textContent = url;
}

async function loadAdminDashboard() {
  const token = document.getElementById("adminToken").value.trim();
  if (!token) return showToast("adminToast", "請輸入管理員金鑰", true);
  localStorage.setItem(KEY_ADMIN, token);

  const res = await fetch("/api/admin/overview", {
    headers: { "X-Admin-Token": token }
  });
  const data = await res.json();
  if (!res.ok) return showToast("adminToast", data.error || "驗證失敗", true);

  document.getElementById("adminUsers").innerHTML = data.users.length
    ? `<table><thead><tr><th>帳號</th><th>暱稱</th><th>餘額</th></tr></thead><tbody>${
        data.users.map(u => `<tr onclick="document.getElementById('topupUid').value='${u.user_id}'" style="cursor:pointer;"><td>${u.user_id}</td><td>${u.nickname}</td><td class="pos">${u.balance} 點</td></tr>`).join("")
      }</tbody></table>`
    : '<div class="sub-text">尚無帳號</div>';

  renderLogs("adminLogs", data.logs || []);
  showToast("adminToast", "後台已同步");
}

async function submitTopup() {
  const token = document.getElementById("adminToken").value.trim();
  const uid = document.getElementById("topupUid").value.trim();
  const points = parseInt(document.getElementById("topupPoints").value, 10);
  const note = document.getElementById("topupNote").value.trim() || "管理員調整";

  const res = await fetch("/api/topup", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Admin-Token": token
    },
    body: JSON.stringify({ admin_token: token, user_id: uid, points, note })
  });
  const data = await res.json();
  if (!res.ok) return showToast("adminToast", data.error || "加值失敗", true);

  showToast("adminToast", `完成！${data.user_id} 目前餘額 ${data.balance} 點`);
  await loadAdminDashboard();
  await refreshWallet(false);
}

(function boot() {
  const savedAdmin = localStorage.getItem(KEY_ADMIN) || "";
  const savedQrUrl = localStorage.getItem(KEY_QR_URL) || window.location.origin;
  document.getElementById("adminToken").value = savedAdmin;
  document.getElementById("qrTargetUrl").value = savedQrUrl;
  refreshWallet(false);
})();
</script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(MAIN_HTML)


@app.route("/api/auth/register", methods=["POST"])
def auth_register():
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id", "")).strip()
    nickname = str(data.get("nickname", "")).strip()
    password = str(data.get("password", ""))

    if len(user_id) < 2 or len(user_id) > 32:
        return jsonify({"ok": False, "error": "帳號 ID 長度需為 2～32 字元"}), 400
    if len(password) < 4:
        return jsonify({"ok": False, "error": "密碼至少需 4 個字元"}), 400

    final_nick = nickname or user_id
    pw_hash = hash_password(password)
    session_token = secrets.token_urlsafe(24)

    with get_db() as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if exists:
            return jsonify({"ok": False, "error": "此帳號 ID 已被註冊"}), 409

        conn.execute(
            "INSERT INTO users (user_id, nickname, password_hash, balance) VALUES (?, ?, ?, 0)",
            (user_id, final_nick, pw_hash)
        )
        conn.execute(
            "INSERT INTO sessions (token, user_id) VALUES (?, ?)",
            (session_token, user_id)
        )
        conn.execute(
            "INSERT INTO logs (user_id, action, delta, note) VALUES (?, 'REGISTER', 0, '註冊新帳號')",
            (user_id,)
        )
        conn.commit()

    return jsonify({"ok": True, "session_token": session_token, "user_id": user_id, "nickname": final_nick})


@app.route("/api/auth/login", methods=["POST"])
def auth_login():
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id", "")).strip()
    password = str(data.get("password", ""))

    with get_db() as conn:
        row = conn.execute(
            "SELECT user_id, nickname, password_hash FROM users WHERE user_id = ?",
            (user_id,)
        ).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            return jsonify({"ok": False, "error": "帳號或密碼錯誤"}), 401

        session_token = secrets.token_urlsafe(24)
        conn.execute("INSERT INTO sessions (token, user_id) VALUES (?, ?)", (session_token, user_id))
        conn.commit()

    return jsonify({
        "ok": True,
        "session_token": session_token,
        "user_id": row["user_id"],
        "nickname": row["nickname"]
    })


@app.route("/api/me")
def me():
    user = get_logged_in_user(request)
    if not user:
        return jsonify({"ok": False, "error": "未登入或登入已失效"}), 401

    with get_db() as conn:
        logs = conn.execute(
            "SELECT action, delta, note, created_at FROM logs WHERE user_id = ? ORDER BY id DESC LIMIT 12",
            (user["user_id"],)
        ).fetchall()

    return jsonify({
        "ok": True,
        "user_id": user["user_id"],
        "nickname": user["nickname"],
        "balance": user["balance"],
        "logs": [dict(r) for r in logs]
    })


@app.route("/api/spend", methods=["POST"])
def spend():
    user = get_logged_in_user(request)
    if not user:
        return jsonify({"ok": False, "error": "請先登入帳號"}), 401

    data = request.get_json(silent=True) or {}
    try:
        credits = int(data.get("credits", 1))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "credits 必須為整數"}), 400

    if credits <= 0 or credits > 10:
        return jsonify({"ok": False, "error": "credits 需介於 1 到 10 之間"}), 400

    cost = credits * UNIT_PRICE
    user_id = user["user_id"]

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row or row["balance"] < cost:
            conn.rollback()
            cur_bal = row["balance"] if row else 0
            return jsonify({"ok": False, "error": f"點數不足（需 {cost} 點，現有 {cur_bal} 點）"}), 400

        new_balance = row["balance"] - cost
        conn.execute(
            "UPDATE users SET balance = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (new_balance, user_id)
        )
        conn.execute(
            "INSERT INTO logs (user_id, action, delta, note) VALUES (?, 'SPEND', ?, ?)",
            (user_id, -cost, f"投幣 {credits} 道")
        )
        conn.commit()

    f1_ok = trigger_credits(credits)
    return jsonify({
        "ok": True,
        "user_id": user_id,
        "credits": credits,
        "cost": cost,
        "balance": new_balance,
        "f1_triggered": f1_ok
    })


@app.route("/api/admin/overview")
def admin_overview():
    if not is_admin(request):
        return jsonify({"ok": False, "error": "管理員金鑰錯誤"}), 403

    with get_db() as conn:
        users = conn.execute(
            "SELECT user_id, nickname, balance, updated_at FROM users ORDER BY balance DESC, user_id ASC"
        ).fetchall()
        logs = conn.execute(
            "SELECT user_id, action, delta, note, created_at FROM logs ORDER BY id DESC LIMIT 30"
        ).fetchall()

    return jsonify({
        "ok": True,
        "users": [dict(u) for u in users],
        "logs": [dict(l) for l in logs]
    })


@app.route("/api/topup", methods=["POST", "GET"])
def topup():
    if not is_admin(request):
        return jsonify({"ok": False, "error": "權限驗證失敗"}), 403

    data = request.get_json(silent=True) or request.args
    user_id = str(data.get("user_id", "")).strip()
    note = str(data.get("note", "點數入帳")).strip()

    try:
        points = int(data.get("points", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "points 必須為整數"}), 400

    if not user_id or points == 0:
        return jsonify({"ok": False, "error": "user_id 與非零 points 為必填"}), 400

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not existing:
            conn.rollback()
            return jsonify({"ok": False, "error": "查無此帳號，請先讓社員註冊帳號"}), 404

        new_balance = existing["balance"] + points
        if new_balance < 0:
            conn.rollback()
            return jsonify({"ok": False, "error": f"餘額不足，無法扣 {abs(points)} 點（現有 {existing['balance']} 點）"}), 400

        conn.execute(
            "UPDATE users SET balance = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (new_balance, user_id)
        )
        action = "TOPUP" if points > 0 else "ADJUST_DEDUCT"
        conn.execute(
            "INSERT INTO logs (user_id, action, delta, note) VALUES (?, ?, ?, ?)",
            (user_id, action, points, note)
        )
        conn.commit()

    return jsonify({"ok": True, "user_id": user_id, "delta": points, "balance": new_balance})


@app.route("/pay", methods=["GET", "POST"])
def legacy_pay():
    data = request.get_json(silent=True) or request.args
    if str(data.get("token", "")).strip() != PAY_TOKEN:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    try:
        amount = int(data.get("amount", UNIT_PRICE))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "invalid amount"}), 400
    if amount < UNIT_PRICE:
        return jsonify({"ok": False, "error": f"金額未達單道門檻 {UNIT_PRICE} 元"}), 400
    credits = amount // UNIT_PRICE
    f1_ok = trigger_credits(credits)
    return jsonify({"ok": True, "amount": amount, "credits": credits, "f1_triggered": f1_ok})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"NDHU 舞萌帳號投幣系統已啟動：http://0.0.0.0:{port} （管理員金鑰：{ADMIN_TOKEN}）")
    app.run(host="0.0.0.0", port=port, debug=False)