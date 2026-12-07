import html
import logging
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, MenuButtonWebApp,
                           Message, ReplyKeyboardMarkup, WebAppInfo)
from . import config, core, db, security

log = logging.getLogger("bot")
bot: Bot | None = (
    Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML)) if config.BOT_TOKEN else None
)
dp = Dispatcher()
r = Router()
dp.include_router(r)

APP_URL = (config.PUBLIC_URL + "/app/") if config.PUBLIC_URL else ""

T_ORDER = "📁 Buyurtma berish"
T_NUMBER = "📞 Raqam olish"
T_ORDERS = "📊 Buyurtmalar"
T_ACCOUNT = "💵 Mening hisobim"
T_REF = "🗣 Referal tizimi"
T_TOPUP = "💰 Hisob to'ldirish"
T_CONTACT = "☎️ Murojaat"
T_GUIDE = "📚 Qo'llanma"


def _btn(text: str, style: str, go: str | None = None) -> KeyboardButton:
    """style: 'success' (yashil) yoki 'danger' (qizil). go — Mini App ichida ochiladigan bo'lim."""
    kw = {"text": text, "style": style}
    if go and APP_URL:
        kw["web_app"] = WebAppInfo(url=f"{APP_URL}?go={go}")
    return KeyboardButton(**kw)


def main_kb() -> ReplyKeyboardMarkup:
    g, d = "success", "danger"
    return ReplyKeyboardMarkup(
        keyboard=[
            [_btn(T_ORDER, g, "order"), _btn(T_NUMBER, g, "numbers")],
            [_btn(T_ORDERS, g), _btn(T_ACCOUNT, g)],
            [_btn(T_REF, g), _btn(T_TOPUP, g, "topup")],
            [_btn(T_CONTACT, d), _btn(T_GUIDE, d)],
        ],
        resize_keyboard=True,
    )


def ensure_user(m: Message):
    u = m.from_user
    db.ex(
        "INSERT INTO users(id,first_name,username) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET"
        " first_name=excluded.first_name, username=excluded.username",
        (u.id, u.first_name or "", u.username or ""),
    )
    row = db.one("SELECT * FROM users WHERE id=?", (u.id,))
    return None if row["banned"] else row


@r.message(CommandStart())
async def start(m: Message):
    existed = db.one("SELECT 1 x FROM users WHERE id=?", (m.from_user.id,))
    u = ensure_user(m)
    if not u:
        return await m.answer("Sizning hisobingiz bloklangan.")
    parts = (m.text or "").split(maxsplit=1)
    if not existed and len(parts) > 1 and parts[1].startswith("ref_") and parts[1][4:].isdigit():
        await core.apply_referral(m.from_user.id, int(parts[1][4:]))
    text = (
        f"Salom, <b>{html.escape(m.from_user.first_name or '')}</b>! 👋\n"
        "<b>Ismoil SMM Shop</b> — SMM xizmatlari, virtual raqamlar, Gift, Premium va Stars.\n\n"
        "Kerakli bo'limni pastdagi tugmalardan tanlang."
    )
    if not APP_URL:
        text += "\n\n⚠️ Mini App manzili sozlanmagan (PUBLIC_URL)."
    await m.answer(text, reply_markup=main_kb())


@r.message(F.text.in_({T_ORDER, T_NUMBER, T_TOPUP}))
async def need_app(m: Message):
    # Mini App sozlangan bo'lsa bu tugmalar xabar yubormaydi; bu faqat zaxira.
    await m.answer("Mini App manzili sozlanmagan. Admin PUBLIC_URL ni kiritishi kerak.")


@r.message(F.text == T_ACCOUNT)
async def account(m: Message):
    u = ensure_user(m)
    if not u:
        return
    n = db.one("SELECT COUNT(*) n FROM orders WHERE user_id=?", (u["id"],))["n"]
    await m.answer(
        f"💵 <b>Mening hisobim</b>\n\n🆔 ID: <code>{u['id']}</code>\n👤 Ism: {html.escape(u['first_name'] or '')}\n"
        f"🔗 Username: {('@' + u['username']) if u['username'] else '—'}\n"
        f"💰 Balans: <b>{core.money(u['balance'])}</b>\n📦 Buyurtmalar: {n} ta"
    )


@r.message(F.text == T_ORDERS)
async def orders(m: Message):
    if not ensure_user(m):
        return
    rows = db.q("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 8", (m.from_user.id,))
    if not rows:
        return await m.answer("Hali buyurtmalar yo'q.")
    lines = [
        f"#{o['id']} · {html.escape(o['product_name'][:40])} · {core.money(o['price'])} · <b>{core.STATUS_UZ.get(o['status'], o['status'])}</b>"
        for o in rows
    ]
    await m.answer("📊 <b>So'nggi buyurtmalar</b>\n\n" + "\n".join(lines))


@r.message(F.text == T_REF)
async def referral(m: Message):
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
async def contact(m: Message):
    if not ensure_user(m):
        return
    sup = db.get_setting("support_username", config.SUPPORT_USERNAME).lstrip("@")
    if not sup:
        return await m.answer("☎️ Murojaat xizmati hozircha sozlanmagan.")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Admin bilan bog'lanish", url=f"https://t.me/{sup}", style="danger")]])
    await m.answer("☎️ Savol yoki muammo bo'lsa, admin bilan bog'laning.", reply_markup=kb)


@r.message(F.text == T_GUIDE)
async def guide(m: Message):
    if not ensure_user(m):
        return
    await m.answer(
        "📚 <b>Qo'llanma</b>\n\n"
        "1️⃣ <b>Hisob to'ldirish</b> — summani kiriting, ko'rsatilgan kartaga o'tkazing va «To'lov qildim» ni bosing. Admin tasdiqlagach balansingiz to'ladi.\n\n"
        "2️⃣ <b>Buyurtma berish</b> — platforma va xizmatni tanlang, havola va miqdorni kiriting.\n\n"
        "3️⃣ <b>Raqam olish</b> — xizmat va davlatni tanlang. Kod «Buyurtmalar» bo'limida ko'rinadi.\n\n"
        "4️⃣ <b>Stars, Premium, Gift</b> — Mini App asosiy bo'limida. @username kiriting, admin yetkazib beradi.\n\n"
        "5️⃣ <b>Referal</b> — do'stlaringizni taklif qiling, har biri uchun bonus oling."
    )


@r.message(Command("admin"))
async def admin_cmd(m: Message):
    if m.from_user.id in config.ADMIN_IDS and config.PUBLIC_URL:
        await m.answer(f"🔐 Admin panel: {config.PUBLIC_URL}/admin")


async def setup_webhook_or_menu(mode: str):
    me = await bot.get_me()
    log.info("Bot: @%s (%s rejimi)", me.username, mode)
    if mode == "webhook":
        await bot.set_webhook(
            f"{config.PUBLIC_URL}/tg/{security.webhook_secret()}",
            secret_token=security.webhook_secret(),
            allowed_updates=["message"],
            drop_pending_updates=True,
        )
    else:
        await bot.delete_webhook(drop_pending_updates=True)
    if APP_URL:
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Do'kon", web_app=WebAppInfo(url=APP_URL)))
        except Exception as e:
            log.warning("menu button: %s", e)
