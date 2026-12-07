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

APP_URL = (config.PUBLIC_URL + "/app") if config.PUBLIC_URL else ""


def main_kb() -> ReplyKeyboardMarkup:
    rows = []
    if APP_URL:
        rows.append([KeyboardButton(text="🛍 Do'kon (Mini App)", web_app=WebAppInfo(url=APP_URL))])
    rows += [
        [KeyboardButton(text="💰 Balans"), KeyboardButton(text="📦 Buyurtmalarim")],
        [KeyboardButton(text="👥 Referal"), KeyboardButton(text="🆔 Mening ID")],
        [KeyboardButton(text="🆘 Yordam")],
    ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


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
        "Do'konni ochish uchun pastdagi tugmani bosing."
    )
    if not APP_URL:
        text += "\n\n⚠️ Mini App manzili sozlanmagan (PUBLIC_URL)."
    await m.answer(text, reply_markup=main_kb())


@r.message(F.text == "💰 Balans")
async def balance(m: Message):
    u = ensure_user(m)
    if u:
        await m.answer(f"💰 Balansingiz: <b>{core.money(u['balance'])}</b>\nHisobni Mini App → «Hisobni to'ldirish» bo'limida to'ldirasiz.")


@r.message(F.text == "👥 Referal")
async def referral(m: Message):
    if not ensure_user(m):
        return
    bonus = int(core.fnum("ref_bonus", 100))
    if bonus <= 0:
        return await m.answer("Referal tizimi hozir o'chiq.")
    me = await bot.get_me()
    n = db.one("SELECT COUNT(*) n FROM users WHERE referred_by=?", (m.from_user.id,))["n"]
    await m.answer(
        f"👥 <b>Do'stlarni taklif qiling</b>\nHar bir yangi do'st uchun <b>{core.money(bonus)}</b> olasiz.\n"
        f"Taklif qilinganlar: <b>{n}</b>\n\nSizning havolangiz:\nhttps://t.me/{me.username}?start=ref_{m.from_user.id}"
    )


@r.message(F.text == "🆔 Mening ID")
async def my_id(m: Message):
    if ensure_user(m):
        await m.answer(f"🆔 Sizning ID: <code>{m.from_user.id}</code>")


@r.message(F.text == "📦 Buyurtmalarim")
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
    await m.answer("📦 <b>So'nggi buyurtmalar</b>\n\n" + "\n".join(lines))


@r.message(F.text == "🆘 Yordam")
async def help_(m: Message):
    if not ensure_user(m):
        return
    sup = db.get_setting("support_username", config.SUPPORT_USERNAME).lstrip("@")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Admin bilan bog'lanish", url=f"https://t.me/{sup}")]]) if sup else None
    await m.answer("🆘 Savol yoki muammo bo'lsa, admin bilan bog'laning." if sup else "🆘 Yordam xizmati hozircha sozlanmagan.", reply_markup=kb)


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
