"""Barcha sozlamalar .env orqali olinadi. Maxfiy ma'lumotlar kodda saqlanmaydi."""
import os
import hashlib
from dotenv import load_dotenv

load_dotenv()


def _ids(s: str):
    out = []
    for x in (s or "").replace(" ", "").split(","):
        if x.lstrip("-").isdigit():
            out.append(int(x))
    return out


BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = _ids(os.getenv("ADMIN_IDS", ""))  # bildirishnomalar uchun (ixtiyoriy)
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "").strip()

_pub = os.getenv("PUBLIC_URL", "").strip()
if not _pub and os.getenv("RENDER_EXTERNAL_URL"):
    _pub = os.getenv("RENDER_EXTERNAL_URL", "")
if not _pub and os.getenv("RAILWAY_PUBLIC_DOMAIN"):
    _pub = "https://" + os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
PUBLIC_URL = _pub.rstrip("/")

SECRET_KEY = os.getenv("SECRET_KEY", "").strip() or hashlib.sha256(
    ("shop-secret|" + BOT_TOKEN).encode()
).hexdigest()

DB_PATH = os.getenv("DB_PATH", "data/shop.db")
PORT = int(os.getenv("PORT", "8000"))
BOT_MODE = os.getenv("BOT_MODE", "").strip().lower() or ("webhook" if PUBLIC_URL else "polling")

SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@")

# Tashqi xizmatlar (keyin ulanadi). Bo'sh bo'lsa, tegishli mahsulotlar sotuvga chiqmaydi.
SMM_API_URL = os.getenv("SMM_API_URL", "").strip()
SMM_API_KEY = os.getenv("SMM_API_KEY", "").strip()
FIVESIM_API_KEY = os.getenv("FIVESIM_API_KEY", "").strip()
LOCKSMM_API_KEY = os.getenv("LOCKSMM_API_KEY", "").strip()
RENTZONE_API_KEY = os.getenv("RENTZONE_API_KEY", "").strip()
RENTZONE_API_URL = os.getenv("RENTZONE_API_URL", "https://rentzone.uz/api/v1/").strip()
LOCKSMM_API_URL = os.getenv("LOCKSMM_API_URL", "https://locksmm.uz").strip()
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5").strip()
