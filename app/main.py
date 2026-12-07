import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import botapp, config, core, db, providers, security
from .core import ApiError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("main")
STATIC = Path(__file__).parent / "static"


async def sync_loop():
    while True:
        try:
            await core.sync_orders()
        except Exception as e:
            log.exception("sync loop: %s", e)
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    tasks = [asyncio.create_task(sync_loop())]
    if not config.ADMIN_PASSWORD:
        log.warning("ADMIN_PASSWORD o'rnatilmagan — admin panelga kirib bo'lmaydi!")
    if botapp.bot:
        try:
            await botapp.setup_webhook_or_menu(config.BOT_MODE)
            if config.BOT_MODE == "polling":
                tasks.append(asyncio.create_task(botapp.dp.start_polling(botapp.bot, handle_signals=False)))
        except Exception as e:
            log.error("Bot ishga tushmadi (token to'g'rimi?): %s", e)
    else:
        log.warning("BOT_TOKEN o'rnatilmagan — bot o'chiq.")
    yield
    for t in tasks:
        t.cancel()
    if botapp.bot:
        await botapp.bot.session.close()


app = FastAPI(title="Ismoil SMM Shop", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(Exception)
async def on_error(request: Request, exc: Exception):
    log.exception("Xato: %s", exc)
    return JSONResponse({"detail": "Serverda xatolik yuz berdi"}, status_code=500)


@app.get("/health")
async def health():
    return {"ok": True}


@app.post("/tg/{secret}")
async def tg_webhook(secret: str, request: Request):
    if not botapp.bot or secret != security.webhook_secret() or \
            request.headers.get("X-Telegram-Bot-Api-Secret-Token") != security.webhook_secret():
        raise HTTPException(403)
    from aiogram.types import Update
    update = Update.model_validate(await request.json(), context={"bot": botapp.bot})
    await botapp.dp.feed_update(botapp.bot, update)
    return {"ok": True}


# =============== MINI APP API ===============
api = APIRouter(prefix="/api")


async def auth(request: Request):
    tu = security.verify_init_data(request.headers.get("X-Init-Data", ""))
    if not tu:
        raise HTTPException(401, "Mini App'ni Telegram ichida oching")
    db.ex(
        "INSERT INTO users(id,first_name,username) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET"
        " first_name=excluded.first_name, username=excluded.username",
        (tu["id"], tu.get("first_name", ""), tu.get("username", "")),
    )
    u = db.one("SELECT * FROM users WHERE id=?", (tu["id"],))
    if u["banned"]:
        raise HTTPException(403, "Hisobingiz bloklangan")
    return u


def order_view(o):
    res = None
    if o.get("result"):
        try:
            res = json.loads(o["result"])
        except Exception:
            res = None
    return {
        "id": o["id"], "name": o["product_name"], "category": o["category"], "link": o["link"],
        "quantity": o["quantity"], "price": o["price"], "status": o["status"],
        "status_text": core.STATUS_UZ.get(o["status"], o["status"]),
        "number": res if o["category"] == "number" and res else None,
        "created_at": o["created_at"],
    }


_bot_un = {"v": None}


async def bot_username():
    if not _bot_un["v"] and botapp.bot:
        try:
            _bot_un["v"] = (await botapp.bot.get_me()).username
        except Exception:
            pass
    return _bot_un["v"]


@api.get("/me")
async def me(u=Depends(auth)):
    cnt = db.one("SELECT COUNT(*) n FROM orders WHERE user_id=?", (u["id"],))["n"]
    sup = db.get_setting("support_username", config.SUPPORT_USERNAME).lstrip("@")
    return {
        "id": u["id"], "first_name": u["first_name"], "username": u["username"], "balance": u["balance"],
        "orders": cnt, "support": sup, "ai": bool(config.ANTHROPIC_API_KEY),
        "min_topup": int(core.fnum("min_topup", 5000)),
        "ref_link": (f"https://t.me/{un}?start=ref_{u['id']}" if (un := await bot_username()) else ""),
        "ref_count": db.one("SELECT COUNT(*) n FROM users WHERE referred_by=?", (u["id"],))["n"],
        "ref_bonus": int(core.fnum("ref_bonus", 100)),
    }


@api.get("/home")
async def home(u=Depends(auth)):
    counts = {k: 0 for k in core.CATS}
    for p in db.q("SELECT * FROM products WHERE active=1"):
        if core.available(p):
            counts[p["category"]] = counts.get(p["category"], 0) + 1
    sc = core.stars_config()
    counts["stars"] = 1 if sc["price"] > 0 else 0
    counts["number"] = 1 if (providers.locksmm.configured or (providers.fivesim.configured and core.fnum("rub_rate"))) else 0
    return {"counts": counts, "stars": sc}


@api.get("/catalog")
async def catalog(category: str, u=Depends(auth)):
    rows = db.q("SELECT * FROM products WHERE category=? AND active=1 ORDER BY name LIMIT 1500", (category,))
    return [core.public_product(p) for p in rows if core.available(p)]


NUMBER_SERVICES = [("telegram", "Telegram"), ("instagram", "Instagram"), ("whatsapp", "WhatsApp"),
                   ("tiktok", "TikTok"), ("google", "Google"), ("facebook", "Facebook"), ("twitter", "X (Twitter)")]
_num_cache: dict[str, tuple[float, list]] = {}


@api.get("/numbers/services")
async def number_services(u=Depends(auth)):
    if providers.locksmm.configured:
        try:
            return [{"id": n["code"], "name": n.get("name", n["code"]), "type": n.get("type", "sms")} for n in await core.ls_networks()]
        except providers.ProviderError:
            raise ApiError(502, "Raqamlar xizmati javob bermadi")
    if not providers.fivesim.configured or not core.fnum("rub_rate"):
        return []
    return [{"id": i, "name": n} for i, n in NUMBER_SERVICES]


@api.get("/numbers/countries")
async def number_countries(service: str, u=Depends(auth)):
    if providers.locksmm.configured:
        try:
            rows = await core.ls_listing(service)
        except providers.ProviderError:
            raise ApiError(502, "Raqamlar xizmati javob bermadi")
        out = [{"country": r_["code"], "name": r_["name"], "operator": "", "price": core.ls_sale(r_["price"]), "count": r_["count"]}
               for r_ in rows if r_["count"] != 0]
        return sorted(out, key=lambda x: x["price"])[:120]
    if service not in dict(NUMBER_SERVICES):
        raise ApiError(400, "Noto'g'ri xizmat")
    if not providers.fivesim.configured:
        raise ApiError(503, "Raqamlar xizmati ulanmagan")
    hit = _num_cache.get(service)
    if not hit or time.time() - hit[0] > 60:
        try:
            _num_cache[service] = (time.time(), await providers.fivesim.prices(service))
        except providers.ProviderError:
            raise ApiError(502, "Raqamlar xizmati javob bermadi")
    out = []
    for r_ in _num_cache[service][1][:80]:
        price = core.number_price(r_["cost"])
        if price:
            out.append({"country": r_["country"], "operator": r_["operator"], "price": price, "count": r_["count"]})
    return out


class NumBuy(BaseModel):
    service: str
    country: str
    operator: str = ""


@api.post("/numbers/buy")
async def numbers_buy(b: NumBuy, u=Depends(auth)):
    return order_view(await core.buy_number(u["id"], b.service, b.country, b.operator))


class OrderIn(BaseModel):
    product_id: int
    link: str = Field(max_length=500)
    quantity: int = 1


@api.post("/orders")
async def orders_create(b: OrderIn, u=Depends(auth)):
    return order_view(await core.create_order(u["id"], b.product_id, b.link, b.quantity))


@api.get("/orders")
async def orders_list(u=Depends(auth)):
    return [order_view(o) for o in db.q("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 50", (u["id"],))]


@api.post("/orders/{oid}/cancel")
async def orders_cancel(oid: int, u=Depends(auth)):
    await core.cancel_number(u["id"], oid)
    return {"ok": True}


class StarsIn(BaseModel):
    username: str = Field(max_length=40)
    quantity: int


@api.post("/stars")
async def stars_order(b: StarsIn, u=Depends(auth)):
    return order_view(await core.create_stars_order(u["id"], b.username, b.quantity))


class PayIn(BaseModel):
    amount: int


@api.post("/payments")
async def pay_create(b: PayIn, u=Depends(auth)):
    card = db.get_setting("card_number")
    if not card:
        raise ApiError(503, "To'lov usuli hali sozlanmagan")
    mn = int(core.fnum("min_topup", 5000))
    if b.amount < mn or b.amount > 100_000_000:
        raise ApiError(400, f"Summa {core.money(mn)} dan 100 000 000 gacha bo'lishi kerak")
    open_n = db.one("SELECT COUNT(*) n FROM payments WHERE user_id=? AND status IN ('pending','submitted')", (u["id"],))["n"]
    if open_n >= 5:
        raise ApiError(429, "Tekshirilmagan to'lovlar ko'p. Avval ularni yakunlang")
    pid = db.ex("INSERT INTO payments(user_id,amount) VALUES(?,?)", (u["id"], b.amount)).lastrowid
    return {"id": pid, "amount": b.amount, "card_number": card, "card_owner": db.get_setting("card_owner"), "code": f"P{pid}"}


class SubmitIn(BaseModel):
    note: str = Field(default="", max_length=200)


@api.post("/payments/{pid}/submit")
async def pay_submit(pid: int, b: SubmitIn, u=Depends(auth)):
    c = db.ex("UPDATE payments SET status='submitted', note=? WHERE id=? AND user_id=? AND status='pending'", (b.note, pid, u["id"]))
    if c.rowcount == 0:
        raise ApiError(400, "To'lov topilmadi yoki allaqachon yuborilgan")
    await core.notify_admins(f"💳 Yangi to'lov #{pid} tekshiruvga yuborildi. Admin panelni oching.")
    return {"ok": True}


@api.get("/payments")
async def pay_list(u=Depends(auth)):
    return db.q("SELECT id,amount,status,created_at FROM payments WHERE user_id=? ORDER BY id DESC LIMIT 50", (u["id"],))


class PromoIn(BaseModel):
    code: str = Field(max_length=40)


@api.post("/promo")
async def promo(b: PromoIn, u=Depends(auth)):
    bonus = core.redeem_promo(u["id"], b.code)
    return {"bonus": bonus}


_ask_log: dict[int, list[float]] = {}


class AskIn(BaseModel):
    text: str = Field(max_length=500)


@api.post("/ask")
async def ask(b: AskIn, u=Depends(auth)):
    if not config.ANTHROPIC_API_KEY:
        raise ApiError(503, "AI yordamchi ulanmagan")
    now = time.time()
    _ask_log[u["id"]] = [t for t in _ask_log.get(u["id"], []) if now - t < 3600]
    if len(_ask_log[u["id"]]) >= 10:
        raise ApiError(429, "Soatiga 10 ta savol berish mumkin")
    _ask_log[u["id"]].append(now)
    system = ("Sen 'Ismoil SMM Shop' do'konining yordamchisisan. O'zbek tilida qisqa va aniq javob ber. "
              "Narxlarni o'ylab topma — narxlar Mini App ichida ko'rsatilgan deb ayt. Hisobni to'ldirish, buyurtma berish, "
              "promokod haqida tushuntirishing mumkin. Bilmasang, admin bilan bog'lanishni maslahat ber.")
    try:
        async with httpx.AsyncClient(timeout=40) as c:
            r_ = await c.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": config.CLAUDE_MODEL, "max_tokens": 500, "system": system,
                      "messages": [{"role": "user", "content": b.text}]},
            )
        data = r_.json()
        providers.log_api("claude", r_.status_code == 200, r_.status_code)
        text = "".join(x.get("text", "") for x in data.get("content", []))
        if not text:
            raise ValueError("empty")
        return {"answer": text}
    except Exception:
        raise ApiError(502, "AI yordamchi hozir javob bera olmadi")


app.include_router(api)

# =============== ADMIN API ===============
adm = APIRouter(prefix="/admin/api")


def admin_auth(request: Request):
    if not security.check_admin_token(request.cookies.get("adm")):
        raise HTTPException(401, "Kirish talab qilinadi")


class LoginIn(BaseModel):
    username: str
    password: str


@adm.post("/login")
async def login(b: LoginIn, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    if security.login_blocked(ip):
        raise HTTPException(429, "Juda ko'p urinish. 10 daqiqadan so'ng qayta urining")
    if not security.check_admin_login(b.username, b.password):
        security.login_failed(ip)
        await asyncio.sleep(1)
        raise HTTPException(401, "Login yoki parol noto'g'ri")
    response.set_cookie("adm", security.make_admin_token(), max_age=12 * 3600, httponly=True, samesite="lax",
                        secure=config.PUBLIC_URL.startswith("https"))
    return {"ok": True}


@adm.post("/logout")
async def logout(response: Response):
    response.delete_cookie("adm")
    return {"ok": True}


@adm.get("/me", dependencies=[Depends(admin_auth)])
async def admin_me():
    return {"ok": True}


L = "date(created_at,'+5 hours')"


@adm.get("/stats", dependencies=[Depends(admin_auth)])
async def stats():
    def s(sql, a=()):
        return db.one(sql, a)

    net = "COALESCE(SUM(price-refunded_amount),0)"
    prof = "COALESCE(SUM(price-refunded_amount-cost),0)"
    today = f"{L}=date('now','+5 hours')"
    month = "strftime('%Y-%m',created_at,'+5 hours')=strftime('%Y-%m','now','+5 hours')"
    ok = "status NOT IN ('canceled','error')"
    return {
        "users": s("SELECT COUNT(*) n FROM users")["n"],
        "users_today": s(f"SELECT COUNT(*) n FROM users WHERE {today}")["n"],
        "balance_total": s("SELECT COALESCE(SUM(balance),0) n FROM users")["n"],
        "orders": s("SELECT COUNT(*) n FROM orders")["n"],
        "orders_active": s("SELECT COUNT(*) n FROM orders WHERE status IN ('pending','processing')")["n"],
        "rev_today": s(f"SELECT {net} n FROM orders WHERE {today} AND {ok}")["n"],
        "rev_month": s(f"SELECT {net} n FROM orders WHERE {month} AND {ok}")["n"],
        "profit_today": s(f"SELECT {prof} n FROM orders WHERE {today} AND {ok}")["n"],
        "profit_month": s(f"SELECT {prof} n FROM orders WHERE {month} AND {ok}")["n"],
        "dep_today": s("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='approved' AND date(checked_at,'+5 hours')=date('now','+5 hours')")["n"],
        "dep_month": s("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='approved' AND strftime('%Y-%m',checked_at,'+5 hours')=strftime('%Y-%m','now','+5 hours')")["n"],
        "pay_pending": s("SELECT COUNT(*) n FROM payments WHERE status='submitted'")["n"],
        "daily": db.q(f"SELECT {L} d, {net} rev, {prof} profit, COUNT(*) n FROM orders WHERE {ok} AND created_at>=datetime('now','-14 days') GROUP BY d ORDER BY d"),
        "monthly": db.q(f"SELECT strftime('%Y-%m',created_at,'+5 hours') d, {net} rev, {prof} profit, COUNT(*) n FROM orders WHERE {ok} AND created_at>=datetime('now','-6 months') GROUP BY d ORDER BY d"),
    }


def page(n):
    return max(int(n), 1), 30


@adm.get("/users", dependencies=[Depends(admin_auth)])
async def users_list(q: str = "", page_: int = 1):
    pg, size = page(page_)
    like = f"%{q}%"
    rows = db.q("SELECT * FROM users WHERE CAST(id AS TEXT) LIKE ? OR username LIKE ? OR first_name LIKE ? ORDER BY created_at DESC LIMIT ? OFFSET ?", (like, like, like, size, (pg - 1) * size))
    return rows


class BalIn(BaseModel):
    delta: int
    note: str = ""


@adm.post("/users/{uid}/balance", dependencies=[Depends(admin_auth)])
async def users_balance(uid: int, b: BalIn):
    core.adjust_balance(uid, b.delta, "Admin: " + (b.note or "tuzatish"))
    return {"ok": True}


class BanIn(BaseModel):
    banned: bool


@adm.post("/users/{uid}/ban", dependencies=[Depends(admin_auth)])
async def users_ban(uid: int, b: BanIn):
    db.ex("UPDATE users SET banned=? WHERE id=?", (1 if b.banned else 0, uid))
    return {"ok": True}


@adm.get("/orders", dependencies=[Depends(admin_auth)])
async def orders_admin(status: str = "", page_: int = 1):
    pg, size = page(page_)
    if status:
        return db.q("SELECT o.*, u.username FROM orders o LEFT JOIN users u ON u.id=o.user_id WHERE o.status=? ORDER BY o.id DESC LIMIT ? OFFSET ?", (status, size, (pg - 1) * size))
    return db.q("SELECT o.*, u.username FROM orders o LEFT JOIN users u ON u.id=o.user_id ORDER BY o.id DESC LIMIT ? OFFSET ?", (size, (pg - 1) * size))


class StatusIn(BaseModel):
    status: str


@adm.post("/orders/{oid}/status", dependencies=[Depends(admin_auth)])
async def order_status(oid: int, b: StatusIn):
    if b.status not in core.STATUS_UZ:
        raise ApiError(400, "Noto'g'ri holat")
    o = db.one("SELECT * FROM orders WHERE id=?", (oid,))
    if not o:
        raise ApiError(404, "Buyurtma topilmadi")
    db.ex("UPDATE orders SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (b.status, oid))
    if b.status in ("canceled", "error"):
        amt = core.refund_order(oid)
        if amt:
            await core.notify(o["user_id"], f"❌ Buyurtma #{oid} bekor qilindi. {core.money(amt)} balansga qaytarildi.")
    elif b.status == "completed":
        await core.notify(o["user_id"], f"✅ Buyurtma #{oid} bajarildi: {o['product_name']}")
    return {"ok": True}


@adm.get("/products", dependencies=[Depends(admin_auth)])
async def products_admin(q: str = "", category: str = "", page_: int = 1):
    pg, size = page(page_)
    where, args = ["1=1"], []
    if q:
        where.append("name LIKE ?")
        args.append(f"%{q}%")
    if category:
        where.append("category=?")
        args.append(category)
    rows = db.q(f"SELECT * FROM products WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ? OFFSET ?", (*args, size, (pg - 1) * size))
    for p in rows:
        p["sale_price"] = core.unit_price(p)
        p["sellable"] = core.available(p)
    return rows


class ProductIn(BaseModel):
    category: str
    name: str = Field(min_length=1, max_length=200)
    provider: str = "manual"
    provider_ref: str | None = None
    cost: float = 0
    price_override: int | None = None
    markup: float | None = None
    min_qty: int = 1
    max_qty: int = 1
    unit_qty: int = 1
    active: int = 1
    description: str = ""


def _check_product(b: ProductIn):
    if b.category not in core.CATS:
        raise ApiError(400, "Noto'g'ri kategoriya")
    if b.provider not in ("smm", "manual"):
        raise ApiError(400, "Provayder smm yoki manual bo'lishi kerak")
    if b.provider == "smm" and not b.provider_ref:
        raise ApiError(400, "SMM mahsuloti uchun provayder xizmat ID kerak")
    if b.unit_qty < 1 or b.min_qty < 1 or b.max_qty < b.min_qty:
        raise ApiError(400, "Miqdor sozlamalari noto'g'ri")


COLS = "category,name,provider,provider_ref,cost,price_override,markup,min_qty,max_qty,unit_qty,active,description"


@adm.post("/products", dependencies=[Depends(admin_auth)])
async def product_add(b: ProductIn):
    _check_product(b)
    vals = [getattr(b, c) for c in COLS.split(",")]
    try:
        pid = db.ex(f"INSERT INTO products({COLS}) VALUES({','.join('?' * 12)})", vals).lastrowid
    except Exception:
        raise ApiError(400, "Bunday provayder xizmat ID allaqachon mavjud")
    return {"id": pid}


@adm.put("/products/{pid}", dependencies=[Depends(admin_auth)])
async def product_edit(pid: int, b: ProductIn):
    _check_product(b)
    sets = ",".join(f"{c}=?" for c in COLS.split(","))
    db.ex(f"UPDATE products SET {sets} WHERE id=?", [getattr(b, c) for c in COLS.split(",")] + [pid])
    return {"ok": True}


@adm.delete("/products/{pid}", dependencies=[Depends(admin_auth)])
async def product_del(pid: int):
    db.ex("DELETE FROM products WHERE id=?", (pid,))
    return {"ok": True}


@adm.post("/smm/sync", dependencies=[Depends(admin_auth)])
async def smm_sync():
    try:
        added, updated = await core.import_smm_services()
    except providers.ProviderError as e:
        raise ApiError(502, f"SMM API xatosi: {e}")
    return {"added": added, "updated": updated}


SETTING_KEYS = ["markup", "markup_number", "usd_rate", "rub_rate", "min_topup", "ref_bonus", "stars_price", "stars_min", "stars_max", "stars_cost", "card_number", "card_owner", "support_username"]


@adm.get("/settings", dependencies=[Depends(admin_auth)])
async def settings_get():
    return {k: db.get_setting(k) for k in SETTING_KEYS}


@adm.post("/settings", dependencies=[Depends(admin_auth)])
async def settings_set(body: dict):
    for k, v in body.items():
        if k in SETTING_KEYS:
            if k in ("markup", "markup_number", "usd_rate", "rub_rate", "min_topup", "ref_bonus", "stars_price", "stars_min", "stars_max", "stars_cost"):
                try:
                    if float(v or 0) < 0:
                        raise ValueError
                except ValueError:
                    raise ApiError(400, f"{k} noto'g'ri qiymat")
            db.set_setting(k, str(v).strip())
    return {"ok": True}


@adm.get("/promos", dependencies=[Depends(admin_auth)])
async def promos_list():
    return db.q("SELECT * FROM promocodes ORDER BY id DESC")


class PromoCreate(BaseModel):
    code: str = Field(min_length=3, max_length=40)
    bonus: int = Field(gt=0)
    max_uses: int = Field(default=0, ge=0)


@adm.post("/promos", dependencies=[Depends(admin_auth)])
async def promos_add(b: PromoCreate):
    try:
        db.ex("INSERT INTO promocodes(code,bonus,max_uses) VALUES(?,?,?)", (b.code.strip().upper(), b.bonus, b.max_uses))
    except Exception:
        raise ApiError(400, "Bunday promokod mavjud")
    return {"ok": True}


@adm.post("/promos/{pid}/toggle", dependencies=[Depends(admin_auth)])
async def promos_toggle(pid: int):
    db.ex("UPDATE promocodes SET active=1-active WHERE id=?", (pid,))
    return {"ok": True}


@adm.delete("/promos/{pid}", dependencies=[Depends(admin_auth)])
async def promos_del(pid: int):
    db.ex("DELETE FROM promo_uses WHERE promo_id=?", (pid,))
    db.ex("DELETE FROM promocodes WHERE id=?", (pid,))
    return {"ok": True}


@adm.get("/payments", dependencies=[Depends(admin_auth)])
async def payments_admin(status: str = "", page_: int = 1):
    pg, size = page(page_)
    base = "SELECT p.*, u.username, u.first_name FROM payments p LEFT JOIN users u ON u.id=p.user_id"
    if status:
        return db.q(base + " WHERE p.status=? ORDER BY p.id DESC LIMIT ? OFFSET ?", (status, size, (pg - 1) * size))
    return db.q(base + " ORDER BY p.id DESC LIMIT ? OFFSET ?", (size, (pg - 1) * size))


@adm.post("/payments/{pid}/approve", dependencies=[Depends(admin_auth)])
async def pay_approve(pid: int):
    await core.approve_payment(pid)
    return {"ok": True}


@adm.post("/payments/{pid}/reject", dependencies=[Depends(admin_auth)])
async def pay_reject(pid: int):
    await core.reject_payment(pid)
    return {"ok": True}


class BroadcastIn(BaseModel):
    text: str = Field(min_length=1, max_length=3500)


async def _broadcast(text: str):
    ok = fail = 0
    for u in db.q("SELECT id FROM users WHERE banned=0"):
        try:
            await botapp.bot.send_message(u["id"], text)
            ok += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.06)
    await core.notify_admins(f"📣 Xabar yuborildi: {ok} ta yetdi, {fail} ta yetmadi.")


@adm.post("/broadcast", dependencies=[Depends(admin_auth)])
async def broadcast(b: BroadcastIn):
    if not botapp.bot:
        raise ApiError(503, "Bot ishga tushmagan")
    n = db.one("SELECT COUNT(*) n FROM users WHERE banned=0")["n"]
    asyncio.create_task(_broadcast(b.text))
    return {"queued": n}


@adm.get("/api-status", dependencies=[Depends(admin_auth)])
async def api_status():
    out = {}
    out["bot"] = {"configured": bool(botapp.bot), "mode": config.BOT_MODE, "ok": False, "detail": ""}
    if botapp.bot:
        try:
            me_ = await botapp.bot.get_me()
            out["bot"].update(ok=True, detail="@" + (me_.username or ""))
        except Exception as e:
            out["bot"]["detail"] = str(e)[:100]
    out["smm"] = {"configured": providers.smm.configured, "ok": False, "detail": ""}
    if providers.smm.configured:
        try:
            bal = await providers.smm.balance()
            out["smm"].update(ok=True, detail=f"Balans: {bal.get('balance')} {bal.get('currency', '')}")
        except providers.ProviderError as e:
            out["smm"]["detail"] = str(e)
    out["fivesim"] = {"configured": providers.fivesim.configured, "ok": False, "detail": ""}
    if providers.fivesim.configured:
        try:
            pr = await providers.fivesim.profile()
            out["fivesim"].update(ok=True, detail=f"Balans: {pr.get('balance')}")
        except providers.ProviderError as e:
            out["fivesim"]["detail"] = str(e)
    out["locksmm"] = {"configured": providers.locksmm.configured, "ok": False, "detail": ""}
    if providers.locksmm.configured:
        try:
            lb = await providers.locksmm.balance()
            out["locksmm"].update(ok=True, detail=f"Balans: {lb.get('balance')} so'm")
        except providers.ProviderError as e:
            out["locksmm"]["detail"] = str(e)
    out["claude"] = {"configured": bool(config.ANTHROPIC_API_KEY), "ok": bool(config.ANTHROPIC_API_KEY), "detail": config.CLAUDE_MODEL}
    out["card"] = {"configured": bool(db.get_setting("card_number")), "ok": bool(db.get_setting("card_number")), "detail": ""}
    out["rates"] = {"usd_rate": core.fnum("usd_rate"), "rub_rate": core.fnum("rub_rate")}
    out["log"] = db.q("SELECT name,ok,detail,created_at FROM api_log ORDER BY id DESC LIMIT 25")
    return out


app.include_router(adm)


@app.get("/")
async def root():
    return RedirectResponse("/app/")


app.mount("/admin", StaticFiles(directory=STATIC / "admin", html=True), name="admin")
app.mount("/app", StaticFiles(directory=STATIC / "miniapp", html=True), name="miniapp")
