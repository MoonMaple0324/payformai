import hashlib
import os
import secrets
import sqlite3
from flask import Flask, Response, jsonify, render_template_string, request

app = Flask(__name__)

DB_PATH = os.environ.get("DB_PATH", "x50_render.db")
UNIT_PRICE = 10
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "ndhu_admin_2026")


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
                gender TEXT NOT NULL DEFAULT '未設定',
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
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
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
        conn.execute("""
            CREATE TABLE IF NOT EXISTS coin_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                credits INTEGER NOT NULL,
                claimed INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            INSERT OR IGNORE INTO users (user_id, nickname, gender, password_hash, balance)
            VALUES (?, ?, ?, ?, 0)
        """, ("ndhu01", "測試社員", "未設定", hash_password("1234")))
        conn.commit()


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
            SELECT u.user_id, u.nickname, u.gender, u.balance
            FROM sessions s
            JOIN users u ON s.user_id = u.user_id
            WHERE s.token = ?
        """, (auth_token,)).fetchone()
        return dict(row) if row else None


HTML_PAGE = """
<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
  <title>NDHU 舞萌點數錢包</title>
  <style>
    body { margin:0; font-family:sans-serif; background:#0f1117; color:#f3f4f6; }
    .wrap { max-width:500px; margin:0 auto; padding:16px; }
    .card { background:#191d27; border:1px solid #2d3548; border-radius:16px; padding:18px; margin-bottom:14px; }
    label { display:block; font-size:13px; color:#9ca3af; margin-top:10px; margin-bottom:4px; }
    input, select, button { width:100%; padding:12px; border-radius:10px; border:1px solid #2d3548; font-size:15px; box-sizing:border-box; }
    input, select { background:#222836; color:#fff; }
    button { background:#00b894; color:#fff; border:none; font-weight:700; cursor:pointer; margin-top:10px; }
    .bal { font-size:34px; font-weight:900; color:#55efc4; margin:8px 0; }
    .msg { margin-top:10px; padding:10px; border-radius:10px; background:#222836; display:none; white-space:pre-line; }
    .hidden { display:none; }
  </style>
</head>
<body>
<div class="wrap">
  <div class="card" id="authBox">
    <h3>社員登入 / 註冊</h3>
    <label>模式</label>
    <select id="mode" onchange="toggleReg()">
      <option value="login">登入帳號</option>
      <option value="register">註冊新帳號</option>
    </select>
    <label>帳號 ID</label>
    <input id="uid" placeholder="例如 ndhu01" />
    <div id="regExtra" class="hidden">
      <label>暱稱</label>
      <input id="nick" placeholder="例如 小明" />
      <label>性別</label>
      <select id="gender">
        <option value="男">男</option>
        <option value="女">女</option>
        <option value="其他">其他</option>
        <option value="不透露">不透露</option>
      </select>
    </div>
    <label>密碼</label>
    <input id="pw" type="password" placeholder="輸入密碼" />
    <button onclick="doAuth()">送出</button>
    <div id="authMsg" class="msg"></div>
  </div>

  <div class="card hidden" id="walletBox">
    <div id="who"></div>
    <div class="bal" id="bal">0 點</div>
    <button onclick="doSpend(1)">投 1 道（-10 點）</button>
    <button onclick="doSpend(2)">投 2 道（-20 點）</button>
    <button style="background:#374151;" onclick="logout()">登出</button>
    <div id="walletMsg" class="msg"></div>
  </div>
</div>
<script>
const S_KEY = "x50_render_session";
function toggleReg() {
  document.getElementById("regExtra").classList.toggle("hidden", document.getElementById("mode").value !== "register");
}
function showMsg(id, t) {
  const el = document.getElementById(id);
  el.style.display = "block";
  el.textContent = t;
}
async function doAuth() {
  const mode = document.getElementById("mode").value;
  const payload = {
    user_id: document.getElementById("uid").value.trim(),
    password: document.getElementById("pw").value,
    nickname: document.getElementById("nick").value.trim(),
    gender: document.getElementById("gender").value
  };
  const res = await fetch(mode === "login" ? "/api/auth/login" : "/api/auth/register", {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
  });
  const data = await res.json();
  if (!res.ok) return showMsg("authMsg", data.error || "失敗");
  localStorage.setItem(S_KEY, data.session_token);
  loadMe();
}
function logout() {
  localStorage.removeItem(S_KEY);
  document.getElementById("walletBox").classList.add("hidden");
  document.getElementById("authBox").classList.remove("hidden");
}
async function loadMe() {
  const tok = localStorage.getItem(S_KEY);
  if (!tok) return;
  const res = await fetch("/api/me", { headers: {"X-Session-Token": tok} });
  const data = await res.json();
  if (!res.ok) return logout();
  document.getElementById("authBox").classList.add("hidden");
  document.getElementById("walletBox").classList.remove("hidden");
  document.getElementById("who").textContent = `${data.nickname}（${data.user_id} · ${data.gender}）`;
  document.getElementById("bal").textContent = `${data.balance} 點`;
}
async function doSpend(credits) {
  const tok = localStorage.getItem(S_KEY);
  const res = await fetch("/api/spend", {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Session-Token": tok},
    body: JSON.stringify({credits})
  });
  const data = await res.json();
  if (!res.ok) return showMsg("walletMsg", data.error || "扣點失敗");
  document.getElementById("bal").textContent = `${data.balance} 點`;
  showMsg("walletMsg", `已扣 ${data.cost} 點並排入 ${data.credits} 道投幣佇列`);
}
loadMe();
</script>
</body>
</html>
"""

init_db()


@app.route("/")
def index():
    return render_template_string(HTML_PAGE)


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
        return jsonify({"ok": False, "error": "帳號至少2碼、密碼至少4碼"}), 400
    tok = secrets.token_urlsafe(24)
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM users WHERE user_id = ?", (uid,)).fetchone():
            return jsonify({"ok": False, "error": "帳號已存在"}), 409
        conn.execute(
            "INSERT INTO users (user_id, nickname, gender, password_hash, balance) VALUES (?, ?, ?, ?, 0)",
            (uid, nick, gender, hash_password(pw))
        )
        conn.execute("INSERT INTO sessions (token, user_id) VALUES (?, ?)", (tok, uid))
        conn.commit()
    return jsonify({"ok": True, "session_token": tok})


@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    uid = str(data.get("user_id", "")).strip()
    pw = str(data.get("password", ""))
    with get_db() as conn:
        row = conn.execute("SELECT user_id, password_hash FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row or not verify_password(pw, row["password_hash"]):
            return jsonify({"ok": False, "error": "帳號或密碼錯誤"}), 401
        tok = secrets.token_urlsafe(24)
        conn.execute("INSERT INTO sessions (token, user_id) VALUES (?, ?)", (tok, uid))
        conn.commit()
    return jsonify({"ok": True, "session_token": tok})


@app.route("/api/me")
def me():
    user = get_logged_in_user(request)
    if not user:
        return jsonify({"ok": False, "error": "未登入"}), 401
    return jsonify({"ok": True, **user})


@app.route("/api/spend", methods=["POST"])
def spend():
    user = get_logged_in_user(request)
    if not user:
        return jsonify({"ok": False, "error": "未登入"}), 401
    credits = int((request.get_json(silent=True) or {}).get("credits", 1))
    if credits <= 0 or credits > 10:
        return jsonify({"ok": False, "error": "道數需介於 1~10"}), 400
    cost = credits * UNIT_PRICE
    uid = user["user_id"]
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT balance FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row or row["balance"] < cost:
            conn.rollback()
            return jsonify({"ok": False, "error": "點數不足"}), 400
        new_bal = row["balance"] - cost
        conn.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, uid))
        conn.execute("INSERT INTO coin_queue (credits, claimed) VALUES (?, 0)", (credits,))
        conn.execute("INSERT INTO logs (user_id, action, delta, note) VALUES (?, 'SPEND', ?, ?)", (uid, -cost, f"投幣 {credits} 道"))
        conn.commit()
    return jsonify({"ok": True, "credits": credits, "cost": cost, "balance": new_bal})


@app.route("/api/topup", methods=["POST", "GET"])
def topup():
    if not is_admin(request):
        return jsonify({"ok": False, "error": "unauthorized"}), 403
    data = request.get_json(silent=True) or request.args
    uid = str(data.get("user_id", "")).strip()
    points = int(data.get("points", 0))
    note = str(data.get("note", "加值")).strip()
    with get_db() as conn:
        row = conn.execute("SELECT balance FROM users WHERE user_id = ?", (uid,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "查無帳號"}), 404
        new_bal = row["balance"] + points
        if new_bal < 0:
            return jsonify({"ok": False, "error": "餘額不足"}), 400
        conn.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, uid))
        conn.execute("INSERT INTO logs (user_id, action, delta, note) VALUES (?, 'TOPUP', ?, ?)", (uid, points, note))
        conn.commit()
    return jsonify({"ok": True, "user_id": uid, "balance": new_bal})


@app.route("/api/pull_credits", methods=["POST", "GET"])
def pull_credits():
    if not is_admin(request):
        return jsonify({"ok": False, "error": "unauthorized"}), 403
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("SELECT id, credits FROM coin_queue WHERE claimed = 0").fetchall()
        total = sum(r["credits"] for r in rows)
        if rows:
            ids = [str(r["id"]) for r in rows]
            conn.execute(f"UPDATE coin_queue SET claimed = 1 WHERE id IN ({','.join(ids)})")
        conn.commit()
    return jsonify({"ok": True, "credits": total})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))