"""Decide which price slots get comfort heat."""

from collections import defaultdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

DEFAULT_SETTINGS = {
    "auto": True,
    "comfort_temp": 24,
    "eco_temp": 17,
    "heat_hours": 8,
    "block_hours": 6,
    "cheap_price": None,
    "max_price": None,
    "comfort_windows": [{"start": "06:00", "end": "08:00"}],
    "warmup_minutes": 30,
    "device_id": None,
}


def _minutes(s: dict) -> float:
    return (datetime.fromisoformat(s["end"]) - datetime.fromisoformat(s["start"])).total_seconds() / 60


def _in_window(t: datetime, windows: list[dict], lead_min: float = 0) -> bool:
    for w in windows:
        a, b = time.fromisoformat(w["start"]), time.fromisoformat(w["end"])
        # Shift the slot time forward by the lead, so the window effectively starts earlier.
        now = (t + timedelta(minutes=lead_min)).time()
        if (a <= now < b) if a <= b else (now >= a or now < b):
            return True
    return False


def plan(slots: list[dict], settings: dict, tz: ZoneInfo) -> list[dict]:
    """Return slots with heat/reason set; cheapest share of each day-block gets comfort."""
    block_h = max(1, int(settings["block_hours"]))
    blocks = defaultdict(list)
    for s in slots:
        local = datetime.fromisoformat(s["start"]).astimezone(tz)
        blocks[(local.date(), local.hour // block_h)].append(s)

    chosen = set()
    for members in blocks.values():
        block_minutes = sum(_minutes(s) for s in members)
        target = settings["heat_hours"] * 60 * block_minutes / (24 * 60)
        got = 0.0
        for s in sorted(members, key=lambda s: s["price"]):
            if got >= target - 1e-6:
                break
            chosen.add(s["start"])
            got += _minutes(s)

    out = []
    for s in slots:
        local = datetime.fromisoformat(s["start"]).astimezone(tz)
        heat, reason = s["start"] in chosen, "cheapest" if s["start"] in chosen else ""
        if settings.get("cheap_price") is not None and s["price"] <= settings["cheap_price"]:
            heat, reason = True, "below cheap price"
        windows = settings.get("comfort_windows") or []
        if _in_window(local, windows):
            heat, reason = True, "comfort time"
        elif _in_window(local, windows, settings.get("warmup_minutes") or 0):
            heat, reason = True, "warming up"
        # The red line wins over everything, comfort times included.
        if settings.get("max_price") is not None and s["price"] > settings["max_price"]:
            heat, reason = False, "above max price"
        out.append({**s, "heat": heat, "reason": reason})
    return out


def slot_at(planned: list[dict], t: datetime) -> dict | None:
    for s in planned:
        if datetime.fromisoformat(s["start"]) <= t < datetime.fromisoformat(s["end"]):
            return s
    return None


def regular_settings(settings: dict) -> dict:
    """The same comfort times and temperatures with no price control: what a plain thermostat schedule would do."""
    return {**settings, "max_price": None, "cheap_price": None, "heat_hours": 0}


def _by_day(slots: list[dict], tz: ZoneInfo) -> dict:
    days = defaultdict(list)
    for s in slots:
        days[datetime.fromisoformat(s["start"]).astimezone(tz).date().isoformat()].append(s)
    return days


def _heat_cost(slots: list[dict], kw: float) -> float:
    return sum(s["price"] * _minutes(s) / 60 for s in slots if s["heat"]) * kw


def day_summary(planned: list[dict], tz: ZoneInfo, power_w: float | None, regular: list[dict] | None = None) -> list[dict]:
    """Per-day heat hours and estimated cost, versus a regular schedule without price control."""
    days = _by_day(planned, tz)
    reg_days = _by_day(regular or [], tz)
    out = []
    for day, ss in sorted(days.items()):
        heat = [s for s in ss if s["heat"]]
        heat_h = sum(_minutes(s) for s in heat) / 60
        avg = sum(s["price"] * _minutes(s) for s in ss) / sum(_minutes(s) for s in ss)
        row = {"day": day, "heat_hours": round(heat_h, 2), "avg_price": round(avg, 3),
               "complete": sum(_minutes(s) for s in ss) >= 23 * 60}
        if heat:
            row["avg_heat_price"] = round(sum(s["price"] * _minutes(s) for s in heat) / (heat_h * 60), 3)
        if power_w:
            kw = power_w / 1000
            row["est_cost"] = round(_heat_cost(ss, kw), 2)
            if day in reg_days:
                row["est_cost_regular"] = round(_heat_cost(reg_days[day], kw), 2)
        out.append(row)
    return out


def window_costs(planned: list[dict], settings: dict, tz: ZoneInfo, power_w: float | None) -> list[list[dict]]:
    """Per comfort time, per day: heated hours, average price and cost if the heater ran the whole time."""
    lead = settings.get("warmup_minutes") or 0
    out = []
    for w in settings.get("comfort_windows") or []:
        days = defaultdict(lambda: {"heat_min": 0.0, "skip_min": 0.0, "price_min": 0.0})
        for s in planned:
            local = datetime.fromisoformat(s["start"]).astimezone(tz)
            if not (_in_window(local, [w]) or _in_window(local, [w], lead)):
                continue
            d = days[local.date().isoformat()]
            if s["heat"]:
                d["heat_min"] += _minutes(s)
                d["price_min"] += s["price"] * _minutes(s)
            else:
                d["skip_min"] += _minutes(s)
        rows = []
        for day, d in sorted(days.items()):
            row = {"day": day, "hours": round(d["heat_min"] / 60, 2), "skipped_hours": round(d["skip_min"] / 60, 2)}
            if d["heat_min"]:
                row["avg_price"] = round(d["price_min"] / d["heat_min"], 3)
                if power_w:
                    row["cost"] = round(d["price_min"] / 60 * power_w / 1000, 2)
            rows.append(row)
        out.append(rows)
    return out
