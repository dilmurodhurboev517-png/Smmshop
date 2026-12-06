"""Biznes mantiq: narxlar, buyurtmalar, balans, promokod, sinxronizatsiya."""
import json
import logging
import math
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
        return db.get_setting("allow_manual", "0") == "1"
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
        await notify_admins(f"🆕 Qo'lda bajariladigan buyurtma #{oid}: {p['name']} → {link}")
    return db.one("SELECT * FROM orders WHERE id=?", (oid,))


async def buy_number(uid: int, service: str, country: str, operator: str):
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
        elif status in ("CANCELED", "TIMEOUT", "BANNED"):
            db.ex("UPDATE orders SET status='canceled', updated_at=CURRENT_TIMESTAMP WHERE id=?", (oid,))
            amt = refund_order(oid)
            await notify(o["user_id"], f"❌ Raqam #{oid} bekor bo'ldi. {money(amt)} qaytarildi.")


async def sync_orders():
    rows = db.q(
        "SELECT * FROM orders WHERE status IN ('pending','processing') AND provider_order_id IS NOT NULL"
        " AND provider IN ('smm','fivesim') ORDER BY id LIMIT 200"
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
