"""登入、session、公開／私人模式。

- 帳密：.env 的 ADMIN_USERNAME、ADMIN_PASSWORD_HASH（bcrypt）。密碼明碼不落地。
- Session：伺服器端記憶體保存（重啟伺服器即全部登出），cookie 只放隨機 token + HMAC(SESSION_SECRET)。
  HttpOnly、SameSite=Lax；COOKIE_SECURE=1 時加 Secure（上線用 HTTPS 時開）。8 小時絕對過期。
- 登入後模式預設 public；登出或過期 → 回到公開模式（沒有 session 就是公開）。
- 登入失敗限流：同 IP 10 分鐘內 5 次失敗 → 鎖 10 分鐘。
- 是否回傳照片一律由 is_private()（is_admin && mode == "private"）在後端判斷。

產生密碼雜湊：python -m app.auth hash-password
互動建立 .env：  python -m app.auth setup
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import os
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

import bcrypt
from fastapi import HTTPException, Request, Response

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
COOKIE = "rp_session"
SESSION_TTL = 8 * 3600
FAIL_WINDOW = 600
FAIL_LIMIT = 5
LOCK_SECONDS = 600


def load_env(path: Path = ENV_PATH) -> None:
    """極簡 .env 讀取（KEY=VALUE，# 註解），不覆蓋已存在的環境變數，不做 $ 展開。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        os.environ.setdefault(k.strip(), v)


load_env()


def _cfg() -> tuple[str, bytes, bytes] | None:
    u, h, s = (os.environ.get(k, "") for k in ("ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "SESSION_SECRET"))
    if not (u and h and s):
        return None
    return u, h.encode(), s.encode()


# ---------- sessions ----------
_lock = threading.Lock()
_sessions: dict[str, dict] = {}            # token → {"exp": epoch, "mode": "public"|"private"}
_failures: dict[str, deque] = defaultdict(deque)
_locked_until: dict[str, float] = {}


def _sign(token: str, secret: bytes) -> str:
    return hmac.new(secret, token.encode(), hashlib.sha256).hexdigest()


def _session(request: Request) -> dict | None:
    cfg = _cfg()
    raw = request.cookies.get(COOKIE)
    if not cfg or not raw or "." not in raw:
        return None
    token, sig = raw.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(token, cfg[2])):
        return None
    with _lock:
        s = _sessions.get(token)
        if s and s["exp"] < time.time():
            _sessions.pop(token, None)
            return None
        return s


def current_mode(request: Request) -> dict:
    s = _session(request)
    return {"is_admin": bool(s), "mode": s["mode"] if s else "public"}


def is_admin(request: Request) -> bool:
    return _session(request) is not None


def is_private(request: Request) -> bool:
    s = _session(request)
    return bool(s) and s["mode"] == "private"


def require_admin(request: Request) -> dict:
    s = _session(request)
    if not s:
        raise HTTPException(401, "需要管理員登入")
    return s


def require_private(request: Request) -> dict:
    s = require_admin(request)
    if s["mode"] != "private":
        raise HTTPException(403, "需要切換到私人模式")
    return s


# ---------- login / logout / mode ----------
def client_ip(request: Request) -> str:
    # 目前只在本機（或 SSH 通道）執行，直接用連線來源。上線放在反向代理後面時，
    # 要改成只信任代理設定的 X-Forwarded-For，否則所有人會共用同一個 IP 的限流額度。
    return request.client.host if request.client else "unknown"


def check_rate_limit(ip: str) -> None:
    now = time.time()
    with _lock:
        until = _locked_until.get(ip, 0)
        if until > now:
            wait = int(until - now) + 1
            raise HTTPException(429, f"登入失敗次數過多，請 {wait // 60 + 1} 分鐘後再試",
                                headers={"Retry-After": str(wait)})


def record_failure(ip: str) -> None:
    now = time.time()
    with _lock:
        q = _failures[ip]
        q.append(now)
        while q and q[0] < now - FAIL_WINDOW:
            q.popleft()
        if len(q) >= FAIL_LIMIT:
            _locked_until[ip] = now + LOCK_SECONDS
            q.clear()


_DUMMY_HASH = bcrypt.hashpw(b"dummy-password", bcrypt.gensalt(rounds=12))


def verify(username: str, password: str) -> bool:
    cfg = _cfg()
    if not cfg:
        return False
    u, h, _ = cfg
    pw = password.encode()[:72]
    user_ok = hmac.compare_digest(username.encode(), u.encode())
    try:  # 帳號錯也照樣跑一次 bcrypt，避免用回應時間猜帳號
        pw_ok = bcrypt.checkpw(pw, h if user_ok else _DUMMY_HASH)
    except ValueError:
        return False
    return user_ok and pw_ok


def login(request: Request, response: Response, username: str, password: str) -> dict:
    if not _cfg():
        raise HTTPException(503, "伺服器尚未設定管理員帳號（.env）")
    ip = client_ip(request)
    check_rate_limit(ip)
    if not verify(username, password):
        record_failure(ip)
        raise HTTPException(401, "帳號或密碼錯誤")
    with _lock:
        _failures.pop(ip, None)
        now = time.time()
        for t in [t for t, s in _sessions.items() if s["exp"] < now]:
            _sessions.pop(t)
        token = secrets.token_urlsafe(32)
        _sessions[token] = {"exp": now + SESSION_TTL, "mode": "public"}  # 登入後預設公開模式
    response.set_cookie(COOKIE, f"{token}.{_sign(token, _cfg()[2])}", max_age=SESSION_TTL, httponly=True,
                        samesite="lax", secure=os.environ.get("COOKIE_SECURE") == "1", path="/")
    return {"is_admin": True, "mode": "public"}


def logout(request: Request, response: Response) -> dict:
    raw = request.cookies.get(COOKIE, "")
    with _lock:
        _sessions.pop(raw.rsplit(".", 1)[0], None)
    response.delete_cookie(COOKIE, path="/")
    return {"is_admin": False, "mode": "public"}


def set_mode(request: Request, mode: str) -> dict:
    s = require_admin(request)
    if mode not in ("public", "private"):
        raise HTTPException(422, "mode 只能是 public 或 private")
    with _lock:
        s["mode"] = mode
    return {"is_admin": True, "mode": mode}


def reset_state() -> None:
    """測試用：清除所有 session 與限流紀錄。"""
    with _lock:
        _sessions.clear()
        _failures.clear()
        _locked_until.clear()


# ---------- CLI ----------
def _ask_password() -> str:
    while True:
        p1 = getpass.getpass("管理員密碼（至少 12 個字元）：")
        if len(p1) < 12:
            print("太短，請至少 12 個字元。")
            continue
        if len(p1.encode()) > 72:
            print("bcrypt 只取前 72 位元組，請短一點。")
            continue
        if getpass.getpass("再輸入一次：") != p1:
            print("兩次不一致。")
            continue
        return p1


def hash_password(p: str) -> str:
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt(rounds=12)).decode()


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd == "hash-password":
        print(hash_password(_ask_password()))
        return 0
    if cmd == "setup":
        if ENV_PATH.exists():
            print(f"{ENV_PATH} 已存在；要重設請先自行刪除或改用 hash-password 更新 ADMIN_PASSWORD_HASH。")
            return 1
        user = input("管理員帳號：").strip()
        if not user:
            print("帳號不可空白。")
            return 1
        h = hash_password(_ask_password())
        ENV_PATH.write_text(
            "# 不可進 git（已列在 .gitignore）\n"
            f"ADMIN_USERNAME={user}\nADMIN_PASSWORD_HASH='{h}'\nSESSION_SECRET={secrets.token_hex(32)}\n"
            "# 上線改用 HTTPS 時設為 1\nCOOKIE_SECURE=0\n", encoding="utf-8")
        ENV_PATH.chmod(0o600)
        print(f"已寫入 {ENV_PATH}（權限 600）。重啟伺服器後生效。")
        return 0
    print("用法：python -m app.auth hash-password | setup")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
