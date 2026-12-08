"""Biznes mantiq: narxlar, buyurtmalar, balans, promokod, sinxronizatsiya."""
import html
import json
import logging
import math
import re
import time
from fastapi import HTTPException
from . import db, providers

log = logging.getLogger("shop")

CATS = {
    "insta": "Instagram", "tg": "Telegram", "tiktok": "TikTok", "other_smm": "Boshqa SMM",
    "gift": "Gift", "premium": "Telegram Premium", "stars": "Telegram Stars",
}
MANUAL_CATS = ("gift", "premium", "stars")
STATUS_UZ = {
    "pending": "Kutilmoqda", "processing": "Jarayonda", "completed": "Bajarildi",
    "partial": "Qisman bajarildi", "canceled": "Bekor qilindi", "error": "Xato",
}


class ApiError(HTTPException):
    def __init__(self, code: int, msg: str):
        super().__init__(code, msg)


def fnum(key, default=0.0):
    try:
        return float(db.get_setting(key, str(default)) or default)
    except ValueError:
        return default


def money(n) -> str:
    return f"{int(n):,}".replace(",", " ") + " so'm"


# ---------- narxlar ----------
def provider_ok(name: str) -> bool:
    if name == "smm":
        return providers.smm.configured
    if name == "fivesim":
        return providers.fivesim.configured
    if name == "manual":
        return True  # Gift/Premium/Stars: admin o'zi yetkazib beradi
    return False


def unit_price(p):
    """Sotuv narxi (so'm). Narx aniqlanmagan bo'lsa None — mahsulot sotilmaydi."""
    if p.get("price_override"):
        return int(p["price_override"])
    if p["provider"] != "smm" or not p["cost"]:
        return None
    rate = fnum("usd_rate")
    if not rate:
        return None
    mk = p["markup"] if p.get("markup") is not None else fnum("markup", 20)
    return math.ceil(p["cost"] * rate * (1 + mk / 100))


def total_price(p, qty):
    up = unit_price(p)
    return None if up is None else math.ceil(up * qty / p["unit_qty"])


def cost_total(p, qty) -> int:
    if p["provider"] == "smm":
        return math.ceil(p["cost"] * fnum("usd_rate") * qty / p["unit_qty"])
    return math.ceil(p["cost"] * qty / p["unit_qty"])


def available(p) -> bool:
    return bool(p["active"]) and provider_ok(p["provider"]) and unit_price(p) is not None


def public_product(p):
    return {
        "id": p["id"], "name": p["name"], "category": p["category"], "price": unit_price(p),
        "unit_qty": p["unit_qty"], "min": p["min_qty"], "max": p["max_qty"],
        "description": p.get("description") or "",
    }


def number_markup() -> float:
    """Raqamlar: provayder narxiga qo'shiladigan ustama (standart 10%)."""
    v = (db.get_setting("markup_number", "") or "").strip()
    try:
        return float(v) if v != "" else 10.0
    except ValueError:
        return 10.0


def ls_sale(cost: int) -> int:
    return math.ceil(cost * (1 + number_markup() / 100))


_cache: dict = {}


async def _cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = await fn()
    _cache[key] = (time.time(), val)
    return val


async def ls_networks():
    return await _cached("ls_nets", 300, providers.locksmm.networks)


async def ls_listing(service: str):
    nets = {n["code"]: n for n in await ls_networks()}
    if service not in nets:
        raise ApiError(400, "Noto'g'ri xizmat")
    return await _cached("ls_" + service, 45, lambda: providers.locksmm.listing(service, nets[service].get("type", "sms")))


def number_price(cost_rub: float):
    rate = fnum("rub_rate")
    if not rate:
        return None
    return math.ceil(cost_rub * rate * (1 + fnum("markup", 20) / 100))


# ---------- balans ----------
def adjust_balance(uid: int, delta: int, reason: str):
    with db.lock:
        c = db.ex("UPDATE users SET balance=balance+? WHERE id=? AND balance+?>=0", (delta, uid, delta))
        if c.rowcount == 0:
            raise ApiError(400, "Balans manfiy bo'lib qolishi mumkin emas yoki foydalanuvchi topilmadi")
        db.ex("INSERT INTO balance_log(user_id,delta,reason) VALUES(?,?,?)", (uid, delta, reason))


def refund_order(oid: int, amount: int | None = None) -> int:
    with db.lock:
        o = db.one("SELECT * FROM orders WHERE id=?", (oid,))
        if not o or o["refunded"]:
            return 0
        amt = o["price"] if amount is None else max(0, min(int(amount), o["price"]))
        db.ex("UPDATE orders SET refunded=1, refunded_amount=? WHERE id=?", (amt, oid))
        if amt:
            adjust_balance(o["user_id"], amt, f"Buyurtma #{oid} qaytarildi")
        return amt


async def notify(uid: int, text: str):
    from . import botapp
    if botapp.bot:
        try:
            await botapp.bot.send_message(uid, text)
        except Exception as e:
            log.info("notify %s failed: %s", uid, e)


# ---------- kanallar: majburiy obuna, promokod va buyurtma kanallari ----------
_CH_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")


def norm_channel(s: str):
    """'@kanal', 't.me/kanal', 'https://t.me/kanal' yoki -100... ID ni normallashtiradi. Noto'g'ri bo'lsa None."""
    s = (s or "").strip()
    if re.fullmatch(r"-100\d{5,}", s):
        return s
    for pre in ("https://t.me/", "http://t.me/", "t.me/", "@"):
        if s.lower().startswith(pre):
            s = s[len(pre):]
            break
    s = s.split("/")[0].split("?")[0]
    return "@" + s if _CH_RE.match(s) else None


def parse_channels(v: str) -> list:
    out = []
    for tok in re.split(r"[,\s]+", v or ""):
        ch = norm_channel(tok)
        if ch and ch not in out:
            out.append(ch)
    return out


def chat_ref(ch: str):
    return int(ch) if ch.lstrip("-").isdigit() else ch


def promo_text(p, ended: bool = False) -> str:
    over = ended or not p["active"] or (p["max_uses"] and p["used"] >= p["max_uses"])
    lim = f"{p['used']}/{p['max_uses']}" if p["max_uses"] else "∞"
    t = (f"🎁 <b>PROMOKOD</b>\n\n🏷 Promokod: <code>{html.escape(p['code'])}</code>\n"
         f"💵 Bonus: <b>{money(p['bonus'])}</b>\n👥 Limit: <b>{lim}</b>\n\n")
    t += "⛔ <b>Bu promokod tugadi!</b>" if over else "Promokodni botda «💵 Mening hisobim» → «🎁 Promokod kiritish» orqali kiriting."
    return t


async def post_promo(pid: int) -> bool:
    from . import botapp
    ch = norm_channel(db.get_setting("promo_channel", ""))
    p = db.one("SELECT * FROM promocodes WHERE id=?", (pid,))
    if not (ch and botapp.bot and p):
        return False
    try:
        msg = await botapp.bot.send_message(chat_ref(ch), promo_text(p), reply_markup=await botapp.open_bot_kb())
        db.ex("UPDATE promocodes SET channel_msg_id=? WHERE id=?", (msg.message_id, pid))
        return True
    except Exception as e:
        log.warning("promo post: %s", e)
        return False


async def refresh_promo_post(pid: int, ended: bool = False):
    from . import botapp
    ch = norm_channel(db.get_setting("promo_channel", ""))
    p = db.one("SELECT * FROM promocodes WHERE id=?", (pid,))
    if not (ch and botapp.bot and p and p["channel_msg_id"]):
        return
    over = ended or not p["active"] or (p["max_uses"] and p["used"] >= p["max_uses"])
    try:
        await botapp.bot.edit_message_text(promo_text(p, ended), chat_id=chat_ref(ch), message_id=p["channel_msg_id"],
                                           reply_markup=None if over else await botapp.open_bot_kb())
    except Exception as e:
        log.info("promo edit: %s", e)


async def redeem_promo_full(uid: int, code: str) -> int:
    bonus = redeem_promo(uid, code)
    p = db.one("SELECT id FROM promocodes WHERE code=?", ((code or "").strip().upper(),))
    if p:
        await refresh_promo_post(p["id"])
    return bonus


def _mask(o) -> str:
    name = (o.get("first_name") or "Mijoz").strip()
    uid = str(o["user_id"])
    return f"{html.escape(name[:1])}*** · ID {uid[:2]}***{uid[-2:]}"


async def post_order_done(oid: int):
    """Buyurtma bajarilganda buyurtmalar kanaliga e'lon (bir marta). Havola va raqamlar yashiriladi."""
    from . import botapp
    ch = norm_channel(db.get_setting("order_channel", ""))
    if not (ch and botapp.bot):
        return
    with db.lock:
        if db.ex("UPDATE orders SET posted=1 WHERE id=? AND posted=0", (oid,)).rowcount == 0:
            return
    o = db.one("SELECT o.*, u.first_name FROM orders o LEFT JOIN users u ON u.id=o.user_id WHERE o.id=?", (oid,))
    if not o:
        return
    t = f"✅ <b>Buyurtma bajarildi</b>\n\n📦 Xizmat: <b>{html.escape(o['product_name'])}</b>\n"
    if o["category"] not in ("number", "stars", "gift", "premium") and o["quantity"] > 1:
        t += f"🔢 Miqdor: <b>{o['quantity']}</b>\n"
    t += f"💰 Summa: <b>{money(o['price'])}</b>\n👤 Mijoz: {_mask(o)}\n🆔 Buyurtma: #{oid}"
    try:
        await botapp.bot.send_message(chat_ref(ch), t, reply_markup=await botapp.open_bot_kb())
    except Exception as e:
        log.warning("order post: %s", e)


async def notify_admins_payment(pid: int):
    """Adminlarga to'lov haqida tasdiqlash tugmalari bilan xabar (botda ham, panelda ham tasdiqlash mumkin)."""
    from . import botapp, config
    p = db.one("SELECT p.*, u.username, u.first_name FROM payments p LEFT JOIN users u ON u.id=p.user_id WHERE p.id=?", (pid,))
    if not botapp.bot or not p:
        return
    text = (f"💳 <b>To'lov #{pid}</b>\nMijoz: {html.escape(p['first_name'] or '')} (@{html.escape(p['username'] or '-')}) · ID {p['user_id']}\n"
            f"Summa: <b>{money(p['amount'])}</b>\nIzoh kodi: P{pid}\n\nPul kartaga tushganini tekshirib tasdiqlang.")
    for a in config.ADMIN_IDS:
        try:
            await botapp.bot.send_message(a, text, reply_markup=botapp.pay_kb(pid))
        except Exception as e:
            log.info("admin notify %s: %s", a, e)


async def notify_admins_order(oid: int):
    from . import botapp, config
    o = db.one("SELECT o.*, u.username, u.first_name FROM orders o LEFT JOIN users u ON u.id=o.user_id WHERE o.id=?", (oid,))
    if not botapp.bot or not o:
        return
    text = (f"🆕 <b>Buyurtma #{oid}</b> (o'zingiz yetkazasiz)\n{html.escape(o['product_name'])}\nQabul qiluvchi: {html.escape(o['link'] or '')}\n"
            f"Miqdor: {o['quantity']}\nSumma: <b>{money(o['price'])}</b>\nMijoz: {html.escape(o['first_name'] or '')} (@{html.escape(o['username'] or '-')}) · ID {o['user_id']}")
    for a in config.ADMIN_IDS:
        try:
            await botapp.bot.send_message(a, text, reply_markup=botapp.order_kb(oid))
        except Exception as e:
            log.info("admin notify %s: %s", a, e)


async def notify_admins(text: str):
    from . import config
    for a in config.ADMIN_IDS:
        await notify(a, text)


# ---------- buyurtmalar ----------
async def create_order(uid: int, product_id: int, link: str, qty: int):
    p = db.one("SELECT * FROM products WHERE id=?", (product_id,))
    if not p or not available(p):
        raise ApiError(404, "Mahsulot hozir sotuvda emas")
    link = (link or "").strip()[:500]
    if not link:
        raise ApiError(400, "Havola yoki username kiriting")
    if p["category"] in MANUAL_CATS or p["provider"] == "manual":
        qty = 1
        link = norm_username(link)
    if qty < p["min_qty"] or qty > p["max_qty"]:
        raise ApiError(400, f"Miqdor {p['min_qty']} dan {p['max_qty']} gacha bo'lishi kerak")
    price = total_price(p, qty)
    with db.lock:
        c = db.ex("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (price, uid, price))
        if c.rowcount == 0:
            raise ApiError(402, "Balans yetarli emas. Hisobni to'ldiring")
        oid = db.ex(
            "INSERT INTO orders(user_id,product_id,product_name,category,provider,link,quantity,price,cost,status)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (uid, p["id"], p["name"], p["category"], p["provider"], link, qty, price, cost_total(p, qty),
             "pending"),
        ).lastrowid
        db.ex("INSERT INTO balance_log(user_id,delta,reason) VALUES(?,?,?)", (uid, -price, f"Buyurtma #{oid}"))
    if p["provider"] == "smm":
        try:
            pid = await providers.smm.add(p["provider_ref"], link, qty)
            db.ex("UPDATE orders SET provider_order_id=?, status='processing', updated_at=CURRENT_TIMESTAMP WHERE id=?", (pid, oid))
        except providers.ProviderError as e:
            db.ex("UPDATE orders SET status='error', result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (str(e)[:200], oid))
            refund_order(oid)
            raise ApiError(502, "Xizmat vaqtincha ishlamayapti. Pul balansingizga qaytarildi")
    else:
        await notify_admins_order(oid)
    return db.one("SELECT * FROM orders WHERE id=?", (oid,))


async def _buy_locksmm(uid: int, service: str, country: str):
    nets = {n["code"]: n for n in await ls_networks()}
    net = nets.get(service)
    if not net:
        raise ApiError(404, "Bu xizmat hozir sotuvda emas")
    ntype = net.get("type", "sms")
    try:
        rows = await providers.locksmm.listing(service, ntype)   # yangi narx, keshsiz
    except providers.ProviderError:
        raise ApiError(502, "Raqamlar xizmati javob bermadi")
    row = next((r for r in rows if r["code"] == country and r["count"] != 0), None)
    if not row:
        raise ApiError(404, "Bu raqam hozir mavjud emas")
    price = ls_sale(row["price"])
    with db.lock:
        c = db.ex("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (price, uid, price))
        if c.rowcount == 0:
            raise ApiError(402, "Balans yetarli emas. Hisobni to'ldiring")
        oid = db.ex(
            "INSERT INTO orders(user_id,product_name,category,provider,link,quantity,price,cost,status)"
            " VALUES(?,?,'number','locksmm',?,1,?,?, 'pending')",
            (uid, f"{net.get('name', service)} · {row['name']}", f"{service}/{country}", price, row["price"]),
        ).lastrowid
        db.ex("INSERT INTO balance_log(user_id,delta,reason) VALUES(?,?,?)", (uid, -price, f"Raqam #{oid}"))
    try:
        res = await providers.locksmm.buy(service, ntype, country, row["price"])
        db.ex(
            "UPDATE orders SET provider_order_id=?, status='processing', result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (str(res["id"]), json.dumps({"phone": res.get("phone"), "code": None, "type": ntype}), oid),
        )
    except providers.ProviderError as e:
        d = e.data or {}
        if d.get("pending"):
            # Javob kechikdi: pul provayderda zaxirada. QAYTA YUBORMAYMIZ, qaytarmaymiz — admin kuzatadi.
            if d.get("id"):
                db.ex("UPDATE orders SET provider_order_id=?, status='processing', result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                      (str(d["id"]), json.dumps({"phone": d.get("phone"), "code": None, "type": ntype}), oid))
            await notify_admins(f"⚠️ Raqam buyurtmasi #{oid} 'pending' holatida (LockSMM javobi kechikdi). Tekshiring.")
            raise ApiError(202, "Buyurtma tekshirilmoqda. Natija Profil → Buyurtmalarim da ko'rinadi, qayta bosmang")
        db.ex("UPDATE orders SET status='error', result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (json.dumps({"error": str(e)[:150]}), oid))
        refund_order(oid)
        if "Balans yetarli emas" in str(e) or "IP" in str(e):
            await notify_admins(f"⚠️ LockSMM xatosi: {e}")
        raise ApiError(502, "Raqam olinmadi. Pul balansingizga qaytarildi")
    return db.one("SELECT * FROM orders WHERE id=?", (oid,))


_USER_RE = re.compile(r"^@?[A-Za-z][A-Za-z0-9_]{3,31}$")


def norm_username(s: str) -> str:
    s = (s or "").strip()
    if not _USER_RE.match(s):
        raise ApiError(400, "To'g'ri Telegram @username kiriting")
    return "@" + s.lstrip("@")


def stars_config() -> dict:
    return {"price": int(fnum("stars_price", 220)), "min": int(fnum("stars_min", 50)), "max": int(fnum("stars_max", 100000)),
            "daily": int(fnum("stars_daily", 0))}


def stars_used_today(uid: int) -> int:
    r = db.one(
        "SELECT COALESCE(SUM(quantity),0) n FROM orders WHERE user_id=? AND category='stars'"
        " AND status NOT IN ('canceled','error') AND date(created_at,'+5 hours')=date('now','+5 hours')", (uid,))
    return int(r["n"])


async def create_stars_order(uid: int, username: str, qty: int):
    cfg = stars_config()
    if cfg["price"] <= 0:
        raise ApiError(503, "Stars hozircha sotuvda emas")
    if qty < cfg["min"] or qty > cfg["max"]:
        raise ApiError(400, f"Stars miqdori {cfg['min']} dan {cfg['max']} gacha bo'lishi kerak")
    username = norm_username(username)
    if cfg["daily"] > 0:
        used = stars_used_today(uid)
        if used + qty > cfg["daily"]:
            raise ApiError(400, f"Kunlik limit {cfg['daily']} Stars. Bugun yana {max(cfg['daily'] - used, 0)} Stars olishingiz mumkin")
    price = qty * cfg["price"]
    cost = math.ceil(qty * fnum("stars_cost", 0))
    with db.lock:
        c = db.ex("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (price, uid, price))
        if c.rowcount == 0:
            raise ApiError(402, "Balans yetarli emas. Hisobni to'ldiring")
        oid = db.ex(
            "INSERT INTO orders(user_id,product_name,category,provider,link,quantity,price,cost,status)"
            " VALUES(?,?,'stars','manual',?,?,?,?, 'pending')",
            (uid, f"{qty} Stars", username, qty, price, cost),
        ).lastrowid
        db.ex("INSERT INTO balance_log(user_id,delta,reason) VALUES(?,?,?)", (uid, -price, f"Stars #{oid}"))
    await notify_admins_order(oid)
    return db.one("SELECT * FROM orders WHERE id=?", (oid,))


async def buy_number(uid: int, service: str, country: str, operator: str = ""):
    if providers.locksmm.configured:
        return await _buy_locksmm(uid, service, country)
    if not providers.fivesim.configured:
        raise ApiError(503, "Raqamlar xizmati ulanmagan")
    try:
        rows = await providers.fivesim.prices(service)
    except providers.ProviderError:
        raise ApiError(502, "Raqamlar xizmati javob bermadi")
    row = next((r for r in rows if r["country"] == country and r["operator"] == operator), None)
    if not row:
        raise ApiError(404, "Bu raqam hozir mavjud emas")
    price = number_price(row["cost"])
    if price is None:
        raise ApiError(503, "Raqam narxi sozlanmagan")
    with db.lock:
        c = db.ex("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (price, uid, price))
        if c.rowcount == 0:
            raise ApiError(402, "Balans yetarli emas. Hisobni to'ldiring")
        oid = db.ex(
            "INSERT INTO orders(user_id,product_name,category,provider,link,quantity,price,cost,status)"
            " VALUES(?,?,'number','fivesim',?,1,?,?, 'pending')",
            (uid, f"{service} · {country}", f"{service}/{country}", price,
             math.ceil(row["cost"] * fnum("rub_rate"))),
        ).lastrowid
        db.ex("INSERT INTO balance_log(user_id,delta,reason) VALUES(?,?,?)", (uid, -price, f"Raqam #{oid}"))
    try:
        res = await providers.fivesim.buy(country, operator, service)
        phone = res.get("phone")
        if not phone:
            raise providers.ProviderError("Raqam qaytmadi")
        db.ex(
            "UPDATE orders SET provider_order_id=?, status='processing', result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (str(res["id"]), json.dumps({"phone": phone, "code": None}), oid),
        )
    except providers.ProviderError as e:
        db.ex("UPDATE orders SET status='error', result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (json.dumps({"error": str(e)[:150]}), oid))
        refund_order(oid)
        raise ApiError(502, "Raqam olinmadi. Pul balansingizga qaytarildi")
    return db.one("SELECT * FROM orders WHERE id=?", (oid,))


async def cancel_number(uid: int, oid: int):
    o = db.one("SELECT * FROM orders WHERE id=? AND user_id=?", (oid, uid))
    if not o or o["category"] != "number" or o["status"] != "processing":
        raise ApiError(400, "Bu buyurtmani bekor qilib bo'lmaydi")
    res = json.loads(o["result"] or "{}")
    if res.get("code"):
        raise ApiError(400, "Kod allaqachon kelgan")
    if o["provider"] == "locksmm":
        if res.get("type") == "telegram":
            raise ApiError(400, "Telegram raqamini bekor qilib bo'lmaydi")
        try:
            await providers.locksmm.cancel(o["provider_order_id"])
        except providers.ProviderError as e:
            w = (e.data or {}).get("wait")
            if w:
                raise ApiError(400, f"Bekor qilish uchun yana {w} soniya kuting")
            raise ApiError(502, "Bekor qilib bo'lmadi, birozdan so'ng urinib ko'ring")
    else:
        try:
            await providers.fivesim.cancel(o["provider_order_id"])
        except providers.ProviderError:
            raise ApiError(502, "Bekor qilib bo'lmadi, birozdan so'ng urinib ko'ring")
    db.ex("UPDATE orders SET status='canceled', updated_at=CURRENT_TIMESTAMP WHERE id=?", (oid,))
    refund_order(oid)


async def sync_one(o):
    oid = o["id"]
    if o["provider"] == "smm":
        st = await providers.smm.status(o["provider_order_id"])
        s = str(st.get("status", "")).lower()
        if s == "completed":
            db.ex("UPDATE orders SET status='completed', updated_at=CURRENT_TIMESTAMP WHERE id=?", (oid,))
            await notify(o["user_id"], f"✅ Buyurtma #{oid} bajarildi: {o['product_name']}")
            await post_order_done(oid)
        elif s in ("canceled", "cancelled", "refunded", "fail", "failed"):
            db.ex("UPDATE orders SET status='canceled', updated_at=CURRENT_TIMESTAMP WHERE id=?", (oid,))
            amt = refund_order(oid)
            await notify(o["user_id"], f"❌ Buyurtma #{oid} bekor qilindi. {money(amt)} balansga qaytarildi.")
        elif s == "partial":
            remains = int(float(st.get("remains", 0) or 0))
            amt = math.floor(o["price"] * remains / max(o["quantity"], 1))
            db.ex("UPDATE orders SET status='partial', updated_at=CURRENT_TIMESTAMP WHERE id=?", (oid,))
            amt = refund_order(oid, amt)
            await notify(o["user_id"], f"⚠️ Buyurtma #{oid} qisman bajarildi. {money(amt)} qaytarildi.")
        elif s in ("in progress", "processing", "pending") and o["status"] != "processing":
            db.ex("UPDATE orders SET status='processing', updated_at=CURRENT_TIMESTAMP WHERE id=?", (oid,))
    elif o["provider"] == "locksmm":
        st = await providers.locksmm.status(o["provider_order_id"])
        state = st.get("state")
        data = json.loads(o["result"] or "{}")
        if state == "received" and st.get("sms"):
            data["code"] = st["sms"]
            if st.get("password"):
                data["password"] = st["password"]
            db.ex("UPDATE orders SET status='completed', result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (json.dumps(data), oid))
            await notify(o["user_id"], f"📩 Raqam #{oid} uchun kod keldi: {data['code']}")
            await post_order_done(oid)
        elif state in ("canceled", "expired"):
            db.ex("UPDATE orders SET status='canceled', updated_at=CURRENT_TIMESTAMP WHERE id=?", (oid,))
            if data.get("type") == "telegram":
                await notify(o["user_id"], f"❌ Raqam #{oid} muddati tugadi (kod olinmadi). Telegram raqamlari uchun pul qaytarilmaydi.")
            else:
                amt = refund_order(oid)
                await notify(o["user_id"], f"❌ Raqam #{oid} bekor bo'ldi. {money(amt)} qaytarildi.")
    elif o["provider"] == "fivesim":
        res = await providers.fivesim.check(o["provider_order_id"])
        sms = res.get("sms") or []
        status = str(res.get("status", "")).upper()
        data = json.loads(o["result"] or "{}")
        if sms:
            data["code"] = sms[-1].get("code") or sms[-1].get("text", "")[:20]
            db.ex("UPDATE orders SET status='completed', result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (json.dumps(data), oid))
            try:
                await providers.fivesim.finish(o["provider_order_id"])
            except providers.ProviderError:
                pass
            await notify(o["user_id"], f"📩 Raqam #{oid} uchun kod keldi: {data['code']}")
            await post_order_done(oid)
        elif status in ("CANCELED", "TIMEOUT", "BANNED"):
            db.ex("UPDATE orders SET status='canceled', updated_at=CURRENT_TIMESTAMP WHERE id=?", (oid,))
            amt = refund_order(oid)
            await notify(o["user_id"], f"❌ Raqam #{oid} bekor bo'ldi. {money(amt)} qaytarildi.")


async def sync_orders():
    rows = db.q(
        "SELECT * FROM orders WHERE status IN ('pending','processing') AND provider_order_id IS NOT NULL"
        " AND provider IN ('smm','fivesim','locksmm') ORDER BY id LIMIT 200"
    )
    for o in rows:
        try:
            await sync_one(o)
        except providers.ProviderError:
            pass
        except Exception as e:
            log.exception("sync order %s: %s", o["id"], e)


async def import_smm_services():
    data = await providers.smm.services()
    if not isinstance(data, list):
        raise providers.ProviderError("Xizmatlar ro'yxati noto'g'ri formatda")
    added = updated = 0
    for s in data:
        try:
            ref = str(s["service"])
            cat_name = (s.get("category") or "").lower()
            name_l = (s.get("name") or "").lower()
            cat = "other_smm"
            if "instagram" in cat_name or "instagram" in name_l:
                cat = "insta"
            elif "telegram" in cat_name or "telegram" in name_l:
                cat = "tg"
            elif "tiktok" in cat_name or "tik tok" in cat_name:
                cat = "tiktok"
            name = (s.get("name") or ref)[:200]
            args = (cat, name, float(s["rate"]), int(float(s.get("min", 1))), int(float(s.get("max", 1))), (s.get("category") or "")[:200], ref)
            with db.lock:
                c = db.ex("UPDATE products SET category=?, name=?, cost=?, min_qty=?, max_qty=?, description=? WHERE provider='smm' AND provider_ref=?", args)
                if c.rowcount == 0:
                    db.ex(
                        "INSERT INTO products(category,name,provider,provider_ref,cost,min_qty,max_qty,unit_qty,description)"
                        " VALUES(?,?, 'smm',?,?,?,?,1000,?)",
                        (cat, name, ref, float(s["rate"]), args[3], args[4], args[5]),
                    )
                    added += 1
                else:
                    updated += 1
        except (KeyError, ValueError, TypeError):
            continue
    return added, updated


# ---------- promokod / to'lov ----------
def redeem_promo(uid: int, code: str) -> int:
    code = (code or "").strip().upper()
    with db.lock:
        p = db.one("SELECT * FROM promocodes WHERE code=? AND active=1", (code,))
        if not p:
            raise ApiError(404, "Promokod topilmadi yoki faol emas")
        if p["max_uses"] and p["used"] >= p["max_uses"]:
            raise ApiError(400, "Promokod limiti tugagan")
        if db.one("SELECT 1 x FROM promo_uses WHERE promo_id=? AND user_id=?", (p["id"], uid)):
            raise ApiError(400, "Siz bu promokoddan allaqachon foydalangansiz")
        db.ex("INSERT INTO promo_uses(promo_id,user_id) VALUES(?,?)", (p["id"], uid))
        db.ex("UPDATE promocodes SET used=used+1 WHERE id=?", (p["id"],))
        adjust_balance(uid, p["bonus"], f"Promokod {code}")
        return p["bonus"]


async def apply_referral(uid: int, ref_id: int):
    """Yangi foydalanuvchi referal havola orqali kirsa, taklif qilgan odamga bonus beradi (1 marta)."""
    bonus = int(fnum("ref_bonus", 100))
    if bonus <= 0 or ref_id == uid:
        return None
    with db.lock:
        ref = db.one("SELECT id, banned FROM users WHERE id=?", (ref_id,))
        if not ref or ref["banned"]:
            return None
        c = db.ex("UPDATE users SET referred_by=? WHERE id=? AND referred_by IS NULL", (ref_id, uid))
        if c.rowcount == 0:
            return None
        adjust_balance(ref_id, bonus, f"Referal: {uid}")
    await notify(ref_id, f"👥 Sizning havolangiz orqali yangi do'st keldi! Balansingizga {money(bonus)} qo'shildi.")
    return ref_id


def create_payment(uid: int, amount: int) -> dict:
    card = db.get_setting("card_number")
    if not card:
        raise ApiError(503, "To'lov usuli hali sozlanmagan")
    mn = int(fnum("min_topup", 5000))
    if amount < mn or amount > 100_000_000:
        raise ApiError(400, f"Summa {money(mn)} dan 100 000 000 gacha bo'lishi kerak")
    open_n = db.one("SELECT COUNT(*) n FROM payments WHERE user_id=? AND status IN ('pending','submitted')", (uid,))["n"]
    if open_n >= 5:
        raise ApiError(429, "Tekshirilmagan to'lovlar ko'p. Avval ularni yakunlang")
    pid = db.ex("INSERT INTO payments(user_id,amount) VALUES(?,?)", (uid, amount)).lastrowid
    return {"id": pid, "amount": amount, "card_number": card, "card_owner": db.get_setting("card_owner"), "code": f"P{pid}"}


async def submit_payment(uid: int, pid: int, note: str = ""):
    c = db.ex("UPDATE payments SET status='submitted', note=? WHERE id=? AND user_id=? AND status='pending'", (note, pid, uid))
    if c.rowcount == 0:
        raise ApiError(400, "To'lov topilmadi yoki allaqachon yuborilgan")
    await notify_admins_payment(pid)


async def admin_set_order_status(oid: int, status: str):
    if status not in STATUS_UZ:
        raise ApiError(400, "Noto'g'ri holat")
    o = db.one("SELECT * FROM orders WHERE id=?", (oid,))
    if not o:
        raise ApiError(404, "Buyurtma topilmadi")
    db.ex("UPDATE orders SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, oid))
    if status in ("canceled", "error"):
        amt = refund_order(oid)
        if amt:
            await notify(o["user_id"], f"❌ Buyurtma #{oid} bekor qilindi. {money(amt)} balansga qaytarildi.")
    elif status == "completed":
        await notify(o["user_id"], f"✅ Buyurtma #{oid} bajarildi: {o['product_name']}")
        await post_order_done(oid)


def admin_stats() -> dict:
    L = "date(created_at,'+5 hours')"
    net, prof = "COALESCE(SUM(price-refunded_amount),0)", "COALESCE(SUM(price-refunded_amount-cost),0)"
    today = f"{L}=date('now','+5 hours')"
    month = "strftime('%Y-%m',created_at,'+5 hours')=strftime('%Y-%m','now','+5 hours')"
    ok = "status NOT IN ('canceled','error')"
    s = lambda sql: db.one(sql)["n"]
    return {
        "users": s("SELECT COUNT(*) n FROM users"),
        "users_today": s(f"SELECT COUNT(*) n FROM users WHERE {today}"),
        "balance_total": s("SELECT COALESCE(SUM(balance),0) n FROM users"),
        "orders": s("SELECT COUNT(*) n FROM orders"),
        "orders_active": s("SELECT COUNT(*) n FROM orders WHERE status IN ('pending','processing')"),
        "rev_today": s(f"SELECT {net} n FROM orders WHERE {today} AND {ok}"),
        "rev_month": s(f"SELECT {net} n FROM orders WHERE {month} AND {ok}"),
        "profit_today": s(f"SELECT {prof} n FROM orders WHERE {today} AND {ok}"),
        "profit_month": s(f"SELECT {prof} n FROM orders WHERE {month} AND {ok}"),
        "dep_today": s("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='approved' AND date(checked_at,'+5 hours')=date('now','+5 hours')"),
        "dep_month": s("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='approved' AND strftime('%Y-%m',checked_at,'+5 hours')=strftime('%Y-%m','now','+5 hours')"),
        "pay_pending": s("SELECT COUNT(*) n FROM payments WHERE status='submitted'"),
    }


NUMBER_SERVICES = [("telegram", "Telegram"), ("instagram", "Instagram"), ("whatsapp", "WhatsApp"),
                   ("tiktok", "TikTok"), ("google", "Google"), ("facebook", "Facebook"), ("twitter", "X (Twitter)")]


async def number_services_list():
    if providers.locksmm.configured:
        try:
            return [{"id": n["code"], "name": n.get("name", n["code"]), "type": n.get("type", "sms")} for n in await ls_networks()]
        except providers.ProviderError:
            raise ApiError(502, "Raqamlar xizmati javob bermadi")
    if not providers.fivesim.configured or not fnum("rub_rate"):
        return []
    return [{"id": i, "name": n, "type": "sms"} for i, n in NUMBER_SERVICES]


async def number_countries_list(service: str):
    if providers.locksmm.configured:
        try:
            rows = await ls_listing(service)
        except providers.ProviderError:
            raise ApiError(502, "Raqamlar xizmati javob bermadi")
        out = [{"country": r["code"], "name": r["name"], "operator": "", "price": ls_sale(r["price"]), "count": r["count"]}
               for r in rows if r["count"] != 0]
        return sorted(out, key=lambda x: x["price"])[:120]
    if service not in dict(NUMBER_SERVICES):
        raise ApiError(400, "Noto'g'ri xizmat")
    if not providers.fivesim.configured:
        raise ApiError(503, "Raqamlar xizmati ulanmagan")
    try:
        rows = await _cached("fs_" + service, 60, lambda: providers.fivesim.prices(service))
    except providers.ProviderError:
        raise ApiError(502, "Raqamlar xizmati javob bermadi")
    out = []
    for r in rows[:80]:
        price = number_price(r["cost"])
        if price:
            out.append({"country": r["country"], "name": r["country"], "operator": r["operator"], "price": price, "count": r["count"]})
    return out


async def approve_payment(pid: int):
    with db.lock:
        p = db.one("SELECT * FROM payments WHERE id=?", (pid,))
        if not p or p["status"] not in ("pending", "submitted"):
            raise ApiError(400, "To'lov allaqachon ko'rib chiqilgan")
        db.ex("UPDATE payments SET status='approved', checked_at=CURRENT_TIMESTAMP WHERE id=?", (pid,))
        adjust_balance(p["user_id"], p["amount"], f"To'lov #{pid}")
    await notify(p["user_id"], f"✅ To'lov #{pid} tasdiqlandi. Balansingizga {money(p['amount'])} qo'shildi.")


async def reject_payment(pid: int):
    p = db.one("SELECT * FROM payments WHERE id=?", (pid,))
    if not p or p["status"] not in ("pending", "submitted"):
        raise ApiError(400, "To'lov allaqachon ko'rib chiqilgan")
    db.ex("UPDATE payments SET status='rejected', checked_at=CURRENT_TIMESTAMP WHERE id=?", (pid,))
    await notify(p["user_id"], f"❌ To'lov #{pid} rad etildi. Savollar bo'lsa, yordam xizmatiga yozing.")
