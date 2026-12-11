# Ismoil SMM Shop

Telegram bot + Mini App (`/app`) + Admin panel (`/admin`) — bitta server, bitta ma'lumotlar bazasi (SQLite).

## Eng oson ishga tushirish (Railway, ~5 daqiqa)

1. Bu papkani GitHub'ga **private** repo qilib yuklang (`.env` yuklanmaydi, `.gitignore` himoya qiladi).
2. railway.app → **New Project → Deploy from GitHub** → repo'ni tanlang (Dockerfile avtomatik topiladi).
3. **Variables** bo'limiga qo'shing:
   - `BOT_TOKEN` — BotFather tokeni
   - `ADMIN_PASSWORD` — admin paroli (uzun qiling)
   - `SECRET_KEY` — tasodifiy 32+ belgi
   - `ADMIN_IDS` — sizning Telegram ID'ingiz (bildirishnomalar uchun)
4. **Settings → Volumes** → mount path: `/app/data` (bazani saqlab qoladi, bo'lmasa har deployda o'chadi).
5. **Settings → Networking → Generate Domain**. Server qayta ishga tushadi, bot webhook va «Do'kon» menyusini o'zi o'rnatadi.
6. Manzillar:
   - Mini App: `https://<domen>/app`
   - Admin panel: `https://<domen>/admin` (login: `ADMIN_USERNAME`, parol: `ADMIN_PASSWORD`)
   - Bot: botingizga `/start` yuboring.

Boshqa variantlar: **Render** (`render.yaml`, disk uchun pullik plan kerak) yoki **VPS**: `cp .env.example .env`, to'ldiring, `docker compose up -d`, domen + HTTPS (Caddy/nginx) ulang va `PUBLIC_URL` ni yozing.

## Admin paneldan birinchi sozlash

**Narx va sozlamalar**: foyda ustamasi, `1 USD = ... so'm`, `1 RUB = ... so'm`, karta raqami/egasi, yordam username. Kurs kiritilmaguncha SMM va raqam mahsulotlari sotuvga chiqmaydi (taxminiy narx yo'q).

## API'larni keyin ulash (Variables'ga qo'shing)

| Xizmat | O'zgaruvchilar |
|---|---|
| SMM panel (standart v2 API: `services`, `add`, `status`, `balance`) | `SMM_API_URL`, `SMM_API_KEY`, so'ng Mahsulotlar → «SMM xizmatlarini yuklash» |
| Virtual raqamlar (locksmm.uz, tavsiya) | `LOCKSMM_API_KEY` (narxlar so'mda, kurs kerak emas) |
| Virtual raqamlar (5sim, muqobil) | `FIVESIM_API_KEY` |
| AI yordamchi (Claude) | `ANTHROPIC_API_KEY` |

API ulanmagan mahsulot Mini App'da ko'rinmaydi. Narxlar API'dan olinadi, ustama admin paneldan.

## Gift / Premium / Stars

Telegram bunday xizmat uchun ochiq sotuv API'si bermaydi. Avto-yetkazib beruvchi tanlangach, `app/providers.py` ga adapter qo'shiladi. Hozircha: Sozlamalarda «Qo'lda bajariladigan mahsulotlar»ni yoqib, Mahsulotlar bo'limida o'z narxingiz bilan Gift/Premium/Stars qo'shasiz; buyurtma kelganda siz bajarib, holatini «Bajarildi» qilasiz (bekor qilsangiz pul avtomatik qaytadi).

## To'lovlar

Mijoz summa kiritadi → kartangiz ko'rsatiladi → «To'lov qildim» → siz bank ilovasida tekshirib, panelda **Tasdiqlaysiz** → balans avtomatik to'ldiriladi. Balans faqat server orqali, admin tasdig'idan keyin o'zgaradi. Click/Payme kabi avtomatik shlyuz keyin ulanadi (shlyuz ma'lumotlari kerak).

## Xavfsizlik

- Token va kalitlar faqat `.env` / hosting Variables'da. Kodda yo'q.
- Mini App so'rovlari Telegram `initData` imzosi (bot tokeni bilan HMAC) orqali tekshiriladi.
- Admin: imzolangan httpOnly cookie, urinishlar cheklangan. Webhook yo'li va sarlavhasi maxfiy.
- Token chat yoki ommaviy joyda ko'ringan bo'lsa, BotFather'da `/revoke` qilib yangilang.

## LockSMM eslatmalari

- LockSMM xarid qilingan IP'ni eslab qoladi. Railway IP'si o'zgarishi mumkin, shuning uchun LockSMM botida «API Sozlash → IP Cheklovi» ni **o'chiring**.
- Telegram raqamini bekor qilib bo'lmaydi va pul qaytmaydi (LockSMM qoidasi). Boshqa tarmoqlarda SMS kelmasa pul qaytadi.
- Admin paneldagi «Raqamlar ustamasi» faqat raqamlarga ta'sir qiladi.

## Qo'shimcha imkoniyatlar

- **NFT ijara (RentZone):** `RENTZONE_API_KEY`. Narx = RentZone narxi + ustama (admin sozlamalarida, standart 10%).
- **Gift avto-yuborish:** gift botning Stars balansidan to'lanadi (Boshqaruv → Gift holati). Qabul qiluvchi botga kirgan bo'lishi kerak.
- **Dizayn boshqaruvi:** Boshqaruv → 🎨 Dizayn boshqaruvi (matnlar, menyu/inline tugmalar, ranglar, premium emoji). Premium emoji faqat bot egasida Telegram Premium bo'lsa ishlaydi.
- **Xabar yuborish:** Boshqaruv → 📨 Foydalanuvchilarga xabar yuborish (hammaga yoki ID bo'yicha; matn, rasm, video, fayl).
- **Chek skrinshoti** to'ldirishda majburiy; **majburiy obuna** cheksiz kanal; **offerta/qo'llanma** admin tahrirlaydi.
