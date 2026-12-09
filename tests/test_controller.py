import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from app.controller import Controller

TZ = ZoneInfo("Europe/Stockholm")


class FakeEbeco:
    def __init__(self):
        self.dev = {"id": 1, "powerOn": True, "selectedProgram": "Manual", "temperatureSet": 19.0}

    async def devices(self):
        return [self.dev]

    async def device(self, _id):
        return dict(self.dev)

    async def update(self, _id, **kw):
        self.dev.update(kw)


class NoPrices:
    connected = False


def test_logs_setpoint_changed_elsewhere(tmp_path):
    eb = FakeEbeco()
    ctl = Controller(eb, NoPrices(), tmp_path, TZ)
    ctl.state["settings"]["eco_temp"] = 19
    ctl.state["override"] = {"mode": "eco", "until": None}
    t = datetime(2026, 12, 9, 12, 0, tzinfo=TZ)

    async def step(minutes):
        now = t.replace(minute=minutes)
        await ctl._read_device(now, force=True)
        await ctl._apply(now)

    asyncio.run(step(0))  # already at eco 19°: nothing to write
    eb.dev["temperatureSet"] = 16.0  # someone else lowers it
    asyncio.run(step(3))
    msgs = [l["msg"] for l in ctl.state["log"]]
    assert "Changed outside this app: 19° → 16°" in msgs
    assert eb.dev["temperatureSet"] == 19.0  # and the app put it back
    asyncio.run(step(6))
    assert sum(m.startswith("Changed outside") for m in [l["msg"] for l in ctl.state["log"]]) == 1
