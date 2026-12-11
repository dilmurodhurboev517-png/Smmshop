"""Dizayn boshqaruvi: bot matnlari, menyu va inline tugmalar, ranglar, premium emoji.
Hammasi bazada saqlanadi, o'zgarishlar darhol kuchga kiradi (kesh yozishda tozalanadi)."""
import html
import json
import re
from datetime import datetime, timedelta, timezone

from . import db

TZ = timezone(timedelta(hours=5))
GVARS = ("id", "name", "username", "balance", "date", "time")

SECTIONS = [
    ("start", "🚀 Boshlash va menyu"), ("account", "👤 Profil va balans"), ("order", "📁 Buyurtma berish"),
    ("stars", "⭐ Stars, Gift, Premium"), ("number", "📞 Raqamlar"), ("nft", "🖼 NFT ijara"),
    ("topup", "💰 Hisobni to'ldirish"), ("support", "🆘 Yordam"), ("ref", "🗣 Referal va promokod"),
    ("rating", "🏆 Izoh va baholash"), ("notify", "🔔 Bildirishnomalar"),
]

# (kalit, bo'lim, nomi, standart matn, qo'shimcha o'zgaruvchilar)
MESSAGES = [
    # ---- boshlash ----
    ("welcome", "start", "/start — xush kelibsiz",
     "Salom, <b>{name}</b>! 👋\n<b>Ismoil SMM Shop</b> — SMM xizmatlari, virtual raqamlar, Gift, Premium va Stars.\n\nKerakli bo'limni pastdagi tugmalardan tanlang.", ()),
    ("banned", "start", "Bloklangan foydalanuvchi", "Sizning hisobingiz bloklangan.", ()),
    ("sub_prompt", "start", "Majburiy obuna so'rovi",
     "📢 <b>Botdan foydalanish uchun kanallarga obuna bo'ling</b>\n\nObuna bo'lgach «Tekshirish» tugmasini bosing.", ()),
    # ---- profil ----
    ("account", "account", "Mening hisobim",
     "💵 <b>Mening hisobim</b>\n\n🆔 ID: <code>{id}</code>\n👤 Ism: {name}\n🔗 Username: {username}\n💰 Balans: <b>{balance}</b>\n📦 Buyurtmalar: {orders_count} ta", ("orders_count",)),
    ("orders_title", "account", "Buyurtmalar ro'yxati sarlavhasi", "📊 <b>So'nggi buyurtmalar</b>\n\n{list}", ("list",)),
    ("orders_empty", "account", "Buyurtmalar yo'q", "Hali buyurtmalar yo'q.", ()),
    # ---- buyurtma ----
    ("order_menu", "order", "Buyurtma bo'limlari", "📁 <b>Buyurtma berish</b>\nBo'limni tanlang:", ()),
    ("order_ask_link", "order", "Havola so'rash", "<b>{product}</b>\nHavolani (link) yuboring:", ("product",)),
    ("order_ask_user", "order", "Username so'rash", "<b>{product}</b>\nQabul qiluvchi Telegram @username ni yuboring:", ("product",)),
    ("order_ask_qty", "order", "Miqdor so'rash", "Miqdorni yuboring ({min} – {max}):", ("min", "max")),
    ("qty_nan", "order", "Miqdor: son emas", "Faqat son yuboring.", ()),
    ("qty_range", "order", "Miqdor: oraliqdan tashqari", "Miqdor {min} – {max} oralig'ida bo'lsin.", ("min", "max")),
    ("order_confirm", "order", "Buyurtmani tasdiqlash",
     "🧾 <b>Buyurtmani tasdiqlang</b>\n\n{details}💰 Jami: <b>{total}</b>\n💳 Balansingiz: {balance}{warn}", ("details", "total", "warn")),
    ("low_balance", "order", "Balans yetarli emas (ogohlantirish)", "⚠️ Balans yetarli emas. Avval hisobni to'ldiring.", ()),
    ("order_done", "order", "Buyurtma qabul qilindi",
     "✅ <b>Buyurtma #{oid} qabul qilindi</b>\n{product}\n💰 {price}\n\n{tail}", ("oid", "product", "price", "tail")),
    ("tail_manual", "order", "Buyurtma: admin yetkazadi", "Admin tez orada yetkazib beradi.", ()),
    ("tail_auto", "order", "Buyurtma: bajarilmoqda", "Buyurtma bajarilmoqda, tugagach xabar beraman.", ()),
    ("tail_sent", "order", "Buyurtma: gift yuborildi", "🎁 Yuborildi!", ()),
    ("not_available", "order", "Mahsulot sotuvda emas", "Bu mahsulot hozir sotuvda emas.", ()),
    ("check_prompt", "order", "Username tekshirish taklifi",
     "👤 Qabul qiluvchi: <b>{target}</b>\n\nTo'g'ri odam ekanini ko'rish uchun «Tekshirish» ni bosing.", ("target",)),
    ("check_found", "order", "Tekshiruv: odam topildi", "👤 <b>{person}</b>\n{handle}\n\n{summary}", ("person", "handle", "summary")),
    ("check_error", "order", "Tekshiruv: tekshirib bo'lmadi",
     "⚠️ {target} ni tekshirib bo'lmadi (Telegram javob bermadi). Username to'g'riligiga o'zingiz ishonch hosil qiling.\n\n{summary}", ("target", "summary")),
    ("check_bad", "order", "Tekshiruv: topilmadi",
     "❌ <b>{target}</b> — {why}.\nUsername'ni tekshirib, qayta yuboring.", ("target", "why")),
    # ---- stars ----
    ("stars_menu", "stars", "Stars: miqdor so'rash",
     "⭐ <b>Telegram Stars</b>\n1 Stars = <b>{price}</b>\n\nNecha Stars kerak? ({min} – {max})\nSonni yuboring yoki tugmani tanlang:", ("price", "min", "max")),
    ("stars_range", "stars", "Stars: oraliqdan tashqari", "Stars miqdori {min} – {max} oralig'ida bo'lsin.", ("min", "max")),
    ("stars_user", "stars", "Stars: username so'rash",
     "⭐ {qty} Stars = <b>{total}</b>\n\nQabul qiluvchi Telegram @username ni yuboring:", ("qty", "total")),
    ("stars_confirm", "stars", "Stars: tasdiqlash",
     "🧾 <b>Buyurtmani tasdiqlang</b>\n\n⭐ {qty} Stars\n👤 {target}\n💰 Jami: <b>{total}</b>\n💳 Balansingiz: {balance}{warn}", ("qty", "target", "total", "warn")),
    ("stars_done", "stars", "Stars: buyurtma qabul qilindi",
     "✅ <b>Buyurtma #{oid} qabul qilindi</b>\n⭐ {qty} Stars → {target}\n💰 {price}\n\nAdmin tez orada yetkazib beradi.", ("oid", "qty", "target", "price")),
    # ---- raqam ----
    ("number_menu", "number", "Raqam: xizmat tanlash", "📞 <b>Raqam olish</b>\nXizmatni tanlang:", ()),
    ("number_unavailable", "number", "Raqamlar mavjud emas", "📞 Raqamlar hozircha mavjud emas.", ()),
    ("number_countries", "number", "Raqam: davlat tanlash", "🌍 <b>Davlatni tanlang</b>\nNarxlar so'mda:", ()),
    ("number_confirm", "number", "Raqam: tasdiqlash",
     "📞 <b>{service} · {country}</b>\n💰 Narx: <b>{price}</b>\n💳 Balansingiz: {balance}\n\n{note}", ("service", "country", "price", "note")),
    ("number_note_tg", "number", "Raqam: Telegram ogohlantirishi",
     "⚠️ <b>Telegram raqamini bekor qilib bo'lmaydi va pul qaytarilmaydi.</b> Raqam bilan norasmiy Telegram ilovasidan kiring. Kod 120 daqiqa ichida keladi.", ()),
    ("number_note_sms", "number", "Raqam: SMS izohi", "SMS kelmasa, pul avtomatik qaytadi.", ()),
    ("number_done", "number", "Raqam olindi",
     "✅ <b>Raqam olindi</b>\n📞 <code>{phone}</code>\n\nKod kelishi bilan sizga xabar yuboraman. Holatni «📊 Buyurtmalar» da ham ko'rasiz.", ("phone",)),
    ("number_cancel_ok", "number", "Raqam bekor qilindi", "✅ Raqam bekor qilindi, pul balansingizga qaytarildi.", ()),
    # ---- NFT ----
    ("nft_menu", "nft", "NFT ijara: bosh menyu",
     "🖼 <b>NFT ijara</b>\nTelegram NFT gift, username va +888 raqamlarni kunlik ijaraga oling.\nNarxlar so'mda, kunlik.", ()),
    ("nft_unavailable", "nft", "NFT ijara mavjud emas", "🖼 NFT ijara hozircha mavjud emas.", ()),
    ("nft_rent_confirm", "nft", "NFT: ijarani tasdiqlash",
     "🧾 <b>Ijarani tasdiqlang</b>\n\n🖼 {item}\n📅 {days} kun\n💰 Jami: <b>{total}</b>\n💳 Balansingiz: {balance}\n\nℹ️ Boshlangan ijarani bekor qilib bo'lmaydi. Buyurtma bajarilmasa, pul qaytadi.{warn}",
     ("item", "days", "total", "warn")),
    ("nft_rent_done", "nft", "NFT: buyurtma qabul qilindi",
     "✅ <b>Buyurtma #{oid} qabul qilindi</b>\n{product}\n💰 {price}\n\nIjara odatda 1–2 daqiqada boshlanadi. Tayyor bo'lganda sizga xabar beraman.", ("oid", "product", "price")),
    ("nft_active", "nft", "NFT: ijara faollashdi",
     "✅ <b>NFT ijara #{oid} faollashdi</b>\n🖼 {item}\n⏳ Tugash: <b>{end}</b>\n\n{howto}\n\n⚠️ Muddat tugagach mahsulot egasiga qaytadi. Kerak bo'lsa, oldindan uzaytiring.", ("oid", "item", "end", "howto")),
    ("nft_howto_link", "nft", "NFT: ulash yo'riqnomasi (gift/username)",
     "🔗 Akkauntga ulash: fragment.com → «Connect TON» → «Copy Link». So'ng «🔗 Ulash» ni bosib havolani yuboring.", ()),
    ("nft_howto_number", "nft", "NFT: raqam yo'riqnomasi",
     "📞 Telegram ilovasida shu raqam bilan kiring. Kod so'ralganda «🔑 Kod olish» tugmasini bosing.", ()),
    ("nft_connect_help", "nft", "NFT: ulash bo'yicha ko'rsatma",
     "🔗 <b>Akkauntga ulash</b>\n1) fragment.com ni oching va Telegram bilan kiring\n2) «Connect TON» → hamyon tanlamang, QR yonidagi «Copy Link» ni bosing\n3) Nusxalangan havolani (<code>tc://...</code>) shu yerga yuboring.\n\nHavola bir necha daqiqa amal qiladi.", ()),
    ("nft_connected", "nft", "NFT: ulandi",
     "✅ <b>Ulandi!</b> Endi Fragment → «My Assets» bo'limida mahsulotni ko'rasiz. Giftni profilingizda «Display on Telegram» orqali ko'rsatasiz.", ()),
    ("nft_code", "nft", "NFT: kirish kodi", "🔑 Kirish kodi: <code>{code}</code>", ("code",)),
    ("nft_extend_ok", "nft", "NFT: uzaytirish yuborildi", "✅ Uzaytirish so'rovi yuborildi. Muddat 1–2 daqiqada yangilanadi.", ()),
    # ---- to'lov ----
    ("topup_ask", "topup", "Hisobni to'ldirish: summa so'rash",
     "💰 <b>Hisob to'ldirish</b>\nSummani yuboring (so'mda, kamida {min}) yoki tugmani tanlang.\nTo'lov kartaga o'tkazma orqali; admin tasdiqlagach balansingizga tushadi.", ("min",)),
    ("topup_num", "topup", "Summa: son emas", "Faqat son yuboring (masalan: 50000).", ()),
    ("topup_pay", "topup", "To'lov ko'rsatmasi (karta)",
     "💳 <b>To'lov #{pid}</b>\n\nQuyidagi kartaga <b>{amount}</b> o'tkazing:\n<code>{card}</code>\n{owner}\n\nO'tkazma izohiga <b>{code}</b> deb yozing. To'lovdan so'ng «To'lov qildim» ni bosib, <b>chek skrinshotini</b> yuboring — admin tekshirib, balansni to'ldiradi.",
     ("pid", "amount", "card", "owner", "code")),
    ("receipt_ask", "topup", "Chek skrinshotini so'rash",
     "📸 <b>To'lov chekining skrinshotini</b> rasm sifatida yuboring.\n(Summa, sana va karta ko'rinib tursin.)", ()),
    ("receipt_bad", "topup", "Chek: rasm emas", "Iltimos, skrinshotni <b>rasm</b> sifatida yuboring.", ()),
    ("receipt_ok", "topup", "Chek qabul qilindi",
     "⏳ <b>Chek qabul qilindi.</b> Admin tekshirib tasdiqlagach, balansingiz to'ldiriladi. Natija haqida xabar beraman.", ()),
    # ---- yordam ----
    ("contact_intro", "support", "Murojaat: kirish",
     "☎️ <b>Murojaat</b>\n\nMuammo yoki savolingizni shu yerga yozing — admin javobini botning o'zida yuboradi. Skrinshot (rasm) ham yuborishingiz mumkin.", ()),
    ("support_ask", "support", "Murojaat: matn so'rash", "✍️ Muammoingizni yozing (rasm ham yuborsangiz bo'ladi):", ()),
    ("support_ok", "support", "Murojaat qabul qilindi", "✅ Murojaatingiz qabul qilindi (#{tid}). Admin javobi shu yerga keladi.", ("tid",)),
    # ---- referal ----
    ("ref_info", "ref", "Referal tizimi",
     "🗣 <b>Referal tizimi</b>\nHar bir yangi do'st uchun <b>{bonus}</b> olasiz.\nTaklif qilinganlar: <b>{count}</b>\n\nSizning havolangiz:\n{link}", ("bonus", "count", "link")),
    ("ref_off", "ref", "Referal o'chiq", "Referal tizimi hozir o'chiq.", ()),
    ("promo_ask", "ref", "Promokod so'rash", "🎁 Promokodni yuboring:", ()),
    ("promo_ok", "ref", "Promokod qabul qilindi", "🎉 Promokod qabul qilindi! Balansingizga <b>{bonus}</b> qo'shildi.", ("bonus",)),
    # ---- baholash ----
    ("rate_prompt", "rating", "Baholash so'rovi", "⭐ <b>Buyurtma #{oid}</b> bajarildi. Xizmatimizni baholang (majburiy emas):", ("oid",)),
    ("rate_comment", "rating", "Izoh so'rash", "{stars} Rahmat! Izoh yozmoqchimisiz? Matnni yuboring yoki o'tkazib yuboring.", ("stars",)),
    ("rate_thanks", "rating", "Baho uchun rahmat", "🙏 Rahmat! Fikringiz qabul qilindi.", ()),
    # ---- bildirishnomalar ----
    ("n_approved", "notify", "To'lov tasdiqlandi", "✅ To'lov #{pid} tasdiqlandi. Balansingizga {amount} qo'shildi.", ("pid", "amount")),
    ("n_rejected", "notify", "To'lov rad etildi", "❌ To'lov #{pid} rad etildi. Savollar bo'lsa, yordam xizmatiga yozing.", ("pid",)),
    ("n_order_done", "notify", "Buyurtma bajarildi", "✅ Buyurtma #{oid} bajarildi: {product}", ("oid", "product")),
    ("n_order_canceled", "notify", "Buyurtma bekor qilindi", "❌ Buyurtma #{oid} bekor qilindi. {amount} balansga qaytarildi.", ("oid", "amount")),
    ("n_order_partial", "notify", "Buyurtma qisman bajarildi", "⚠️ Buyurtma #{oid} qisman bajarildi. {amount} qaytarildi.", ("oid", "amount")),
    ("n_number_code", "notify", "Raqam uchun kod keldi", "📩 Raqam #{oid} uchun kod keldi: {code}", ("oid", "code")),
    ("n_number_canceled", "notify", "Raqam bekor bo'ldi", "❌ Raqam #{oid} bekor bo'ldi. {amount} qaytarildi.", ("oid", "amount")),
    ("n_gift_sent", "notify", "Gift yuborildi", "🎁 <b>Gift yuborildi!</b>\n{product} → {target}", ("product", "target")),
    ("n_ref_joined", "notify", "Referal: yangi do'st", "👥 Sizning havolangiz orqali yangi do'st keldi! Balansingizga {bonus} qo'shildi.", ("bonus",)),
    ("n_ticket_answer", "notify", "Admin javobi (murojaat)",
     "📩 <b>Admin javobi</b> (murojaat #{tid})\n\n{text}\n\nYana savolingiz bo'lsa, «☎️ Murojaat» tugmasidan yozing.", ("tid", "text")),
]
MSG = {m[0]: m for m in MESSAGES}
SAMPLE = {"orders_count": "5", "list": "#12 · Premium · 20 000 so'm", "product": "Instagram layk", "min": "10", "max": "1000", "details": "📦 Mahsulot\n🔗 https://...\n",
          "total": "7 200 so'm", "warn": "", "oid": "123", "price": "7 200 so'm", "tail": "Buyurtma bajarilmoqda.", "target": "@username", "person": "Ali Valiyev",
          "handle": "@ali", "summary": "(buyurtma xulosasi)", "why": "topilmadi", "qty": "100", "service": "Telegram", "country": "Bangladesh", "note": "SMS kelmasa, pul qaytadi.",
          "phone": "+8801700000000", "item": "Plush Pepe #11", "days": "3", "end": "01.01.2027 12:00", "howto": "(yo'riqnoma)", "code": "12345", "pid": "55",
          "amount": "50 000 so'm", "card": "8600 1234 5678 9012", "owner": "ISMOIL", "tid": "7", "bonus": "100 so'm", "count": "3", "link": "https://t.me/bot?start=ref_1",
          "stars": "⭐⭐⭐⭐⭐", "text": "Javob matni", "price_": ""}

MENU = [  # kalit, standart nom, standart rang, keng (alohida qatorda)
    ("order", "📁 Buyurtma berish", "success", False), ("number", "📞 Raqam olish", "success", False),
    ("orders", "📊 Buyurtmalar", "success", False), ("account", "💵 Mening hisobim", "success", False),
    ("ref", "🗣 Referal tizimi", "success", False), ("topup", "💰 Hisob to'ldirish", "success", False),
    ("nft", "🖼 NFT ijara", "success", True), ("rating", "🏆 Reyting", "success", False),
    ("reviews", "⭐ Izohlar", "success", False), ("contact", "☎️ Murojaat", "danger", False),
    ("guide", "📚 Qo'llanma", "danger", False),
]
ADMIN_BTN = ("admin", "⚙️ Boshqaruv", "primary", True)
MENU_ALL = {m[0]: m for m in MENU + [ADMIN_BTN]}
DEFAULT_ORDER = [m[0] for m in MENU]

INLINE_LABELS = [
    "❌ Bekor qilish", "✅ Tekshirish", "🎁 Promokod kiritish", "✍️ Xabar yozish", "📜 Offerta", "🔑 Kod olish", "🔗 Ulash",
    "⏳ Uzaytirish", "⬅️ NFT ijara", "✅ Ijaraga olish", "⬅️ Orqaga", "✅ Uzaytirish", "🔎 Qidirish", "🔢 Boshqa kun", "⬅️ Ijara",
    "⏭ O'tkazib yuborish", "📸 Instagram", "✈️ Telegram", "🎵 TikTok", "🌐 Boshqa SMM", "⭐ Stars", "💎 Premium", "🎁 Gift",
    "✅ Tasdiqlash", "❌ Bekor", "🔍 Tekshirish", "✏️ Boshqa username", "⬅️ Menyu", "🛒 Buyurtma berish", "✅ Sotib olish", "✅ To'lov qildim",
]
INLINE_STYLE_DEFAULT = {'✅ Tasdiqlash': 'success', '❌ Bekor qilish': 'danger', '✅ Tekshirish': 'success', '✍️ Xabar yozish': 'success', '🔑 Kod olish': 'success', '🔗 Ulash': 'success', '✅ Ijaraga olish': 'success', '✅ Uzaytirish': 'success', '❌ Bekor': 'danger', '🔍 Tekshirish': 'success', '🛒 Buyurtma berish': 'success', '✅ Sotib olish': 'success', "✅ To'lov qildim": 'success'}
STYLES = [("success", "🟢 Yashil"), ("danger", "🔴 Qizil"), ("primary", "🔵 Ko'k"), ("none", "⚪ Standart")]
STYLE_DOT = {"success": "🟢", "danger": "🔴", "primary": "🔵", "none": "⚪", None: "⚪"}

_cache = {"texts": None, "buttons": None, "inline": None}


def invalidate():
    for k in _cache:
        _cache[k] = None


def money(n) -> str:
    return f"{int(n):,}".replace(",", " ") + " so'm"


def _load(name, sql, keyf):
    if _cache[name] is None:
        try:
            _cache[name] = {keyf(r): r for r in db.q(sql)}
        except Exception:
            return {}
    return _cache[name]


def _texts():
    return _load("texts", "SELECT key, value FROM design_texts", lambda r: r["key"])


def _buttons():
    return _load("buttons", "SELECT key, label, style, icon FROM design_buttons", lambda r: r["key"])


def _inline():
    return _load("inline", "SELECT src, label, style, icon FROM design_inline", lambda r: r["src"])


# ---------------- matnlar ----------------
def gvars(uid=None) -> dict:
    u = db.one("SELECT * FROM users WHERE id=?", (uid,)) if uid else None
    now = datetime.now(TZ)
    return {
        "id": u["id"] if u else "—",
        "name": html.escape(u["first_name"] or "") if u else "—",
        "username": ("@" + html.escape(u["username"])) if (u and u["username"]) else "—",
        "balance": money(u["balance"]) if u else "—",
        "date": now.strftime("%d.%m.%Y"), "time": now.strftime("%H:%M"),
    }


def fill(tpl: str, values: dict) -> str:
    """{o'zgaruvchi} larni almashtiradi; noma'lumlari o'zgarishsiz qoladi (xato bermaydi)."""
    return re.sub(r"\{(\w+)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), tpl)


def current(key: str) -> str:
    row = _texts().get(key)
    return row["value"] if row and row["value"] else MSG[key][3]


def is_changed(key: str) -> bool:
    row = _texts().get(key)
    return bool(row and row["value"] and row["value"] != MSG[key][3])


def premium_on() -> bool:
    return db.get_setting("premium_emoji", "0") == "1"


def _premium(text: str) -> str:
    if premium_on():
        return text
    return re.sub(r'<tg-emoji emoji-id="[^"]*">(.*?)</tg-emoji>', r"\1", text, flags=re.S)


def tx(key: str, uid=None, **kw) -> str:
    """Xabar matnini oladi: bazadagi tahrir yoki standart; o'zgaruvchilar almashtiriladi."""
    vals = gvars(uid)
    vals.update({k: v for k, v in kw.items()})
    return _premium(fill(current(key), vals))


def render_template(key: str, tpl: str, uid=None) -> str:
    vals = gvars(uid)
    vals.update(SAMPLE)
    return _premium(fill(tpl, vals))


ALLOWED_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre", "tg-spoiler", "tg-emoji", "blockquote"}


def validate_html(text: str):
    """Telegram HTML uchun tekshiruv. Xato bo'lsa — sababi, aks holda None."""
    if not text.strip():
        return "Matn bo'sh"
    if len(text) > 3500:
        return "Matn juda uzun (3500 belgigacha)"
    stack = []
    for m in re.finditer(r"<(/?)([A-Za-z][A-Za-z0-9-]*)([^>]*)>", text):
        closing, tag = m.group(1), m.group(2).lower()
        if tag not in ALLOWED_TAGS:
            return f"«&lt;{tag}&gt;» tegi ruxsat etilmagan (b, i, u, s, code, pre, a, tg-emoji, blockquote mumkin)"
        if closing:
            if not stack or stack[-1] != tag:
                return f"«&lt;/{tag}&gt;» noto'g'ri joyda yopilgan"
            stack.pop()
        else:
            stack.append(tag)
    if stack:
        return f"«&lt;{stack[-1]}&gt;» tegi yopilmagan"
    stripped = re.sub(r"<[^>]*>", "", text)
    if re.search(r"<", stripped) or re.search(r"&(?!(amp|lt|gt|quot|#\d+|#x[0-9a-fA-F]+);)", stripped):
        return "Yolg'iz «&lt;» yoki «&amp;» belgisi bor. Ularni «&amp;lt;» / «&amp;amp;» deb yozing"
    return None


def search_messages(q: str, limit: int = 12) -> list:
    q = (q or "").strip().lower()
    if not q:
        return []
    out = []
    for key, sec, title, default, _vars in MESSAGES:
        hay = " ".join([key, title, default, current(key)]).lower()
        if q in hay:
            out.append(key)
    return out[:limit]


def save_text(key: str, value: str):
    old = _texts().get(key)
    db.ex("INSERT INTO design_history(kind,key,old,new) VALUES('text',?,?,?)", (key, old["value"] if old else None, value))
    db.ex("INSERT INTO design_texts(key,value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP", (key, value))
    invalidate()


def reset_text(key: str):
    old = _texts().get(key)
    if old:
        db.ex("INSERT INTO design_history(kind,key,old,new) VALUES('text',?,?,NULL)", (key, old["value"]))
        db.ex("DELETE FROM design_texts WHERE key=?", (key,))
        invalidate()


def has_history(kind: str, key: str) -> bool:
    return bool(db.one("SELECT 1 x FROM design_history WHERE kind=? AND key=?", (kind, key)))


def undo(kind: str, key: str) -> bool:
    """Oxirgi o'zgarishni bekor qiladi (oldingi qiymatni qaytaradi)."""
    h = db.one("SELECT * FROM design_history WHERE kind=? AND key=? ORDER BY id DESC LIMIT 1", (kind, key))
    if not h:
        return False
    if kind == "text":
        if h["old"] is None:
            db.ex("DELETE FROM design_texts WHERE key=?", (key,))
        else:
            db.ex("INSERT INTO design_texts(key,value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, h["old"]))
    elif kind in ("menu", "inline"):
        old = json.loads(h["old"]) if h["old"] else None
        tbl, col = ("design_buttons", "key") if kind == "menu" else ("design_inline", "src")
        if old is None:
            db.ex(f"DELETE FROM {tbl} WHERE {col}=?", (key,))
        else:
            db.ex(f"INSERT INTO {tbl}({col},label,style,icon) VALUES(?,?,?,?) ON CONFLICT({col}) DO UPDATE SET label=excluded.label, style=excluded.style, icon=excluded.icon",
                  (key, old.get("label"), old.get("style"), old.get("icon")))
    db.ex("DELETE FROM design_history WHERE id=?", (h["id"],))
    invalidate()
    return True


# ---------------- menyu tugmalari ----------------
def menu_keys() -> list:
    try:
        saved = json.loads(db.get_setting("menu_order", "") or "[]")
    except Exception:
        saved = []
    order = [k for k in saved if k in DEFAULT_ORDER]
    return order + [k for k in DEFAULT_ORDER if k not in order]


def menu_label(key: str) -> str:
    row = _buttons().get(key)
    return row["label"] if row and row["label"] else MENU_ALL[key][1]


def menu_style(key: str):
    row = _buttons().get(key)
    st = row["style"] if row and row["style"] else MENU_ALL[key][2]
    return None if st == "none" else st


def menu_icon(key: str):
    row = _buttons().get(key)
    return row["icon"] if row and row["icon"] else None


def menu_wide(key: str) -> bool:
    return MENU_ALL[key][3]


def menu_match(key: str, text) -> bool:
    """Tugma bosildimi? Joriy nom yoki (agar boshqa tugma band qilmagan bo'lsa) standart nom."""
    if not text:
        return False
    if text == menu_label(key):
        return True
    default = MENU_ALL[key][1]
    return text == default and all(menu_label(k) != default for k in MENU_ALL if k != key)


def _menu_snapshot(key: str):
    row = _buttons().get(key)
    return json.dumps({"label": row["label"], "style": row["style"], "icon": row["icon"]}) if row else None


def _menu_upsert(key: str, **fields):
    old = _menu_snapshot(key)
    db.ex("INSERT INTO design_history(kind,key,old,new) VALUES('menu',?,?,NULL)", (key, old))
    cur = _buttons().get(key) or {}
    vals = {"label": cur.get("label"), "style": cur.get("style"), "icon": cur.get("icon")}
    vals.update(fields)
    db.ex("INSERT INTO design_buttons(key,label,style,icon) VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET label=excluded.label, style=excluded.style, icon=excluded.icon",
          (key, vals["label"], vals["style"], vals["icon"]))
    invalidate()


def label_taken(label: str, except_key: str = "") -> bool:
    return any(menu_label(k) == label for k in MENU_ALL if k != except_key)


def set_menu_label(key: str, label: str):
    _menu_upsert(key, label=label)


def set_menu_style(key: str, style: str):
    _menu_upsert(key, style=style)


def set_menu_icon(key: str, icon):
    _menu_upsert(key, icon=icon)


def next_style(current_style):
    keys = [s[0] for s in STYLES]
    cur = current_style or "none"
    return keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0]


def move_menu(key: str, delta: int) -> bool:
    order = menu_keys()
    i = order.index(key)
    j = i + delta
    if j < 0 or j >= len(order):
        return False
    order[i], order[j] = order[j], order[i]
    db.set_setting("menu_order", json.dumps(order))
    return True


def reset_menu_button(key: str):
    if key in _buttons():
        db.ex("INSERT INTO design_history(kind,key,old,new) VALUES('menu',?,?,NULL)", (key, _menu_snapshot(key)))
        db.ex("DELETE FROM design_buttons WHERE key=?", (key,))
        invalidate()


# ---------------- inline tugmalar ----------------
def inline_for(src: str, default_style=None):
    """(yorliq, rang, ikonka) — bazadagi tahrir bilan."""
    row = _inline().get(src)
    if not row:
        return src, default_style, None
    st = row["style"] if row["style"] else default_style
    return (row["label"] or src), (None if st == "none" else st), row["icon"]


def inline_current_style(src: str):
    """Tugmaning hozirgi rangi: bazadagi tahrir yoki standart."""
    row = _inline().get(src)
    if row and row["style"]:
        return None if row["style"] == "none" else row["style"]
    return INLINE_STYLE_DEFAULT.get(src)


def _inline_upsert(src: str, **fields):
    row = _inline().get(src)
    old = json.dumps({"label": row["label"], "style": row["style"], "icon": row["icon"]}) if row else None
    db.ex("INSERT INTO design_history(kind,key,old,new) VALUES('inline',?,?,NULL)", (src, old))
    cur = row or {}
    vals = {"label": cur.get("label"), "style": cur.get("style"), "icon": cur.get("icon")}
    vals.update(fields)
    db.ex("INSERT INTO design_inline(src,label,style,icon) VALUES(?,?,?,?) ON CONFLICT(src) DO UPDATE SET label=excluded.label, style=excluded.style, icon=excluded.icon",
          (src, vals["label"], vals["style"], vals["icon"]))
    invalidate()


def set_inline_label(src: str, label: str):
    _inline_upsert(src, label=label)


def set_inline_style(src: str, style: str):
    _inline_upsert(src, style=style)


def set_inline_icon(src: str, icon):
    _inline_upsert(src, icon=icon)


def reset_inline(src: str):
    row = _inline().get(src)
    if row:
        db.ex("INSERT INTO design_history(kind,key,old,new) VALUES('inline',?,?,NULL)",
              (src, json.dumps({"label": row["label"], "style": row["style"], "icon": row["icon"]})))
        db.ex("DELETE FROM design_inline WHERE src=?", (src,))
        invalidate()


# ---------------- hammasini tiklash ----------------
def reset_all():
    for t in ("design_texts", "design_buttons", "design_inline", "design_history"):
        db.ex(f"DELETE FROM {t}")
    db.ex("DELETE FROM settings WHERE key IN ('menu_order','premium_emoji')")
    invalidate()


def stats() -> dict:
    return {"texts": len(_texts()), "buttons": len(_buttons()), "inline": len(_inline()),
            "order": db.get_setting("menu_order", "") not in ("", "[]")}
