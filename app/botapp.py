import asyncio
import hashlib
import html
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                           MenuButtonWebApp, Message, ReplyKeyboardMarkup, WebAppInfo)
from . import config, core, db, design, providers, security

log = logging.getLogger("bot")
bot: Bot | None = (
    Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML)) if config.BOT_TOKEN else None
)
dp = Dispatcher()
r = Router()

APP_URL = (config.PUBLIC_URL + "/app/") if config.PUBLIC_URL else ""

T_ORDER = "📁 Buyurtma berish"
T_NUMBER = "📞 Raqam olish"
T_ORDERS = "📊 Buyurtmalar"
T_ACCOUNT = "💵 Mening hisobim"
T_REF = "🗣 Referal tizimi"
T_TOPUP = "💰 Hisob to'ldirish"
T_CONTACT = "☎️ Murojaat"
T_GUIDE = "📚 Qo'llanma"
T_NFT = "🖼 NFT ijara"
T_RATING = "🏆 Reyting"
T_REVIEWS = "⭐ Izohlar"
T_ADMIN = "⚙️ Boshqaruv"

PAGE = 8
SMM_CATS = ("insta", "tg", "tiktok", "other_smm")
CAT_TITLE = {"insta": "Instagram", "tg": "Telegram", "tiktok": "TikTok", "other_smm": "Boshqa SMM",
             "gift": "🎁 Gift", "premium": "💎 Telegram Premium", "stars": "⭐ Stars"}
SETTINGS = [
    ("stars_price", "⭐ 1 Stars narxi (so'm)"), ("stars_min", "Stars minimal"), ("stars_max", "Stars maksimal"),
    ("stars_daily", "Stars kunlik limit (0=yo'q)"), ("ref_bonus", "👥 Referal bonusi"),
    ("markup", "SMM ustama %"), ("markup_number", "Raqam ustama %"), ("usd_rate", "1 USD = so'm"),
    ("min_topup", "Minimal to'ldirish"), ("markup_nft", "🖼 NFT ustama %"), ("gift_auto", "🎁 Gift avto-yuborish (1/0)"),
    ("promo_channel", "🎁 Promokod kanali"), ("order_channel", "📦 Buyurtmalar kanali"), ("card_number", "💳 Karta raqami"),
    ("card_owner", "Karta egasi"), ("support_username", "Yordam @username"),
    ("offer_text", "📜 Offerta matni"), ("guide_text", "📚 Qo'llanma matni"),
]
CH_KEYS = {"sub_channels", "promo_channel", "order_channel"}
DOC_KEYS = {"offer_text", "guide_text"}
NUMERIC = {"gift_auto", "markup_nft", "stars_price", "stars_min", "stars_max", "stars_daily", "ref_bonus", "markup", "markup_number", "usd_rate", "min_topup"}


# ---------------- yordamchilar ----------------
def esc(s) -> str:
    return html.escape(str(s if s is not None else ""))


def B(text, data, style=None):
    label, st, icon = design.inline_for(text, style)
    kw = {"text": label, "callback_data": data}
    if st:
        kw["style"] = st
    if icon and design.premium_on():
        kw["icon_custom_emoji_id"] = icon
    return InlineKeyboardButton(**kw)


def T(key: str, uid=None, **kw) -> str:
    """Dizayn boshqaruvidagi xabar shabloni (o'zgaruvchilar bilan)."""
    return design.tx(key, uid, **kw)


def mb(key: str):
    """Menyu tugmasi filtri: tugma nomi dizaynda o'zgartirilgan bo'lsa ham ishlaydi."""
    def _f(m) -> bool:
        return design.menu_match(key, getattr(m, "text", None))
    return _f


def ikb(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def is_admin(uid: int) -> bool:
    return uid in core.admin_ids()


def is_owner(uid: int) -> bool:
    """Asosiy admin (.env dagi ADMIN_IDS): boshqa adminlarni qo'sha va o'chira oladi."""
    return uid in config.ADMIN_IDS


def _btn(key: str) -> KeyboardButton:
    """Menyu tugmasi: nomi, rangi (success/danger/primary) va premium ikonkasi dizayn bazasidan olinadi."""
    kw = {"text": design.menu_label(key)}
    st = design.menu_style(key)
    if st:
        kw["style"] = st
    icon = design.menu_icon(key)
    if icon and design.premium_on():
        kw["icon_custom_emoji_id"] = icon
    return KeyboardButton(**kw)


def main_kb(admin: bool = False) -> ReplyKeyboardMarkup:
    rows, pend = [], []
    for k in design.menu_keys():
        if design.menu_wide(k):
            if pend:
                rows.append(pend)
                pend = []
            rows.append([_btn(k)])
        else:
            pend.append(_btn(k))
            if len(pend) == 2:
                rows.append(pend)
                pend = []
    if pend:
        rows.append(pend)
    if admin:
        rows.append([_btn("admin")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def pay_kb(pid: int):
    return ikb([[B("✅ Tasdiqlash", f"adm:pa:{pid}", "success"), B("❌ Rad etish", f"adm:pr:{pid}", "danger")]])


def order_kb(oid: int):
    return ikb([[B("✅ Bajarildi", f"adm:oc:{oid}", "success"), B("❌ Bekor (pul qaytadi)", f"adm:ox:{oid}", "danger")]])


def rate_kb(oid: int):
    return ikb([[B(f"{n}⭐", f"rv:s:{oid}:{n}") for n in range(1, 6)]])


def review_admin_kb(rid: int):
    return ikb([[B("🗑 Yashirish", f"adm:rvh:{rid}", "danger")]])


def ticket_kb(tid: int):
    return ikb([[B("✍️ Javob berish", f"adm:rp:{tid}", "success"), B("✅ Yopish", f"adm:tc:{tid}")]])


def ticket_text(t) -> str:
    u = db.one("SELECT * FROM users WHERE id=?", (t["user_id"],)) or {}
    return (f"🆘 <b>Murojaat #{t['id']}</b>\n👤 {esc(u.get('first_name'))} (@{esc(u.get('username') or '-')}) · ID <code>{t['user_id']}</code>\n"
            f"💰 Balans: {core.money(u.get('balance', 0))}\n\n{esc(t['text'])}")


async def send_ticket(chat_id: int, t):
    kb = ticket_kb(t["id"])
    cap = ticket_text(t)
    if t.get("photo"):
        if len(cap) <= 1024:
            return await bot.send_photo(chat_id, t["photo"], caption=cap, reply_markup=kb)
        await bot.send_photo(chat_id, t["photo"])
    await bot.send_message(chat_id, cap, reply_markup=kb)


def cancel_kb():
    return ikb([[B("❌ Bekor qilish", "o:n", "danger")]])


def ensure_from(u):
    db.ex(
        "INSERT INTO users(id,first_name,username) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET"
        " first_name=excluded.first_name, username=excluded.username",
        (u.id, u.first_name or "", u.username or ""),
    )
    row = db.one("SELECT * FROM users WHERE id=?", (u.id,))
    return None if row["banned"] else row


def ensure_user(m: Message):
    return ensure_from(m.from_user)


async def show(target, text: str, kb=None):
    """CallbackQuery bo'lsa xabarni tahrirlaydi, aks holda yangi xabar yuboradi."""
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, reply_markup=kb)
            return
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
        await target.message.answer(text, reply_markup=kb)
    else:
        await target.answer(text, reply_markup=kb)


async def append_note(cb: CallbackQuery, note: str):
    try:
        await cb.message.edit_text(f"{cb.message.html_text}\n\n{note}", reply_markup=None)
    except TelegramBadRequest:
        pass


def parse_int(s: str):
    try:
        return int((s or "").strip().replace(" ", "").replace(",", ""))
    except ValueError:
        return None


_me = {"u": None}
_sub_ok: dict = {}
SUB_TTL = 300


async def bot_username():
    if not _me["u"] and bot:
        try:
            _me["u"] = (await bot.get_me()).username
        except Exception:
            pass
    return _me["u"]


async def open_bot_kb():
    un = await bot_username()
    return ikb([[InlineKeyboardButton(text="🤖 Botga o'tish", url=f"https://t.me/{un}")]]) if un else None


async def check_subs(uid: int) -> list:
    """Majburiy obuna: obuna bo'lmagan kanallar ro'yxati (bo'sh = hammasi joyida)."""
    chans = [c for c in core.parse_channels(db.get_setting("sub_channels", "")) if not c.startswith("-")]
    if not chans or not bot or is_admin(uid):
        return []
    if time.time() - _sub_ok.get(uid, 0) < SUB_TTL:
        return []
    missing = []
    for ch in chans:
        try:
            mem = await bot.get_chat_member(ch, uid)
            st = getattr(mem.status, "value", mem.status)
            if st in ("creator", "administrator", "member") or (st == "restricted" and getattr(mem, "is_member", False)):
                continue
            missing.append(ch)
        except Exception as e:
            log.warning("obuna tekshiruvi %s: %s (kanal sozlamasini tekshiring)", ch, e)  # xato bo'lsa foydalanuvchini bloklamaymiz
    if not missing:
        _sub_ok[uid] = time.time()
    return missing


async def prompt_subscribe(event, missing: list, ref: str = "0"):
    rows = [[InlineKeyboardButton(text=f"📢 {c}", url=f"https://t.me/{c[1:]}")] for c in missing]
    rows.append([B("✅ Tekshirish", f"sub:check:{ref}", "success")])
    msg = event.message if isinstance(event, CallbackQuery) else event
    await msg.answer(T("sub_prompt", event.from_user.id), reply_markup=ikb(rows))


class SubGate(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user and not is_admin(user.id):
            skip = (isinstance(event, Message) and (event.text or "").startswith("/start")) or \
                   (isinstance(event, CallbackQuery) and (event.data or "").startswith("sub:"))
            if not skip:
                missing = await check_subs(user.id)
                if missing:
                    if isinstance(event, CallbackQuery):
                        await event.answer("Avval kanallarga obuna bo'ling", show_alert=True)
                    await prompt_subscribe(event, missing)
                    return None
        return await handler(event, data)


async def bot_is_admin(chat: str) -> bool:
    try:
        me = await bot.get_me()
        mem = await bot.get_chat_member(core.chat_ref(chat), me.id)
        return getattr(mem.status, "value", mem.status) in ("administrator", "creator")
    except Exception:
        return False


# ---------------- holatlar ----------------
class Order(StatesGroup):
    link = State()
    qty = State()


class StarsF(StatesGroup):
    qty = State()
    user = State()


class Topup(StatesGroup):
    amount = State()
    receipt = State()


class Search(StatesGroup):
    q = State()


class PromoF(StatesGroup):
    code = State()


class Support(StatesGroup):
    msg = State()


class ReviewF(StatesGroup):
    comment = State()


class NftF(StatesGroup):
    search = State()
    days = State()
    link = State()
    ext = State()


class AdminS(StatesGroup):
    user = State()
    bal = State()
    bc = State()
    promo = State()
    setval = State()
    price = State()
    pname = State()
    pprice = State()
    reply = State()
    addadm = State()
    subadd = State()


# ---------------- start va asosiy menyu ----------------
@r.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    existed = db.one("SELECT 1 x FROM users WHERE id=?", (m.from_user.id,))
    u = ensure_user(m)
    if not u:
        return await m.answer(T("banned"))
    parts = (m.text or "").split(maxsplit=1)
    ref = int(parts[1][4:]) if (not existed and len(parts) > 1 and parts[1].startswith("ref_") and parts[1][4:].isdigit()) else 0
    missing = await check_subs(m.from_user.id)
    if missing:
        return await prompt_subscribe(m, missing, str(ref))
    if ref:
        await core.apply_referral(m.from_user.id, ref)
    await welcome(m, m.from_user)


async def welcome(msg, user):
    await msg.answer(T("welcome", user.id), reply_markup=main_kb(is_admin(user.id)))


@r.callback_query(F.data.startswith("sub:check:"))
async def sub_check(cb: CallbackQuery, state: FSMContext):
    missing = await check_subs(cb.from_user.id)
    if missing:
        return await cb.answer("Hali obuna bo'lmagansiz: " + ", ".join(missing), show_alert=True)
    await cb.answer("✅ Rahmat!")
    if not ensure_from(cb.from_user):
        return
    ref = cb.data.split(":")[2]
    if ref.isdigit() and int(ref) > 0:
        await core.apply_referral(cb.from_user.id, int(ref))
    try:
        await cb.message.delete()
    except Exception:
        pass
    await welcome(cb.message, cb.from_user)


@r.message(mb("order"))
async def h_order(m: Message, state: FSMContext):
    await state.clear()
    if ensure_user(m):
        await order_menu(m)


@r.message(mb("number"))
async def h_number(m: Message, state: FSMContext):
    await state.clear()
    if ensure_user(m):
        await number_menu(m)


@r.message(mb("topup"))
async def h_topup(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    mn = int(core.fnum("min_topup", 5000))
    chips = [B(core.money(v), f"t:a:{v}") for v in (10000, 25000, 50000, 100000) if v >= mn]
    rows = [chips[:2], chips[2:]] if chips else []
    rows.append([B("❌ Bekor qilish", "o:n", "danger")])
    await state.set_state(Topup.amount)
    await m.answer(T("topup_ask", m.from_user.id, min=core.money(mn)), reply_markup=ikb([r_ for r_ in rows if r_]))


@r.message(mb("account"))
async def h_account(m: Message, state: FSMContext):
    await state.clear()
    u = ensure_user(m)
    if not u:
        return
    n = db.one("SELECT COUNT(*) n FROM orders WHERE user_id=?", (u["id"],))["n"]
    await m.answer(T("account", u["id"], orders_count=n), reply_markup=ikb([[B("🎁 Promokod kiritish", "pm:in")]]))


@r.callback_query(F.data == "pm:in")
async def promo_in(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    await state.clear()
    await state.set_state(PromoF.code)
    await cb.message.answer(T("promo_ask"), reply_markup=cancel_kb())


@r.message(PromoF.code, F.text)
async def promo_code(m: Message, state: FSMContext):
    try:
        bonus = await core.redeem_promo_full(m.from_user.id, m.text)
    except core.ApiError as e:
        return await m.answer(f"❌ {esc(e.detail)}", reply_markup=cancel_kb())
    await state.clear()
    await m.answer(T("promo_ok", m.from_user.id, bonus=core.money(bonus)))


@r.message(mb("orders"))
async def h_orders(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    rows = db.q("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 8", (m.from_user.id,))
    if not rows:
        return await m.answer(T("orders_empty"))
    lines, btns = [], []
    for o in rows:
        line = f"#{o['id']} · {esc(o['product_name'][:40])} · {core.money(o['price'])} · <b>{core.STATUS_UZ.get(o['status'], o['status'])}</b>"
        if o["category"] == "number" and o["result"]:
            try:
                res = json.loads(o["result"])
            except Exception:
                res = {}
            if res.get("phone"):
                line += f"\n   📞 <code>{esc(res['phone'])}</code> · " + (f"Kod: <b>{esc(res['code'])}</b>" if res.get("code") else "kod kutilmoqda")
                if res.get("password"):
                    line += f" · Parol: <code>{esc(res['password'])}</code>"
            if o["status"] == "processing" and not res.get("code") and res.get("type") != "telegram":
                btns.append([B(f"❌ #{o['id']} raqamni bekor qilish", f"n:c:{o['id']}", "danger")])
        if o["provider"] == "rentzone":
            nd = core._nft_order_json(o)
            if o["status"] == "completed":
                left = nft_left(nd)
                line += f"\n   ⏳ {left} qoldi" if left else ""
                btns.append([B(f"🖼 #{o['id']} ijarani boshqarish", f"nf:o:{o['id']}", "success")])
        lines.append(line)
    await m.answer(T("orders_title", m.from_user.id, list="\n\n".join(lines)), reply_markup=ikb(btns) if btns else None)


@r.message(mb("ref"))
async def h_ref(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    bonus = int(core.fnum("ref_bonus", 100))
    if bonus <= 0:
        return await m.answer(T("ref_off"))
    me = await bot.get_me()
    n = db.one("SELECT COUNT(*) n FROM users WHERE referred_by=?", (m.from_user.id,))["n"]
    await m.answer(T("ref_info", m.from_user.id, bonus=core.money(bonus), count=n,
                     link=f"https://t.me/{me.username}?start=ref_{m.from_user.id}"))


@r.message(mb("contact"))
async def h_contact(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    sup = db.get_setting("support_username", config.SUPPORT_USERNAME).lstrip("@")
    rows = [[B("✍️ Xabar yozish", "sp:w", "success")]]
    if sup:
        rows.append([InlineKeyboardButton(text="👤 Admin bilan to'g'ridan-to'g'ri yozish", url=f"https://t.me/{sup}")])
    await m.answer(T("contact_intro", m.from_user.id), reply_markup=ikb(rows))


@r.callback_query(F.data == "sp:w")
async def support_start(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    await state.clear()
    await state.set_state(Support.msg)
    await cb.message.answer(T("support_ask"), reply_markup=cancel_kb())


@r.message(Support.msg, F.text | F.photo)
async def support_msg(m: Message, state: FSMContext):
    text = (m.text or m.caption or "").strip()
    photo = m.photo[-1].file_id if m.photo else None
    try:
        tid = core.create_ticket(m.from_user.id, text, photo)
    except core.ApiError as e:
        await state.clear()
        return await m.answer(f"❌ {esc(e.detail)}")
    await state.clear()
    await core.notify_admins_ticket(tid)
    await m.answer(T("support_ok", m.from_user.id, tid=tid))


@r.message(mb("guide"))
async def h_guide(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    await m.answer(esc(core.docs()["guide"])[:3900], reply_markup=ikb([[B("📜 Offerta", "dc:offer")]]))


@r.callback_query(F.data == "dc:offer")
async def offer_cb(cb: CallbackQuery):
    await cb.answer()
    txt = core.docs()["offer"]
    for i in range(0, len(txt), 3800):
        await cb.message.answer(esc(txt[i:i + 3800]))


# ---------------- NFT IJARA (rentzone.uz) ----------------
def _fmt_end(ts) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(int(ts), tz=timezone(timedelta(hours=5))).strftime("%d.%m.%Y %H:%M")


def nft_left(data: dict) -> str:
    ts = data.get("end_at")
    if not ts:
        return ""
    s = int(ts) - int(time.time())
    if s <= 0:
        return "tugagan"
    d, h = s // 86400, (s % 86400) // 3600
    return f"{d} kun {h} soat" if d else f"{h} soat {(s % 3600) // 60} daqiqa"


def nft_active_text(o, data: dict) -> str:
    kind = data.get("kind", "gift")
    howto = T("nft_howto_number") if kind == "number" else T("nft_howto_link")
    return T("nft_active", o["user_id"], oid=o["id"], item=esc(data.get("item") or o["product_name"]), end=_fmt_end(data.get("end_at")), howto=howto)


def nft_manage_kb(oid: int, kind: str):
    first = B("🔑 Kod olish", f"nf:cd:{oid}", "success") if kind == "number" else B("🔗 Ulash", f"nf:cn:{oid}", "success")
    return ikb([[first], [B("⏳ Uzaytirish", f"nf:ex:{oid}")]])


def nft_item_text(it: dict) -> str:
    t = f"🖼 <b>{esc(it['name'])}</b>"
    if it.get("collection"):
        t += f"\n📚 {esc(it['collection'])}"
    for k, v in list((it.get("attributes") or {}).items())[:5]:
        t += f"\n• {esc(k)}: {esc(v)}"
    t += f"\n\n💰 Narx: <b>{core.money(it['price'])}</b> / kun\n📅 Muddat: {it['min_days']} – {it['max_days']} kun"
    if not it.get("available", True):
        t += "\n\n⛔ Hozir band"
    return t


def days_chips(prefix: str, lo: int, hi: int, extra=None):
    chips = [B(f"{n} kun", f"{prefix}:{n}") for n in (1, 3, 7, 14, 30) if lo <= n <= hi][:5]
    rows = [chips[:3], chips[3:]] if chips else []
    return [r_ for r_ in rows if r_] + ([extra] if extra else [])


async def nft_menu(target):
    if not providers.rentzone.configured:
        return await show(target, T("nft_unavailable"))
    try:
        cats = await core.nft_categories()
    except core.ApiError as e:
        return await show(target, f"❌ {esc(e.detail)}")
    rows = [[B(f"{c['name']} ({c['count']})", f"nf:l:{c['category']}:1")] for c in cats if c["category"] in core.NFT_CATS]
    await show(target, T("nft_menu"), ikb(rows) if rows else None)


@r.message(mb("nft"))
async def h_nft(m: Message, state: FSMContext):
    await state.clear()
    if ensure_user(m):
        await nft_menu(m)


async def nft_rent_card(target, uid: int, item_id: int, days: int):
    """Ijara xulosasi: aniq narx (API'dan) + tasdiqlash."""
    try:
        it = await core.nft_item(item_id)
        q = await core.nft_quote(days, item_id=item_id)
    except core.ApiError as e:
        return await show(target, f"❌ {esc(e.detail)}", ikb([[B("⬅️ NFT ijara", "nf:m")]]))
    bal = db.one("SELECT balance FROM users WHERE id=?", (uid,))["balance"]
    warn = ("\n\n" + T("low_balance")) if bal < q["price"] else ""
    text = T("nft_rent_confirm", uid, item=esc(it["name"]), days=days, total=core.money(q["price"]), warn=warn)
    await show(target, text, ikb([[B("✅ Ijaraga olish", f"nf:y:{item_id}:{days}", "success")], [B("⬅️ Orqaga", f"nf:i:{item_id}")]]))


async def nft_extend_card(target, uid: int, oid: int, days: int):
    o = db.one("SELECT * FROM orders WHERE id=? AND user_id=? AND provider='rentzone'", (oid, uid))
    if not o:
        return await show(target, "Buyurtma topilmadi.", None)
    try:
        q = await core.nft_quote(days, order=int(o["provider_order_id"]))
    except core.ApiError as e:
        return await show(target, f"❌ {esc(e.detail)}", ikb([[B("⬅️ Orqaga", f"nf:o:{oid}")]]))
    bal = db.one("SELECT balance FROM users WHERE id=?", (uid,))["balance"]
    text = f"⏳ <b>Uzaytirish</b> · #{oid}\n+{days} kun\n💰 Jami: <b>{core.money(q['price'])}</b>\n💳 Balansingiz: {core.money(bal)}"
    if bal < q["price"]:
        text += "\n\n⚠️ Balans yetarli emas."
    await show(target, text, ikb([[B("✅ Uzaytirish", f"nf:ey:{oid}:{days}", "success")], [B("⬅️ Orqaga", f"nf:o:{oid}")]]))


@r.callback_query(F.data.startswith("nf:"))
async def nft_cb(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    await state.clear()
    p = cb.data.split(":")
    act, uid = p[1], cb.from_user.id
    back = ikb([[B("⬅️ NFT ijara", "nf:m")]])
    if act == "m":
        return await nft_menu(cb)
    if act == "l":
        cat, page = p[2], int(p[3])
        try:
            d = await core.nft_items(cat, "", page, 8)
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", back)
        if not d["items"]:
            return await show(cb, "Hozircha mahsulot yo'q.", back)
        rows = [[B(f"{x['name'][:24]} · {core.money(x['price'])}/kun", f"nf:i:{x['id']}")] for x in d["items"]]
        if d["pages"] > 1:
            rows.append([B("◀️", f"nf:l:{cat}:{page - 1}") if page > 1 else B("·", "x"), B(f"{page}/{d['pages']}", "x"),
                         B("▶️", f"nf:l:{cat}:{page + 1}") if page < d["pages"] else B("·", "x")])
        rows.append([B("🔎 Qidirish", f"nf:q:{cat}")])
        rows.append([B("⬅️ Orqaga", "nf:m")])
        return await show(cb, f"{core.NFT_CATS.get(cat, cat)}\nNarx bo'yicha (arzonidan): {d['total']} ta", ikb(rows))
    if act == "q":
        await state.set_state(NftF.search)
        await state.update_data(cat=p[2])
        return await cb.message.answer("🔎 Qidiruv so'zini yuboring (masalan: pepe, @nom, 8881234):", reply_markup=cancel_kb())
    if act == "i":
        try:
            it = await core.nft_item(int(p[2]))
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", back)
        rows = days_chips(f"nf:d:{it['id']}", it["min_days"], it["max_days"], [B("🔢 Boshqa kun", f"nf:c:{it['id']}")]) if it["available"] else []
        rows.append([B("⬅️ Orqaga", f"nf:l:{it['category']}:1")])
        kb = ikb(rows)
        if it.get("image"):
            try:
                await cb.message.delete()
            except Exception:
                pass
            try:
                return await bot.send_photo(uid, it["image"], caption=nft_item_text(it), reply_markup=kb)
            except Exception:
                return await bot.send_message(uid, nft_item_text(it), reply_markup=kb)
        return await show(cb, nft_item_text(it), kb)
    if act == "d":
        return await nft_rent_card(cb, uid, int(p[2]), int(p[3]))
    if act == "c":
        try:
            it = await core.nft_item(int(p[2]))
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", back)
        await state.set_state(NftF.days)
        await state.update_data(item_id=it["id"])
        return await cb.message.answer(f"Necha kunga ijaraga olasiz? ({it['min_days']} – {it['max_days']}) Sonni yuboring:", reply_markup=cancel_kb())
    if act == "y":
        try:
            o = await core.nft_rent(uid, int(p[2]), int(p[3]))
        except core.ApiError as e:
            return await show(cb, f"{'⏳' if e.status_code == 202 else '❌'} {esc(e.detail)}", back)
        return await show(cb, T("nft_rent_done", uid, oid=o["id"], product=esc(o["product_name"]), price=core.money(o["price"])), None)
    # ---- ijarani boshqarish ----
    if act == "o":
        o = db.one("SELECT * FROM orders WHERE id=? AND user_id=? AND provider='rentzone'", (int(p[2]), uid))
        if not o:
            return await show(cb, "Buyurtma topilmadi.", None)
        nd = core._nft_order_json(o)
        text = nft_active_text(o, nd) + (f"\n\n⏳ Qoldi: <b>{nft_left(nd)}</b>" if nft_left(nd) else "")
        return await show(cb, text, nft_manage_kb(o["id"], nd.get("kind", "gift")))
    if act == "cn":
        await state.set_state(NftF.link)
        await state.update_data(oid=int(p[2]))
        return await cb.message.answer(T("nft_connect_help"), reply_markup=cancel_kb())
    if act == "cd":
        try:
            code = await core.nft_code(uid, int(p[2]))
        except core.ApiError as e:
            return await cb.message.answer(f"❌ {esc(e.detail)}")
        return await cb.message.answer(T("nft_code", uid, code=esc(code)))
    if act == "ex":
        rows = days_chips(f"nf:ed:{p[2]}", 1, 30, [B("🔢 Boshqa kun", f"nf:ec:{p[2]}")]) + [[B("⬅️ Orqaga", f"nf:o:{p[2]}")]]
        return await show(cb, f"⏳ <b>Ijarani uzaytirish</b> · #{p[2]}\nNecha kunga uzaytirasiz?", ikb(rows))
    if act == "ed":
        return await nft_extend_card(cb, uid, int(p[2]), int(p[3]))
    if act == "ec":
        await state.set_state(NftF.ext)
        await state.update_data(oid=int(p[2]))
        return await cb.message.answer("Necha kunga uzaytirasiz? Sonni yuboring:", reply_markup=cancel_kb())
    if act == "ey":
        try:
            await core.nft_extend(uid, int(p[2]), int(p[3]))
        except core.ApiError as e:
            return await show(cb, f"{'⏳' if e.status_code == 202 else '❌'} {esc(e.detail)}", ikb([[B("⬅️ Orqaga", f"nf:o:{p[2]}")]]))
        return await show(cb, T("nft_extend_ok"), ikb([[B("⬅️ Ijara", f"nf:o:{p[2]}")]]))


@r.message(NftF.search, F.text)
async def nft_search(m: Message, state: FSMContext):
    d = await state.get_data()
    await state.clear()
    try:
        res = await core.nft_items(d.get("cat", "gift"), (m.text or "").strip()[:40], 1, 10)
    except core.ApiError as e:
        return await m.answer(f"❌ {esc(e.detail)}")
    if not res["items"]:
        return await m.answer("Hech narsa topilmadi.", reply_markup=ikb([[B("⬅️ NFT ijara", "nf:m")]]))
    rows = [[B(f"{x['name'][:24]} · {core.money(x['price'])}/kun", f"nf:i:{x['id']}")] for x in res["items"]]
    rows.append([B("⬅️ NFT ijara", "nf:m")])
    await m.answer(f"🔎 Natijalar: {res['total']} ta", reply_markup=ikb(rows))


@r.message(NftF.days, F.text)
async def nft_days(m: Message, state: FSMContext):
    d = await state.get_data()
    days = parse_int(m.text)
    if not days or days < 1:
        return await m.answer("Faqat musbat son yuboring.", reply_markup=cancel_kb())
    await state.clear()
    await nft_rent_card(m, m.from_user.id, d["item_id"], days)


@r.message(NftF.ext, F.text)
async def nft_ext_days(m: Message, state: FSMContext):
    d = await state.get_data()
    days = parse_int(m.text)
    if not days or days < 1:
        return await m.answer("Faqat musbat son yuboring.", reply_markup=cancel_kb())
    await state.clear()
    await nft_extend_card(m, m.from_user.id, d["oid"], days)


@r.message(NftF.link, F.text)
async def nft_link(m: Message, state: FSMContext):
    d = await state.get_data()
    try:
        await core.nft_connect(m.from_user.id, d["oid"], m.text or "")
    except core.ApiError as e:
        return await m.answer(f"❌ {esc(e.detail)}", reply_markup=cancel_kb())
    await state.clear()
    await m.answer(T("nft_connected"))


def rating_view(period: str, uid: int):
    top = core.leaderboard(period, 10)
    medals = ["🥇", "🥈", "🥉"]
    lines = [f"{medals[i] if i < 3 else str(i + 1) + '.'} <b>{esc(x['name'])}</b> — {core.money(x['spent'])} · {x['orders']} ta"
             for i, x in enumerate(top)]
    text = "🏆 <b>Reyting — top xaridorlar</b> " + ("(shu oy)" if period == "month" else "(hammasi)") + "\n\n"
    text += "\n".join(lines) if lines else "Hozircha reyting bo'sh. Birinchi bo'ling!"
    me = core.user_rank(uid, period)
    if me:
        text += f"\n\n📍 Sizning o'rningiz: <b>{me['rank']}</b> · {core.money(me['spent'])}"
    kb = ikb([[B("📅 Shu oy" + (" ✅" if period == "month" else ""), "rt:m"), B("🌐 Hammasi" + (" ✅" if period == "all" else ""), "rt:a")]])
    return text, kb


def reviews_view(page: int):
    per = 5
    s = core.reviews_summary()
    if not s["count"]:
        return "⭐ <b>Izohlar</b>\n\nHozircha izohlar yo'q. Birinchi bo'lib xarid qiling va izoh qoldiring!", None
    pages = (s["count"] + per - 1) // per
    page = max(0, min(page, pages - 1))
    items = core.list_reviews(per, page * per)
    text = f"⭐ <b>Izohlar</b>\nO'rtacha baho: <b>{s['avg']}</b> / 5 · {s['count']} ta izoh\n"
    for it in items:
        text += f"\n{'⭐' * it['rating']} <b>{esc(it['name'])}</b> · {esc(it['product'])}\n"
        if it["comment"]:
            text += f"💬 {esc(it['comment'])}\n"
    nav = []
    if page > 0:
        nav.append(B("◀️", f"rv:l:{page - 1}"))
    nav.append(B(f"{page + 1}/{pages}", "x"))
    if page < pages - 1:
        nav.append(B("▶️", f"rv:l:{page + 1}"))
    return text, ikb([nav])


@r.message(mb("rating"))
async def h_rating(m: Message, state: FSMContext):
    await state.clear()
    if ensure_user(m):
        text, kb = rating_view("all", m.from_user.id)
        await m.answer(text, reply_markup=kb)


@r.message(mb("reviews"))
async def h_reviews(m: Message, state: FSMContext):
    await state.clear()
    if ensure_user(m):
        text, kb = reviews_view(0)
        await m.answer(text, reply_markup=kb)


@r.callback_query(F.data.startswith("rt:"))
async def rating_cb(cb: CallbackQuery):
    await cb.answer()
    text, kb = rating_view("month" if cb.data == "rt:m" else "all", cb.from_user.id)
    await show(cb, text, kb)


async def finish_review(target, uid: int, state: FSMContext, comment: str):
    d = await state.get_data()
    await state.clear()
    try:
        rid = core.create_review(uid, d["oid"], d["rating"], comment)
    except core.ApiError as e:
        return await target.answer(f"❌ {esc(e.detail)}")
    await core.notify_admins_review(rid)
    await target.answer(T("rate_thanks") + ("" if comment else ""))


@r.callback_query(F.data.startswith("rv:"))
async def review_cb(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    p = cb.data.split(":")
    if p[1] == "l":
        text, kb = reviews_view(int(p[2]))
        return await show(cb, text, kb)
    if p[1] == "s":
        oid, rating = int(p[2]), int(p[3])
        if not core.can_review(cb.from_user.id, oid):
            return await show(cb, "Bu buyurtmaga izoh qoldirib bo'lmaydi yoki allaqachon qoldirilgan.", None)
        await state.clear()
        await state.set_state(ReviewF.comment)
        await state.update_data(oid=oid, rating=rating)
        return await show(cb, T("rate_comment", cb.from_user.id, stars="⭐" * rating),
                          ikb([[B("⏭ O'tkazib yuborish", "rv:skip")]]))
    if p[1] == "skip":
        d = await state.get_data()
        if "oid" not in d:
            return await show(cb, "Eskirgan.", None)
        await finish_review(cb.message, cb.from_user.id, state, "")
        return await show(cb, "✅ Baho saqlandi.", None)


@r.message(ReviewF.comment, F.text)
async def review_comment(m: Message, state: FSMContext):
    await finish_review(m, m.from_user.id, state, m.text or "")


@r.message(mb("admin"))
async def h_admin(m: Message, state: FSMContext):
    await state.clear()
    if is_admin(m.from_user.id):
        await admin_menu(m)


@r.message(Command("admin"))
async def cmd_admin(m: Message, state: FSMContext):
    await state.clear()
    if is_admin(m.from_user.id):
        await admin_menu(m)


@r.callback_query(F.data == "x")
async def noop(cb: CallbackQuery):
    await cb.answer()


# ---------------- BUYURTMA BERISH ----------------
async def order_menu(target):
    kb = ikb([
        [B("📸 Instagram", "o:c:insta:0"), B("✈️ Telegram", "o:c:tg:0")],
        [B("🎵 TikTok", "o:c:tiktok:0"), B("🌐 Boshqa SMM", "o:c:other_smm:0")],
        [B("⭐ Stars", "st:s"), B("💎 Premium", "o:c:premium:0")],
        [B("🎁 Gift", "o:c:gift:0")],
    ])
    await show(target, T("order_menu"), kb)


def avail_products(cat: str):
    return [p for p in db.q("SELECT * FROM products WHERE category=? AND active=1 ORDER BY price_override IS NULL, price_override, CASE WHEN price_override IS NULL THEN name END, id LIMIT 2000", (cat,)) if core.available(p)]


def price_text(p) -> str:
    return core.money(core.unit_price(p)) + (f"/{p['unit_qty']}" if p["unit_qty"] > 1 else "")


async def list_cat(target, cat: str, page: int = 0, q: str = ""):
    items = avail_products(cat)
    if q:
        items = [p for p in items if q.lower() in p["name"].lower()]
    title = CAT_TITLE.get(cat, cat)
    if not items:
        return await show(target, f"<b>{title}</b>\nHozircha mavjud emas.", ikb([[B("⬅️ Orqaga", "o:menu")]]))
    pages = max(1, (len(items) + PAGE - 1) // PAGE)
    if q:
        shown = items[:15]
    else:
        page = max(0, min(page, pages - 1))
        shown = items[page * PAGE:(page + 1) * PAGE]
    rows = [[B(f"{p['name'][:32]} · {price_text(p)}", f"o:p:{p['id']}")] for p in shown]
    if not q and pages > 1:
        rows.append([
            B("◀️", f"o:c:{cat}:{page - 1}") if page > 0 else B("·", "x"),
            B(f"{page + 1}/{pages}", "x"),
            B("▶️", f"o:c:{cat}:{page + 1}") if page < pages - 1 else B("·", "x"),
        ])
    if cat in SMM_CATS:
        rows.append([B("🔎 Qidirish", f"o:q:{cat}")])
    rows.append([B("⬅️ Orqaga", "o:menu")])
    head = f"<b>{title}</b>\n" + (f"🔎 «{esc(q)}»" if q else f"Sahifa {page + 1}/{pages}")
    await show(target, head, ikb(rows))


def is_manual(p) -> bool:
    return p["category"] in core.MANUAL_CATS or p["provider"] == "manual"


def order_summary(d: dict, uid: int):
    p = db.one("SELECT * FROM products WHERE id=?", (d.get("pid", 0),))
    if not p or not core.available(p):
        return None
    total = core.total_price(p, d["qty"])
    bal = db.one("SELECT balance FROM users WHERE id=?", (uid,))["balance"]
    details = f"📦 {esc(p['name'])}\n🔗 {esc(d['link'])}\n"
    if not is_manual(p):
        details += f"🔢 Miqdor: {d['qty']}\n"
    warn = ("\n\n" + T("low_balance")) if bal < total else ""
    return T("order_confirm", uid, details=details, total=core.money(total), warn=warn)


def stars_summary(d: dict, uid: int) -> str:
    total = d["sq"] * core.stars_config()["price"]
    bal = db.one("SELECT balance FROM users WHERE id=?", (uid,))["balance"]
    warn = ("\n\n" + T("low_balance")) if bal < total else ""
    return T("stars_confirm", uid, qty=d["sq"], target=esc(d["su"]), total=core.money(total), warn=warn)


async def order_confirm(m: Message, state: FSMContext):
    d = await state.get_data()
    text = order_summary(d, m.from_user.id)
    if not text:
        await state.clear()
        return await m.answer(T("not_available"))
    await state.set_state(None)
    await m.answer(text, reply_markup=ikb([[B("✅ Tasdiqlash", "o:y", "success"), B("❌ Bekor", "o:n", "danger")]]))


async def check_prompt(m: Message, uname: str):
    """Username kiritilgach: «Tekshirish» tugmasi. Bosilganda kimniki ekani pastda chiqadi."""
    await m.answer(T("check_prompt", m.from_user.id, target=esc(uname)),
                   reply_markup=ikb([[B("🔍 Tekshirish", "uc:go", "success")], [B("✏️ Boshqa username", "uc:re")], [B("❌ Bekor", "o:n", "danger")]]))


@r.callback_query(F.data.startswith("uc:"))
async def check_cb(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    d = await state.get_data()
    flow = d.get("flow")
    if cb.data == "uc:re":
        await cb.answer()
        if flow == "o":
            await state.set_state(Order.link)
        elif flow == "s":
            await state.set_state(StarsF.user)
        else:
            return await show(cb, "Eskirgan. Qaytadan boshlang.", ikb([[B("⬅️ Menyu", "o:menu")]]))
        return await show(cb, "✏️ Yangi @username ni yuboring:", cancel_kb())
    uname = d.get("link") if flow == "o" else d.get("su")
    if not uname or flow not in ("o", "s"):
        await cb.answer()
        return await show(cb, "Eskirgan. Qaytadan boshlang.", ikb([[B("⬅️ Menyu", "o:menu")]]))
    await cb.answer("Tekshirilmoqda...")
    res = await core.lookup_username(uname)
    summary = order_summary(d, cb.from_user.id) if flow == "o" else stars_summary(d, cb.from_user.id)
    if summary is None:
        return await show(cb, T("not_available"), ikb([[B("⬅️ Menyu", "o:menu")]]))
    confirm = [B("✅ Tasdiqlash", "o:y" if flow == "o" else "st:y", "success")]
    again = [B("✏️ Boshqa username", "uc:re")]
    st = res["status"]
    if st == "found":
        text, kb = T("check_found", cb.from_user.id, person=esc(res["name"]), handle=esc(res["username"]), summary=summary), ikb([confirm, again, [B("❌ Bekor", "o:n", "danger")]])
    elif st == "error":
        text, kb = T("check_error", cb.from_user.id, target=esc(uname), summary=summary), ikb([confirm, again, [B("❌ Bekor", "o:n", "danger")]])
    else:
        why = {"notfound": "topilmadi", "channel": "kanal yoki guruh, odam emas", "bot": "bot, odam emas"}.get(st, "noto'g'ri")
        return await show(cb, T("check_bad", cb.from_user.id, target=esc(uname), why=why), ikb([again, [B("❌ Bekor", "o:n", "danger")]]))
    try:
        await cb.message.delete()
    except Exception:
        pass
    if st == "found" and res.get("photo"):
        try:
            return await bot.send_photo(cb.from_user.id, res["photo"], caption=text, reply_markup=kb)
        except Exception:
            pass
    await bot.send_message(cb.from_user.id, text, reply_markup=kb)


@r.callback_query(F.data.startswith("o:"))
async def order_cb(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    p = cb.data.split(":")
    act = p[1]
    if act == "menu":
        await state.clear()
        return await order_menu(cb)
    if act == "n":
        await state.clear()
        return await show(cb, "Bekor qilindi.", ikb([[B("⬅️ Menyu", "o:menu")]]))
    if act == "c":
        await state.clear()
        return await list_cat(cb, p[2], int(p[3]))
    if act == "p":
        prod = db.one("SELECT * FROM products WHERE id=?", (int(p[2]),))
        if not prod or not core.available(prod):
            return await show(cb, T("not_available"), ikb([[B("⬅️ Orqaga", "o:menu")]]))
        text = f"<b>{esc(prod['name'])}</b>\n\n💰 Narx: <b>{core.money(core.unit_price(prod))}</b>"
        if prod["unit_qty"] > 1:
            text += f" / {prod['unit_qty']} ta"
        if not is_manual(prod):
            text += f"\n📏 Miqdor: {prod['min_qty']} – {prod['max_qty']}"
            if prod["description"]:
                text += f"\n{esc(prod['description'])}"
        kb = ikb([[B("🛒 Buyurtma berish", f"o:b:{prod['id']}", "success")], [B("⬅️ Orqaga", f"o:c:{prod['category']}:0")]])
        return await show(cb, text, kb)
    if act == "b":
        prod = db.one("SELECT * FROM products WHERE id=?", (int(p[2]),))
        if not prod or not core.available(prod):
            return await cb.message.answer(T("not_available"))
        await state.clear()
        await state.set_state(Order.link)
        await state.update_data(pid=prod["id"])
        key = "order_ask_user" if is_manual(prod) else "order_ask_link"
        return await cb.message.answer(T(key, cb.from_user.id, product=esc(prod["name"])), reply_markup=cancel_kb())
    if act == "q":
        await state.clear()
        await state.set_state(Search.q)
        await state.update_data(cat=p[2])
        return await cb.message.answer("🔎 Qidiruv so'zini yuboring (masalan: like, follower):", reply_markup=cancel_kb())
    if act == "y":
        d = await state.get_data()
        if "pid" not in d or "qty" not in d:
            return await show(cb, "Buyurtma eskirgan. Qaytadan boshlang.", ikb([[B("⬅️ Menyu", "o:menu")]]))
        await state.clear()
        try:
            o = await core.create_order(cb.from_user.id, d["pid"], d["link"], d["qty"])
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", ikb([[B("⬅️ Menyu", "o:menu")]]))
        if o["status"] == "completed":
            tail = T("tail_sent")
        else:
            tail = T("tail_manual") if o["provider"] == "manual" else T("tail_auto")
        return await show(cb, T("order_done", cb.from_user.id, oid=o["id"], product=esc(o["product_name"]), price=core.money(o["price"]), tail=tail), None)


@r.message(Order.link, F.text)
async def order_link(m: Message, state: FSMContext):
    d = await state.get_data()
    p = db.one("SELECT * FROM products WHERE id=?", (d.get("pid", 0),))
    if not p or not core.available(p):
        await state.clear()
        return await m.answer(T("not_available"))
    val = (m.text or "").strip()
    if is_manual(p):
        try:
            val = core.norm_username(val)
        except core.ApiError as e:
            return await m.answer(f"❌ {esc(e.detail)}", reply_markup=cancel_kb())
        await state.update_data(link=val, qty=1, flow="o")
        await state.set_state(None)
        return await check_prompt(m, val)
    await state.update_data(link=val[:500])
    await state.set_state(Order.qty)
    await m.answer(T("order_ask_qty", m.from_user.id, min=p["min_qty"], max=p["max_qty"]), reply_markup=cancel_kb())


@r.message(Order.qty, F.text)
async def order_qty(m: Message, state: FSMContext):
    d = await state.get_data()
    p = db.one("SELECT * FROM products WHERE id=?", (d.get("pid", 0),))
    if not p:
        await state.clear()
        return await m.answer("Mahsulot topilmadi.")
    qty = parse_int(m.text)
    if qty is None:
        return await m.answer(T("qty_nan"), reply_markup=cancel_kb())
    if qty < p["min_qty"] or qty > p["max_qty"]:
        return await m.answer(T("qty_range", m.from_user.id, min=p["min_qty"], max=p["max_qty"]), reply_markup=cancel_kb())
    await state.update_data(qty=qty)
    await order_confirm(m, state)


@r.message(Search.q, F.text)
async def search_q(m: Message, state: FSMContext):
    d = await state.get_data()
    await state.clear()
    await list_cat(m, d.get("cat", "insta"), 0, (m.text or "").strip()[:40])


# ---------------- STARS ----------------
@r.callback_query(F.data.startswith("st:"))
async def stars_cb(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    p = cb.data.split(":")
    cfg = core.stars_config()
    if p[1] == "s":
        if cfg["price"] <= 0:
            return await cb.message.answer("Stars hozircha sotuvda emas.")
        await state.clear()
        await state.set_state(StarsF.qty)
        chips = [B(str(v), f"st:q:{v}") for v in (50, 100, 250, 500, 1000, 2000) if cfg["min"] <= v <= cfg["max"]]
        rows = [chips[i:i + 3] for i in range(0, len(chips), 3)] + [[B("❌ Bekor qilish", "o:n", "danger")]]
        return await cb.message.answer(
            T("stars_menu", cb.from_user.id, price=core.money(cfg["price"]), min=cfg["min"], max=cfg["max"]), reply_markup=ikb(rows))
    if p[1] == "q":
        return await stars_ask_user(cb.message, state, int(p[2]), cfg)
    if p[1] == "y":
        d = await state.get_data()
        if "sq" not in d or "su" not in d:
            return await show(cb, "Buyurtma eskirgan. Qaytadan boshlang.", ikb([[B("⬅️ Menyu", "o:menu")]]))
        await state.clear()
        try:
            o = await core.create_stars_order(cb.from_user.id, d["su"], d["sq"])
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", ikb([[B("⬅️ Menyu", "o:menu")]]))
        return await show(cb, T("stars_done", cb.from_user.id, oid=o["id"], qty=o["quantity"], target=esc(o["link"]), price=core.money(o["price"])), None)


async def stars_ask_user(target, state: FSMContext, qty: int, cfg=None):
    cfg = cfg or core.stars_config()
    if qty < cfg["min"] or qty > cfg["max"]:
        return await target.answer(T("stars_range", target.chat.id, min=cfg["min"], max=cfg["max"]), reply_markup=cancel_kb())
    await state.set_state(StarsF.user)
    await state.update_data(sq=qty)
    await target.answer(T("stars_user", target.chat.id, qty=qty, total=core.money(qty * cfg["price"])), reply_markup=cancel_kb())


@r.message(StarsF.qty, F.text)
async def stars_qty(m: Message, state: FSMContext):
    qty = parse_int(m.text)
    if qty is None:
        return await m.answer(T("qty_nan"), reply_markup=cancel_kb())
    await stars_ask_user(m, state, qty)


@r.message(StarsF.user, F.text)
async def stars_user(m: Message, state: FSMContext):
    try:
        username = core.norm_username(m.text)
    except core.ApiError as e:
        return await m.answer(f"❌ {esc(e.detail)}", reply_markup=cancel_kb())
    await state.update_data(su=username, flow="s")
    await state.set_state(None)
    await check_prompt(m, username)


# ---------------- RAQAM OLISH ----------------
async def number_menu(target):
    try:
        svcs = await core.number_services_list()
    except core.ApiError as e:
        return await show(target, f"❌ {esc(e.detail)}")
    if not svcs:
        return await show(target, T("number_unavailable"))
    btns = [B(s["name"][:20], f"n:s:{s['id']}:0") for s in svcs if len(f"n:s:{s['id']}:0".encode()) <= 64]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    await show(target, T("number_menu"), ikb(rows))


@r.callback_query(F.data.startswith("n:"))
async def num_cb(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    await state.clear()
    p = cb.data.split(":")
    act = p[1]
    if act == "m":
        return await number_menu(cb)
    if act == "s":
        svc, page = p[2], int(p[3])
        try:
            rows_ = await core.number_countries_list(svc)
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", ikb([[B("⬅️ Orqaga", "n:m")]]))
        if not rows_:
            return await show(cb, "Hozircha mavjud raqam yo'q.", ikb([[B("⬅️ Orqaga", "n:m")]]))
        per = 10
        pages = max(1, (len(rows_) + per - 1) // per)
        page = max(0, min(page, pages - 1))
        kb = []
        for c in rows_[page * per:(page + 1) * per]:
            data = f"n:b:{svc}:{c['country']}:{c['operator']}"
            if len(data.encode()) > 64:
                continue
            cnt = f" · {c['count']} ta" if c.get("count") is not None else ""
            kb.append([B(f"{c['name'][:22]} · {core.money(c['price'])}{cnt}", data)])
        if pages > 1:
            kb.append([
                B("◀️", f"n:s:{svc}:{page - 1}") if page > 0 else B("·", "x"),
                B(f"{page + 1}/{pages}", "x"),
                B("▶️", f"n:s:{svc}:{page + 1}") if page < pages - 1 else B("·", "x"),
            ])
        kb.append([B("⬅️ Orqaga", "n:m")])
        return await show(cb, T("number_countries"), ikb(kb))
    if act == "b":
        svc, country, op = p[2], p[3], p[4]
        try:
            rows_ = await core.number_countries_list(svc)
            svcs = await core.number_services_list()
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", ikb([[B("⬅️ Orqaga", "n:m")]]))
        c = next((x for x in rows_ if x["country"] == country and x["operator"] == op), None)
        if not c:
            return await show(cb, "Bu raqam hozir mavjud emas.", ikb([[B("⬅️ Orqaga", f"n:s:{svc}:0")]]))
        s = next((x for x in svcs if x["id"] == svc), {"name": svc, "type": "sms"})
        bal = db.one("SELECT balance FROM users WHERE id=?", (cb.from_user.id,))["balance"]
        note = (T("number_note_tg")
                if s.get("type") == "telegram" else T("number_note_sms"))
        text = T("number_confirm", cb.from_user.id, service=esc(s["name"]), country=esc(c["name"]), price=core.money(c["price"]), note=note)
        return await show(cb, text, ikb([[B("✅ Sotib olish", f"n:y:{svc}:{country}:{op}", "success")], [B("⬅️ Orqaga", f"n:s:{svc}:0")]]))
    if act == "y":
        try:
            o = await core.buy_number(cb.from_user.id, p[2], p[3], p[4])
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", ikb([[B("⬅️ Orqaga", "n:m")]]))
        try:
            res = json.loads(o["result"] or "{}")
        except Exception:
            res = {}
        return await show(cb, T("number_done", cb.from_user.id, phone=esc(res.get("phone"))), None)
    if act == "c":
        try:
            await core.cancel_number(cb.from_user.id, int(p[2]))
        except core.ApiError as e:
            return await cb.message.answer(f"❌ {esc(e.detail)}")
        return await cb.message.answer(T("number_cancel_ok"))


# ---------------- HISOB TO'LDIRISH ----------------
async def topup_create(target, uid: int, amount: int, state: FSMContext):
    try:
        pay = core.create_payment(uid, amount)
    except core.ApiError as e:
        return await target.answer(f"❌ {esc(e.detail)}", reply_markup=cancel_kb())
    await state.clear()
    await target.answer(
        T("topup_pay", uid, pid=pay["id"], amount=core.money(pay["amount"]), card=esc(pay["card_number"]),
          owner=esc(pay["card_owner"]), code=pay["code"]),
        reply_markup=ikb([[B("✅ To'lov qildim", f"t:p:{pay['id']}", "success")]]),
    )


@r.callback_query(F.data.startswith("t:"))
async def topup_cb(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    p = cb.data.split(":")
    if p[1] == "a":
        return await topup_create(cb.message, cb.from_user.id, int(p[2]), state)
    if p[1] == "p":
        pid = int(p[2])
        if not db.one("SELECT 1 x FROM payments WHERE id=? AND user_id=? AND status='pending'", (pid, cb.from_user.id)):
            return await cb.message.answer("❌ To'lov topilmadi yoki allaqachon yuborilgan.")
        await state.set_state(Topup.receipt)
        await state.update_data(pid=pid)
        return await cb.message.answer(T("receipt_ask"), reply_markup=cancel_kb())


@r.message(Topup.receipt, F.photo)
async def topup_receipt(m: Message, state: FSMContext):
    d = await state.get_data()
    try:
        await core.submit_payment(m.from_user.id, d["pid"], "", m.photo[-1].file_id)
    except core.ApiError as e:
        await state.clear()
        return await m.answer(f"❌ {esc(e.detail)}")
    await state.clear()
    await m.answer(T("receipt_ok"))


@r.message(Topup.receipt)
async def topup_receipt_bad(m: Message, state: FSMContext):
    await m.answer(T("receipt_bad"), reply_markup=cancel_kb())


@r.message(Topup.amount, F.text)
async def topup_amount(m: Message, state: FSMContext):
    amount = parse_int(m.text)
    if amount is None:
        return await m.answer(T("topup_num"), reply_markup=cancel_kb())
    await topup_create(m, m.from_user.id, amount, state)


# ---------------- ADMIN BOSHQARUVI (botda) ----------------
def admin_kb(owner: bool = False):
    rows = [
        [B("📊 Statistika", "adm:stats"), B("💳 To'lovlar", "adm:pays")],
        [B("📦 Buyurtmalar", "adm:ords"), B("👤 Foydalanuvchi", "adm:user")],
        [B("📨 Foydalanuvchilarga xabar yuborish", "adm:bc"), B("🎁 Promokod", "adm:promo")],
        [B("🛒 Mahsulotlar", "adm:prod"), B("⚙️ Sozlamalar", "adm:set")],
        [B("📢 Majburiy obuna", "adm:sc")],
        [B("🆘 Murojaatlar", "adm:tk"), B("⭐ Izohlar", "adm:rv")],
        [B("🎨 Dizayn boshqaruvi", "ds:m")],
        [B("🎁 Gift holati", "adm:gc"), B("🔗 API holati", "adm:api")],
    ]
    if owner:
        rows.append([B("👮 Adminlar", "adm:ad")])
    if config.PUBLIC_URL:
        rows.append([InlineKeyboardButton(text="🌐 Veb admin panel", url=config.PUBLIC_URL + "/admin")])
    return ikb(rows)


async def admin_menu(target):
    await show(target, "⚙️ <b>Boshqaruv paneli</b>", admin_kb(is_owner(target.from_user.id)))


def _uname(uid: int) -> str:
    u = db.one("SELECT first_name, username FROM users WHERE id=?", (uid,))
    if not u:
        return f"ID {uid}"
    return f"{u['first_name'] or 'Foydalanuvchi'}" + (f" (@{u['username']})" if u["username"] else "") + f" · {uid}"


def admins_view():
    lines = ["👑 <b>Asosiy adminlar</b> (o'chirib bo'lmaydi):"] + [f"• {esc(_uname(i))}" for i in config.ADMIN_IDS]
    added = db.q("SELECT user_id FROM admins ORDER BY created_at")
    lines += ["", "👮 <b>Qo'shilgan adminlar:</b>"] + ([f"• {esc(_uname(a['user_id']))}" for a in added] if added else ["— yo'q"])
    kb = [[B(f"🗑 {(_uname(a['user_id']))[:30]}", f"adm:ar:{a['user_id']}")] for a in added]
    kb += [[B("➕ Admin qo'shish", "adm:an", "success")], [B("⬅️ Panel", "adm:menu")]]
    return "👮 <b>Adminlar</b>\n\n" + "\n".join(lines), ikb(kb)


async def tell_admin_status(uid: int, granted: bool):
    """Yangi/olib tashlangan adminga xabar yuboradi va pastdagi tugmalarni darhol yangilaydi."""
    try:
        text = ("👮 Siz admin qilib tayinlandingiz! Pastda «⚙️ Boshqaruv» tugmasi paydo bo'ldi." if granted
                else "Sizning admin huquqingiz olib tashlandi.")
        await bot.send_message(uid, text, reply_markup=main_kb(granted))
    except Exception as e:
        log.info("admin status notify %s: %s", uid, e)


BACK_ADM = ikb([[B("⬅️ Panel", "adm:menu")]])


async def admin_user_card(target, uid: int):
    u = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        return await show(target, "Foydalanuvchi topilmadi.", BACK_ADM)
    n = db.one("SELECT COUNT(*) n FROM orders WHERE user_id=?", (uid,))["n"]
    refs = db.one("SELECT COUNT(*) n FROM users WHERE referred_by=?", (uid,))["n"]
    text = (f"👤 <b>{esc(u['first_name'])}</b> (@{esc(u['username'] or '-')})\n🆔 <code>{uid}</code>\n💰 Balans: <b>{core.money(u['balance'])}</b>\n"
            f"📦 Buyurtmalar: {n} · 👥 Takliflar: {refs}\nHolat: {'🚫 bloklangan' if u['banned'] else '✅ faol'}")
    kb = ikb([
        [B("➕ Balans qo'shish", f"adm:ub:{uid}:+", "success"), B("➖ Balans ayirish", f"adm:ub:{uid}:-", "danger")],
        [B("✅ Blokdan chiqarish" if u["banned"] else "🚫 Bloklash", f"adm:ban:{uid}")],
        [B("⬅️ Panel", "adm:menu")],
    ])
    await show(target, text, kb)


def _sv(key: str) -> str:
    v = db.get_setting(key) or ""
    if key in DOC_KEYS:
        return "o'zgartirilgan" if v.strip() else "standart"
    return v if len(v) <= 40 else v[:40] + "…"


def settings_view():
    lines = [f"{label}: <b>{esc(_sv(key) or '—')}</b>" for key, label in SETTINGS]
    rows = [[B(label, f"adm:s:{key}")] for key, label in SETTINGS]
    rows = [[rows[i][0], rows[i + 1][0]] if i + 1 < len(rows) else [rows[i][0]] for i in range(0, len(rows), 2)]
    rows.append([B("⬅️ Panel", "adm:menu")])
    return "⚙️ <b>Sozlamalar</b>\nO'zgartirmoqchi bo'lganini tanlang:\n\n" + "\n".join(lines), ikb(rows)


async def gift_check_text() -> str:
    lines = ["🎁 <b>Gift avto-yuborish holati</b>\n"]
    try:
        bal = await bot.get_my_star_balance()
        lines.append(f"⭐ Botning Stars balansi: <b>{getattr(bal, 'amount', bal)}</b>")
    except Exception:
        lines.append("⭐ Bot balansi: bu yerdan aniqlab bo'lmadi (@BotFather → botingiz → Balance)")
    ok = True
    for p in db.q("SELECT * FROM products WHERE category='gift' ORDER BY price_override, id"):
        g = core.parse_gift(p["name"])
        if not g:
            lines.append(f"⚪ {esc(p['name'])} — nom formati «🍾 Nom 50 stars» emas")
            continue
        try:
            tg = await core.find_tg_gift(g[2], g[0])
        except Exception as e:
            lines.append(f"❌ Telegram gift ro'yxatini olib bo'lmadi: {esc(str(e)[:90])}")
            ok = False
            break
        lines.append(("✅ " if tg else "❌ ") + esc(p["name"]) + ("" if tg else " — Telegram'da mos gift topilmadi"))
    lines.append(f"\nAvto-yuborish: <b>{'yoqiq' if db.get_setting('gift_auto', '1') == '1' else 'o`chiq'}</b>")
    lines.append("Qabul qiluvchi botga kirgan bo'lsa (yoki o'zi uchun olsa), gift avtomatik yuboriladi; aks holda sizga xabar keladi.")
    return "\n".join(lines)


async def api_status_text() -> str:
    out = []
    try:
        me = await bot.get_me()
        out.append(f"✅ Bot: @{me.username}")
    except Exception as e:
        out.append(f"❌ Bot: {esc(str(e)[:60])}")
    for name, prov, fn in (("SMM panel", providers.smm, "balance"), ("LockSMM", providers.locksmm, "balance"),
                           ("RentZone (NFT)", providers.rentzone, "balance"), ("5sim", providers.fivesim, "profile")):
        if not prov.configured:
            out.append(f"⚪ {name}: ulanmagan")
            continue
        try:
            d = await getattr(prov, fn)()
            out.append(f"✅ {name}: balans {esc(d.get('balance'))}")
        except providers.ProviderError as e:
            out.append(f"❌ {name}: {esc(str(e)[:80])}")
    out.append(f"{'✅' if config.ANTHROPIC_API_KEY else '⚪'} Claude API")
    out.append(f"{'✅' if db.get_setting('card_number') else '⚠️'} Karta ma'lumotlari")
    return "🔗 <b>API holati</b>\n\n" + "\n".join(out)


@r.callback_query(F.data.startswith("adm:"))
async def adm_cb(cb: CallbackQuery, state: FSMContext):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    await cb.answer()
    await adm_dispatch(cb, state, cb.data)


async def adm_dispatch(cb: CallbackQuery, state: FSMContext, data: str):
    p = data.split(":")
    act = p[1]
    if act == "menu":
        await state.clear()
        return await admin_menu(cb)
    if act == "stats":
        s = core.admin_stats()
        text = (f"📊 <b>Statistika</b>\n\n👥 Foydalanuvchilar: {s['users']} (+{s['users_today']} bugun)\n📦 Buyurtmalar: {s['orders']} ({s['orders_active']} faol)\n\n"
                f"💵 Bugun: {core.money(s['rev_today'])} (foyda {core.money(s['profit_today'])})\n"
                f"💵 Shu oy: {core.money(s['rev_month'])} (foyda {core.money(s['profit_month'])})\n\n"
                f"💳 To'ldirish bugun: {core.money(s['dep_today'])}\n💳 To'ldirish shu oy: {core.money(s['dep_month'])}\n"
                f"💰 Mijozlar balansi: {core.money(s['balance_total'])}\n⏳ Tekshiruvdagi to'lovlar: {s['pay_pending']}")
        return await show(cb, text, BACK_ADM)
    if act == "pays":
        rows = db.q("SELECT p.*, u.username, u.first_name FROM payments p LEFT JOIN users u ON u.id=p.user_id WHERE p.status='submitted' ORDER BY p.id LIMIT 10")
        await show(cb, f"💳 Tekshiruvdagi to'lovlar: <b>{len(rows)}</b> ta", BACK_ADM)
        for x in rows:
            await cb.message.answer(
                f"💳 <b>To'lov #{x['id']}</b>\n{esc(x['first_name'])} (@{esc(x['username'] or '-')}) · ID {x['user_id']}\nSumma: <b>{core.money(x['amount'])}</b> · izoh: P{x['id']}",
                reply_markup=pay_kb(x["id"]))
        return
    if act in ("pa", "pr"):
        pid = int(p[2])
        try:
            await (core.approve_payment(pid) if act == "pa" else core.reject_payment(pid))
        except core.ApiError as e:
            return await append_note(cb, f"⚠️ {esc(e.detail)}")
        return await append_note(cb, "✅ <b>Tasdiqlandi</b>" if act == "pa" else "❌ <b>Rad etildi</b>")
    if act == "ords":
        rows = db.q("SELECT * FROM orders WHERE provider='manual' AND status IN ('pending','processing') ORDER BY id LIMIT 10")
        await show(cb, f"📦 Yetkazilishi kutilayotgan buyurtmalar: <b>{len(rows)}</b> ta", BACK_ADM)
        for o in rows:
            await cb.message.answer(
                f"📦 <b>#{o['id']}</b> · {esc(o['product_name'])}\nQabul qiluvchi: {esc(o['link'])}\nSumma: {core.money(o['price'])} · mijoz ID {o['user_id']}",
                reply_markup=order_kb(o["id"]))
        return
    if act in ("oc", "ox"):
        oid = int(p[2])
        try:
            await core.admin_set_order_status(oid, "completed" if act == "oc" else "canceled")
        except core.ApiError as e:
            return await append_note(cb, f"⚠️ {esc(e.detail)}")
        return await append_note(cb, "✅ <b>Bajarildi</b>" if act == "oc" else "❌ <b>Bekor qilindi, pul qaytarildi</b>")
    if act == "user":
        await state.clear()
        await state.set_state(AdminS.user)
        return await cb.message.answer("👤 Foydalanuvchi ID yoki @username ni yuboring:", reply_markup=BACK_ADM)
    if act == "ub":
        await state.clear()
        await state.set_state(AdminS.bal)
        await state.update_data(uid=int(p[2]), sign=p[3])
        return await cb.message.answer(f"Summani yuboring (so'mda) — balans {'qo`shiladi' if p[3] == '+' else 'ayiriladi'}:", reply_markup=BACK_ADM)
    if act == "ban":
        uid = int(p[2])
        db.ex("UPDATE users SET banned=1-banned WHERE id=?", (uid,))
        return await admin_user_card(cb, uid)
    if act == "bc":
        await state.clear()
        return await bc_menu(cb)
    if act == "promo":
        await state.clear()
        rows = db.q("SELECT * FROM promocodes ORDER BY id DESC LIMIT 15")
        lines = [f"<code>{esc(x['code'])}</code> · {core.money(x['bonus'])} · {x['used']}/{x['max_uses'] or '∞'}" + ("" if x["active"] else " (o'chiq)") for x in rows]
        kb = [[B(f"🗑 {x['code']}", f"adm:pd:{x['id']}")] for x in rows[:10]]
        kb += [[B("➕ Yangi promokod", "adm:pn", "success")], [B("⬅️ Panel", "adm:menu")]]
        return await show(cb, "🎁 <b>Promokodlar</b>\n\n" + ("\n".join(lines) if lines else "Hozircha yo'q."), ikb(kb))
    if act == "pn":
        await state.clear()
        await state.set_state(AdminS.promo)
        return await cb.message.answer("Yuboring: <code>KOD BONUS LIMIT</code>\nMasalan: <code>YANGIYIL 5000 100</code>\n(LIMIT = necha kishi ishlata oladi, 0 = cheksiz)", reply_markup=BACK_ADM)
    if act == "pd":
        pid = int(p[2])
        await core.refresh_promo_post(pid, ended=True)
        db.ex("DELETE FROM promo_uses WHERE promo_id=?", (pid,))
        db.ex("DELETE FROM promocodes WHERE id=?", (pid,))
        return await adm_dispatch(cb, state, "adm:promo")
    if act == "set":
        await state.clear()
        text, kb = settings_view()
        return await show(cb, text, kb)
    if act == "s":
        key = p[2]
        label = dict(SETTINGS).get(key)
        if not label:
            return
        await state.clear()
        await state.set_state(AdminS.setval)
        await state.update_data(key=key)
        hint = "\n\nYangi matnni yuboring (3900 belgigacha). «-» yuborsangiz standart matn qaytadi." if key in DOC_KEYS else "\n\nYangi qiymatni yuboring:"
        return await cb.message.answer(f"{label}\nHozirgi qiymat: <b>{esc(_sv(key) or '—')}</b>{hint}", reply_markup=BACK_ADM)
    if act == "prod":
        await state.clear()
        kb = [[B("🎁 Gift", "adm:pc:gift"), B("💎 Premium", "adm:pc:premium")], [B("⬅️ Panel", "adm:menu")]]
        return await show(cb, "🛒 <b>Mahsulotlar</b>\nGift va Premium narxlarini shu yerda boshqarasiz.\n⭐ Stars narxi — Sozlamalar bo'limida.\nSMM xizmatlari uchun veb panelni ishlating.", ikb(kb))
    if act == "pc":
        cat = p[2]
        rows = db.q("SELECT * FROM products WHERE category=? ORDER BY price_override, id", (cat,))
        kb = [[B(f"{'🟢' if x['active'] else '🔴'} {x['name'][:26]} · {core.money(x['price_override'] or 0)}", f"adm:pv:{x['id']}")] for x in rows[:25]]
        kb += [[B("➕ Qo'shish", f"adm:pnew:{cat}", "success")], [B("⬅️ Orqaga", "adm:prod")]]
        return await show(cb, f"<b>{CAT_TITLE.get(cat, cat)}</b>\nMahsulotni tanlang yoki yangisini qo'shing:", ikb(kb))
    if act == "pv":
        x = db.one("SELECT * FROM products WHERE id=?", (int(p[2]),))
        if not x:
            return await show(cb, "Topilmadi.", BACK_ADM)
        kb = [[B("✏️ Narxni o'zgartirish", f"adm:pe:{x['id']}")],
              [B("🔴 O'chirib qo'yish" if x["active"] else "🟢 Yoqish", f"adm:pt:{x['id']}")],
              [B("🗑 O'chirish", f"adm:px:{x['id']}", "danger")], [B("⬅️ Orqaga", f"adm:pc:{x['category']}")]]
        return await show(cb, f"<b>{esc(x['name'])}</b>\nNarx: <b>{core.money(x['price_override'] or 0)}</b>\nHolat: {'🟢 sotuvda' if x['active'] else '🔴 o`chiq'}", ikb(kb))
    if act == "pe":
        await state.clear()
        await state.set_state(AdminS.price)
        await state.update_data(pid=int(p[2]))
        return await cb.message.answer("Yangi narxni yuboring (so'mda):", reply_markup=BACK_ADM)
    if act == "pt":
        db.ex("UPDATE products SET active=1-active WHERE id=?", (int(p[2]),))
        return await adm_dispatch(cb, state, f"adm:pv:{p[2]}")
    if act == "px":
        x = db.one("SELECT * FROM products WHERE id=?", (int(p[2]),))
        if not x:
            return await show(cb, "Topilmadi.", BACK_ADM)
        return await show(cb, f"🗑 <b>{esc(x['name'])}</b> o'chirilsinmi?", ikb([[B("Ha, o'chirish", f"adm:pxy:{x['id']}", "danger"), B("Yo'q", f"adm:pv:{x['id']}")]]))
    if act == "pxy":
        x = db.one("SELECT * FROM products WHERE id=?", (int(p[2]),))
        if x:
            db.ex("DELETE FROM products WHERE id=?", (x["id"],))
            return await adm_dispatch(cb, state, f"adm:pc:{x['category']}")
        return await show(cb, "Topilmadi.", BACK_ADM)
    if act == "pnew":
        await state.clear()
        await state.set_state(AdminS.pname)
        await state.update_data(cat=p[2])
        return await cb.message.answer(f"{CAT_TITLE.get(p[2], p[2])}: yangi mahsulot nomini yuboring (masalan «Telegram Premium 3 oy»):", reply_markup=BACK_ADM)
    if act in ("ad", "an", "ay", "ar", "ary"):
        if not is_owner(cb.from_user.id):
            return await cb.message.answer("🔒 Adminlarni faqat asosiy admin boshqara oladi.")
        if act == "ad":
            await state.clear()
            text, kb = admins_view()
            return await show(cb, text, kb)
        if act == "an":
            await state.clear()
            await state.set_state(AdminS.addadm)
            return await cb.message.answer("👮 Yangi adminning Telegram ID yoki @username ini yuboring.\n(U botga kamida bir marta /start bosgan bo'lishi kerak.)", reply_markup=BACK_ADM)
        uid = int(p[2])
        if act == "ay":
            if uid in core.admin_ids():
                return await show(cb, "Bu foydalanuvchi allaqachon admin.", BACK_ADM)
            db.ex("INSERT OR IGNORE INTO admins(user_id, added_by) VALUES(?,?)", (uid, cb.from_user.id))
            await tell_admin_status(uid, True)
            text, kb = admins_view()
            return await show(cb, "✅ Admin qo'shildi.\n\n" + text, kb)
        if act == "ar":
            return await show(cb, f"🗑 <b>{esc(_uname(uid))}</b> adminlikdan olib tashlansinmi?",
                              ikb([[B("Ha, olib tashlash", f"adm:ary:{uid}", "danger"), B("Yo'q", "adm:ad")]]))
        if act == "ary":
            db.ex("DELETE FROM admins WHERE user_id=?", (uid,))
            await tell_admin_status(uid, False)
            text, kb = admins_view()
            return await show(cb, "✅ Olib tashlandi.\n\n" + text, kb)
    if act == "sc":
        await state.clear()
        text, kb = subs_view()
        return await show(cb, text, kb)
    if act == "sca":
        await state.clear()
        await state.set_state(AdminS.subadd)
        return await cb.message.answer("📢 Qo'shiladigan kanal(lar)ni yuboring: <code>@kanal</code>\nBir nechtasini vergul yoki bo'sh joy bilan ajrating. Kanallar soni cheklanmagan.\n\n⚠️ Bot har bir kanalda <b>admin</b> bo'lishi shart.", reply_markup=BACK_ADM)
    if act == "scd":
        name = ("@" + p[2]).lower()
        db.set_setting("sub_channels", ",".join(c for c in sub_list() if c.lower() != name))
        _sub_ok.clear()
        text, kb = subs_view()
        return await show(cb, "✅ O'chirildi.\n\n" + text, kb)
    if act == "rv":
        rows = db.q("SELECT r.*, o.product_name, u.first_name FROM reviews r JOIN orders o ON o.id=r.order_id JOIN users u ON u.id=r.user_id WHERE r.hidden=0 ORDER BY r.id DESC LIMIT 8")
        s = core.reviews_summary()
        await show(cb, f"⭐ Izohlar: <b>{s['count']}</b> ta · o'rtacha <b>{s['avg']}</b>", BACK_ADM)
        for x in rows:
            await cb.message.answer(f"{'⭐' * x['rating']} #{x['id']} · {esc(x['first_name'])} (ID {x['user_id']})\n{esc(x['product_name'])}" + (f"\n\n{esc(x['comment'])}" if x["comment"] else ""),
                                    reply_markup=review_admin_kb(x["id"]))
        return
    if act == "rvh":
        db.ex("UPDATE reviews SET hidden=1 WHERE id=?", (int(p[2]),))
        return await append_note(cb, "🗑 <b>Yashirildi</b>")
    if act == "tk":
        rows = db.q("SELECT * FROM tickets WHERE status='open' ORDER BY id LIMIT 8")
        await show(cb, f"🆘 Javob kutayotgan murojaatlar: <b>{len(rows)}</b> ta", BACK_ADM)
        for t in rows:
            await send_ticket(cb.from_user.id, t)
        return
    if act == "rp":
        await state.clear()
        await state.set_state(AdminS.reply)
        await state.update_data(tid=int(p[2]))
        return await cb.message.answer(f"✍️ Murojaat #{p[2]} uchun javobni yozing (mijozga botdan yuboriladi):", reply_markup=BACK_ADM)
    if act == "tc":
        db.ex("UPDATE tickets SET status='closed' WHERE id=?", (int(p[2]),))
        return await append_note(cb, "✅ <b>Yopildi</b>")
    if act == "gc":
        return await show(cb, await gift_check_text(), BACK_ADM)
    if act == "api":
        return await show(cb, await api_status_text(), BACK_ADM)


def sub_list() -> list:
    return [c for c in core.parse_channels(db.get_setting("sub_channels", "")) if not c.startswith("-")]


def subs_view():
    chs = sub_list()
    text = "📢 <b>Majburiy obuna</b>\n\nFoydalanuvchilar quyidagi kanallarning barchasiga obuna bo'lmaguncha botdan foydalana olmaydi. Kanallar soni cheklanmagan.\n\n"
    text += "\n".join(f"{i + 1}. {esc(c)}" for i, c in enumerate(chs)) if chs else "— hozircha kanal yo'q (talab o'chiq)"
    kb = [[B(f"🗑 {c}", f"adm:scd:{c[1:]}")] for c in chs] + [[B("➕ Kanal qo'shish", "adm:sca", "success")], [B("⬅️ Panel", "adm:menu")]]
    return text, ikb(kb)


@r.message(AdminS.subadd, F.text)
async def adm_subadd(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    toks = []
    for t_ in [x for x in re.split(r"[,\s]+", m.text or "") if x]:
        c = core.norm_channel(t_)
        if not c or c.startswith("-"):
            return await m.answer(f"❌ «{esc(t_)}» noto'g'ri. Faqat ochiq kanal: <code>@kanal_nomi</code>.", reply_markup=BACK_ADM)
        toks.append(c)
    if not toks:
        return await m.answer("Kanalni yuboring: <code>@kanal</code>", reply_markup=BACK_ADM)
    cur, added = sub_list(), []
    for c in toks:
        if c.lower() in [x.lower() for x in cur]:
            continue
        if not await bot_is_admin(c):
            return await m.answer(f"❌ {esc(c)}: kanal topilmadi yoki bot unda admin emas.\nBotni kanalga <b>admin</b> qiling va qayta yuboring.", reply_markup=BACK_ADM)
        cur.append(c)
        added.append(c)
    db.set_setting("sub_channels", ",".join(cur))
    _sub_ok.clear()
    await state.clear()
    text, kb = subs_view()
    await m.answer(("✅ Qo'shildi: " + ", ".join(esc(a) for a in added) if added else "ℹ️ Bu kanallar allaqachon qo'shilgan.") + "\n\n" + text, reply_markup=kb)


@r.message(AdminS.addadm, F.text)
async def adm_addadm(m: Message, state: FSMContext):
    if not is_owner(m.from_user.id):
        return
    q = (m.text or "").strip().lstrip("@")
    if q.isdigit():
        uid = int(q)
    else:
        row = db.one("SELECT id FROM users WHERE LOWER(username)=LOWER(?)", (q,))
        if not row:
            return await m.answer("Bunday @username topilmadi. U botga /start bosganmi? ID yuborib ham ko'ring.", reply_markup=BACK_ADM)
        uid = row["id"]
    if uid in core.admin_ids():
        await state.clear()
        return await m.answer("Bu foydalanuvchi allaqachon admin.", reply_markup=BACK_ADM)
    known = db.one("SELECT 1 x FROM users WHERE id=?", (uid,))
    await state.clear()
    await m.answer(f"👮 <b>{esc(_uname(uid))}</b> admin qilinsinmi?\n\nAdmin to'lovlarni tasdiqlay, balansni o'zgartira va xabar yubora oladi."
                   + ("" if known else "\n\n⚠️ Bu ID botga hali kirmagan. Admin bo'lishi uchun u botga /start bosishi kerak."),
                   reply_markup=ikb([[B("✅ Ha, qo'shish", f"adm:ay:{uid}", "success"), B("❌ Yo'q", "adm:menu", "danger")]]))


@r.message(AdminS.reply, F.text)
async def adm_reply(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    d = await state.get_data()
    try:
        await core.answer_ticket(d["tid"], (m.text or "").strip()[:1500])
    except core.ApiError as e:
        return await m.answer(f"❌ {esc(e.detail)}", reply_markup=BACK_ADM)
    await state.clear()
    await m.answer(f"✅ Javob #{d['tid']} murojaatga yuborildi.", reply_markup=BACK_ADM)


@r.message(AdminS.user, F.text)
async def adm_user(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    q = (m.text or "").strip().lstrip("@")
    row = db.one("SELECT id FROM users WHERE id=? OR LOWER(username)=LOWER(?)", (int(q) if q.isdigit() else -1, q))
    if not row:
        return await m.answer("Foydalanuvchi topilmadi. ID yoki @username ni qayta yuboring:", reply_markup=BACK_ADM)
    await state.clear()
    await admin_user_card(m, row["id"])


@r.message(AdminS.bal, F.text)
async def adm_bal(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    amt = parse_int(m.text)
    if not amt or amt <= 0:
        return await m.answer("Musbat son yuboring.", reply_markup=BACK_ADM)
    d = await state.get_data()
    delta = amt if d["sign"] == "+" else -amt
    try:
        core.adjust_balance(d["uid"], delta, "Admin (bot)")
    except core.ApiError as e:
        return await m.answer(f"❌ {esc(e.detail)}", reply_markup=BACK_ADM)
    await state.clear()
    await core.notify(d["uid"], f"💰 Balansingiz o'zgardi: {'+' if delta > 0 else '−'}{core.money(abs(delta))}")
    await admin_user_card(m, d["uid"])


@r.message(AdminS.promo, F.text)
async def adm_promo(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    parts = (m.text or "").split()
    bonus = parse_int(parts[1]) if len(parts) > 1 else None
    limit = parse_int(parts[2]) if len(parts) > 2 else 0
    if len(parts) < 2 or not bonus or bonus <= 0 or limit is None or limit < 0 or len(parts[0]) < 3:
        return await m.answer("Format: <code>KOD BONUS LIMIT</code>, masalan <code>YANGIYIL 5000 100</code>", reply_markup=BACK_ADM)
    try:
        pid = db.ex("INSERT INTO promocodes(code,bonus,max_uses) VALUES(?,?,?)", (parts[0].upper(), bonus, limit)).lastrowid
    except Exception:
        return await m.answer("Bunday promokod allaqachon bor. Boshqa nom yuboring:", reply_markup=BACK_ADM)
    await state.clear()
    posted = await core.post_promo(pid)
    note = "\n📣 Kanalga yuborildi." if posted else (
        "\n⚠️ Kanalga yuborilmadi (bot kanalda admin emas)." if core.norm_channel(db.get_setting("promo_channel", "")) else "")
    await m.answer(f"✅ Promokod yaratildi: <code>{esc(parts[0].upper())}</code> — {core.money(bonus)}{note}", reply_markup=BACK_ADM)


@r.message(AdminS.setval, F.text)
async def adm_setval(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    d = await state.get_data()
    key, val = d["key"], (m.text or "").strip()
    if key in NUMERIC:
        try:
            if float(val) < 0:
                raise ValueError
        except ValueError:
            return await m.answer("Musbat son yuboring.", reply_markup=BACK_ADM)
    if key in DOC_KEYS:
        if val == "-":
            val = ""
        elif len(val) > 3900:
            return await m.answer("❌ Matn juda uzun (3900 belgigacha).", reply_markup=BACK_ADM)
    if key in CH_KEYS:
        if val in ("-", "0"):
            val = ""
        else:
            raw = [t for t in re.split(r"[,\s]+", val) if t]
            toks = core.parse_channels(val)
            if not raw or not all(core.norm_channel(t) for t in raw):
                return await m.answer("❌ Kanalni <code>@kanal_nomi</code> ko'rinishida yuboring (bir nechta bo'lsa vergul bilan). O'chirish uchun «-» yuboring.", reply_markup=BACK_ADM)
            if key == "sub_channels" and any(t.startswith("-") for t in toks):
                return await m.answer("❌ Majburiy obuna uchun faqat ochiq kanal (@nom) bo'ladi.", reply_markup=BACK_ADM)
            if key != "sub_channels" and len(toks) > 1:
                return await m.answer("❌ Bu yerga bitta kanal yuboring.", reply_markup=BACK_ADM)
            for t in toks:
                if not await bot_is_admin(t):
                    return await m.answer(f"❌ {esc(t)}: kanal topilmadi yoki bot unda admin emas.\nBotni kanalga <b>admin</b> qiling va qayta yuboring.", reply_markup=BACK_ADM)
            val = ",".join(toks)
        _sub_ok.clear()
    db.set_setting(key, val.lstrip("@") if key == "support_username" else val)
    await state.clear()
    text, kb = settings_view()
    await m.answer("✅ Saqlandi.\n\n" + text, reply_markup=kb)


@r.message(AdminS.price, F.text)
async def adm_price(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    price = parse_int(m.text)
    if not price or price <= 0:
        return await m.answer("Musbat son yuboring.", reply_markup=BACK_ADM)
    d = await state.get_data()
    db.ex("UPDATE products SET price_override=? WHERE id=?", (price, d["pid"]))
    await state.clear()
    await m.answer(f"✅ Narx yangilandi: {core.money(price)}", reply_markup=ikb([[B("⬅️ Mahsulotga", f"adm:pv:{d['pid']}")]]))


@r.message(AdminS.pname, F.text)
async def adm_pname(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    name = (m.text or "").strip()[:100]
    if len(name) < 2:
        return await m.answer("Nomi juda qisqa.", reply_markup=BACK_ADM)
    await state.update_data(name=name)
    await state.set_state(AdminS.pprice)
    await m.answer(f"«{esc(name)}» narxini yuboring (so'mda):", reply_markup=BACK_ADM)


@r.message(AdminS.pprice, F.text)
async def adm_pprice(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    price = parse_int(m.text)
    if not price or price <= 0:
        return await m.answer("Musbat son yuboring.", reply_markup=BACK_ADM)
    d = await state.get_data()
    db.ex("INSERT INTO products(category,name,provider,price_override,min_qty,max_qty,unit_qty) VALUES(?,?, 'manual', ?,1,1,1)", (d["cat"], d["name"], price))
    await state.clear()
    await m.answer(f"✅ Qo'shildi: <b>{esc(d['name'])}</b> — {core.money(price)}", reply_markup=ikb([[B("⬅️ Ro'yxat", f"adm:pc:{d['cat']}")]]))


# ---------------- XABAR YUBORISH (admin) ----------------
SEND_DELAY = 0.05        # ~20 xabar/soniya: Telegram'ning umumiy chegarasidan (~30/s) past
PROGRESS_EVERY = 3.0     # progress xabari kamida 3 soniyada bir yangilanadi
_running: dict = {}      # bid -> {"stop": bool}
BC_HTML_RE = re.compile(r"</?(b|i|u|s|code|pre|a|blockquote|tg-emoji|tg-spoiler)\b", re.I)


class BcS(StatesGroup):
    uid = State()
    content = State()


def bc_audience(c) -> list:
    if c["target"] == "user":
        return [c["target_uid"]]
    return [r["id"] for r in db.q("SELECT id FROM users WHERE banned=0 ORDER BY id")]


def bc_counts(bid: int):
    r = db.one("SELECT SUM(status='sent') s, SUM(status='blocked') b, SUM(status='failed') f FROM broadcast_log WHERE broadcast_id=?", (bid,))
    return int(r["s"] or 0), int(r["b"] or 0), int(r["f"] or 0)


def bc_bar(done: int, total: int, width: int = 10) -> str:
    k = int(width * done / total) if total else width
    return "▓" * k + "░" * (width - k)


def bc_text(c) -> str:
    s, bl, f = bc_counts(c["id"])
    done, total = s + bl + f, (c["total"] or 0)
    pct = int(100 * done / total) if total else 100
    head = {"done": "✅ <b>Yuborish yakunlandi</b>", "canceled": "⛔ <b>Yuborish to'xtatildi</b>", "paused": "⏸ <b>Yuborish pauzada</b>",
            "draft": "📝 <b>Qoralama</b>"}.get(c["status"], "📨 <b>Yuborilmoqda…</b>")
    return (f"{head}  <i>#{c['id']}</i>\n\n{bc_bar(done, total)} {pct}%  ({done}/{total})\n\n"
            f"✅ Yetkazildi: <b>{s}</b>\n🚫 Bot bloklangan: <b>{bl}</b>\n❌ Boshqa xato: <b>{f}</b>")


async def bc_send(c, chat_id: int):
    kind, text, fid = c["kind"], c["text"] or "", c["file_id"]
    if kind == "text":
        return await bot.send_message(chat_id, text)
    cap = text or None
    if kind == "photo":
        return await bot.send_photo(chat_id, fid, caption=cap)
    if kind == "video":
        return await bot.send_video(chat_id, fid, caption=cap)
    return await bot.send_document(chat_id, fid, caption=cap)


async def _deliver(c, uid: int):
    """Bitta foydalanuvchiga yuboradi: ('sent'|'blocked'|'failed', xato matni)."""
    for _ in range(2):
        try:
            await bc_send(c, uid)
            return "sent", None
        except TelegramRetryAfter as e:      # Telegram «sekinroq» desa — kutamiz va qayta urinamiz
            await asyncio.sleep(min(int(getattr(e, "retry_after", 1) or 1), 30) + 1)
        except TelegramForbiddenError as e:  # bot bloklangan / akkaunt o'chirilgan
            return "blocked", str(e)[:120]
        except TelegramBadRequest as e:
            return "failed", str(e)[:120]
        except Exception as e:
            return "failed", str(e)[:120]
    return "failed", "Telegram chegarasi (flood)"


def bc_progress_kb(bid: int):
    return ikb([[B("⛔ To'xtatish", f"bc:stop:{bid}", "danger")]])


async def _bc_edit(chat_id, msg_id, text, kb=None):
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=msg_id, reply_markup=kb)
    except Exception:
        pass


def start_campaign(bid: int, chat_id=None, msg_id=None):
    """Yuborishni fonda boshlaydi. «Band» belgisi darhol qo'yiladi — ikki yuborish bir vaqtda ishlamaydi."""
    c = db.one("SELECT status FROM broadcasts WHERE id=?", (bid,))
    if bid in _running or not c or c["status"] in ("done", "canceled"):
        return None
    _running[bid] = {"stop": False}
    return asyncio.create_task(_engine(bid, chat_id, msg_id))


async def run_campaign(bid: int, chat_id=None, msg_id=None):
    c = db.one("SELECT status FROM broadcasts WHERE id=?", (bid,))
    if bid in _running or not c or c["status"] in ("done", "canceled"):
        return None
    _running[bid] = {"stop": False}
    return await _engine(bid, chat_id, msg_id)


async def _engine(bid: int, chat_id=None, msg_id=None):
    """Yuborish dvigateli: har bir foydalanuvchiga ko'pi bilan bir marta (broadcast_log), xavfsiz tezlikda."""
    ctrl = _running[bid]
    try:
        c = db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))
        audience = bc_audience(c)
        done = {r["user_id"] for r in db.q("SELECT user_id FROM broadcast_log WHERE broadcast_id=?", (bid,))}
        db.ex("UPDATE broadcasts SET status='running', total=?, started_at=COALESCE(started_at, CURRENT_TIMESTAMP) WHERE id=?", (len(audience), bid))
        last = 0.0
        for uid in audience:
            if ctrl["stop"]:
                break
            if uid in done:
                continue
            status, err = await _deliver(c, uid)
            db.ex("INSERT OR IGNORE INTO broadcast_log(broadcast_id,user_id,status,error) VALUES(?,?,?,?)", (bid, uid, status, err))
            if chat_id and msg_id and time.time() - last >= PROGRESS_EVERY:
                last = time.time()
                await _bc_edit(chat_id, msg_id, bc_text(db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))), bc_progress_kb(bid))
            await asyncio.sleep(SEND_DELAY)
        db.ex("UPDATE broadcasts SET status=?, finished_at=CURRENT_TIMESTAMP WHERE id=?", ("canceled" if ctrl["stop"] else "done", bid))
    except Exception as e:
        log.exception("broadcast %s: %s", bid, e)
        db.ex("UPDATE broadcasts SET status='paused' WHERE id=?", (bid,))
    finally:
        _running.pop(bid, None)
    s, bl, f = bc_counts(bid)
    db.ex("UPDATE broadcasts SET sent=?, blocked=?, failed=? WHERE id=?", (s, bl, f, bid))
    c = db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))
    kb = ikb([[B("📊 Tafsilot", f"bc:v:{bid}")], [B("⬅️ Panel", "adm:menu")]])
    if chat_id and msg_id:
        await _bc_edit(chat_id, msg_id, bc_text(c), kb)
        try:
            await bot.send_message(chat_id, bc_text(c), reply_markup=kb)
        except Exception:
            pass
    else:
        await core.notify_admins(re.sub(r"<[^>]+>", "", bc_text(c)))
    return c


async def broadcast(text: str):
    """Veb admin paneldan: matnni hammaga yuboradi (xavfsiz tezlikda, takrorlanmasdan)."""
    h = hashlib.sha1(("text" + text).encode()).hexdigest()
    bid = db.ex("INSERT INTO broadcasts(admin_id,kind,text,target,status,hash) VALUES(0,'text',?,'all','running',?)", (text, h)).lastrowid
    await run_campaign(bid)


async def bc_menu(target):
    n = db.one("SELECT COUNT(*) n FROM users WHERE banned=0")["n"]
    kb = ikb([[B("👥 Barcha foydalanuvchilarga", "bc:all", "success")], [B("👤 Bitta foydalanuvchiga (ID)", "bc:one")],
              [B("📊 Oxirgi yuborishlar", "bc:hist")], [B("⬅️ Panel", "adm:menu")]])
    await show(target, f"📨 <b>Foydalanuvchilarga xabar yuborish</b>\n\nBazada <b>{n}</b> ta faol foydalanuvchi bor.\nKimga yuboramiz?", kb)


BC_BACK = ikb([[B("⬅️ Xabar yuborish", "adm:bc")]])
BC_PROMPT = ("✍️ Xabarni yuboring: <b>matn</b>, <b>rasm</b>, <b>video</b> yoki <b>fayl</b> (izoh bilan).\n\n"
             "Formatlash: Telegram'ning qalin/kursiv/havola formatlashidan yoki HTML teglardan "
             "(<code>&lt;b&gt;</code>, <code>&lt;i&gt;</code>, <code>&lt;a href=\"...\"&gt;</code>, <code>&lt;code&gt;</code>) foydalaning.\n"
             "Matn 4000, rasm/video/fayl izohi 1024 belgigacha.")


@r.callback_query(F.data.startswith("bc:"))
async def bc_cb(cb: CallbackQuery, state: FSMContext):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    await cb.answer()
    p = cb.data.split(":")
    act = p[1]
    if act == "all":
        await state.clear()
        await state.set_state(BcS.content)
        await state.update_data(target="all", target_uid=None)
        return await cb.message.answer(BC_PROMPT, reply_markup=BC_BACK)
    if act == "one":
        await state.clear()
        await state.set_state(BcS.uid)
        return await cb.message.answer("👤 Foydalanuvchining Telegram <b>ID</b> raqamini yuboring:", reply_markup=BC_BACK)
    if act == "x":
        db.ex("UPDATE broadcasts SET status='canceled' WHERE id=? AND status='draft'", (int(p[2]),))
        await state.clear()
        return await show(cb, "❌ Bekor qilindi. Hech narsa yuborilmadi.", BC_BACK)
    if act == "redo":
        d = db.one("SELECT * FROM broadcasts WHERE id=?", (int(p[2]),))
        if d and d["status"] == "draft":
            db.ex("UPDATE broadcasts SET status='canceled' WHERE id=?", (d["id"],))
            await state.clear()
            await state.set_state(BcS.content)
            await state.update_data(target=d["target"], target_uid=d["target_uid"])
            return await cb.message.answer(BC_PROMPT, reply_markup=BC_BACK)
        return
    if act == "go":
        bid = int(p[2])
        if _running:
            return await cb.message.answer("⏳ Hozir boshqa yuborish davom etmoqda. Tugashini kuting yoki uni to'xtating.")
        if db.ex("UPDATE broadcasts SET status='running' WHERE id=? AND status='draft'", (bid,)).rowcount == 0:
            return await cb.message.answer("ℹ️ Bu xabar allaqachon yuborilgan yoki bekor qilingan.")
        await state.clear()
        await show(cb, "🚀 Yuborish boshlandi…", None)
        pm = await cb.message.answer("⏳ Tayyorlanmoqda…", reply_markup=bc_progress_kb(bid))
        start_campaign(bid, cb.message.chat.id, pm.message_id)
        return
    if act == "stop":
        ctrl = _running.get(int(p[2]))
        if ctrl:
            ctrl["stop"] = True
            return await cb.message.answer("⛔ To'xtatilmoqda… (joriy xabar yuborilgach to'xtaydi)")
        return await cb.message.answer("Bu yuborish allaqachon tugagan.")
    if act == "resume":
        bid = int(p[2])
        c = db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))
        if not c or c["status"] != "paused" or _running:
            return await cb.message.answer("Davom ettirib bo'lmaydi.")
        pm = await cb.message.answer("⏳ Davom ettirilmoqda… (oldin yetkazilganlarga qayta yuborilmaydi)", reply_markup=bc_progress_kb(bid))
        start_campaign(bid, cb.message.chat.id, pm.message_id)
        return
    if act == "hist":
        rows = db.q("SELECT * FROM broadcasts WHERE status!='draft' ORDER BY id DESC LIMIT 8")
        if not rows:
            return await show(cb, "📊 Hali xabar yuborilmagan.", BC_BACK)
        icon = {"done": "✅", "running": "📨", "paused": "⏸", "canceled": "⛔"}
        kb = [[B(f"{icon.get(x['status'], '•')} #{x['id']} · {x['sent']}/{x['total']} · {(x['created_at'] or '')[5:16]}", f"bc:v:{x['id']}")] for x in rows]
        kb.append([B("⬅️ Orqaga", "adm:bc")])
        return await show(cb, "📊 <b>Oxirgi yuborishlar</b>", ikb(kb))
    if act == "v":
        bid = int(p[2])
        c = db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))
        if not c:
            return
        s, bl, f = bc_counts(bid)
        errs = db.q("SELECT error, COUNT(*) n FROM broadcast_log WHERE broadcast_id=? AND status!='sent' GROUP BY error ORDER BY n DESC LIMIT 5", (bid,))
        text = bc_text(c) + f"\n\n🗂 Turi: {c['kind']} · {'hammaga' if c['target'] == 'all' else 'ID ' + str(c['target_uid'])}"
        if errs:
            text += "\n\n<b>Xatolar:</b>\n" + "\n".join(f"• {esc((e['error'] or '')[:60])} — {e['n']} ta" for e in errs)
        kb = []
        if c["status"] == "paused":
            kb.append([B("▶️ Davom ettirish", f"bc:resume:{bid}", "success")])
        if c["status"] == "running":
            kb.append([B("⛔ To'xtatish", f"bc:stop:{bid}", "danger")])
        kb.append([B("⬅️ Ro'yxat", "bc:hist")])
        return await show(cb, text, ikb(kb))


@r.message(BcS.uid, F.text)
async def bc_uid(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    uid = parse_int(m.text)
    if not uid or not db.one("SELECT 1 x FROM users WHERE id=?", (uid,)):
        return await m.answer("❌ Bunday ID bazada topilmadi. To'g'ri ID yuboring:", reply_markup=BC_BACK)
    await state.set_state(BcS.content)
    await state.update_data(target="user", target_uid=uid)
    await m.answer(f"👤 <b>{esc(_uname(uid))}</b>\n\n" + BC_PROMPT, reply_markup=BC_BACK)


@r.message(BcS.content)
async def bc_content(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    d = await state.get_data()
    kind, fid = "text", None
    if getattr(m, "photo", None):
        kind, fid = "photo", m.photo[-1].file_id
    elif getattr(m, "video", None):
        kind, fid = "video", m.video.file_id
    elif getattr(m, "document", None):
        kind, fid = "document", m.document.file_id
    elif not m.text:
        return await m.answer("❌ Faqat matn, rasm, video yoki fayl yuboring.", reply_markup=BC_BACK)
    raw = (m.text if kind == "text" else m.caption) or ""
    ents = (m.entities if kind == "text" else getattr(m, "caption_entities", None)) or []
    text = raw if (not ents and BC_HTML_RE.search(raw)) else (m.html_text or "")
    limit = 4000 if kind == "text" else 1024
    if kind == "text" and not text.strip():
        return await m.answer("❌ Matn bo'sh.", reply_markup=BC_BACK)
    if len(text) > limit:
        return await m.answer(f"❌ Matn juda uzun: {len(text)} / {limit} belgi. Qisqartirib qayta yuboring.", reply_markup=BC_BACK)
    err = design.validate_html(text) if text.strip() else None
    if err:
        return await m.answer(f"❌ HTML xatosi: {err}", reply_markup=BC_BACK)
    h = hashlib.sha1((kind + text + (fid or "")).encode()).hexdigest()
    bid = db.ex("INSERT INTO broadcasts(admin_id,kind,text,file_id,target,target_uid,status,hash) VALUES(?,?,?,?,?,?,'draft',?)",
                (m.from_user.id, kind, text, fid, d.get("target", "all"), d.get("target_uid"), h)).lastrowid
    c = db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))
    try:
        await bc_send(c, m.from_user.id)         # ko'rib chiqish: xabar aynan foydalanuvchida qanday bo'lsa, shunday
    except Exception as e:
        db.ex("UPDATE broadcasts SET status='canceled' WHERE id=?", (bid,))
        return await m.answer(f"❌ Xabarni yuborib bo'lmadi: {esc(str(e)[:150])}\nMatn/HTML'ni tekshirib qayta yuboring.", reply_markup=BC_BACK)
    n = len(bc_audience(c))
    dup = db.one("SELECT id FROM broadcasts WHERE hash=? AND target='all' AND status IN ('done','running','paused') AND created_at > datetime('now','-1 day') AND id!=?", (h, bid))
    warn = f"\n\n⚠️ <b>Bu xabar oxirgi 24 soatda allaqachon yuborilgan (#{dup['id']}).</b> Takror yubormaslik tavsiya etiladi." if (dup and c["target"] == "all") else ""
    secs = int(n * SEND_DELAY) + 1
    who = f"ID <code>{c['target_uid']}</code>" if c["target"] == "user" else "barcha foydalanuvchilar"
    await state.set_state(None)
    await m.answer(f"👆 Yuqorida xabar ko'rinishi.\n\n📨 Qabul qiluvchilar: <b>{n}</b> ta ({who})\n⏱ Taxminiy vaqt: ~{secs} soniya{warn}",
                   reply_markup=ikb([[B("🚀 Baribir yuborish" if warn else "🚀 Yuborishni boshlash", f"bc:go:{bid}", "success")],
                                     [B("✏️ Qayta yozish", f"bc:redo:{bid}")], [B("❌ Bekor qilish", f"bc:x:{bid}", "danger")]]))


# ---------------- DIZAYN BOSHQARUVI (admin) ----------------
class DesignS(StatesGroup):
    search = State()
    text = State()
    label = State()
    premium = State()
    icon = State()


DS_PER = 8
_push_running = {"on": False}


def ds_back():
    return ikb([[B("⬅️ Dizayn", "ds:m")]])


def custom_emoji_ids(m) -> list:
    ents = (getattr(m, "entities", None) or getattr(m, "caption_entities", None) or [])
    return [e.custom_emoji_id for e in ents if getattr(e, "type", "") == "custom_emoji" and getattr(e, "custom_emoji_id", None)]


async def design_menu(target):
    on = design.premium_on()
    text = ("🎨 <b>Dizayn boshqaruvi</b>\n\nBu yerda foydalanuvchi ko'radigan barcha matnlarni, tugma nomlarini, ranglarini va custom emojilarni o'zgartirasiz.\n\n"
            "💡 <i>Kerakli matnni topolmasangiz — «Qidirish» tugmasidan foydalaning.</i>\n\n"
            "✨ <b>Premium emoji:</b> " + ("✅ yoqilgan" if on else "❌ o'chirilgan"))
    kb = ikb([
        [B("🔎 Matnni qidirish", "ds:q")], [B("💬 Bo'limlar bo'yicha matnlar", "ds:s")], [B("🎛 Menyu tugmalari", "ds:b")],
        [B("🔘 Inline tugmalar", "ds:i:0")], [B("🎨 Tugma ranglari", "ds:c")],
        [B("✨ Premium emoji — " + ("❌ o'chirish" if on else "✅ yoqish"), "ds:pe")],
        [B("♻️ Standart holatga qaytarish", "ds:ra")], [B("⬅️ Panel", "adm:menu")],
    ])
    await show(target, text, kb)


def ds_sec_name(sec: str) -> str:
    return dict(design.SECTIONS).get(sec, sec)


async def design_editor(target, key: str, note: str = ""):
    _k, sec, title, default, vars_ = design.MSG[key]
    cur = design.current(key)
    vlist = " ".join("{" + v + "}" for v in (*design.GVARS, *vars_))
    text = (f"{note}💬 <b>{esc(title)}</b>\n<code>{key}</code> · {esc(ds_sec_name(sec))}\n"
            f"{'✏️ <i>o`zgartirilgan</i>' if design.is_changed(key) else '▫️ <i>standart</i>'}\n\n"
            f"<b>Hozirgi matn:</b>\n<pre>{esc(cur[:1500])}</pre>\n🧩 <b>O'zgaruvchilar:</b> <code>{vlist}</code>")
    rows = [[B("✏️ Tahrirlash", f"ds:ed:{key}", "success"), B("👁 Ko'rish", f"ds:pv:{key}")]]
    extra = []
    if design.has_history("text", key):
        extra.append(B("↩️ Oldingi holat", f"ds:un:{key}"))
    if design.is_changed(key):
        extra.append(B("♻️ Standartga", f"ds:rs:{key}"))
    if extra:
        rows.append(extra)
    rows.append([B("⬅️ Orqaga", f"ds:s:{sec}:0")])
    await show(target, text, ikb(rows))


def ds_menu_list():
    keys = design.menu_keys()
    text = ("🎛 <b>Menyu tugmalari</b>\n\nTugmani tanlang — nomini/emojisini, tartibini va rangini o'zgartirasiz.\n"
            "Tugmalar 2 tadan qatorga joylanadi (NFT ijara alohida qatorda).\n\n")
    text += "\n".join(f"{i + 1}. {design.menu_label(k)}" for i, k in enumerate(keys))
    rows = [[B(f"{design.STYLE_DOT[design.menu_style(k)]} {design.menu_label(k)}", f"ds:bc:{k}")] for k in keys]
    rows.append([B("📣 Menyuni hammaga yangilash", "ds:bx")])
    rows.append([B("⬅️ Dizayn", "ds:m")])
    return text, ikb(rows)


async def ds_menu_card(target, key: str, note: str = ""):
    keys = design.menu_keys()
    pos = f"{keys.index(key) + 1}/{len(keys)}"
    st = design.menu_style(key) or "none"
    text = (f"{note}🎛 <b>{esc(design.menu_label(key))}</b>\n\nTartib: {pos}\nRang: {dict(design.STYLES)[st]}\n"
            f"Premium ikonka: {'<code>' + esc(design.menu_icon(key)) + '</code>' if design.menu_icon(key) else '—'}\n"
            f"Standart nomi: {esc(design.MENU_ALL[key][1])}")
    rows = [[B("✏️ Nomi / emoji", f"ds:bl:{key}", "success")], [B("⬆️ Yuqoriga", f"ds:bu:{key}"), B("⬇️ Pastga", f"ds:bd:{key}")],
            [B("🎨 Rang", f"ds:bs:{key}"), B("✨ Premium ikonka", f"ds:bi:{key}")]]
    extra = []
    if design.has_history("menu", key):
        extra.append(B("↩️ Oldingi holat", f"ds:bun:{key}"))
    extra.append(B("♻️ Standart", f"ds:br:{key}"))
    rows.append(extra)
    rows.append([B("⬅️ Menyu tugmalari", "ds:b")])
    await show(target, text, ikb(rows))


async def ds_show_keyboard(chat_id: int):
    """Admin yangi menyuni darhol ko'rishi uchun klaviaturani qayta yuboradi."""
    try:
        await bot.send_message(chat_id, "👇 Yangi menyu ko'rinishi", reply_markup=main_kb(is_admin(chat_id)))
    except Exception as e:
        log.info("ds keyboard: %s", e)


def ds_inline_list(page: int, colors: bool = False):
    labels = design.INLINE_LABELS
    pages = (len(labels) + DS_PER - 1) // DS_PER
    page = max(0, min(page, pages - 1))
    rows = []
    for i in range(page * DS_PER, min(len(labels), (page + 1) * DS_PER)):
        src = labels[i]
        lab, _st0, _ic = design.inline_for(src)
        st = design.inline_current_style(src)
        if colors:
            rows.append([B(f"{design.STYLE_DOT[st or 'none']} {lab}", f"ds:ciy:{i}:{page}")])
        else:
            rows.append([B(f"{lab}" + (" ✏️" if lab != src else ""), f"ds:ic:{i}")])
    nav = [B("◀️", f"ds:{'ci' if colors else 'i'}:{page - 1}") if page > 0 else B("·", "x"), B(f"{page + 1}/{pages}", "x"),
           B("▶️", f"ds:{'ci' if colors else 'i'}:{page + 1}") if page < pages - 1 else B("·", "x")]
    rows.append(nav)
    rows.append([B("⬅️ " + ("Ranglar" if colors else "Dizayn"), "ds:c" if colors else "ds:m")])
    head = ("🎨 <b>Inline tugma ranglari</b>\nBosib rangni almashtiring: 🟢 → 🔴 → 🔵 → ⚪" if colors else
            "🔘 <b>Inline tugmalar</b>\nXabarlar ostidagi tugmalar. Tanlab matnini o'zgartiring.")
    return head, ikb(rows), page


async def ds_inline_card(target, idx: int, note: str = ""):
    src = design.INLINE_LABELS[idx]
    lab, _st0, ic = design.inline_for(src)
    st = design.inline_current_style(src)
    text = (f"{note}🔘 <b>Inline tugma</b>\n\nStandart: {esc(src)}\nHozirgi: <b>{esc(lab)}</b>\nRang: {dict(design.STYLES)[st or 'none']}\n"
            f"Premium ikonka: {'<code>' + esc(ic) + '</code>' if ic else '—'}\n\nO'zgartirish bu tugma ishlatilgan barcha joylarga ta'sir qiladi.")
    rows = [[B("✏️ Matni", f"ds:il:{idx}", "success"), B("🎨 Rang", f"ds:icy:{idx}")], [B("✨ Premium ikonka", f"ds:ii:{idx}")]]
    extra = []
    if design.has_history("inline", src):
        extra.append(B("↩️ Oldingi holat", f"ds:iun:{idx}"))
    extra.append(B("♻️ Standart", f"ds:ir:{idx}"))
    rows.append(extra)
    rows.append([B("⬅️ Inline tugmalar", f"ds:i:{idx // DS_PER}")])
    await show(target, text, ikb(rows))


async def ds_push_menu():
    """Hamma foydalanuvchiga yangi menyuni yuboradi (xavfsiz tezlikda, bir marta)."""
    ok = fail = 0
    for u in db.q("SELECT id FROM users WHERE banned=0 ORDER BY id"):
        try:
            await bot.send_message(u["id"], "🔄 Menyu yangilandi.", reply_markup=main_kb(is_admin(u["id"])))
            ok += 1
        except Exception:
            fail += 1
        await asyncio.sleep(SEND_DELAY)
    _push_running["on"] = False
    await core.notify_admins(f"📣 Menyu yangilandi: {ok} ta yetdi, {fail} ta yetmadi.")


@r.callback_query(F.data.startswith("ds:"))
async def design_cb(cb: CallbackQuery, state: FSMContext):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    await cb.answer()
    p = cb.data.split(":")
    act = p[1]
    uid = cb.from_user.id
    if act == "m":
        await state.clear()
        return await design_menu(cb)
    # ---- qidirish ----
    if act == "q":
        await state.clear()
        await state.set_state(DesignS.search)
        return await cb.message.answer("🔎 Qidirish uchun so'z yuboring: xabar nomi yoki matnidan bir bo'lak (masalan: «to'lov», «raqam», «salom»).", reply_markup=ds_back())
    # ---- bo'limlar ----
    if act == "s" and len(p) == 2:
        rows = [[B(f"{name} ({sum(1 for m in design.MESSAGES if m[1] == sec)})", f"ds:s:{sec}:0")] for sec, name in design.SECTIONS]
        rows.append([B("⬅️ Dizayn", "ds:m")])
        return await show(cb, "💬 <b>Bo'limlar bo'yicha matnlar</b>\nBo'limni tanlang:", ikb(rows))
    if act == "s":
        sec, page = p[2], int(p[3])
        items = [m for m in design.MESSAGES if m[1] == sec]
        pages = max(1, (len(items) + DS_PER - 1) // DS_PER)
        page = max(0, min(page, pages - 1))
        rows = [[B(("✏️ " if design.is_changed(m[0]) else "") + m[2], f"ds:e:{m[0]}")] for m in items[page * DS_PER:(page + 1) * DS_PER]]
        if pages > 1:
            rows.append([B("◀️", f"ds:s:{sec}:{page - 1}") if page > 0 else B("·", "x"), B(f"{page + 1}/{pages}", "x"),
                         B("▶️", f"ds:s:{sec}:{page + 1}") if page < pages - 1 else B("·", "x")])
        rows.append([B("⬅️ Bo'limlar", "ds:s")])
        return await show(cb, f"{ds_sec_name(sec)}\nXabarni tanlang (✏️ — o'zgartirilgan):", ikb(rows))
    # ---- xabar tahrirlash ----
    if act == "e":
        await state.clear()
        return await design_editor(cb, p[2])
    if act == "ed":
        key = p[2]
        await state.clear()
        await state.set_state(DesignS.text)
        await state.update_data(key=key)
        _k, sec, title, default, vars_ = design.MSG[key]
        vlist = " ".join("{" + v + "}" for v in (*design.GVARS, *vars_))
        return await cb.message.answer(
            f"✏️ <b>{esc(title)}</b>\n\nYangi matnni yuboring. Formatlash uchun Telegram'ning qalin/kursiv/havola tugmalaridan yoki HTML teglardan foydalaning; "
            f"premium emoji ham qo'yishingiz mumkin.\n\n🧩 O'zgaruvchilar: <code>{vlist}</code>\n\n<b>Standart matn:</b>\n<pre>{esc(default)}</pre>",
            reply_markup=ikb([[B("❌ Bekor qilish", f"ds:e:{key}", "danger")]]))
    if act == "pv":
        key = p[2]
        return await cb.message.answer("👁 <b>Ko'rinishi</b> (namunaviy ma'lumotlar bilan):\n\n" + design.render_template(key, design.current(key), uid))
    if act == "sv":
        d = await state.get_data()
        if "draft" not in d:
            return await show(cb, "Qoralama topilmadi (eskirgan).", ds_back())
        design.save_text(d["key"], d["draft"])
        await state.clear()
        return await design_editor(cb, d["key"], "✅ <b>Saqlandi!</b> Bot darhol yangi matnni ishlatadi.\n\n")
    if act == "cn":
        d = await state.get_data()
        await state.clear()
        return await design_editor(cb, d["key"], "❌ Bekor qilindi, o'zgarish saqlanmadi.\n\n") if "key" in d else await design_menu(cb)
    if act == "un":
        ok = design.undo("text", p[2])
        return await design_editor(cb, p[2], "↩️ Oldingi holat qaytarildi.\n\n" if ok else "")
    if act == "rs":
        design.reset_text(p[2])
        return await design_editor(cb, p[2], "♻️ Standart matn qaytarildi.\n\n")
    # ---- menyu tugmalari ----
    if act == "b" and len(p) == 2:
        await state.clear()
        text, kb = ds_menu_list()
        return await show(cb, text, kb)
    if act == "bc":
        await state.clear()
        return await ds_menu_card(cb, p[2])
    if act == "bl":
        await state.clear()
        await state.set_state(DesignS.label)
        await state.update_data(kind="m", key=p[2])
        return await cb.message.answer(f"✏️ <b>{esc(design.menu_label(p[2]))}</b> uchun yangi nom yuboring (emoji bilan, 40 belgigacha).\nMasalan: <code>🚀 Buyurtma berish</code>", reply_markup=ikb([[B("❌ Bekor qilish", f"ds:bc:{p[2]}", "danger")]]))
    if act in ("bu", "bd"):
        design.move_menu(p[2], -1 if act == "bu" else 1)
        await ds_show_keyboard(uid)
        return await ds_menu_card(cb, p[2], "✅ Tartib o'zgardi.\n\n")
    if act == "bs":
        design.set_menu_style(p[2], design.next_style(design.menu_style(p[2])))
        await ds_show_keyboard(uid)
        return await ds_menu_card(cb, p[2], "🎨 Rang almashtirildi.\n\n")
    if act == "br":
        design.reset_menu_button(p[2])
        await ds_show_keyboard(uid)
        return await ds_menu_card(cb, p[2], "♻️ Standart holat qaytarildi.\n\n")
    if act == "bun":
        ok = design.undo("menu", p[2])
        await ds_show_keyboard(uid)
        return await ds_menu_card(cb, p[2], "↩️ Oldingi holat qaytarildi.\n\n" if ok else "")
    if act == "bi":
        await state.clear()
        await state.set_state(DesignS.icon)
        await state.update_data(kind="m", key=p[2])
        return await cb.message.answer("✨ Tugma uchun <b>premium emoji</b> yuboring (faqat bitta emoji). O'chirish uchun «-» yuboring.", reply_markup=ikb([[B("❌ Bekor qilish", f"ds:bc:{p[2]}", "danger")]]))
    if act == "bx":
        return await show(cb, "📣 Yangi menyu <b>barcha foydalanuvchilarga</b> yuboriladi (har biriga bitta qisqa xabar).\nDavom etamizmi?",
                          ikb([[B("✅ Ha, yuborish", "ds:bxy", "success"), B("❌ Yo'q", "ds:b", "danger")]]))
    if act == "bxy":
        if _push_running["on"]:
            return await cb.message.answer("⏳ Menyu allaqachon yuborilmoqda.")
        _push_running["on"] = True
        asyncio.create_task(ds_push_menu())
        return await show(cb, "📣 Menyu yuborilmoqda. Tugagach natijani yozaman.", ds_back())
    # ---- inline tugmalar ----
    if act == "i":
        head, kb, _pg = ds_inline_list(int(p[2]))
        return await show(cb, head, kb)
    if act == "ic":
        await state.clear()
        return await ds_inline_card(cb, int(p[2]))
    if act == "il":
        await state.clear()
        await state.set_state(DesignS.label)
        await state.update_data(kind="i", key=int(p[2]))
        return await cb.message.answer(f"✏️ <b>{esc(design.INLINE_LABELS[int(p[2])])}</b> tugmasi uchun yangi matn yuboring (emoji bilan, 40 belgigacha).", reply_markup=ikb([[B("❌ Bekor qilish", f"ds:ic:{p[2]}", "danger")]]))
    if act == "icy":
        i = int(p[2]); src = design.INLINE_LABELS[i]
        design.set_inline_style(src, design.next_style(design.inline_current_style(src)))
        return await ds_inline_card(cb, i, "🎨 Rang almashtirildi.\n\n")
    if act == "ir":
        design.reset_inline(design.INLINE_LABELS[int(p[2])])
        return await ds_inline_card(cb, int(p[2]), "♻️ Standart holat qaytarildi.\n\n")
    if act == "iun":
        ok = design.undo("inline", design.INLINE_LABELS[int(p[2])])
        return await ds_inline_card(cb, int(p[2]), "↩️ Oldingi holat qaytarildi.\n\n" if ok else "")
    if act == "ii":
        await state.clear()
        await state.set_state(DesignS.icon)
        await state.update_data(kind="i", key=int(p[2]))
        return await cb.message.answer("✨ Tugma uchun <b>premium emoji</b> yuboring (bitta). O'chirish uchun «-» yuboring.", reply_markup=ikb([[B("❌ Bekor qilish", f"ds:ic:{p[2]}", "danger")]]))
    # ---- ranglar ----
    if act == "c":
        return await show(cb, "🎨 <b>Tugma ranglari</b>\n\n🟢 yashil · 🔴 qizil · 🔵 ko'k · ⚪ standart\nRanglar qo'llab-quvvatlanadigan Telegram ilovalarida ko'rinadi (eski ilovalarda oddiy ko'rinadi).",
                          ikb([[B("🎛 Menyu tugmalari", "ds:cm")], [B("🔘 Inline tugmalar", "ds:ci:0")], [B("⬅️ Dizayn", "ds:m")]]))
    if act == "cm":
        rows = [[B(f"{design.STYLE_DOT[design.menu_style(k)]} {design.menu_label(k)}", f"ds:cmy:{k}")] for k in design.menu_keys()]
        rows.append([B("⬅️ Ranglar", "ds:c")])
        return await show(cb, "🎨 <b>Menyu tugma ranglari</b>\nBosib rangni almashtiring: 🟢 → 🔴 → 🔵 → ⚪", ikb(rows))
    if act == "cmy":
        design.set_menu_style(p[2], design.next_style(design.menu_style(p[2])))
        await ds_show_keyboard(uid)
        cb2 = cb
        rows = [[B(f"{design.STYLE_DOT[design.menu_style(k)]} {design.menu_label(k)}", f"ds:cmy:{k}")] for k in design.menu_keys()]
        rows.append([B("⬅️ Ranglar", "ds:c")])
        return await show(cb2, "🎨 <b>Menyu tugma ranglari</b>\nBosib rangni almashtiring: 🟢 → 🔴 → 🔵 → ⚪", ikb(rows))
    if act == "ci":
        head, kb, _pg = ds_inline_list(int(p[2]), colors=True)
        return await show(cb, head, kb)
    if act == "ciy":
        i, page = int(p[2]), int(p[3])
        src = design.INLINE_LABELS[i]
        design.set_inline_style(src, design.next_style(design.inline_current_style(src)))
        head, kb, _pg = ds_inline_list(page, colors=True)
        return await show(cb, head, kb)
    # ---- premium emoji ----
    if act == "pe":
        if design.premium_on():
            db.set_setting("premium_emoji", "0")
            return await design_menu(cb)
        await state.clear()
        await state.set_state(DesignS.premium)
        return await cb.message.answer(
            "✨ <b>Premium emoji</b>\n\nTekshirish uchun bitta <b>premium emoji</b> yuboring. Bot uni sinab ko'radi; ishlasa, yoqiladi.\n\n"
            "ℹ️ Telegram qoidasi: premium emoji botda faqat <b>bot egasida Telegram Premium</b> bo'lsa (yoki botga Fragment'dan qo'shimcha username olingan bo'lsa) ishlaydi.",
            reply_markup=ds_back())
    # ---- hammasini tiklash ----
    if act == "ra":
        st = design.stats()
        return await show(cb, f"♻️ <b>Standart holatga qaytarish</b>\n\nBarcha dizayn sozlamalari o'chadi:\n• o'zgartirilgan matnlar: {st['texts']}\n• menyu tugmalari: {st['buttons']}\n• inline tugmalar: {st['inline']}\n• tugma tartibi va premium emoji\n\nDavom etamizmi?",
                          ikb([[B("✅ Ha, qaytarish", "ds:ray", "danger"), B("❌ Yo'q", "ds:m")]]))
    if act == "ray":
        design.reset_all()
        await ds_show_keyboard(uid)
        return await show(cb, "♻️ Hamma dizayn sozlamalari standart holatga qaytdi.", ds_back())


@r.message(DesignS.search, F.text)
async def ds_search(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    keys = design.search_messages(m.text or "")
    if not keys:
        return await m.answer("Hech narsa topilmadi. Boshqa so'z bilan urinib ko'ring:", reply_markup=ds_back())
    await state.clear()
    rows = [[B(("✏️ " if design.is_changed(k) else "") + design.MSG[k][2], f"ds:e:{k}")] for k in keys]
    rows.append([B("⬅️ Dizayn", "ds:m")])
    await m.answer(f"🔎 Topildi: <b>{len(keys)}</b> ta", reply_markup=ikb(rows))


@r.message(DesignS.text, F.text)
async def ds_text(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    d = await state.get_data()
    key = d.get("key")
    if not key:
        return
    raw = m.text or ""
    draft = raw if (not (m.entities or []) and BC_HTML_RE.search(raw)) else (m.html_text or "")
    err = design.validate_html(draft)
    if err:
        return await m.answer(f"❌ {err}\n\nQayta yuboring:", reply_markup=ikb([[B("❌ Bekor qilish", f"ds:e:{key}", "danger")]]))
    uid = m.from_user.id
    try:
        await m.answer("👁 <b>Ko'rinishi</b> (namunaviy ma'lumotlar bilan):\n\n" + design.render_template(key, draft, uid))
    except Exception as e:
        return await m.answer(f"❌ Telegram bu matnni qabul qilmadi: {esc(str(e)[:150])}\nHTML'ni tekshirib qayta yuboring:", reply_markup=ikb([[B("❌ Bekor qilish", f"ds:e:{key}", "danger")]]))
    unknown = sorted(set(re.findall(r"\{(\w+)\}", draft)) - set(design.GVARS) - set(design.MSG[key][4]))
    warn = ("\n\n⚠️ Noma'lum o'zgaruvchilar (o'zgarishsiz qoladi): " + ", ".join("{" + u + "}" for u in unknown)) if unknown else ""
    await state.update_data(draft=draft)
    await state.set_state(None)
    await m.answer("Shu matnni saqlaymizmi?" + warn, reply_markup=ikb([[B("💾 Saqlash", "ds:sv", "success"), B("❌ Bekor qilish", "ds:cn", "danger")]]))


@r.message(DesignS.label, F.text)
async def ds_label(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    d = await state.get_data()
    label = (m.text or "").strip()
    if not label or len(label) > 40 or "\n" in label:
        return await m.answer("❌ Nom 1–40 belgi, bir qatorda bo'lsin. Qayta yuboring:")
    if d["kind"] == "m":
        if design.label_taken(label, d["key"]):
            return await m.answer("❌ Bu nom boshqa menyu tugmasida ishlatilgan. Boshqa nom yuboring:")
        design.set_menu_label(d["key"], label)
        await state.clear()
        await ds_show_keyboard(m.from_user.id)
        return await ds_menu_card(m, d["key"], "✅ Nom o'zgartirildi.\n\n")
    src = design.INLINE_LABELS[d["key"]]
    design.set_inline_label(src, label)
    await state.clear()
    await ds_inline_card(m, d["key"], "✅ Tugma matni o'zgartirildi.\n\n")


@r.message(DesignS.icon)
async def ds_icon(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    d = await state.get_data()
    ids = custom_emoji_ids(m)
    val = None
    if (m.text or "").strip() == "-":
        val = ""
    elif ids:
        val = ids[0]
    else:
        return await m.answer("❌ Premium emoji topilmadi. Xabarga premium emoji qo'shib yuboring (yoki o'chirish uchun «-»).")
    if d["kind"] == "m":
        design.set_menu_icon(d["key"], val or None)
        await state.clear()
        await ds_show_keyboard(m.from_user.id)
        return await ds_menu_card(m, d["key"], "✅ Ikonka saqlandi" + ("" if design.premium_on() else " (Premium emoji yoqilmagan — avval «✨ Premium emoji» ni yoqing)") + ".\n\n")
    design.set_inline_icon(design.INLINE_LABELS[d["key"]], val or None)
    await state.clear()
    await ds_inline_card(m, d["key"], "✅ Ikonka saqlandi" + ("" if design.premium_on() else " (Premium emoji yoqilmagan)") + ".\n\n")


@r.message(DesignS.premium)
async def ds_premium(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    ids = custom_emoji_ids(m)
    if not ids:
        return await m.answer("❌ Premium emoji topilmadi. Premium emoji bor xabar yuboring (oddiy emoji emas).", reply_markup=ds_back())
    try:
        await bot.send_message(m.chat.id, f'<tg-emoji emoji-id="{ids[0]}">⭐</tg-emoji> Premium emoji ishlayapti!')
    except Exception as e:
        return await m.answer("❌ Telegram premium emojini qabul qilmadi: " + esc(str(e)[:150]) +
                              "\n\nBu odatda bot egasida Telegram Premium yo'qligini bildiradi. Premium emoji o'chiq qoldi.", reply_markup=ds_back())
    db.set_setting("premium_emoji", "1")
    await state.clear()
    await m.answer("✅ Premium emoji yoqildi! Endi matnlarda <code>&lt;tg-emoji emoji-id=\"...\"&gt;🙂&lt;/tg-emoji&gt;</code> yoki to'g'ridan-to'g'ri premium emoji qo'yib tahrirlay olasiz.", reply_markup=ikb([[B("⬅️ Dizayn", "ds:m")]]))


r.message.outer_middleware(SubGate())
r.callback_query.outer_middleware(SubGate())
dp.include_router(r)


async def setup_webhook_or_menu(mode: str):
    me = await bot.get_me()
    log.info("Bot: @%s (%s rejimi)", me.username, mode)
    if mode == "webhook":
        await bot.set_webhook(
            f"{config.PUBLIC_URL}/tg/{security.webhook_secret()}",
            secret_token=security.webhook_secret(),
            allowed_updates=["message", "callback_query"],
            drop_pending_updates=True,
        )
    else:
        await bot.delete_webhook(drop_pending_updates=True)
    if APP_URL:
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Do'kon", web_app=WebAppInfo(url=APP_URL)))
        except Exception as e:
            log.warning("menu button: %s", e)
