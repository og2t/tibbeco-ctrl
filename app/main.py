"""Web app and API for price-aware floor heating."""

import asyncio
import html
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, planner
from .controller import Controller
from .ebeco import EbecoClient, MockEbecoClient
from .prices import ElprisetPrices, MockPrices, PriceError, TibberPrices

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"


def load_env_file(path: Path):
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


load_env_file(ROOT / "tibbeco.env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Stockholm"))
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)


def make_ebeco():
    if os.environ.get("EBECO_MOCK") == "1":
        return MockEbecoClient()
    return EbecoClient(os.environ["EBECO_USERNAME"], os.environ["EBECO_PASSWORD"])


def make_prices():
    source = os.environ.get("PRICE_SOURCE", "tibber")
    if source == "mock":
        return MockPrices()
    if source == "elpriset":
        return ElprisetPrices(os.environ.get("ELPRIS_AREA", "SE3"))
    return TibberPrices(
        client_id=os.environ["TIBBER_CLIENT_ID"],
        client_secret=os.environ.get("TIBBER_CLIENT_SECRET", ""),
        redirect_uri=os.environ.get("TIBBER_REDIRECT_URI", "http://localhost:8080/tibber/callback"),
        home_id=os.environ.get("TIBBER_HOME_ID", ""),
        token_file=DATA / "tibber_tokens.json",
    )


def build_stamp() -> str:
    f = Path(__file__).resolve().parent / "BUILD"
    if f.exists():
        return f.read_text().strip()
    newest = max(p.stat().st_mtime for p in Path(__file__).resolve().parent.rglob("*") if p.is_file())
    return datetime.fromtimestamp(newest, TZ).strftime("%Y-%m-%d %H:%M")


BUILD = build_stamp()

ctl = Controller(make_ebeco(), make_prices(), DATA, TZ)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(ctl.run())
    yield
    task.cancel()
    await ctl.ebeco.close()


security = HTTPBasic(auto_error=False)


def check_auth(creds: HTTPBasicCredentials | None = Depends(security)):
    pw = os.environ.get("APP_PASSWORD")
    if not pw:
        return
    if creds is None or not secrets.compare_digest(creds.password.encode(), pw.encode()):
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


app = FastAPI(lifespan=lifespan, dependencies=[Depends(check_auth)])
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def same_origin_only(request, call_next):
    # Block other websites from changing state through the visitor's browser.
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        if site in ("cross-site", "same-site") or (origin and origin.split("://", 1)[-1] != host):
            return PlainTextResponse("Cross-site request blocked", 403)
    return await call_next(request)


@app.middleware("http")
async def no_stale_cache(request, call_next):
    # Browsers revalidate via ETag, so a deploy shows up on the next reload.
    resp = await call_next(request)
    resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript")


@app.get("/api/state")
def get_state():
    now = ctl.now()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    planned = [s for s in ctl.planned() if datetime.fromisoformat(s["end"]) > day0]
    dev = ctl.device or {}
    return {
        "now": now.isoformat(),
        "version": __version__,
        "build": BUILD,
        "device": ctl.device,
        "devices": [{"id": d["id"], "name": d.get("displayName")} for d in ctl.devices],
        "desired": ctl.desired(now),
        "settings": ctl.state["settings"],
        "override": ctl.state["override"],
        "slots": planned,
        "summary": planner.day_summary(planned, TZ, dev.get("installedEffect"),
                                       [s for s in ctl.regular() if datetime.fromisoformat(s["end"]) > day0]),
        "month": month_savings(now),
        "window_costs": planner.window_costs(planned, ctl.state["settings"], TZ, dev.get("installedEffect")),
        "currency": getattr(ctl.prices, "currency", None) or ctl.state.get("currency") or os.environ.get("CURRENCY", "SEK"),
        "price_source": ctl.prices.name,
        "price_connected": ctl.prices.connected,
        "errors": ctl.errors,
        "log": ctl.state["log"][:30],
        "temps": [r for r in ctl.state["temps"] if datetime.fromisoformat(r["t"]) >= day0],
    }


def month_savings(now: datetime) -> dict:
    """Saved this calendar month versus the regular schedule, from the daily history."""
    month = now.strftime("%Y-%m")
    days = [v for d, v in ctl.state["history"].items() if d.startswith(month)]
    return {"saved": round(sum(v["regular"] - v["planned"] for v in days), 2),
            "regular": round(sum(v["regular"] for v in days), 2), "days": len(days)}


class Window(BaseModel):
    start: str = Field(pattern=r"^\d\d:\d\d$")
    end: str = Field(pattern=r"^\d\d:\d\d$")


class Settings(BaseModel):
    auto: bool
    comfort_temp: float = Field(ge=5, le=35)
    eco_temp: float = Field(ge=5, le=35)
    heat_hours: float = Field(ge=0, le=24)
    block_hours: int = Field(ge=1, le=24)
    cheap_price: float | None = None
    max_price: float | None = None
    comfort_windows: list[Window] = []
    warmup_minutes: int = Field(default=30, ge=0, le=240)
    device_id: int | None = None


@app.put("/api/settings")
def put_settings(s: Settings):
    ctl.state["settings"] = s.model_dump()
    ctl.note("Settings changed")
    ctl.save()
    ctl.poke()
    return {"ok": True}


class Override(BaseModel):
    mode: str = Field(pattern="^(comfort|eco|off)$")
    hours: float | None = Field(default=None, gt=0, le=24 * 14)


@app.post("/api/override")
def post_override(o: Override):
    now = ctl.now()
    if o.hours:
        until = now + timedelta(hours=o.hours)
    elif o.mode == "off":
        until = None  # Off stays until Schedule is tapped, for holidays
    elif o.mode == "eco":
        until = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)  # skip the rest of today
    else:
        until = ctl.next_change(now) or now + timedelta(hours=2)
    ctl.state["override"] = {"mode": o.mode, "until": until.isoformat() if until else None}
    ctl.note(f"Manual {o.mode}" + (f" until {until:%a %H:%M}" if until else " until Schedule"))
    ctl.save()
    ctl.poke()
    return {"ok": True}


@app.delete("/api/override")
def delete_override():
    ctl.state["override"] = None
    ctl.note("Back to schedule")
    ctl.save()
    ctl.poke()
    return {"ok": True}


@app.post("/api/refresh")
async def refresh():
    now = ctl.now()
    await ctl._refresh_prices(now, force=True)
    await ctl._read_device(now, force=True)
    ctl.save()
    return {"ok": True}


# ---- Tibber login (OAuth2 + PKCE) ----

def tibber() -> TibberPrices:
    if not isinstance(ctl.prices, TibberPrices):
        raise HTTPException(400, "Price source is not Tibber")
    return ctl.prices


@app.get("/api/tibber/login")
def tibber_login():
    return RedirectResponse(tibber().authorize_url())


@app.get("/tibber/callback")
async def tibber_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return HTMLResponse(f"<p>Tibber login failed: {html.escape(error)}</p><p><a href='/'>Back</a></p>", 400)
    try:
        await tibber().complete_auth(code, state)
    except PriceError as e:
        return HTMLResponse(f"<p>{html.escape(str(e))}</p><p><a href='/'>Back</a></p>", 400)
    ctl.note("Tibber connected")
    ctl._price_tried_at = None
    ctl.poke()
    return RedirectResponse("/")


class PastedUrl(BaseModel):
    url: str


@app.post("/api/tibber/complete")
async def tibber_complete(p: PastedUrl):
    try:
        await tibber().complete_auth_from_url(p.url)
    except PriceError as e:
        raise HTTPException(400, str(e))
    ctl.note("Tibber connected")
    ctl._price_tried_at = None
    ctl.poke()
    return {"ok": True}


@app.post("/api/tibber/disconnect")
def tibber_disconnect():
    tibber().disconnect()
    ctl.note("Tibber disconnected")
    return {"ok": True}

