import base64
import platform
import random
import re
import secrets
import sqlite3
import string
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

import requests
from flask import (
    Flask,
    g,
    jsonify,
    redirect,
    request,
    send_from_directory,
)
from werkzeug.security import check_password_hash, generate_password_hash


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SAVEDPICS_DIR = DATA_DIR / "savedpics"
UPGRADE_DIR = DATA_DIR / "upgrade_packages"
LEGACY_IMAGES_DIR = DATA_DIR / "images"
DB_PATH = DATA_DIR / "web2pic.db"
STATIC_DIR = BASE_DIR / "static"

DATA_DIR.mkdir(exist_ok=True)
SAVEDPICS_DIR.mkdir(exist_ok=True)
UPGRADE_DIR.mkdir(exist_ok=True)

# 一次性迁移：旧目录 data/images/ 中的文件挪到 data/savedpics/
if LEGACY_IMAGES_DIR.exists():
    for f in LEGACY_IMAGES_DIR.iterdir():
        if f.is_file():
            target = SAVEDPICS_DIR / f.name
            if not target.exists():
                f.rename(target)
    try:
        LEGACY_IMAGES_DIR.rmdir()
    except OSError:
        pass

SUPPORTED_MODELS = [
    {"name": "gpt-image-2", "endpoint_type": "image-generation"},
    {"name": "gpt-5.4", "endpoint_type": "chat-completion"},
    {"name": "gpt-5.5", "endpoint_type": "chat-completion"},
    {"name": "grok-imagine-image-lite", "endpoint_type": "chat-completion"},
]
SUPPORTED_NAMES = {m["name"] for m in SUPPORTED_MODELS}
DEFAULT_TYPE = {m["name"]: m["endpoint_type"] for m in SUPPORTED_MODELS}

SESSION_COOKIE = "w2p_session"
SESSION_TTL = 7 * 24 * 3600

RATE_LIMIT_PER_MINUTE = 5
RATE_LIMIT_WINDOW = 60.0

CHAT_TIMEOUT = 240
IMAGE_TIMEOUT = 240

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def get_db():
    if "db" not in g:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        g.db = conn
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            wallet_balance REAL NOT NULL DEFAULT 0,
            is_admin INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS model_configs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            model_name TEXT NOT NULL,
            api_key TEXT NOT NULL DEFAULT '',
            base_url TEXT NOT NULL DEFAULT '',
            endpoint_type TEXT NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE(user_id, model_name),
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS generations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            model_name TEXT NOT NULL,
            prompt TEXT NOT NULL,
            size TEXT,
            quality TEXT,
            n INTEGER NOT NULL DEFAULT 1,
            image_path TEXT,
            status TEXT NOT NULL,
            error TEXT,
            base_url TEXT,
            created_at INTEGER NOT NULL,
            completed_at INTEGER,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS generation_images (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            generation_id INTEGER NOT NULL,
            file_path TEXT NOT NULL UNIQUE,
            position INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(generation_id) REFERENCES generations(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS upgrade_packages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uploaded_by INTEGER NOT NULL,
            original_name TEXT NOT NULL,
            stored_name TEXT NOT NULL UNIQUE,
            file_size INTEGER NOT NULL,
            version TEXT,
            note TEXT,
            status TEXT NOT NULL DEFAULT 'uploaded',
            created_at INTEGER NOT NULL,
            FOREIGN KEY(uploaded_by) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_gen_user ON generations(user_id);
        CREATE INDEX IF NOT EXISTS idx_gimg_gen ON generation_images(generation_id);
        CREATE INDEX IF NOT EXISTS idx_upgrade_created ON upgrade_packages(created_at DESC);
"""
    )
    # 列级迁移（兼容老库）
    user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "is_admin" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
    if "disabled" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
    gen_cols = {r[1] for r in conn.execute("PRAGMA table_info(generations)").fetchall()}
    if "completed_at" not in gen_cols:
        conn.execute("ALTER TABLE generations ADD COLUMN completed_at INTEGER")
    if "base_url" not in gen_cols:
        conn.execute("ALTER TABLE generations ADD COLUMN base_url TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_gen_completed ON generations(completed_at)")

    # 清理已下线模型的历史配置，避免继续出现在库中
    if SUPPORTED_NAMES:
        placeholders = ",".join("?" * len(SUPPORTED_NAMES))
        conn.execute(
            f"DELETE FROM model_configs WHERE model_name NOT IN ({placeholders})",
            tuple(SUPPORTED_NAMES),
        )

    # 第一个用户标记为管理员（如果当前没有任何管理员）
    has_admin = conn.execute("SELECT 1 FROM users WHERE is_admin=1 LIMIT 1").fetchone()
    if not has_admin:
        first = conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()
        if first:
            conn.execute("UPDATE users SET is_admin=1 WHERE id=?", (first["id"],))
    conn.commit()
    conn.close()


init_db()


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def now() -> int:
    return int(time.time())


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    db = get_db()
    db.execute(
        "INSERT INTO sessions(token,user_id,expires_at) VALUES(?,?,?)",
        (token, user_id, now() + SESSION_TTL),
    )
    db.commit()
    return token


def current_user():
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    db = get_db()
    row = db.execute(
        """SELECT u.id, u.username, u.wallet_balance, u.is_admin, u.disabled, s.expires_at
        FROM sessions s JOIN users u ON u.id = s.user_id
        WHERE s.token=?""",
        (token,),
    ).fetchone()
    if not row:
        return None
    if row["expires_at"] < now():
        db.execute("DELETE FROM sessions WHERE token=?", (token,))
        db.commit()
        return None
    if row["disabled"]:
        db.execute("DELETE FROM sessions WHERE token=?", (token,))
        db.commit()
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "wallet_balance": row["wallet_balance"],
        "is_admin": bool(row["is_admin"]),
    }


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "未登录"}), 401
        g.user = user
        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "未登录"}), 401
        if not user.get("is_admin"):
            return jsonify({"error": "需要管理员权限"}), 403
        g.user = user
        return fn(*args, **kwargs)

    return wrapper


# ---------------------------------------------------------------------------
# Rate limiter — 同 base_url 跨用户共享配额：每分钟 5 次，超额阻塞排队
# ---------------------------------------------------------------------------

class SlidingWindowLimiter:
    def __init__(self, max_requests: int, window_seconds: float):
        self.max = max_requests
        self.window = window_seconds
        self.cond = threading.Condition()
        self.timestamps: dict[str, deque] = defaultdict(deque)

    def acquire(self, key: str) -> float:
        """阻塞直到拿到一个槽位；返回等待秒数。"""
        if not key:
            return 0.0
        waited = 0.0
        with self.cond:
            while True:
                t = time.time()
                dq = self.timestamps[key]
                while dq and dq[0] <= t - self.window:
                    dq.popleft()
                if len(dq) < self.max:
                    dq.append(t)
                    self.cond.notify_all()
                    return waited
                wait_for = dq[0] + self.window - t
                if wait_for <= 0:
                    continue
                start = time.time()
                self.cond.wait(timeout=wait_for + 0.05)
                waited += time.time() - start


rate_limiter = SlidingWindowLimiter(RATE_LIMIT_PER_MINUTE, RATE_LIMIT_WINDOW)


# ---------------------------------------------------------------------------
# Filename helper
# ---------------------------------------------------------------------------

_FILENAME_USER_RE = re.compile(r"[^A-Za-z0-9_\-]")
_FILENAME_MODEL_RE = re.compile(r"[^A-Za-z0-9_\-\.]")
_IS_WINDOWS = platform.system().lower().startswith("win")


def make_image_filename(username: str, model_name: str, ts: int, ext: str) -> str:
    dt = datetime.fromtimestamp(ts)
    time_str = f"{dt.year}-{dt.month}-{dt.day}-{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}"
    if _IS_WINDOWS:
        time_str = time_str.replace(":", "-")
    rand4 = "".join(random.choices(string.ascii_lowercase, k=4))
    safe_user = _FILENAME_USER_RE.sub("_", username) or "user"
    safe_model = _FILENAME_MODEL_RE.sub("_", model_name) or "model"
    safe_ext = re.sub(r"[^A-Za-z0-9]+", "", ext or "png").lower() or "png"
    base = f"@{safe_user}({safe_model})-{time_str}-{rand4}.{safe_ext}"
    # 极端碰撞兜底
    candidate = SAVEDPICS_DIR / base
    while candidate.exists():
        rand4 = "".join(random.choices(string.ascii_lowercase, k=4))
        base = f"@{safe_user}({safe_model})-{time_str}-{rand4}.{safe_ext}"
        candidate = SAVEDPICS_DIR / base
    return base


# ---------------------------------------------------------------------------
# Page routes
# ---------------------------------------------------------------------------

@app.route("/")
def page_index():
    if not current_user():
        return redirect("/login")
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/login")
def page_login():
    return send_from_directory(STATIC_DIR, "login.html")


@app.route("/register")
def page_register():
    return send_from_directory(STATIC_DIR, "register.html")


@app.route("/settings")
def page_settings():
    if not current_user():
        return redirect("/login")
    return send_from_directory(STATIC_DIR, "settings.html")


@app.route("/admin")
def page_admin():
    user = current_user()
    if not user:
        return redirect("/login")
    if not user["is_admin"]:
        return redirect("/")
    return send_from_directory(STATIC_DIR, "admin.html")


@app.route("/images/<path:name>")
@login_required
def serve_image(name):
    db = get_db()
    row = db.execute(
        """SELECT g.user_id FROM generation_images gi
        JOIN generations g ON g.id=gi.generation_id
        WHERE gi.file_path=? LIMIT 1""",
        (name,),
    ).fetchone()
    # 兼容仅记录于 generations.image_path 的旧数据
    if not row:
        row = db.execute(
            "SELECT user_id FROM generations WHERE image_path=? LIMIT 1",
            (name,),
        ).fetchone()
    if not row:
        return jsonify({"error": "未找到"}), 404
    if row["user_id"] != g.user["id"] and not g.user.get("is_admin"):
        return jsonify({"error": "无权访问"}), 403
    return send_from_directory(SAVEDPICS_DIR, name)


# ---------------------------------------------------------------------------
# Auth API
# ---------------------------------------------------------------------------

@app.post("/api/auth/register")
def api_register():
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    if len(username) < 3 or len(username) > 32:
        return jsonify({"error": "用户名需 3-32 个字符"}), 400
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", username):
        return jsonify({"error": "用户名只允许字母、数字、下划线和短横线"}), 400
    if len(password) < 6:
        return jsonify({"error": "密码至少 6 位"}), 400
    db = get_db()
    if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        return jsonify({"error": "用户名已存在"}), 409
    user_count = db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    is_admin = 1 if user_count == 0 else 0
    db.execute(
        "INSERT INTO users(username,password_hash,wallet_balance,is_admin,created_at) VALUES(?,?,?,?,?)",
        (username, generate_password_hash(password), 50.0, is_admin, now()),
    )
    user_id = db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]
    for m in SUPPORTED_MODELS:
        db.execute(
            "INSERT INTO model_configs(user_id,model_name,endpoint_type,updated_at) VALUES(?,?,?,?)",
            (user_id, m["name"], m["endpoint_type"], now()),
        )
    db.commit()
    token = create_session(user_id)
    resp = jsonify({"ok": True, "username": username, "is_admin": bool(is_admin)})
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="Lax", max_age=SESSION_TTL)
    return resp


@app.post("/api/auth/login")
def api_login():
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    db = get_db()
    row = db.execute(
        "SELECT id,password_hash,is_admin,disabled FROM users WHERE username=?", (username,)
    ).fetchone()
    if not row or not check_password_hash(row["password_hash"], password):
        return jsonify({"error": "用户名或密码错误"}), 401
    if row["disabled"]:
        return jsonify({"error": "该账号已被管理员禁用"}), 403
    token = create_session(row["id"])
    resp = jsonify({"ok": True, "username": username, "is_admin": bool(row["is_admin"])})
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="Lax", max_age=SESSION_TTL)
    return resp


@app.post("/api/auth/logout")
def api_logout():
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db = get_db()
        db.execute("DELETE FROM sessions WHERE token=?", (token,))
        db.commit()
    resp = jsonify({"ok": True})
    resp.delete_cookie(SESSION_COOKIE)
    return resp


@app.get("/api/auth/me")
def api_me():
    user = current_user()
    if not user:
        return jsonify({"user": None})
    return jsonify({"user": user})


@app.post("/api/auth/change-password")
@login_required
def api_change_password():
    body = request.get_json(silent=True) or {}
    old_pw = body.get("old_password") or ""
    new_pw = body.get("new_password") or ""
    if not old_pw or not new_pw:
        return jsonify({"error": "请填写原密码和新密码"}), 400
    if len(new_pw) < 6:
        return jsonify({"error": "新密码至少 6 位"}), 400
    db = get_db()
    row = db.execute("SELECT password_hash FROM users WHERE id=?", (g.user["id"],)).fetchone()
    if not row or not check_password_hash(row["password_hash"], old_pw):
        return jsonify({"error": "原密码错误"}), 403
    db.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new_pw), g.user["id"]))
    db.commit()
    return jsonify({"ok": True, "message": "密码已修改"})


# ---------------------------------------------------------------------------
# Settings API
# ---------------------------------------------------------------------------

def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "***" + key[-2:]
    return key[:3] + "***" + key[-4:]


@app.get("/api/settings/models")
@login_required
def api_get_models():
    db = get_db()
    rows = db.execute(
        "SELECT model_name, api_key, base_url, endpoint_type FROM model_configs WHERE user_id=?",
        (g.user["id"],),
    ).fetchall()
    existing = {r["model_name"]: r for r in rows}
    items = []
    for m in SUPPORTED_MODELS:
        r = existing.get(m["name"])
        api_key = (r["api_key"] if r else "") or ""
        items.append({
            "model_name": m["name"],
            "endpoint_type": (r["endpoint_type"] if r else m["endpoint_type"]),
            "base_url": (r["base_url"] if r else "") or "",
            "api_key_masked": mask_key(api_key),
            "has_api_key": bool(api_key),
        })
    return jsonify({"models": items})


@app.post("/api/settings/models")
@login_required
def api_set_model():
    body = request.get_json(silent=True) or {}
    model = (body.get("model_name") or "").strip()
    if model not in SUPPORTED_NAMES:
        return jsonify({"error": "不支持的模型"}), 400
    base_url = (body.get("base_url") or "").strip().rstrip("/")
    api_key = (body.get("api_key") or "").strip()
    keep_key = bool(body.get("keep_api_key"))
    db = get_db()
    existing = db.execute(
        "SELECT api_key FROM model_configs WHERE user_id=? AND model_name=?",
        (g.user["id"], model),
    ).fetchone()
    final_key = existing["api_key"] if (existing and keep_key) else api_key
    if existing:
        db.execute(
            "UPDATE model_configs SET api_key=?, base_url=?, updated_at=? WHERE user_id=? AND model_name=?",
            (final_key, base_url, now(), g.user["id"], model),
        )
    else:
        db.execute(
            "INSERT INTO model_configs(user_id,model_name,api_key,base_url,endpoint_type,updated_at) VALUES(?,?,?,?,?,?)",
            (g.user["id"], model, final_key, base_url, DEFAULT_TYPE[model], now()),
        )
    db.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Image generation
# ---------------------------------------------------------------------------

def _ext_from_url(u: str):
    m = re.search(r"\.(png|jpe?g|webp|gif)(?:\?|#|$)", u, re.I)
    if not m:
        return None
    e = m.group(1).lower()
    return "jpg" if e == "jpeg" else e


def _ext_from_mime(mime: str) -> str:
    mime = (mime or "").lower()
    return {
        "jpeg": "jpg",
        "jpg": "jpg",
        "png": "png",
        "webp": "webp",
        "gif": "gif",
        "svg+xml": "svg",
    }.get(mime, "png")


def _describe_error(r: requests.Response) -> str:
    try:
        j = r.json()
    except Exception:  # noqa: BLE001
        return f"HTTP {r.status_code}: {r.text[:200]}"
    err = j.get("error") or j
    if isinstance(err, dict):
        msg = err.get("message") or err.get("msg") or str(err)
        return f"HTTP {r.status_code}: {msg}"
    return f"HTTP {r.status_code}: {err}"


def _all_images_from_text(content: str):
    found = []
    for m in re.finditer(r"!\[[^\]]*\]\(data:image/([\w+]+);base64,([A-Za-z0-9+/=\s]+?)\)", content):
        found.append(("base64", m.group(1).lower(), re.sub(r"\s+", "", m.group(2))))
    if found:
        return found
    for m in re.finditer(r"data:image/([\w+]+);base64,([A-Za-z0-9+/=]+)", content):
        found.append(("base64", m.group(1).lower(), m.group(2)))
    if found:
        return found
    for m in re.finditer(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", content):
        found.append(("url", None, m.group(1)))
    if found:
        return found
    for m in re.finditer(r"(https?://[^\s)]+\.(?:png|jpg|jpeg|webp|gif))", content, re.I):
        found.append(("url", None, m.group(1)))
    return found


def _call_image_generation(cfg: sqlite3.Row, prompt: str, size: str, quality: str, n: int):
    """返回 [(bytes, ext), ...]"""
    url = cfg["base_url"].rstrip("/") + "/v1/images/generations"
    payload = {"model": cfg["model_name"], "prompt": prompt, "n": n}
    if size and size != "auto":
        payload["size"] = size
    if quality and quality != "auto":
        payload["quality"] = quality
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    r = requests.post(url, json=payload, headers=headers, timeout=IMAGE_TIMEOUT)
    if r.status_code >= 400:
        raise RuntimeError(_describe_error(r))
    body = r.json()
    out = []
    for item in body.get("data", []):
        if item.get("b64_json"):
            out.append((base64.b64decode(item["b64_json"]), "png"))
        elif item.get("url"):
            sub = requests.get(item["url"], timeout=IMAGE_TIMEOUT)
            sub.raise_for_status()
            out.append((sub.content, _ext_from_url(item["url"]) or "png"))
    if not out:
        raise RuntimeError("接口未返回图片数据")
    return out


def _call_chat_completion(cfg: sqlite3.Row, prompt: str, size: str, quality: str, n: int):
    """返回 [(bytes, ext), ...]"""
    url = cfg["base_url"].rstrip("/") + "/v1/chat/completions"
    user_prompt = prompt
    hints = []
    if size and size != "auto":
        hints.append(f"图片尺寸: {size}")
    if quality and quality != "auto":
        hints.append(f"画质: {quality}")
    if n and n > 1:
        hints.append(f"请生成 {n} 张")
    if hints:
        user_prompt = prompt + "\n\n" + "；".join(hints)
    payload = {
        "model": cfg["model_name"],
        "messages": [{"role": "user", "content": user_prompt}],
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    r = requests.post(url, json=payload, headers=headers, timeout=CHAT_TIMEOUT)
    if r.status_code >= 400:
        raise RuntimeError(_describe_error(r))
    body = r.json()
    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError("接口未返回任何 choices")
    out = []
    for ch in choices:
        msg = ch.get("message") or {}
        for key in ("images", "image_urls"):
            for item in (msg.get(key) or []):
                if isinstance(item, str) and item.startswith("http"):
                    sub = requests.get(item, timeout=CHAT_TIMEOUT)
                    sub.raise_for_status()
                    out.append((sub.content, _ext_from_url(item) or "png"))
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(
                (c.get("text") or "") if isinstance(c, dict) else str(c) for c in content
            )
        if isinstance(content, str):
            for kind, mime, data in _all_images_from_text(content):
                if kind == "base64":
                    out.append((base64.b64decode(data), _ext_from_mime(mime)))
                else:
                    sub = requests.get(data, timeout=CHAT_TIMEOUT)
                    sub.raise_for_status()
                    out.append((sub.content, _ext_from_url(data) or "png"))
    if not out:
        snippet = ""
        if choices and choices[0].get("message"):
            c = choices[0]["message"].get("content")
            if isinstance(c, str):
                snippet = c[:200]
        raise RuntimeError(f"模型未返回图片数据。预览: {snippet}")
    return out


@app.post("/api/generate")
@login_required
def api_generate():
    body = request.get_json(silent=True) or {}
    model = (body.get("model") or "").strip()
    prompt = (body.get("prompt") or "").strip()
    size = (body.get("size") or "auto").strip()
    quality = (body.get("quality") or "auto").strip()
    try:
        n = int(body.get("n") or 1)
    except (TypeError, ValueError):
        n = 1
    n = max(1, min(4, n))
    if model not in SUPPORTED_NAMES:
        return jsonify({"error": "不支持的模型"}), 400
    if not prompt:
        return jsonify({"error": "提示词不能为空"}), 400
    db = get_db()
    cfg = db.execute(
        "SELECT model_name, api_key, base_url, endpoint_type FROM model_configs WHERE user_id=? AND model_name=?",
        (g.user["id"], model),
    ).fetchone()
    if not cfg or not cfg["api_key"] or not cfg["base_url"]:
        return jsonify({"error": "请先在设置中配置该模型的 API Key 和 Base URL"}), 400

    rec_id = db.execute(
        "INSERT INTO generations(user_id,model_name,prompt,size,quality,n,status,base_url,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (g.user["id"], model, prompt, size, quality, n, "queued", cfg["base_url"], now()),
    ).lastrowid
    db.commit()

    waited = rate_limiter.acquire(cfg["base_url"])

    db.execute("UPDATE generations SET status=? WHERE id=?", ("running", rec_id))
    db.commit()

    try:
        if cfg["endpoint_type"] == "image-generation":
            results = _call_image_generation(cfg, prompt, size, quality, n)
        else:
            results = _call_chat_completion(cfg, prompt, size, quality, n)
        completed_ts = now()
        saved_files = []
        for i, (raw, ext) in enumerate(results):
            fname = make_image_filename(g.user["username"], model, completed_ts, ext)
            (SAVEDPICS_DIR / fname).write_bytes(raw)
            db.execute(
                "INSERT INTO generation_images(generation_id, file_path, position) VALUES(?,?,?)",
                (rec_id, fname, i),
            )
            saved_files.append(fname)
        db.execute(
            "UPDATE generations SET status=?, image_path=?, completed_at=? WHERE id=?",
            ("ok", saved_files[0], completed_ts, rec_id),
        )
        db.commit()
        return jsonify({
            "ok": True,
            "id": rec_id,
            "model": model,
            "wait_seconds": round(waited, 1),
            "completed_at": completed_ts,
            "images": [{"path": f, "url": f"/images/{f}"} for f in saved_files],
        })
    except requests.RequestException as exc:
        db.execute(
            "UPDATE generations SET status=?, error=? WHERE id=?",
            ("error", str(exc)[:500], rec_id),
        )
        db.commit()
        return jsonify({"error": f"网络错误: {exc}"}), 502
    except Exception as exc:  # noqa: BLE001
        db.execute(
            "UPDATE generations SET status=?, error=? WHERE id=?",
            ("error", str(exc)[:500], rec_id),
        )
        db.commit()
        return jsonify({"error": str(exc)}), 502


# ---------------------------------------------------------------------------
# History (current user)
# ---------------------------------------------------------------------------

@app.get("/api/history")
@login_required
def api_history():
    return jsonify({"items": list_generations(user_id=g.user["id"], limit=200)})


def list_generations(*, user_id=None, date_from=None, date_to=None, limit=200):
    db = get_db()
    where = []
    args = []
    if user_id is not None:
        where.append("g.user_id = ?")
        args.append(user_id)
    if date_from is not None:
        where.append("COALESCE(g.completed_at, g.created_at) >= ?")
        args.append(int(date_from))
    if date_to is not None:
        where.append("COALESCE(g.completed_at, g.created_at) <= ?")
        args.append(int(date_to))
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    args.append(int(limit))
    rows = db.execute(
        f"""SELECT g.id, g.model_name, g.prompt, g.size, g.quality, g.n,
                    g.image_path, g.status, g.error, g.created_at, g.completed_at,
                    g.user_id, u.username
            FROM generations g LEFT JOIN users u ON u.id = g.user_id
            {where_sql}
            ORDER BY g.id DESC LIMIT ?""",
        tuple(args),
    ).fetchall()
    if not rows:
        return []
    gen_ids = [r["id"] for r in rows]
    placeholders = ",".join("?" * len(gen_ids))
    img_rows = db.execute(
        f"SELECT generation_id, file_path FROM generation_images WHERE generation_id IN ({placeholders}) ORDER BY position",
        tuple(gen_ids),
    ).fetchall()
    img_map: dict[int, list[str]] = defaultdict(list)
    for ir in img_rows:
        img_map[ir["generation_id"]].append(ir["file_path"])
    items = []
    for r in rows:
        files = img_map.get(r["id"]) or ([r["image_path"]] if r["image_path"] else [])
        items.append({
            "id": r["id"],
            "user_id": r["user_id"],
            "username": r["username"],
            "model": r["model_name"],
            "prompt": r["prompt"],
            "size": r["size"],
            "quality": r["quality"],
            "n": r["n"],
            "image_url": f"/images/{files[0]}" if files else None,
            "files": [{"path": f, "url": f"/images/{f}"} for f in files],
            "status": r["status"],
            "error": r["error"],
            "created_at": r["created_at"],
            "completed_at": r["completed_at"],
        })
    return items


# ---------------------------------------------------------------------------
# Wallet
# ---------------------------------------------------------------------------

@app.get("/api/wallet")
@login_required
def api_wallet():
    db = get_db()
    row = db.execute(
        "SELECT wallet_balance FROM users WHERE id=?", (g.user["id"],)
    ).fetchone()
    return jsonify({"balance": row["wallet_balance"] if row else 0})


@app.post("/api/wallet/topup")
@login_required
def api_topup():
    body = request.get_json(silent=True) or {}
    try:
        amount = float(body.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0 or amount > 10000:
        return jsonify({"error": "充值金额需在 0-10000 之间"}), 400
    db = get_db()
    db.execute(
        "UPDATE users SET wallet_balance = wallet_balance + ? WHERE id=?",
        (amount, g.user["id"]),
    )
    db.commit()
    row = db.execute(
        "SELECT wallet_balance FROM users WHERE id=?", (g.user["id"],)
    ).fetchone()
    return jsonify({"ok": True, "balance": row["wallet_balance"]})


# ---------------------------------------------------------------------------
# Admin API
# ---------------------------------------------------------------------------

@app.get("/api/admin/users")
@admin_required
def api_admin_users():
    db = get_db()
    rows = db.execute(
        """SELECT u.id, u.username, u.is_admin, u.disabled, u.wallet_balance, u.created_at,
                    (SELECT COUNT(*) FROM generations g WHERE g.user_id=u.id) AS gen_count
            FROM users u ORDER BY u.id ASC"""
    ).fetchall()
    return jsonify({
        "users": [
            {
                "id": r["id"],
                "username": r["username"],
                "is_admin": bool(r["is_admin"]),
                "disabled": bool(r["disabled"]),
                "wallet_balance": r["wallet_balance"],
                "created_at": r["created_at"],
                "generation_count": r["gen_count"],
            }
            for r in rows
        ]
    })


@app.post("/api/admin/users/<int:uid>/toggle-disable")
@admin_required
def api_admin_toggle_disable(uid):
    db = get_db()
    row = db.execute("SELECT id, is_admin, disabled FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        return jsonify({"error": "用户不存在"}), 404
    if row["is_admin"]:
        return jsonify({"error": "不能禁用管理员账号"}), 400
    new_val = 0 if row["disabled"] else 1
    db.execute("UPDATE users SET disabled=? WHERE id=?", (new_val, uid))
    if new_val:
        db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    db.commit()
    return jsonify({"ok": True, "disabled": bool(new_val)})


@app.post("/api/admin/users/<int:uid>/reset-password")
@admin_required
def api_admin_reset_password(uid):
    body = request.get_json(silent=True) or {}
    new_pw = (body.get("new_password") or "").strip()
    if len(new_pw) < 6:
        return jsonify({"error": "新密码至少 6 位"}), 400
    db = get_db()
    row = db.execute("SELECT id FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        return jsonify({"error": "用户不存在"}), 404
    db.execute(
        "UPDATE users SET password_hash=? WHERE id=?",
        (generate_password_hash(new_pw), uid),
    )
    db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    db.commit()
    return jsonify({"ok": True, "message": "密码已重置，该用户需重新登录"})


@app.post("/api/admin/users/<int:uid>/delete")
@admin_required
def api_admin_delete_user(uid):
    db = get_db()
    row = db.execute("SELECT id, is_admin FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        return jsonify({"error": "用户不存在"}), 404
    if row["is_admin"]:
        return jsonify({"error": "不能删除管理员账号"}), 400
    if uid == g.user["id"]:
        return jsonify({"error": "不能删除自己"}), 400
    db.execute("DELETE FROM users WHERE id=?", (uid,))
    db.commit()
    return jsonify({"ok": True})


@app.get("/api/admin/generations")
@admin_required
def api_admin_generations():
    user_id = request.args.get("user_id")
    date_from = request.args.get("from")
    date_to = request.args.get("to")
    limit = request.args.get("limit", "200")
    try:
        limit = max(1, min(int(limit), 1000))
    except (TypeError, ValueError):
        limit = 200
    user_id = int(user_id) if (user_id and user_id.isdigit()) else None
    date_from = int(date_from) if (date_from and date_from.isdigit()) else None
    date_to = int(date_to) if (date_to and date_to.isdigit()) else None
    items = list_generations(
        user_id=user_id, date_from=date_from, date_to=date_to, limit=limit
    )
    return jsonify({"items": items})


@app.get("/api/admin/upgrades")
@admin_required
def api_admin_upgrades():
    db = get_db()
    rows = db.execute(
        """SELECT up.id, up.original_name, up.stored_name, up.file_size, up.version,
                    up.note, up.status, up.created_at, u.username AS uploaded_by_name
            FROM upgrade_packages up
            LEFT JOIN users u ON u.id = up.uploaded_by
            ORDER BY up.id DESC LIMIT 100"""
    ).fetchall()
    return jsonify({
        "items": [
            {
                "id": r["id"],
                "original_name": r["original_name"],
                "stored_name": r["stored_name"],
                "file_size": r["file_size"],
                "version": r["version"],
                "note": r["note"],
                "status": r["status"],
                "created_at": r["created_at"],
                "uploaded_by": r["uploaded_by_name"],
            }
            for r in rows
        ]
    })


@app.post("/api/admin/upgrades/upload")
@admin_required
def api_admin_upgrade_upload():
    file = request.files.get("file")
    version = (request.form.get("version") or "").strip()
    note = (request.form.get("note") or "").strip()
    if not file or not file.filename:
        return jsonify({"error": "请选择升级包文件"}), 400
    original_name = Path(file.filename).name
    ext = Path(original_name).suffix.lower()
    if ext not in {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z"}:
        return jsonify({"error": "仅允许上传常见压缩包格式"}), 400
    stored_name = f"{int(time.time())}-{uuid.uuid4().hex[:8]}{ext}"
    target = UPGRADE_DIR / stored_name
    file.save(target)
    file_size = target.stat().st_size
    db = get_db()
    db.execute(
        """INSERT INTO upgrade_packages(uploaded_by, original_name, stored_name, file_size, version, note, status, created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (g.user["id"], original_name, stored_name, file_size, version or None, note or None, "uploaded", now()),
    )
    db.commit()
    return jsonify({
        "ok": True,
        "message": "升级包已保存，当前版本仅预留上传接口，尚不会自动执行升级。",
        "stored_name": stored_name,
        "file_size": file_size,
    })


@app.get("/api/admin/upgrades/download/<path:stored_name>")
@admin_required
def api_admin_upgrade_download(stored_name):
    db = get_db()
    row = db.execute(
        "SELECT stored_name, original_name FROM upgrade_packages WHERE stored_name=? LIMIT 1",
        (stored_name,),
    ).fetchone()
    if not row:
        return jsonify({"error": "升级包不存在"}), 404
    return send_from_directory(UPGRADE_DIR, row["stored_name"], as_attachment=True, download_name=row["original_name"])


@app.post("/api/admin/upgrades/<int:pkg_id>/apply")
@admin_required
def api_admin_upgrade_apply(pkg_id):
    import shutil
    import subprocess
    import zipfile

    db = get_db()
    row = db.execute(
        "SELECT id, stored_name, original_name, status FROM upgrade_packages WHERE id=?",
        (pkg_id,),
    ).fetchone()
    if not row:
        return jsonify({"error": "升级包不存在"}), 404
    if row["status"] == "applied":
        return jsonify({"error": "该升级包已应用过"}), 400
    pkg_path = UPGRADE_DIR / row["stored_name"]
    if not pkg_path.exists():
        return jsonify({"error": "升级包文件丢失"}), 404
    ext = pkg_path.suffix.lower()
    if ext != ".zip":
        return jsonify({"error": "当前仅支持 .zip 格式的在线升级"}), 400

    # 备份当前代码（不含 data/）
    backup_name = f"backup-{int(time.time())}"
    backup_dir = UPGRADE_DIR / backup_name
    try:
        for item in BASE_DIR.iterdir():
            if item.name in ("data", "__pycache__"):
                continue
            dest = backup_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dest)
            else:
                backup_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dest)
    except Exception as exc:
        return jsonify({"error": f"备份失败: {exc}"}), 500

    # 解压覆盖
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = zf.namelist()
            # 检测是否有单层根目录（如 web2pic/app.py）
            top_dirs = {n.split("/")[0] for n in names if "/" in n}
            strip_prefix = ""
            if len(top_dirs) == 1:
                candidate = top_dirs.pop() + "/"
                if all(n.startswith(candidate) or n == candidate.rstrip("/") for n in names):
                    strip_prefix = candidate
            for member in zf.infolist():
                if member.is_dir():
                    continue
                inner_path = member.filename
                if strip_prefix and inner_path.startswith(strip_prefix):
                    inner_path = inner_path[len(strip_prefix):]
                if not inner_path:
                    continue
                # 跳过 data/ 目录，保护用户数据
                if inner_path.startswith("data/") or inner_path == "data":
                    continue
                target = BASE_DIR / inner_path
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, open(target, "wb") as dst:
                    dst.write(src.read())
    except Exception as exc:
        return jsonify({"error": f"解压失败: {exc}"}), 500

    db.execute(
        "UPDATE upgrade_packages SET status=? WHERE id=?", ("applied", pkg_id)
    )
    db.commit()

    # 尝试重启 supervisor（仅 Linux）
    restart_msg = ""
    if platform.system().lower() != "windows":
        try:
            result = subprocess.run(
                ["supervisorctl", "restart", "web2pic"],
                capture_output=True, text=True, timeout=15,
            )
            restart_msg = result.stdout.strip() or result.stderr.strip()
        except Exception as exc:
            restart_msg = f"自动重启失败: {exc}，请手动执行 supervisorctl restart web2pic"

    return jsonify({
        "ok": True,
        "message": "升级包已解压覆盖，data/ 目录已保护。" + (f" 重启结果: {restart_msg}" if restart_msg else " 请手动重启服务。"),
        "backup": backup_name,
    })


@app.get("/api/models")
def api_supported_models():
    return jsonify({"models": SUPPORTED_MODELS})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=25000, debug=False, threaded=True)
