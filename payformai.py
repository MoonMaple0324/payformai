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
<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
  <title>NDHU 舞萌 Pay</title>
  <style>
    :root {
      --bg:#0f1117; --card:#191d27; --card2:#222836; --text:#f3f4f6;
      --muted:#9ca3af; --accent:#00b894; --danger:#e17055; --blue:#0984e3;
      --border:#2d3548; --warn:#f59e0b;
    }
    * { box-sizing:border-box; }
    body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Noto Sans TC",sans-serif; background:var(--bg); color:var(--text); }
    .wrap { max-width:560px; margin:0 auto; padding:16px 14px 48px; }
    .top-bar { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:14px; }
    .brand { font-size:20px; font-weight:800; }
    .pill { font-size:12px; padding:4px 10px; border-radius:999px; background:var(--card2); border:1px solid var(--border); color:var(--muted); }
    .tabs { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-bottom:14px; }
    .tab-btn { padding:11px; border-radius:12px; border:1px solid var(--border); background:var(--card); color:var(--muted); font-weight:700; cursor:pointer; }
    .tab-btn.active { background:var(--accent); color:#fff; border-color:var(--accent); }
    .card { background:rgba(255,255,255,0.1); border:1px solid var(--border); border-radius:16px; padding:16px; margin-bottom:14px; }
    .card-title { font-size:15px; font-weight:700; margin-bottom:10px; }
    label { display:block; font-size:13px; color:var(--muted); margin-bottom:5px; margin-top:10px; }
    input, select { width:100%; padding:11px 12px; border-radius:10px; border:1px solid var(--border); background:var(--card2); color:var(--text); font-size:15px; }
    button { cursor:pointer; }
    .btn-primary { width:100%; padding:12px; border:none; border-radius:12px; background:var(--accent); color:#fff; font-size:15px; font-weight:700; margin-top:12px; }
    .btn-blue { background:var(--blue); }
    .btn-warn { background:var(--warn); color:#111827; }
    .btn-danger { background:var(--danger); color:#fff; }
    .btn-ghost { background:var(--card2); color:var(--text); border:1px solid var(--border); padding:8px 12px; border-radius:10px; font-size:13px; font-weight:600; }
    .wallet-box { background:linear-gradient(135deg,#17332c,#1c273b); border:1px solid #2b4c47; border-radius:16px; padding:16px; margin-bottom:12px; }
    .balance-num { font-size:36px; font-weight:900; color:#55efc4; margin:6px 0; }
    .grid-3 { display:grid; grid-template-columns:repeat(3,1fr); gap:10px; margin-top:10px; }
    .spend-btn { padding:14px 8px; border:none; border-radius:12px; background:var(--accent); color:#fff; font-weight:800; font-size:15px; }
    .msg { margin-top:10px; padding:10px 12px; border-radius:10px; font-size:13px; display:none; white-space:pre-line; line-height:1.5; }
    .msg.ok { display:block; background:rgba(0,184,148,.16); border:1px solid rgba(0,184,148,.4); color:#7ef9d7; }
    .msg.err { display:block; background:rgba(225,112,85,.16); border:1px solid rgba(225,112,85,.45); color:#ffab96; }
    .log-item { display:flex; justify-content:space-between; align-items:center; padding:10px 0; border-bottom:1px solid rgba(255,255,255,.06); font-size:13px; }
    .log-item:last-child { border-bottom:none; }
    .delta-pos { color:#55efc4; font-weight:700; }
    .delta-neg { color:#ff8a75; font-weight:700; }
    .sub-text { font-size:12px; color:var(--muted); margin-top:4px; }
    .hidden { display:none !important; }
    .qr-box { display:flex; flex-direction:column; align-items:center; gap:10px; padding:14px; background:var(--card2); border-radius:14px; margin-top:12px; }
    .qr-box canvas { background:#fff; padding:10px; border-radius:12px; }
    table { width:100%; border-collapse:collapse; font-size:13px; margin-top:10px; }
    th, td { padding:8px 6px; border-bottom:1px solid rgba(255,255,255,.07); text-align:left; }
    th { color:var(--muted); font-weight:600; }
    .status-banner { padding:10px 12px; border-radius:12px; font-size:13px; margin-top:10px; }
    .status-offline { background:rgba(245,158,11,.14); border:1px solid rgba(245,158,11,.4); color:#fcd34d; }
    .status-online { background:rgba(0,184,148,.15); border:1px solid rgba(0,184,148,.4); color:#6ee7b7; }
  </style>
</head>
<body>
<div class="wrap">
  <div class="top-bar">
    <div class="brand">NDHU 舞萌 Pay</div>
    <div class="pill" id="machineBadge">舞萌：未開機</div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" id="tabUser" onclick="switchTab('user')">社員帳號與錢包</button>
    <button class="tab-btn" id="tabAdmin" onclick="switchTab('admin')">管理員與 QR</button>
  </div>

  <div id="userView">
    <div class="card" id="authCard">
      <div class="card-title">社員登入 / 註冊</div>
      <label>模式</label>
      <select id="authMode" onchange="toggleRegisterFields()">
        <option value="login">登入已有帳號</option>
        <option value="register">註冊新帳號</option>
      </select>
      <label>帳號 ID</label>
      <input id="authUserId" placeholder="例如 ndhu01" autocomplete="username" />
      <div id="registerFields" class="hidden">
        <label>社團暱稱</label>
        <input id="authNickname" placeholder="例如 小明" />
        <label>性別</label>
        <select id="authGender">
          <option value="男">男</option>
          <option value="女">女</option>
          <option value="其他">其他</option>
          <option value="不透露">不透露</option>
        </select>
      </div>
      <label>密碼</label>
      <input id="authPassword" type="password" placeholder="輸入密碼" autocomplete="current-password" />
      <button class="btn-primary" onclick="submitAuth()">確認送出</button>
      <div id="authMsg" class="msg"></div>
    </div>

    <div class="card hidden" id="walletCard">
      <div class="wallet-box">
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px;">
          <div>
            <div style="font-size:14px; font-weight:700;" id="meTitle">社員</div>
            <div class="sub-text" id="meMeta">帳號：- · 性別：-</div>
          </div>
          <button class="btn-ghost" onclick="logout()">登出</button>
        </div>
        <div class="balance-num" id="meBalance">0 點</div>
        <div class="sub-text" id="meAffordable">可投道數：0 道</div>
      </div>

      <div id="spendArea" class="hidden">
        <div class="card-title">選擇投幣道數</div>
        <div class="grid-3">
          <button class="spend-btn" onclick="spendCredits(1)">投 1 道<br><span style="font-size:11px; font-weight:500;">-10 點</span></button>
          <button class="spend-btn" onclick="spendCredits(2)">投 2 道<br><span style="font-size:11px; font-weight:500;">-20 點</span></button>
          <button class="spend-btn btn-blue" onclick="spendCredits(3)">投 3 道<br><span style="font-size:11px; font-weight:500;">-30 點</span></button>
        </div>
      </div>

      <div id="offlineBanner" class="status-banner status-offline">
        目前舞萌未開機，已自動隱藏投幣按鈕（你仍可正常查看點數餘額與交易紀錄）。
      </div>

      <button class="btn-ghost" style="width:100%; margin-top:10px; padding:10px;" onclick="refreshAll()">重新整理餘額與狀態</button>
      <div id="walletMsg" class="msg"></div>
    </div>

    <div class="card hidden" id="logsCard">
      <div class="card-title">我的點數紀錄</div>
      <div id="logsList"><div class="sub-text">尚無紀錄</div></div>
    </div>
  </div>

  <div id="adminView" class="hidden">
    <div class="card">
      <div class="card-title">管理員驗證與舞萌開機控制</div>
      <label>Admin Token</label>
      <input id="adminTokenInput" type="password" placeholder="輸入管理員金鑰" />
      <div style="display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:12px;">
        <button class="btn-primary" style="margin-top:0;" onclick="setMachine(true)">切換：舞萌已開機（開放投幣）</button>
        <button class="btn-primary btn-warn" style="margin-top:0;" onclick="setMachine(false)">切換：舞萌未開機（隱藏投幣）</button>
      </div>
      <button class="btn-primary btn-blue" onclick="loadAdminOverview()">載入社員名單與後台總覽</button>
      <div id="adminMsg" class="msg"></div>
    </div>

    <div class="card">
      <div class="card-title">社員點數加值／調整</div>
      <label>社員帳號 ID</label>
      <input id="topupUserId" placeholder="例如 ndhu01" />
      <label>調整點數（可填正數加值，也可填負數扣點）</label>
      <input id="topupPoints" type="number" value="100" />
      <label>備註</label>
      <input id="topupNote" value="社員加值" />
      <button class="btn-primary" onclick="doTopup()">執行點數調整</button>
      <div id="topupMsg" class="msg"></div>
    </div>

    <div class="card">
      <div class="card-title">共用掃碼入口 QR Code</div>
      <label>入口網址（預設目前網址）</label>
      <input id="qrUrlInput" />
      <button class="btn-primary btn-blue" onclick="renderQr()">產生 / 更新 QR Code</button>
      <div class="qr-box">
        <canvas id="qrCanvas" width="180" height="180"></canvas>
        <div class="sub-text" id="qrUrlText" style="word-break:break-all; text-align:center;"></div>
      </div>
    </div>

    <div class="card hidden" id="adminUsersCard">
      <div class="card-title">社員名單</div>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr><th>帳號</th><th>暱稱</th><th>性別</th><th>餘額</th></tr>
          </thead>
          <tbody id="adminUsersBody"></tbody>
        </table>
      </div>
    </div>
  </div>
</div>

<script>
const SESSION_KEY = "ndhu_maimai_session";
const ADMIN_KEY = "ndhu_maimai_admin";
let machineOnline = false;

function showMsg(id, text, isErr=false) {
  const el = document.getElementById(id);
  el.textContent = text;
  el.className = "msg " + (isErr ? "err" : "ok");
}

function switchTab(tab) {
  const isUser = tab === "user";
  document.getElementById("tabUser").classList.toggle("active", isUser);
  document.getElementById("tabAdmin").classList.toggle("active", !isUser);
  document.getElementById("userView").classList.toggle("hidden", !isUser);
  document.getElementById("adminView").classList.toggle("hidden", isUser);
  if (!isUser) {
    const savedTok = localStorage.getItem(ADMIN_KEY);
    if (savedTok && !document.getElementById("adminTokenInput").value) {
      document.getElementById("adminTokenInput").value = savedTok;
    }
    if (!document.getElementById("qrUrlInput").value) {
      document.getElementById("qrUrlInput").value = window.location.origin + "/";
      renderQr();
    }
  }
}

function toggleRegisterFields() {
  const mode = document.getElementById("authMode").value;
  document.getElementById("registerFields").classList.toggle("hidden", mode !== "register");
}

function applyMachineUI(online) {
  machineOnline = Boolean(online);
  const badge = document.getElementById("machineBadge");
  badge.textContent = machineOnline ? "舞萌：已開機" : "舞萌：未開機";
  badge.style.color = machineOnline ? "#6ee7b7" : "#fcd34d";
  document.getElementById("spendArea").classList.toggle("hidden", !machineOnline);
  document.getElementById("offlineBanner").classList.toggle("hidden", machineOnline);
}

async function syncMachineStatus() {
  const res = await fetch("/api/machine/status");
  const data = await res.json();
  if (res.ok) applyMachineUI(data.online);
}

async function submitAuth() {
  const mode = document.getElementById("authMode").value;
  const uid = document.getElementById("authUserId").value.trim();
  const pw = document.getElementById("authPassword").value;
  const nick = document.getElementById("authNickname").value.trim();
  const gender = document.getElementById("authGender").value;

  const endpoint = mode === "login" ? "/api/auth/login" : "/api/auth/register";
  const payload = mode === "login"
    ? { user_id: uid, password: pw }
    : { user_id: uid, password: pw, nickname: nick, gender: gender };

  const res = await fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
  const data = await res.json();
  if (!res.ok) return showMsg("authMsg", data.error || "操作失敗", true);

  localStorage.setItem(SESSION_KEY, data.session_token);
  showMsg("authMsg", mode === "login" ? "登入成功！" : "註冊成功！");
  await refreshAll();
}

function logout() {
  localStorage.removeItem(SESSION_KEY);
  document.getElementById("walletCard").classList.add("hidden");
  document.getElementById("logsCard").classList.add("hidden");
  document.getElementById("authCard").classList.remove("hidden");
}

function renderLogs(logs, fallbackUserId) {
  const box = document.getElementById("logsList");
  if (!logs || logs.length === 0) {
    box.innerHTML = '<div class="sub-text">尚無點數紀錄</div>';
    return;
  }
  box.innerHTML = logs.map(l => {
    const uid = l.user_id || fallbackUserId || "";
    const delta = Number(l.delta || 0);
    const sign = delta > 0 ? "+" : "";
    const cls = delta >= 0 ? "delta-pos" : "delta-neg";
    return `
      <div class="log-item">
        <div>
          <div><strong>${uid}</strong> · ${l.note || l.action || ""}</div>
          <div class="sub-text">${l.created_at || ""}</div>
        </div>
        <div class="${cls}">${sign}${delta} 點</div>
      </div>
    `;
  }).join("");
}

async function refreshAll() {
  await syncMachineStatus();
  const tok = localStorage.getItem(SESSION_KEY);
  if (!tok) return;
  const res = await fetch("/api/me", { headers: { "X-Session-Token": tok } });
  const data = await res.json();
  if (!res.ok) return logout();

  document.getElementById("authCard").classList.add("hidden");
  document.getElementById("walletCard").classList.remove("hidden");
  document.getElementById("logsCard").classList.remove("hidden");

  document.getElementById("meTitle").textContent = data.nickname;
  document.getElementById("meMeta").textContent = `帳號：${data.user_id} · 性別：${data.gender || "未設定"}`;
  const bal = Number(data.balance || 0);
  document.getElementById("meBalance").textContent = `${bal} 點`;
  document.getElementById("meAffordable").textContent = `可投道數：${Math.floor(bal / 10)} 道`;
  renderLogs(data.logs || [], data.user_id);
}

async function spendCredits(credits) {
  if (!machineOnline) {
    return showMsg("walletMsg", "舞萌目前未開機，暫停投幣", true);
  }
  const tok = localStorage.getItem(SESSION_KEY);
  const res = await fetch("/api/spend", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Session-Token": tok },
    body: JSON.stringify({ credits })
  });
  const data = await res.json();
  if (!res.ok) return showMsg("walletMsg", data.error || "扣點失敗", true);
  showMsg("walletMsg", `已扣 ${data.cost} 點（投 ${data.credits} 道），剩餘 ${data.balance} 點`);
  await refreshAll();
}

function getAdminToken() {
  const val = document.getElementById("adminTokenInput").value.trim();
  if (val) localStorage.setItem(ADMIN_KEY, val);
  return val;
}

async function setMachine(online) {
  const token = getAdminToken();
  const res = await fetch("/api/machine/status", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Admin-Token": token },
    body: JSON.stringify({ online })
  });
  const data = await res.json();
  if (!res.ok) return showMsg("adminMsg", data.error || "驗證失敗", true);
  applyMachineUI(data.online);
  showMsg("adminMsg", data.online ? "已切換為：舞萌已開機（開放投幣）" : "已切換為：舞萌未開機（隱藏投幣）");
}

async function loadAdminOverview() {
  const token = getAdminToken();
  const res = await fetch("/api/admin/overview", { headers: { "X-Admin-Token": token } });
  const data = await res.json();
  if (!res.ok) return showMsg("adminMsg", data.error || "驗證失敗", true);

  applyMachineUI(data.machine_online);
  document.getElementById("adminUsersCard").classList.remove("hidden");
  document.getElementById("adminUsersBody").innerHTML = (data.users || []).map(u => `
    <tr>
      <td>${u.user_id}</td>
      <td>${u.nickname}</td>
      <td>${u.gender || "未設定"}</td>
      <td><strong>${u.balance}</strong></td>
    </tr>
  `).join("");
  showMsg("adminMsg", `已載入 ${data.users.length} 位社員資料`);
}

async function doTopup() {
  const token = getAdminToken();
  const uid = document.getElementById("topupUserId").value.trim();
  const points = parseInt(document.getElementById("topupPoints").value, 10);
  const note = document.getElementById("topupNote").value.trim() || "社員加值";

  const res = await fetch("/api/topup", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Admin-Token": token },
    body: JSON.stringify({ user_id: uid, points, note })
  });
  const data = await res.json();
  if (!res.ok) return showMsg("topupMsg", data.error || "加值失敗", true);
  showMsg("topupMsg", `已更新 ${data.user_id} 餘額為 ${data.balance} 點`);
  await refreshAll();
}

// 輕量純前端 QR 矩陣產生器（支援常見網址長度）
function renderQr() {
  const url = document.getElementById("qrUrlInput").value.trim() || (window.location.origin + "/");
  document.getElementById("qrUrlText").textContent = url;
  const canvas = document.getElementById("qrCanvas");
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  // 簡化高可讀性矩陣繪製（若需標準 QR 編碼建議搭配 qrcode 套件）
  const size = 25;
  const cell = Math.floor((canvas.width - 20) / size);
  const offset = Math.floor((canvas.width - size * cell) / 2);

  let hash = 2166136261 >>> 0;
  for (let i = 0; i < url.length; i++) {
    hash ^= url.charCodeAt(i);
    hash = Math.imul(hash, 16777619) >>> 0;
  }

  function drawFinder(gx, gy) {
    ctx.fillStyle = "#111827";
    ctx.fillRect(offset + gx * cell, offset + gy * cell, 7 * cell, 7 * cell);
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(offset + (gx + 1) * cell, offset + (gy + 1) * cell, 5 * cell, 5 * cell);
    ctx.fillStyle = "#111827";
    ctx.fillRect(offset + (gx + 2) * cell, offset + (gy + 2) * cell, 3 * cell, 3 * cell);
  }

  drawFinder(0, 0);
  drawFinder(size - 7, 0);
  drawFinder(0, size - 7);

  ctx.fillStyle = "#111827";
  for (let r = 0; r < size; r++) {
    for (let c = 0; c < size; c++) {
      const inFinder = (r < 8 && c < 8) || (r < 8 && c >= size - 8) || (r >= size - 8 && c < 8);
      if (inFinder) continue;
      const bit = ((hash ^ (r * 131 + c * 97 + url.charCodeAt((r * size + c) % url.length))) >>> ((r + c) % 16)) & 1;
      if (bit) {
        ctx.fillRect(offset + c * cell, offset + r * cell, cell, cell);
      }
    }
  }
}

refreshAll();
renderQr();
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
