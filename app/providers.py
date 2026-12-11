"""Tashqi xizmatlar: SMM panel (standart v2 API) va 5sim (virtual raqamlar)."""
import httpx
from . import config, db


class ProviderError(Exception):
    def __init__(self, msg, data=None):
        super().__init__(msg)
        self.data = data or {}


def log_api(name: str, ok: bool, detail=""):
    db.ex("INSERT INTO api_log(name,ok,detail) VALUES(?,?,?)", (name, 1 if ok else 0, str(detail)[:300]))
    db.ex("DELETE FROM api_log WHERE id < (SELECT MAX(id)-300 FROM api_log)")


class SMM:
    @property
    def configured(self) -> bool:
        return bool(config.SMM_API_URL and config.SMM_API_KEY)

    async def call(self, **params):
        if not self.configured:
            raise ProviderError("SMM API ulanmagan")
        try:
            async with httpx.AsyncClient(timeout=40) as c:
                r = await c.post(config.SMM_API_URL, data={"key": config.SMM_API_KEY, **params})
            data = r.json()
        except Exception as e:
            log_api("smm", False, e)
            raise ProviderError("SMM API bilan aloqa xatosi")
        if isinstance(data, dict) and data.get("error"):
            log_api("smm", False, data["error"])
            raise ProviderError(str(data["error"]))
        log_api("smm", True, params.get("action"))
        return data

    async def services(self):
        return await self.call(action="services")

    async def add(self, service, link, quantity):
        d = await self.call(action="add", service=service, link=link, quantity=quantity)
        if not d.get("order"):
            raise ProviderError("Buyurtma ID qaytmadi")
        return str(d["order"])

    async def status(self, order_id):
        return await self.call(action="status", order=order_id)

    async def balance(self):
        return await self.call(action="balance")


class FiveSim:
    base = "https://5sim.net/v1"

    @property
    def configured(self) -> bool:
        return bool(config.FIVESIM_API_KEY)

    async def get(self, path, auth=True):
        headers = {"Accept": "application/json"}
        if auth:
            if not self.configured:
                raise ProviderError("Raqamlar API ulanmagan")
            headers["Authorization"] = "Bearer " + config.FIVESIM_API_KEY
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.get(self.base + path, headers=headers)
            if r.status_code != 200:
                log_api("fivesim", False, f"{r.status_code} {r.text[:120]}")
                raise ProviderError(r.text[:120] or f"HTTP {r.status_code}")
            try:
                data = r.json()
            except Exception:
                data = {"raw": r.text}
        except ProviderError:
            raise
        except Exception as e:
            log_api("fivesim", False, e)
            raise ProviderError("Raqamlar API bilan aloqa xatosi")
        log_api("fivesim", True, path.split("?")[0])
        return data

    async def prices(self, product: str):
        """[{country, operator, cost(RUB), count}] — har bir davlat uchun eng arzon mavjud operator."""
        data = await self.get(f"/guest/prices?product={product}", auth=False)
        block = data.get(product, data) if isinstance(data, dict) else {}
        out = []
        for country, ops in (block or {}).items():
            if not isinstance(ops, dict):
                continue
            best = None
            for op, v in ops.items():
                if isinstance(v, dict) and v.get("count", 0) > 0 and v.get("cost"):
                    if best is None or v["cost"] < best["cost"]:
                        best = {"country": country, "operator": op, "cost": float(v["cost"]), "count": int(v["count"])}
            if best:
                out.append(best)
        return sorted(out, key=lambda x: x["cost"])

    async def buy(self, country, operator, product):
        return await self.get(f"/user/buy/activation/{country}/{operator}/{product}")

    async def check(self, oid):
        return await self.get(f"/user/check/{oid}")

    async def cancel(self, oid):
        return await self.get(f"/user/cancel/{oid}")

    async def finish(self, oid):
        return await self.get(f"/user/finish/{oid}")

    async def profile(self):
        return await self.get("/user/profile")


class LockSMM:
    """locksmm.uz — virtual raqamlar (Telegram + boshqa tarmoqlar). Narxlar so'mda."""

    @property
    def configured(self) -> bool:
        return bool(config.LOCKSMM_API_KEY)

    async def call(self, action, **params):
        if not self.configured:
            raise ProviderError("LockSMM API ulanmagan")
        try:
            async with httpx.AsyncClient(timeout=65) as c:
                r = await c.post(config.LOCKSMM_API_URL, data={"key": config.LOCKSMM_API_KEY, "action": action, **params})
            data = r.json()
        except Exception as e:
            log_api("locksmm", False, e)
            raise ProviderError("LockSMM bilan aloqa xatosi")
        if not isinstance(data, dict):
            raise ProviderError("LockSMM noto'g'ri javob qaytardi")
        if data.get("status") != "ok":
            msg = str(data.get("error") or "Noma'lum xato")
            # "SMS kodi hali kelmadi" — oddiy holat, xato sifatida yozmaymiz
            if "hali kelmadi" not in msg:
                log_api("locksmm", False, f"{action}: {msg}")
            raise ProviderError(msg, data)
        log_api("locksmm", True, action)
        return data

    async def networks(self):
        return (await self.call("networks")).get("networks", [])

    async def listing(self, network: str, ntype: str):
        d = await (self.call("countries") if ntype == "telegram" else self.call("prices", network=network))
        out = []
        for c in d.get("countries", []):
            try:
                out.append({"code": str(c["code"]), "name": c.get("name") or str(c["code"]),
                            "price": int(c["price"]), "count": c.get("count")})
            except (KeyError, ValueError, TypeError):
                continue
        return out

    async def buy(self, network: str, ntype: str, code: str, max_price: int):
        if ntype == "telegram":
            return await self.call("getnum", code=code, max_price=max_price)
        return await self.call("buy", network=network, code=code, max_price=max_price)

    async def status(self, oid):
        return await self.call("status", id=oid)

    async def cancel(self, oid):
        return await self.call("cancel", id=oid)

    async def balance(self):
        return await self.call("balance")


class RentZone:
    """rentzone.uz — Telegram NFT (gift, username, +888 raqam) kunlik ijarasi. Narxlar so'mda."""

    @property
    def configured(self) -> bool:
        return bool(config.RENTZONE_API_KEY)

    async def call(self, action, **params):
        if not self.configured:
            raise ProviderError("RentZone API ulanmagan")
        body = {"key": config.RENTZONE_API_KEY, "action": action, "lang": "uz"}
        body.update({k: v for k, v in params.items() if v is not None})
        try:
            async with httpx.AsyncClient(timeout=45) as c:
                r = await c.post(config.RENTZONE_API_URL, data=body)
            data = r.json()
        except Exception as e:
            log_api("rentzone", False, e)
            raise ProviderError("RentZone bilan aloqa xatosi", {"code": "network"})
        if not isinstance(data, dict):
            raise ProviderError("RentZone noto'g'ri javob qaytardi", {"code": "network"})
        if "error" in data:
            log_api("rentzone", False, f"{action}: {data.get('code')} {data.get('error')}")
            raise ProviderError(str(data["error"]), data)
        log_api("rentzone", True, action)
        return data

    async def balance(self):
        return await self.call("balance")

    async def categories(self):
        return (await self.call("categories")).get("categories", [])

    async def items(self, **f):
        return await self.call("items", **f)

    async def item(self, id):
        return (await self.call("item", id=id)).get("item", {})

    async def price(self, days, id=None, order=None):
        return await self.call("price", id=id, order=order, days=days)

    async def rent(self, id, days, max_price):
        return await self.call("rent", id=id, days=days, max_price=max_price)

    async def status(self, order):
        return (await self.call("status", order=order)).get("order", {})

    async def connect(self, order, link):
        return await self.call("connect", order=order, link=link)

    async def code(self, order):
        return await self.call("code", order=order)

    async def extend(self, order, days, max_price):
        return await self.call("extend", order=order, days=days, max_price=max_price)


smm = SMM()
fivesim = FiveSim()
locksmm = LockSMM()
rentzone = RentZone()
