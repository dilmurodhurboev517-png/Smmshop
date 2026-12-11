import os
import sqlite3
import threading
from . import config

lock = threading.RLock()
_dir = os.path.dirname(config.DB_PATH)
if _dir:
    os.makedirs(_dir, exist_ok=True)
conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None)
conn.row_factory = sqlite3.Row
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA foreign_keys=ON")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY,
  first_name TEXT, username TEXT,
  balance INTEGER NOT NULL DEFAULT 0,
  banned INTEGER NOT NULL DEFAULT 0,
  referred_by INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  category TEXT NOT NULL,
  name TEXT NOT NULL,
  provider TEXT NOT NULL DEFAULT 'manual',
  provider_ref TEXT,
  cost REAL NOT NULL DEFAULT 0,
  price_override INTEGER,
  markup REAL,
  min_qty INTEGER NOT NULL DEFAULT 1,
  max_qty INTEGER NOT NULL DEFAULT 1,
  unit_qty INTEGER NOT NULL DEFAULT 1,
  active INTEGER NOT NULL DEFAULT 1,
  description TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_prod_ref ON products(provider, provider_ref) WHERE provider_ref IS NOT NULL;
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  product_id INTEGER,
  product_name TEXT NOT NULL,
  category TEXT NOT NULL,
  provider TEXT NOT NULL,
  link TEXT, quantity INTEGER NOT NULL DEFAULT 1,
  price INTEGER NOT NULL, cost INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending',
  provider_order_id TEXT, result TEXT,
  refunded INTEGER NOT NULL DEFAULT 0, refunded_amount INTEGER NOT NULL DEFAULT 0,
  posted INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_orders_user ON orders(user_id, id DESC);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL, amount INTEGER NOT NULL,
  method TEXT NOT NULL DEFAULT 'card',
  status TEXT NOT NULL DEFAULT 'pending',
  note TEXT, photo TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  checked_at TEXT
);
CREATE TABLE IF NOT EXISTS promocodes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE, bonus INTEGER NOT NULL,
  max_uses INTEGER NOT NULL DEFAULT 0, used INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  channel_msg_id INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS promo_uses(
  promo_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  PRIMARY KEY(promo_id, user_id)
);
CREATE TABLE IF NOT EXISTS balance_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL, delta INTEGER NOT NULL, reason TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS broadcasts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  admin_id INTEGER NOT NULL DEFAULT 0, kind TEXT NOT NULL DEFAULT 'text',
  text TEXT, file_id TEXT, target TEXT NOT NULL DEFAULT 'all', target_uid INTEGER,
  status TEXT NOT NULL DEFAULT 'draft', total INTEGER NOT NULL DEFAULT 0,
  sent INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
  hash TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, started_at TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS broadcast_log(
  broadcast_id INTEGER NOT NULL, user_id INTEGER NOT NULL, status TEXT NOT NULL, error TEXT,
  PRIMARY KEY(broadcast_id, user_id)
);
CREATE TABLE IF NOT EXISTS design_texts(
  key TEXT PRIMARY KEY, value TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS design_buttons(key TEXT PRIMARY KEY, label TEXT, style TEXT, icon TEXT);
CREATE TABLE IF NOT EXISTS design_inline(src TEXT PRIMARY KEY, label TEXT, style TEXT, icon TEXT);
CREATE TABLE IF NOT EXISTS design_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL, key TEXT NOT NULL, old TEXT, new TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS admins(
  user_id INTEGER PRIMARY KEY, added_by INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id INTEGER NOT NULL UNIQUE, user_id INTEGER NOT NULL,
  rating INTEGER NOT NULL, comment TEXT, hidden INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS tickets(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL, text TEXT, photo TEXT,
  status TEXT NOT NULL DEFAULT 'open', answer TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, answered_at TEXT
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS api_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT, ok INTEGER, detail TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

GIFTS = [
    ("🧸 Ayiqcha", 15), ("❤️ Yurak", 15),
    ("🎁 Gift", 25), ("🌹 Atirgul", 25),
    ("🎂 Tort", 50), ("💐 Gullar", 50), ("🍾 Sharbat", 50), ("🚀 Raketa", 50),
    ("🏆 Kubok", 100), ("💎 Diamond", 100), ("💍 Uzuk", 100),
]

DEFAULTS = {"markup": "20", "min_topup": "5000", "ref_bonus": "100", "markup_number": "10",
            "gift_auto": "1", "stars_price": "220", "stars_min": "50", "stars_max": "100000", "stars_daily": "0"}


def init():
    with lock:
        conn.executescript(SCHEMA)
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)")]
        if "referred_by" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN referred_by INTEGER")
        if "channel_msg_id" not in [r["name"] for r in conn.execute("PRAGMA table_info(promocodes)")]:
            conn.execute("ALTER TABLE promocodes ADD COLUMN channel_msg_id INTEGER")
        if "photo" not in [r["name"] for r in conn.execute("PRAGMA table_info(payments)")]:
            conn.execute("ALTER TABLE payments ADD COLUMN photo TEXT")
        if "posted" not in [r["name"] for r in conn.execute("PRAGMA table_info(orders)")]:
            conn.execute("ALTER TABLE orders ADD COLUMN posted INTEGER NOT NULL DEFAULT 0")
        for k, v in DEFAULTS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        conn.execute("UPDATE settings SET value='10' WHERE key='markup_number' AND (value IS NULL OR value='')")
        conn.execute("UPDATE broadcasts SET status='paused' WHERE status='running'")   # server qayta ishga tushsa, yarim yo'lda qolganlar pauzada
        if conn.execute("SELECT 1 FROM settings WHERE key='gifts_v2'").fetchone() is None:
            # eski (birinchi) Gift ro'yxatini olib tashlab, yangisini qo'yamiz. 1 Stars = 220 so'm
            for stars in (15, 25, 50, 100):
                conn.execute("DELETE FROM products WHERE category='gift' AND name=?", (f"🎁 Gift {stars} Stars",))
            for name, stars in GIFTS:
                conn.execute(
                    "INSERT INTO products(category,name,provider,price_override,min_qty,max_qty,unit_qty,description)"
                    " VALUES('gift',?, 'manual', ?, 1, 1, 1, ?)",
                    (f"{name} {stars} stars", stars * 220, f"{stars} Stars qiymatidagi sovg'a"),
                )
            conn.execute("INSERT INTO settings(key,value) VALUES('gifts_v2','1')")


def q(sql, args=()):
    with lock:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def one(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql, args=()):
    with lock:
        return conn.execute(sql, args)


def get_setting(key, default=""):
    r = one("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r and r["value"] is not None else default


def set_setting(key, value):
    ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
