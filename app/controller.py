"""Background loop: refresh prices, read the thermostat, apply the plan."""

import asyncio
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import planner

log = logging.getLogger(__name__)

TICK_SECONDS = 60
DEVICE_POLL_MINUTES = 3
PRICE_RETRY_MINUTES = 60
TOMORROW_PUBLISHED_HOUR = 13


class Controller:
    def __init__(self, ebeco, prices, data_dir: Path, tz: ZoneInfo):
        self.ebeco = ebeco
        self.prices = prices
        self.tz = tz
        self.state_file = data_dir / "state.json"
        self.state = self._load()
        self.device: dict | None = None
        self.devices: list[dict] = []
        self.errors: dict[str, str] = {}
        self._device_read_at: datetime | None = None
        self._price_tried_at: datetime | None = None
        self._last_write: tuple[str, datetime] | None = None
        self._target: tuple | None = None  # (powerOn, temperatureSet) the app last wrote
        self._seen: tuple | None = None  # the same pair as last read from the thermostat
        self._wake = asyncio.Event()

    # ---- persistence ----

    def _load(self) -> dict:
        try:
            st = json.loads(self.state_file.read_text())
        except (FileNotFoundError, ValueError):
            st = {}
        st["settings"] = {**planner.DEFAULT_SETTINGS, **st.get("settings", {})}
        st["settings"]["auto"] = True  # the Schedule mode button is the only on/off control now
        st.setdefault("override", None)
        st.setdefault("prices", [])
        st.setdefault("log", [])
        st.setdefault("temps", [])
        st.setdefault("history", {})  # day -> {"planned": cost, "regular": cost}
        return st

    def save(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        tmp.replace(self.state_file)

    def note(self, msg: str):
        log.info(msg)
        self.state["log"] = ([{"t": self.now().isoformat(timespec="seconds"), "msg": msg}] + self.state["log"])[:100]

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def poke(self):
        """Run the loop now (after a settings or override change)."""
        self._wake.set()

    # ---- views ----

    def planned(self) -> list[dict]:
        return planner.plan(self.state["prices"], self.state["settings"], self.tz)

    def regular(self) -> list[dict]:
        return planner.plan(self.state["prices"], planner.regular_settings(self.state["settings"]), self.tz)

    def _record_costs(self, now: datetime):
        """Keep each day's planned and regular-schedule cost, so savings add up over months."""
        power = (self.device or {}).get("installedEffect")
        if not power:
            return
        today = now.date().isoformat()
        hist = self.state["history"]
        for row in planner.day_summary(self.planned(), self.tz, power, self.regular()):
            if not row["complete"] or "est_cost_regular" not in row or row["day"] > today:
                continue
            # Today follows the current settings; earlier days keep what they were planned with.
            if row["day"] == today or row["day"] not in hist:
                hist[row["day"]] = {"planned": row["est_cost"], "regular": row["est_cost_regular"]}
        for day in sorted(hist)[:-400]:
            del hist[day]

    def desired(self, now: datetime) -> dict | None:
        """What the thermostat should be doing now, or None to leave it alone."""
        s, ov = self.state["settings"], self.state["override"]
        if ov and (ov.get("until") is None or datetime.fromisoformat(ov["until"]) > now):
            if ov["mode"] == "off":
                return {"powerOn": False, "why": "manual: off"}
            temp = s["comfort_temp"] if ov["mode"] == "comfort" else s["eco_temp"]
            return {"powerOn": True, "temperatureSet": temp, "why": f"manual: {ov['mode']}"}
        if ov:
            self.state["override"] = None
            self.note("Manual override ended")
        if not s["auto"]:
            return None
        cur = planner.slot_at(self.planned(), now)
        if cur is None:
            # No prices for now: keep the floor comfortable until prices come back.
            return {"powerOn": True, "temperatureSet": s["comfort_temp"], "why": "no price data"}
        temp = s["comfort_temp"] if cur["heat"] else s["eco_temp"]
        why = cur["reason"] or "eco slot"
        return {"powerOn": True, "temperatureSet": temp, "why": why}

    def next_change(self, now: datetime) -> datetime | None:
        """When the plan next switches between comfort and eco, or the end of known prices."""
        future = [p for p in self.planned() if datetime.fromisoformat(p["end"]) > now]
        if not future:
            return None
        for a, b in zip(future, future[1:]):
            if a["heat"] != b["heat"]:
                return datetime.fromisoformat(b["start"])
        return datetime.fromisoformat(future[-1]["end"])

    # ---- loop ----

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception as e:  # keep the loop alive whatever happens
                log.exception("tick failed")
                self.errors["loop"] = str(e)
            self.save()
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), TICK_SECONDS)
            except TimeoutError:
                pass

    async def tick(self):
        now = self.now()
        await self._refresh_prices(now)
        await self._read_device(now)
        await self._apply(now)
        self._record_costs(now)

    def _have_tomorrow(self, now: datetime) -> bool:
        end_tomorrow = (now + timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
        return any(datetime.fromisoformat(p["end"]) >= end_tomorrow for p in self.state["prices"])

    def _have_now(self, now: datetime) -> bool:
        return planner.slot_at(self.state["prices"], now) is not None

    async def _refresh_prices(self, now: datetime, force=False):
        if not self.prices.connected:
            self.errors["prices"] = "Price source not connected"
            return
        need = not self._have_now(now) or (now.hour >= TOMORROW_PUBLISHED_HOUR and not self._have_tomorrow(now))
        recently = self._price_tried_at and now - self._price_tried_at < timedelta(minutes=PRICE_RETRY_MINUTES)
        if not force and (not need or recently):
            return
        self._price_tried_at = now
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            fresh = await self.prices.fetch(day0 - timedelta(days=1), day0 + timedelta(days=2))
        except Exception as e:
            self.errors["prices"] = str(e)
            log.warning("price fetch failed: %s", e)
            return
        self.errors.pop("prices", None)
        self.state["currency"] = getattr(self.prices, "currency", None) or self.state.get("currency")
        merged = {p["start"]: p for p in self.state["prices"]}
        merged.update({p["start"]: p for p in fresh})
        keep_from = day0 - timedelta(days=1)
        self.state["prices"] = sorted(
            (p for p in merged.values() if datetime.fromisoformat(p["start"]) >= keep_from),
            key=lambda p: datetime.fromisoformat(p["start"]),
        )
        self.note(f"Prices updated from {self.prices.name} ({len(fresh)} slots)")

    async def _read_device(self, now: datetime, force=False):
        if not force and self._device_read_at and now - self._device_read_at < timedelta(minutes=DEVICE_POLL_MINUTES):
            return
        self._device_read_at = now
        try:
            if not self.devices:
                self.devices = await self.ebeco.devices()
            dev_id = self.state["settings"]["device_id"] or (self.devices[0]["id"] if self.devices else None)
            if dev_id is None:
                raise RuntimeError("No thermostats on this Ebeco account")
            self.device = await self.ebeco.device(dev_id)
            self._check_outside_change(self.device)
            self._record(now, self.device)
            self.errors.pop("ebeco", None)
        except Exception as e:
            self.errors["ebeco"] = str(e)
            log.warning("thermostat read failed: %s", e)

    def _check_outside_change(self, d: dict):
        """Log when the thermostat moves away from what the app set, after it had settled there."""
        seen = (bool(d.get("powerOn")), float(d.get("temperatureSet", -1)) if d.get("powerOn") else None)
        if self._target and self._seen == self._target and seen != self._target:
            fmt = lambda p: f"{p[1]:g}°" if p[0] else "off"
            self.note(f"Changed outside this app: {fmt(self._seen)} → {fmt(seen)}")
        self._seen = seen

    def _record(self, now: datetime, d: dict):
        """Keep 48 h of thermostat readings for the temperature chart."""
        num = lambda *keys: next((float(d[k]) for k in keys if d.get(k) is not None), None)
        self.state["temps"].append({
            "t": now.isoformat(timespec="seconds"),
            "floor": num("temperatureFloorDecimals", "temperatureFloor"),
            "room": num("temperatureRoomDecimals", "temperatureRoom"),
            "set": num("temperatureSet") if d.get("powerOn") else None,
            "relay": bool(d.get("relayOn")),
            "on": d.get("todaysOnMinutes"),  # thermostat's heater-on minutes since midnight
        })
        cutoff = now - timedelta(hours=48)
        self.state["temps"] = [r for r in self.state["temps"] if datetime.fromisoformat(r["t"]) >= cutoff]

    async def _apply(self, now: datetime):
        want = self.desired(now)
        d = self.device
        if want is None or d is None:
            return
        changes = {}
        if want["powerOn"] and d.get("selectedProgram") != "Manual":
            changes["selectedProgram"] = "Manual"
        if d.get("powerOn") != want["powerOn"]:
            changes["powerOn"] = want["powerOn"]
        if want["powerOn"] and float(d.get("temperatureSet", -1)) != float(want["temperatureSet"]):
            changes["temperatureSet"] = want["temperatureSet"]
            changes["powerOn"] = True
        target = (want["powerOn"], float(want["temperatureSet"]) if want["powerOn"] else None)
        if not changes:
            self._target = target
            return
        # The thermostat takes a while to report a change, so don't resend the same one right away.
        key = json.dumps(changes, sort_keys=True)
        if self._last_write and self._last_write[0] == key and now - self._last_write[1] < timedelta(minutes=10):
            return
        self._last_write = (key, now)
        try:
            if "selectedProgram" in changes:
                await self.ebeco.update(d["id"], selectedProgram=changes.pop("selectedProgram"))
            if changes:
                await self.ebeco.update(d["id"], **changes)
        except Exception as e:
            self.errors["ebeco"] = str(e)
            log.warning("thermostat update failed: %s", e)
            return
        self._target = target
        desc = "off" if not want["powerOn"] else f"{want['temperatureSet']}°"
        self.note(f"Thermostat set to {desc} ({want['why']})")
        d.update({k: v for k, v in want.items() if k != "why"})
        if want["powerOn"]:
            d["selectedProgram"] = "Manual"
