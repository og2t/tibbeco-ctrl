"""Electricity price sources: Tibber Data API (OAuth2), elprisetjustnu.se, or mock."""

import asyncio
import base64
import hashlib
import json
import logging
import math
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import __version__

log = logging.getLogger(__name__)

USER_AGENT = f"tibbeco-ctrl/{__version__} httpx/{httpx.__version__}"
TIBBER_API = "https://data-api.tibber.com"
TIBBER_AUTHORIZE = "https://thewall.tibber.com/connect/authorize"
TIBBER_TOKEN = "https://thewall.tibber.com/connect/token"
TIBBER_SCOPES = "openid offline_access data-api-user-read data-api-homes-read data-api-prices-read"


class PriceError(Exception):
    pass


def slot(start: datetime, minutes: int, price: float) -> dict:
    return {"start": start.isoformat(), "end": (start + timedelta(minutes=minutes)).isoformat(), "price": price}


class TibberPrices:
    name = "tibber"

    def __init__(self, client_id, client_secret, redirect_uri, home_id, token_file: Path):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.home_id = home_id
        self.token_file = token_file
        self.currency = None
        self._pending: dict[str, str] = {}  # OAuth state -> PKCE verifier
        self._http = httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT})

    # ---- OAuth ----

    @property
    def connected(self) -> bool:
        return self.token_file.exists()

    def authorize_url(self) -> str:
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        self._pending[state] = verifier
        return TIBBER_AUTHORIZE + "?" + urlencode({
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": TIBBER_SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })

    async def complete_auth(self, code: str, state: str):
        verifier = self._pending.pop(state, None)
        if verifier is None:
            raise PriceError("Unknown or expired login attempt; start the Tibber login again")
        await self._token_request({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": verifier,
        })

    async def complete_auth_from_url(self, url: str):
        q = parse_qs(urlparse(url.strip()).query)
        if "error" in q:
            raise PriceError(f"Tibber refused the login: {q['error'][0]}")
        if "code" not in q or "state" not in q:
            raise PriceError("That URL has no code/state parameters")
        await self.complete_auth(q["code"][0], q["state"][0])

    def disconnect(self):
        self.token_file.unlink(missing_ok=True)

    async def _token_request(self, form: dict):
        form["client_id"] = self.client_id
        if self.client_secret:
            form["client_secret"] = self.client_secret
        r = await self._http.post(TIBBER_TOKEN, data=form)
        if r.status_code != 200:
            raise PriceError(f"Tibber token request failed: HTTP {r.status_code} {r.text[:200]}")
        tok = r.json()
        old = self._load_tokens()
        tok["refresh_token"] = tok.get("refresh_token") or old.get("refresh_token")
        tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
        self.token_file.write_text(json.dumps(tok))
        self.token_file.chmod(0o600)

    def _load_tokens(self) -> dict:
        try:
            return json.loads(self.token_file.read_text())
        except (FileNotFoundError, ValueError):
            return {}

    async def _access_token(self) -> str:
        tok = self._load_tokens()
        if not tok:
            raise PriceError("Tibber is not connected yet")
        if time.time() >= tok.get("expires_at", 0):
            if not tok.get("refresh_token"):
                raise PriceError("Tibber session expired; connect again")
            await self._token_request({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
            tok = self._load_tokens()
        return tok["access_token"]

    async def _get(self, url: str, params=None) -> dict:
        for attempt in range(5):
            r = await self._http.get(url, params=params, headers={"Authorization": f"Bearer {await self._access_token()}"})
            if r.status_code == 200:
                return r.json()
            if r.status_code == 401 and attempt == 0:
                tok = self._load_tokens()
                tok["expires_at"] = 0
                self.token_file.write_text(json.dumps(tok))
                continue
            if r.status_code in (429, 500, 502, 503):
                retry_after = r.headers.get("Retry-After", "")
                delay = float(retry_after) if retry_after.isdigit() else secrets.randbelow(1000 * 2**attempt) / 1000
                await asyncio.sleep(min(delay, 60))
                continue
            raise PriceError(f"Tibber HTTP {r.status_code}: {r.text[:200]}")
        raise PriceError("Tibber kept failing; giving up for now")

    # ---- prices ----

    async def homes(self) -> list[dict]:
        return (await self._get(f"{TIBBER_API}/v1/homes"))["homes"]

    async def fetch(self, since: datetime, until: datetime) -> list[dict]:
        if not self.home_id:
            homes = await self.homes()
            if not homes:
                raise PriceError("No homes on this Tibber account")
            self.home_id = homes[0]["id"]
            log.info("Using Tibber home %s (%s)", homes[0]["name"], self.home_id)
        url = f"{TIBBER_API}/v1/homes/{self.home_id}/prices"
        params = {"since": since.isoformat()}
        out = []
        for _ in range(4):
            page = await self._get(url, params)
            self.currency = page.get("currency", self.currency)
            for item in page["items"]:
                c = item["consumption"]
                # Grid fees can vary by time of day, so they count when ranking cheap slots.
                total = float(c["price"]) + float(c.get("thirdPartyPrice") or 0)
                out.append(slot(datetime.fromisoformat(item["time"]), 15, total))
            if not page["items"] or not page.get("next"):
                break
            if datetime.fromisoformat(page["items"][-1]["time"]) + timedelta(minutes=15) >= until:
                break
            url, params = _abs(page["next"]), None
        return out


class ElprisetPrices:
    """Swedish spot prices (no grid fees or tax), free and keyless."""

    name = "elprisetjustnu"
    currency = "SEK"

    def __init__(self, area: str):
        self.area = area
        self._http = httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT})

    connected = True

    async def fetch(self, since: datetime, until: datetime) -> list[dict]:
        out = []
        day = since.date()
        while day <= until.date():
            r = await self._http.get(f"https://www.elprisetjustnu.se/api/v1/prices/{day:%Y}/{day:%m-%d}_{self.area}.json")
            if r.status_code == 404:
                break
            r.raise_for_status()
            for p in r.json():
                start = datetime.fromisoformat(p["time_start"])
                mins = int((datetime.fromisoformat(p["time_end"]) - start).total_seconds() // 60)
                out.append(slot(start, mins, float(p["SEK_per_kWh"])))
            day += timedelta(days=1)
        return out


class MockPrices:
    name = "mock"
    currency = "SEK"
    connected = True

    async def fetch(self, since: datetime, until: datetime) -> list[dict]:
        out, t = [], since
        while t < until:
            h = t.hour + t.minute / 60
            day_shape = 0.6 + 0.5 * math.exp(-((h - 8) ** 2) / 4) + 0.8 * math.exp(-((h - 18) ** 2) / 5)
            out.append(slot(t, 15, round(day_shape + 0.1 * math.sin(t.day * 3 + h), 3)))
            t += timedelta(minutes=15)
        return out


def _abs(link: str) -> str:
    return link if link.startswith("http") else TIBBER_API + link

