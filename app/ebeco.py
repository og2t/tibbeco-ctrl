"""Client for the Ebeco Connect cloud API (EB-Therm 500, Wallflex 500/600)."""

import asyncio
import logging

import httpx

log = logging.getLogger(__name__)

API_URL = "https://ebecoconnect.com/api"
HEADERS = {"Abp.TenantId": "1", "Content-Type": "application/json"}


class EbecoError(Exception):
    pass


class EbecoClient:
    def __init__(self, username: str, password: str):
        self._username = username
        self._password = password
        self._token: str | None = None
        self._http = httpx.AsyncClient(base_url=API_URL, headers=HEADERS, timeout=15)

    async def close(self):
        await self._http.aclose()

    async def _login(self):
        r = await self._http.post(
            "/TokenAuth",
            json={"userNameOrEmailAddress": self._username, "password": self._password},
        )
        if r.status_code != 200:
            raise EbecoError(f"Ebeco login failed: HTTP {r.status_code}")
        self._token = r.json()["result"]["accessToken"]

    async def _request(self, method: str, path: str, **kw):
        # Ebeco allows ~30 requests/min per IP, so retry sparingly and never on 429.
        for attempt in range(3):
            if self._token is None:
                await self._login()
            try:
                r = await self._http.request(
                    method, path, headers={"Authorization": f"Bearer {self._token}"}, **kw
                )
            except httpx.TransportError as e:
                log.warning("Ebeco request failed: %s", e)
                await asyncio.sleep(2)
                continue
            if r.status_code in (200, 201):
                return r.json().get("result")
            if r.status_code == 429:
                raise EbecoError("Ebeco rate limit hit (HTTP 429)")
            if r.status_code in (401, 403):
                self._token = None
                continue
            log.warning("Ebeco HTTP %s on %s", r.status_code, path)
            await asyncio.sleep(2)
        raise EbecoError(f"Ebeco request to {path} failed")

    async def devices(self) -> list[dict]:
        return await self._request("GET", "/services/app/Devices/GetUserDevices/") or []

    async def device(self, device_id: int) -> dict:
        return await self._request(
            "GET", "/services/app/Devices/GetUserDeviceById/", params={"id": device_id}
        )

    async def update(self, device_id: int, **fields):
        """Send powerOn / temperatureSet / selectedProgram changes."""
        await self._request(
            "PUT", "/services/app/Devices/UpdateUserDevice", json={"id": device_id, **fields}
        )


class MockEbecoClient:
    """In-memory thermostat for trying the app without real credentials."""

    def __init__(self):
        self._dev = {
            "id": 1,
            "displayName": "Floor (mock)",
            "powerOn": True,
            "selectedProgram": "Manual",
            "temperatureSet": 22.0,
            "temperatureFloor": 23.4,
            "temperatureRoom": 21.2,
            "relayOn": False,
            "todaysOnMinutes": 95,
            "installedEffect": 800,
            "hasError": False,
        }

    async def close(self):
        pass

    async def devices(self):
        return [dict(self._dev)]

    async def device(self, device_id):
        d = self._dev
        d["relayOn"] = d["powerOn"] and d["temperatureFloor"] < d["temperatureSet"]
        d["temperatureFloor"] = round(d["temperatureFloor"] + (0.3 if d["relayOn"] else -0.15), 1)
        d["temperatureRoom"] = round(d["temperatureRoom"] + (d["temperatureFloor"] - d["temperatureRoom"]) * 0.05, 1)
        return dict(d)

    async def update(self, device_id, **fields):
        self._dev.update(fields)
