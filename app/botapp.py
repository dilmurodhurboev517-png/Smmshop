import asyncio
import html
import json
import logging
import re
import time

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                           MenuButtonWebApp, Message, ReplyKeyboardMarkup, WebAppInfo)
from . import config, core, db, providers, security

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
    ("min_topup", "Minimal to'ldirish"), ("sub_channels", "📢 Majburiy obuna kanallari"),
    ("promo_channel", "🎁 Promokod kanali"), ("order_channel", "📦 Buyurtmalar kanali"), ("card_number", "💳 Karta raqami"),
    ("card_owner", "Karta egasi"), ("support_username", "Yordam @username"),
]
CH_KEYS = {"sub_channels", "promo_channel", "order_channel"}
NUMERIC = {"stars_price", "stars_min", "stars_max", "stars_daily", "ref_bonus", "markup", "markup_number", "usd_rate", "min_topup"}


# ---------------- yordamchilar ----------------
def esc(s) -> str:
    return html.escape(str(s if s is not None else ""))


def B(text, data, style=None):
    kw = {"text": text, "callback_data": data}
    if style:
        kw["style"] = style
    return InlineKeyboardButton(**kw)


def ikb(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def is_admin(uid: int) -> bool:
    return uid in config.ADMIN_IDS


def _btn(text: str, style: str) -> KeyboardButton:
    """style: 'success' (yashil), 'danger' (qizil), 'primary' (ko'k)."""
    return KeyboardButton(text=text, style=style)


def main_kb(admin: bool = False) -> ReplyKeyboardMarkup:
    g, d = "success", "danger"
    rows = [
        [_btn(T_ORDER, g), _btn(T_NUMBER, g)],
        [_btn(T_ORDERS, g), _btn(T_ACCOUNT, g)],
        [_btn(T_REF, g), _btn(T_TOPUP, g)],
        [_btn(T_RATING, g), _btn(T_REVIEWS, g)],
        [_btn(T_CONTACT, d), _btn(T_GUIDE, d)],
    ]
    if admin:
        rows.append([_btn(T_ADMIN, "primary")])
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


CANCEL = ikb([[B("❌ Bekor qilish", "o:n", "danger")]])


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
    await msg.answer("📢 <b>Botdan foydalanish uchun kanallarga obuna bo'ling</b>\n\nObuna bo'lgach «Tekshirish» tugmasini bosing.", reply_markup=ikb(rows))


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


class Search(StatesGroup):
    q = State()


class PromoF(StatesGroup):
    code = State()


class Support(StatesGroup):
    msg = State()


class ReviewF(StatesGroup):
    comment = State()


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


# ---------------- start va asosiy menyu ----------------
@r.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    existed = db.one("SELECT 1 x FROM users WHERE id=?", (m.from_user.id,))
    u = ensure_user(m)
    if not u:
        return await m.answer("Sizning hisobingiz bloklangan.")
    parts = (m.text or "").split(maxsplit=1)
    ref = int(parts[1][4:]) if (not existed and len(parts) > 1 and parts[1].startswith("ref_") and parts[1][4:].isdigit()) else 0
    missing = await check_subs(m.from_user.id)
    if missing:
        return await prompt_subscribe(m, missing, str(ref))
    if ref:
        await core.apply_referral(m.from_user.id, ref)
    await welcome(m, m.from_user)


async def welcome(msg, user):
    await msg.answer(
        f"Salom, <b>{esc(user.first_name)}</b>! 👋\n"
        "<b>Ismoil SMM Shop</b> — SMM xizmatlari, virtual raqamlar, Gift, Premium va Stars.\n\n"
        "Kerakli bo'limni pastdagi tugmalardan tanlang.",
        reply_markup=main_kb(is_admin(user.id)),
    )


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


@r.message(F.text == T_ORDER)
async def h_order(m: Message, state: FSMContext):
    await state.clear()
    if ensure_user(m):
        await order_menu(m)


@r.message(F.text == T_NUMBER)
async def h_number(m: Message, state: FSMContext):
    await state.clear()
    if ensure_user(m):
        await number_menu(m)


@r.message(F.text == T_TOPUP)
async def h_topup(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    mn = int(core.fnum("min_topup", 5000))
    chips = [B(core.money(v), f"t:a:{v}") for v in (10000, 25000, 50000, 100000) if v >= mn]
    rows = [chips[:2], chips[2:]] if chips else []
    rows.append([B("❌ Bekor qilish", "o:n", "danger")])
    await state.set_state(Topup.amount)
    await m.answer(
        f"💰 <b>Hisob to'ldirish</b>\nSummani yuboring (so'mda, kamida {core.money(mn)}) yoki tugmani tanlang.\n"
        "To'lov kartaga o'tkazma orqali; admin tasdiqlagach balansingizga tushadi.",
        reply_markup=ikb([r_ for r_ in rows if r_]),
    )


@r.message(F.text == T_ACCOUNT)
async def h_account(m: Message, state: FSMContext):
    await state.clear()
    u = ensure_user(m)
    if not u:
        return
    n = db.one("SELECT COUNT(*) n FROM orders WHERE user_id=?", (u["id"],))["n"]
    await m.answer(
        f"💵 <b>Mening hisobim</b>\n\n🆔 ID: <code>{u['id']}</code>\n👤 Ism: {esc(u['first_name'])}\n"
        f"🔗 Username: {('@' + esc(u['username'])) if u['username'] else '—'}\n"
        f"💰 Balans: <b>{core.money(u['balance'])}</b>\n📦 Buyurtmalar: {n} ta",
        reply_markup=ikb([[B("🎁 Promokod kiritish", "pm:in")]]),
    )


@r.callback_query(F.data == "pm:in")
async def promo_in(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    await state.clear()
    await state.set_state(PromoF.code)
    await cb.message.answer("🎁 Promokodni yuboring:", reply_markup=CANCEL)


@r.message(PromoF.code, F.text)
async def promo_code(m: Message, state: FSMContext):
    try:
        bonus = await core.redeem_promo_full(m.from_user.id, m.text)
    except core.ApiError as e:
        return await m.answer(f"❌ {esc(e.detail)}", reply_markup=CANCEL)
    await state.clear()
    await m.answer(f"🎉 Promokod qabul qilindi! Balansingizga <b>{core.money(bonus)}</b> qo'shildi.")


@r.message(F.text == T_ORDERS)
async def h_orders(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    rows = db.q("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 8", (m.from_user.id,))
    if not rows:
        return await m.answer("Hali buyurtmalar yo'q.")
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
        lines.append(line)
    await m.answer("📊 <b>So'nggi buyurtmalar</b>\n\n" + "\n\n".join(lines), reply_markup=ikb(btns) if btns else None)


@r.message(F.text == T_REF)
async def h_ref(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    bonus = int(core.fnum("ref_bonus", 100))
    if bonus <= 0:
        return await m.answer("Referal tizimi hozir o'chiq.")
    me = await bot.get_me()
    n = db.one("SELECT COUNT(*) n FROM users WHERE referred_by=?", (m.from_user.id,))["n"]
    await m.answer(
        f"🗣 <b>Referal tizimi</b>\nHar bir yangi do'st uchun <b>{core.money(bonus)}</b> olasiz.\n"
        f"Taklif qilinganlar: <b>{n}</b>\n\nSizning havolangiz:\nhttps://t.me/{me.username}?start=ref_{m.from_user.id}"
    )


@r.message(F.text == T_CONTACT)
async def h_contact(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    sup = db.get_setting("support_username", config.SUPPORT_USERNAME).lstrip("@")
    rows = [[B("✍️ Xabar yozish", "sp:w", "success")]]
    if sup:
        rows.append([InlineKeyboardButton(text="👤 Admin bilan to'g'ridan-to'g'ri yozish", url=f"https://t.me/{sup}")])
    await m.answer(
        "☎️ <b>Murojaat</b>\n\nMuammo yoki savolingizni shu yerga yozing — admin javobini botning o'zida yuboradi. "
        "Skrinshot (rasm) ham yuborishingiz mumkin.", reply_markup=ikb(rows))


@r.callback_query(F.data == "sp:w")
async def support_start(cb: CallbackQuery, state: FSMContext):
    if not ensure_from(cb.from_user):
        return await cb.answer("Hisobingiz bloklangan", show_alert=True)
    await cb.answer()
    await state.clear()
    await state.set_state(Support.msg)
    await cb.message.answer("✍️ Muammoingizni yozing (rasm ham yuborsangiz bo'ladi):", reply_markup=CANCEL)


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
    await m.answer(f"✅ Murojaatingiz qabul qilindi (#{tid}). Admin javobi shu yerga keladi.")


@r.message(F.text == T_GUIDE)
async def h_guide(m: Message, state: FSMContext):
    await state.clear()
    if not ensure_user(m):
        return
    await m.answer(
        "📚 <b>Qo'llanma</b>\n\n"
        "1️⃣ <b>Hisob to'ldirish</b> — summani yuboring, ko'rsatilgan kartaga o'tkazing va «To'lov qildim» ni bosing. Admin tasdiqlagach balans to'ladi.\n\n"
        "2️⃣ <b>Buyurtma berish</b> — xizmatni tanlang, havola va miqdorni yuboring.\n\n"
        "3️⃣ <b>Raqam olish</b> — xizmat va davlatni tanlang. Kod kelganda sizga xabar yuboriladi.\n\n"
        "4️⃣ <b>Stars, Premium, Gift</b> — «Buyurtma berish» ichida. @username yuboring, admin yetkazib beradi.\n\n"
        "5️⃣ <b>Referal</b> — do'stlaringizni taklif qiling, har biri uchun bonus oling."
    )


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


@r.message(F.text == T_RATING)
async def h_rating(m: Message, state: FSMContext):
    await state.clear()
    if ensure_user(m):
        text, kb = rating_view("all", m.from_user.id)
        await m.answer(text, reply_markup=kb)


@r.message(F.text == T_REVIEWS)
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
    await target.answer("🙏 Rahmat! Fikringiz qabul qilindi." + ("" if comment else ""))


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
        return await show(cb, f"{'⭐' * rating} Rahmat! Izoh yozmoqchimisiz? Matnni yuboring yoki o'tkazib yuboring.",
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


@r.message(F.text == T_ADMIN)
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
    await show(target, "📁 <b>Buyurtma berish</b>\nBo'limni tanlang:", kb)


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


async def order_confirm(m: Message, state: FSMContext):
    d = await state.get_data()
    p = db.one("SELECT * FROM products WHERE id=?", (d["pid"],))
    if not p or not core.available(p):
        await state.clear()
        return await m.answer("Bu mahsulot hozir sotuvda emas.")
    total = core.total_price(p, d["qty"])
    bal = db.one("SELECT balance FROM users WHERE id=?", (m.from_user.id,))["balance"]
    text = f"🧾 <b>Buyurtmani tasdiqlang</b>\n\n📦 {esc(p['name'])}\n🔗 {esc(d['link'])}\n"
    if not is_manual(p):
        text += f"🔢 Miqdor: {d['qty']}\n"
    text += f"💰 Jami: <b>{core.money(total)}</b>\n💳 Balansingiz: {core.money(bal)}"
    if bal < total:
        text += "\n\n⚠️ Balans yetarli emas. Avval hisobni to'ldiring."
    await state.set_state(None)
    await m.answer(text, reply_markup=ikb([[B("✅ Tasdiqlash", "o:y", "success"), B("❌ Bekor", "o:n", "danger")]]))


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
            return await show(cb, "Bu mahsulot hozir sotuvda emas.", ikb([[B("⬅️ Orqaga", "o:menu")]]))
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
            return await cb.message.answer("Bu mahsulot hozir sotuvda emas.")
        await state.clear()
        await state.set_state(Order.link)
        await state.update_data(pid=prod["id"])
        ask = "Qabul qiluvchi Telegram @username ni yuboring:" if is_manual(prod) else "Havolani (link) yuboring:"
        return await cb.message.answer(f"<b>{esc(prod['name'])}</b>\n{ask}", reply_markup=CANCEL)
    if act == "q":
        await state.clear()
        await state.set_state(Search.q)
        await state.update_data(cat=p[2])
        return await cb.message.answer("🔎 Qidiruv so'zini yuboring (masalan: like, follower):", reply_markup=CANCEL)
    if act == "y":
        d = await state.get_data()
        if "pid" not in d or "qty" not in d:
            return await show(cb, "Buyurtma eskirgan. Qaytadan boshlang.", ikb([[B("⬅️ Menyu", "o:menu")]]))
        await state.clear()
        try:
            o = await core.create_order(cb.from_user.id, d["pid"], d["link"], d["qty"])
        except core.ApiError as e:
            return await show(cb, f"❌ {esc(e.detail)}", ikb([[B("⬅️ Menyu", "o:menu")]]))
        tail = "Admin tez orada yetkazib beradi." if o["provider"] == "manual" else "Buyurtma bajarilmoqda, tugagach xabar beraman."
        return await show(cb, f"✅ <b>Buyurtma #{o['id']} qabul qilindi</b>\n{esc(o['product_name'])}\n💰 {core.money(o['price'])}\n\n{tail}", None)


@r.message(Order.link, F.text)
async def order_link(m: Message, state: FSMContext):
    d = await state.get_data()
    p = db.one("SELECT * FROM products WHERE id=?", (d.get("pid", 0),))
    if not p or not core.available(p):
        await state.clear()
        return await m.answer("Bu mahsulot hozir sotuvda emas.")
    val = (m.text or "").strip()
    if is_manual(p):
        try:
            val = core.norm_username(val)
        except core.ApiError as e:
            return await m.answer(f"❌ {esc(e.detail)}", reply_markup=CANCEL)
        await state.update_data(link=val, qty=1)
        return await order_confirm(m, state)
    await state.update_data(link=val[:500])
    await state.set_state(Order.qty)
    await m.answer(f"Miqdorni yuboring ({p['min_qty']} – {p['max_qty']}):", reply_markup=CANCEL)


@r.message(Order.qty, F.text)
async def order_qty(m: Message, state: FSMContext):
    d = await state.get_data()
    p = db.one("SELECT * FROM products WHERE id=?", (d.get("pid", 0),))
    if not p:
        await state.clear()
        return await m.answer("Mahsulot topilmadi.")
    qty = parse_int(m.text)
    if qty is None:
        return await m.answer("Faqat son yuboring.", reply_markup=CANCEL)
    if qty < p["min_qty"] or qty > p["max_qty"]:
        return await m.answer(f"Miqdor {p['min_qty']} – {p['max_qty']} oralig'ida bo'lsin.", reply_markup=CANCEL)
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
            f"⭐ <b>Telegram Stars</b>\n1 Stars = <b>{core.money(cfg['price'])}</b>\n\nNecha Stars kerak? ({cfg['min']} – {cfg['max']})\nSonni yuboring yoki tugmani tanlang:",
            reply_markup=ikb(rows))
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
        return await show(cb, f"✅ <b>Buyurtma #{o['id']} qabul qilindi</b>\n⭐ {o['quantity']} Stars → {esc(o['link'])}\n💰 {core.money(o['price'])}\n\nAdmin tez orada yetkazib beradi.", None)


async def stars_ask_user(target, state: FSMContext, qty: int, cfg=None):
    cfg = cfg or core.stars_config()
    if qty < cfg["min"] or qty > cfg["max"]:
        return await target.answer(f"Stars miqdori {cfg['min']} – {cfg['max']} oralig'ida bo'lsin.", reply_markup=CANCEL)
    await state.set_state(StarsF.user)
    await state.update_data(sq=qty)
    await target.answer(f"⭐ {qty} Stars = <b>{core.money(qty * cfg['price'])}</b>\n\nQabul qiluvchi Telegram @username ni yuboring:", reply_markup=CANCEL)


@r.message(StarsF.qty, F.text)
async def stars_qty(m: Message, state: FSMContext):
    qty = parse_int(m.text)
    if qty is None:
        return await m.answer("Faqat son yuboring.", reply_markup=CANCEL)
    await stars_ask_user(m, state, qty)


@r.message(StarsF.user, F.text)
async def stars_user(m: Message, state: FSMContext):
    try:
        username = core.norm_username(m.text)
    except core.ApiError as e:
        return await m.answer(f"❌ {esc(e.detail)}", reply_markup=CANCEL)
    d = await state.get_data()
    cfg = core.stars_config()
    total = d["sq"] * cfg["price"]
    bal = db.one("SELECT balance FROM users WHERE id=?", (m.from_user.id,))["balance"]
    await state.update_data(su=username)
    await state.set_state(None)
    text = f"🧾 <b>Buyurtmani tasdiqlang</b>\n\n⭐ {d['sq']} Stars\n👤 {esc(username)}\n💰 Jami: <b>{core.money(total)}</b>\n💳 Balansingiz: {core.money(bal)}"
    if bal < total:
        text += "\n\n⚠️ Balans yetarli emas. Avval hisobni to'ldiring."
    await m.answer(text, reply_markup=ikb([[B("✅ Tasdiqlash", "st:y", "success"), B("❌ Bekor", "o:n", "danger")]]))


# ---------------- RAQAM OLISH ----------------
async def number_menu(target):
    try:
        svcs = await core.number_services_list()
    except core.ApiError as e:
        return await show(target, f"❌ {esc(e.detail)}")
    if not svcs:
        return await show(target, "📞 Raqamlar hozircha mavjud emas.")
    btns = [B(s["name"][:20], f"n:s:{s['id']}:0") for s in svcs if len(f"n:s:{s['id']}:0".encode()) <= 64]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    await show(target, "📞 <b>Raqam olish</b>\nXizmatni tanlang:", ikb(rows))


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
        return await show(cb, "🌍 <b>Davlatni tanlang</b>\nNarxlar so'mda:", ikb(kb))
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
        note = ("⚠️ <b>Telegram raqamini bekor qilib bo'lmaydi va pul qaytarilmaydi.</b> Raqam bilan norasmiy Telegram ilovasidan kiring. Kod 120 daqiqa ichida keladi."
                if s.get("type") == "telegram" else "SMS kelmasa, pul avtomatik qaytadi.")
        text = (f"📞 <b>{esc(s['name'])} · {esc(c['name'])}</b>\n💰 Narx: <b>{core.money(c['price'])}</b>\n"
                f"💳 Balansingiz: {core.money(bal)}\n\n{note}")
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
        return await show(cb, f"✅ <b>Raqam olindi</b>\n📞 <code>{esc(res.get('phone'))}</code>\n\nKod kelishi bilan sizga xabar yuboraman. Holatni «📊 Buyurtmalar» da ham ko'rasiz.", None)
    if act == "c":
        try:
            await core.cancel_number(cb.from_user.id, int(p[2]))
        except core.ApiError as e:
            return await cb.message.answer(f"❌ {esc(e.detail)}")
        return await cb.message.answer("✅ Raqam bekor qilindi, pul balansingizga qaytarildi.")


# ---------------- HISOB TO'LDIRISH ----------------
async def topup_create(target, uid: int, amount: int, state: FSMContext):
    try:
        pay = core.create_payment(uid, amount)
    except core.ApiError as e:
        return await target.answer(f"❌ {esc(e.detail)}", reply_markup=CANCEL)
    await state.clear()
    await target.answer(
        f"💳 <b>To'lov #{pay['id']}</b>\n\nQuyidagi kartaga <b>{core.money(pay['amount'])}</b> o'tkazing:\n"
        f"<code>{esc(pay['card_number'])}</code>\n{esc(pay['card_owner'])}\n\n"
        f"O'tkazma izohiga <b>{pay['code']}</b> deb yozing. To'lovdan so'ng tugmani bosing — admin tekshirib, balansni to'ldiradi.",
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
        try:
            await core.submit_payment(cb.from_user.id, int(p[2]))
        except core.ApiError as e:
            return await cb.message.answer(f"❌ {esc(e.detail)}")
        await show(cb, f"{cb.message.html_text}\n\n⏳ <b>Tekshiruvga yuborildi.</b> Tasdiqlangach xabar beraman.", None)


@r.message(Topup.amount, F.text)
async def topup_amount(m: Message, state: FSMContext):
    amount = parse_int(m.text)
    if amount is None:
        return await m.answer("Faqat son yuboring (masalan: 50000).", reply_markup=CANCEL)
    await topup_create(m, m.from_user.id, amount, state)


# ---------------- ADMIN BOSHQARUVI (botda) ----------------
def admin_kb():
    rows = [
        [B("📊 Statistika", "adm:stats"), B("💳 To'lovlar", "adm:pays")],
        [B("📦 Buyurtmalar", "adm:ords"), B("👤 Foydalanuvchi", "adm:user")],
        [B("📣 Xabar yuborish", "adm:bc"), B("🎁 Promokod", "adm:promo")],
        [B("🛒 Mahsulotlar", "adm:prod"), B("⚙️ Sozlamalar", "adm:set")],
        [B("🆘 Murojaatlar", "adm:tk"), B("⭐ Izohlar", "adm:rv")],
        [B("🔗 API holati", "adm:api")],
    ]
    if config.PUBLIC_URL:
        rows.append([InlineKeyboardButton(text="🌐 Veb admin panel", url=config.PUBLIC_URL + "/admin")])
    return ikb(rows)


async def admin_menu(target):
    await show(target, "⚙️ <b>Boshqaruv paneli</b>", admin_kb())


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


def settings_view():
    lines = [f"{label}: <b>{esc(db.get_setting(key) or '—')}</b>" for key, label in SETTINGS]
    rows = [[B(label, f"adm:s:{key}")] for key, label in SETTINGS]
    rows = [[rows[i][0], rows[i + 1][0]] if i + 1 < len(rows) else [rows[i][0]] for i in range(0, len(rows), 2)]
    rows.append([B("⬅️ Panel", "adm:menu")])
    return "⚙️ <b>Sozlamalar</b>\nO'zgartirmoqchi bo'lganini tanlang:\n\n" + "\n".join(lines), ikb(rows)


async def api_status_text() -> str:
    out = []
    try:
        me = await bot.get_me()
        out.append(f"✅ Bot: @{me.username}")
    except Exception as e:
        out.append(f"❌ Bot: {esc(str(e)[:60])}")
    for name, prov, fn in (("SMM panel", providers.smm, "balance"), ("LockSMM", providers.locksmm, "balance"), ("5sim", providers.fivesim, "profile")):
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
        await state.set_state(AdminS.bc)
        return await cb.message.answer("📣 Hamma foydalanuvchilarga yuboriladigan xabar matnini yuboring:", reply_markup=BACK_ADM)
    if act == "bcy":
        d = await state.get_data()
        await state.clear()
        if not d.get("text"):
            return await show(cb, "Xabar topilmadi.", BACK_ADM)
        asyncio.create_task(broadcast(d["text"]))
        return await show(cb, "📣 Xabar yuborilmoqda. Tugagach natijani yozaman.", BACK_ADM)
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
        return await cb.message.answer(f"{label}\nHozirgi qiymat: <b>{esc(db.get_setting(key) or '—')}</b>\n\nYangi qiymatni yuboring:", reply_markup=BACK_ADM)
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
    if act == "api":
        return await show(cb, await api_status_text(), BACK_ADM)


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


@r.message(AdminS.bc, F.text)
async def adm_bc(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        return
    n = db.one("SELECT COUNT(*) n FROM users WHERE banned=0")["n"]
    await state.update_data(text=m.text)
    await state.set_state(None)
    await m.answer(f"📣 <b>Ko'rinishi:</b>\n\n{m.text}\n\n— {n} ta foydalanuvchiga yuborilsinmi?",
                   reply_markup=ikb([[B("✅ Yuborish", "adm:bcy", "success"), B("❌ Bekor", "adm:menu", "danger")]]))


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


async def broadcast(text: str):
    ok = fail = 0
    for u in db.q("SELECT id FROM users WHERE banned=0"):
        try:
            try:
                await bot.send_message(u["id"], text)
            except TelegramBadRequest:
                await bot.send_message(u["id"], text, parse_mode=None)
            ok += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.06)
    await core.notify_admins(f"📣 Xabar yuborildi: {ok} ta yetdi, {fail} ta yetmadi.")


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
