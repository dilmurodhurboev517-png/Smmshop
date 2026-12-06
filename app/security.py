import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl
from . import config


def verify_init_data(init_data: str, max_age: int = 86400 * 3):
    """Telegram Mini App initData imzosini bot tokeni orqali tekshiradi."""
    if not init_data or not config.BOT_TOKEN:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        got = parsed.pop("hash", None)
        if not got:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret = hmac.new(b"WebAppData", config.BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, got):
            return None
        if time.time() - int(parsed.get("auth_date", "0")) > max_age:
            return None
        user = json.loads(parsed["user"])
        return user if "id" in user else None
    except Exception:
        return None


def _sign(payload: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_admin_token(ttl: int = 12 * 3600) -> str:
    exp = str(int(time.time()) + ttl)
    return f"{exp}.{_sign('adm' + exp)}"


def check_admin_token(token: str | None) -> bool:
    try:
        exp, sig = (token or "").split(".", 1)
        return int(exp) > time.time() and hmac.compare_digest(sig, _sign("adm" + exp))
    except Exception:
        return False


def check_admin_login(username: str, password: str) -> bool:
    if not config.ADMIN_PASSWORD:
        return False
    a = hmac.compare_digest(username.encode(), config.ADMIN_USERNAME.encode())
    b = hmac.compare_digest(password.encode(), config.ADMIN_PASSWORD.encode())
    return a and b


def webhook_secret() -> str:
    return hashlib.sha256(("wh|" + config.BOT_TOKEN + config.SECRET_KEY).encode()).hexdigest()[:40]


_fails: dict[str, list[float]] = {}


def login_blocked(ip: str) -> bool:
    now = time.time()
    _fails[ip] = [t for t in _fails.get(ip, []) if now - t < 600]
    return len(_fails[ip]) >= 5


def login_failed(ip: str):
    _fails.setdefault(ip, []).append(time.time())
