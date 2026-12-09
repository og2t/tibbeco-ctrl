from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app import planner

TZ = ZoneInfo("Europe/Stockholm")


def day_slots(prices_by_hour):
    t0 = datetime(2026, 12, 4, tzinfo=TZ)
    return [{"start": (t0 + timedelta(hours=h)).isoformat(),
            "end": (t0 + timedelta(hours=h + 1)).isoformat(), "price": p} for h, p in enumerate(prices_by_hour)]


def base(**kw):
    return {**planner.DEFAULT_SETTINGS, "comfort_windows": [], "warmup_minutes": 0, **kw}


def test_cheapest_hours_per_block():
    prices = [float(h % 6) for h in range(24)]  # cheapest is the first hour of each 6 h block
    out = planner.plan(day_slots(prices), base(heat_hours=4, block_hours=6), TZ)
    assert [i for i, s in enumerate(out) if s["heat"]] == [0, 6, 12, 18]


def test_whole_day_block_picks_global_cheapest():
    prices = [5.0] * 24
    prices[3] = prices[4] = 1.0
    out = planner.plan(day_slots(prices), base(heat_hours=2, block_hours=24), TZ)
    assert [i for i, s in enumerate(out) if s["heat"]] == [3, 4]


def test_window_and_price_limits():
    prices = [1.0] * 24
    prices[7] = 9.0
    prices[20] = 0.1
    out = planner.plan(day_slots(prices), base(heat_hours=0, max_price=5, cheap_price=0.2,
                                               comfort_windows=[{"start": "07:00", "end": "08:00"}]), TZ)
    assert not out[7]["heat"] and out[7]["reason"] == "above max price"
    assert out[20]["heat"] and out[20]["reason"] == "below cheap price"
    assert sum(s["heat"] for s in out) == 1


def test_overnight_window():
    out = planner.plan(day_slots([1.0] * 24), base(heat_hours=0, comfort_windows=[{"start": "22:00", "end": "02:00"}]), TZ)
    assert [i for i, s in enumerate(out) if s["heat"]] == [0, 1, 22, 23]


def test_warmup_before_window():
    out = planner.plan(day_slots([1.0] * 24), base(heat_hours=0, warmup_minutes=60,
                                                   comfort_windows=[{"start": "20:00", "end": "23:00"}]), TZ)
    assert [(i, s["reason"]) for i, s in enumerate(out) if s["heat"]] == [
        (19, "warming up"), (20, "comfort time"), (21, "comfort time"), (22, "comfort time")]


def test_window_costs():
    prices = [1.0] * 24
    prices[21] = 9.0
    s = base(heat_hours=0, max_price=5, warmup_minutes=60, comfort_windows=[{"start": "20:00", "end": "23:00"}])
    out = planner.window_costs(planner.plan(day_slots(prices), s, TZ), s, TZ, 1000)
    assert out == [[{"day": "2026-12-04", "hours": 3.0, "skipped_hours": 1.0, "avg_price": 1.0, "cost": 3.0}]]


def test_savings_against_regular_schedule():
    prices = [1.0] * 24
    prices[20] = 9.0  # one expensive comfort hour gets skipped
    s = base(heat_hours=0, max_price=5, comfort_windows=[{"start": "20:00", "end": "22:00"}])
    planned = planner.plan(day_slots(prices), s, TZ)
    regular = planner.plan(day_slots(prices), planner.regular_settings(s), TZ)
    row = planner.day_summary(planned, TZ, 1000, regular)[0]
    assert row["est_cost"] == 1.0 and row["est_cost_regular"] == 10.0
