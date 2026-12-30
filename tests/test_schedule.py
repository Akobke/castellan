import asyncio
import json
import time

import pytest

from castellan.heartbeat import standing_orders
from castellan.providers.base import Health
from castellan.scheduler import next_run, parse_duration
from tests.conftest import wait_state


async def settle(app):
    while app.scheduler._running:
        await asyncio.gather(*app.scheduler._running)


def outbox(app):
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM outbox ORDER BY id")]


def test_times():
    assert parse_duration("1d12h") == 129600
    for bad in ("", "soon", "5 parsecs", "10"):
        with pytest.raises(ValueError):
            parse_duration(bad)
    # 02:30 UTC on 2027-01-01 is still the evening before in New York.
    assert next_run("cron", "0 9 * * *", "America/New_York", 1798770600) == 1798812000
    with pytest.raises(ValueError):
        next_run("cron", "every day", "", 0)


async def test_shell_job_runs_and_reports_changes_only(make_app, tmp_path):
    app = await make_app(start=False)
    source = tmp_path / "value"
    source.write_text("one")
    job = app.scheduler.create("watch", "interval", "1m", "shell", f"cat '{source}'", notify="change")
    for expected in (1, 1, 2):
        app.db.update("jobs", {"id": job["id"]}, next_run=time.time() - 1)
        await app.scheduler.tick()
        await settle(app)
        assert len(outbox(app)) == expected
        if app.scheduler.get(job["id"])["run_count"] == 2:
            source.write_text("two")
    assert app.db.scalar("SELECT COUNT(*) FROM audit WHERE actor='scheduler'") == 3


async def test_reminder_survives_restart_and_fires_once(make_app):
    first = await make_app(start=False)
    job = first.scheduler.create("tea", "delay", "1m", "notify", "Tea is ready")
    first.db.update("jobs", {"id": job["id"]}, next_run=time.time() - 7200)  # due while the host was off
    first.db.close()
    second = await make_app(start=False)
    for _ in range(2):
        await second.scheduler.tick()
        await settle(second)
    assert [m["text"] for m in outbox(second)] == ["Tea is ready"]
    assert not second.scheduler.get(job["id"])["enabled"]


async def test_missed_recurring_runs_are_skipped_not_replayed(make_app):
    app = await make_app(start=False)
    job = app.scheduler.create("nightly", "cron", "0 3 * * *", "shell", "echo ran")
    app.db.update("jobs", {"id": job["id"]}, next_run=time.time() - 5 * 86400)
    await app.scheduler.tick()
    await settle(app)
    row = app.scheduler.get(job["id"])
    assert row["run_count"] == 0 and "missed" in row["last_status"] and row["next_run"] > time.time()


async def test_conditions_expiry_and_limits(make_app):
    app = await make_app(start=False)
    gated = app.scheduler.create("gated", "interval", "1m", "shell", "echo no", condition="exit 1")
    expired = app.scheduler.create("old", "interval", "1m", "shell", "echo no", expires_at=time.time() - 5)
    limited = app.scheduler.create("twice", "interval", "1m", "shell", "echo yes", max_runs=1)
    app.db.execute("UPDATE jobs SET next_run=?", (time.time() - 1,))
    await app.scheduler.tick()
    await settle(app)
    assert app.scheduler.get(gated["id"])["last_status"] == "condition not met"
    assert app.scheduler.get(expired["id"])["last_status"] == "expired"
    assert not app.scheduler.get(limited["id"])["enabled"]
    assert len(outbox(app)) == 1


async def test_task_job_runs_an_agent(make_app):
    app = await make_app(lambda req: "disk is fine")
    job = app.scheduler.create("check", "interval", "1h", "task", "Check the disk")
    await app.scheduler.run_now(job)
    task = app.orchestrator.listing(kinds=("scheduled",))[0]
    await wait_state(app, task["id"], "completed")
    assert outbox(app)[-1]["text"] == "disk is fine"


async def test_heartbeat_does_not_call_a_model_without_instructions(make_app):
    app = await make_app()
    app.configure({"heartbeat.consolidate_hour": 24}, "test")
    report = await app.heartbeat.beat(force_wake=True)
    assert report["wake"] == "no standing instructions" and not app.providers["claude"].calls
    assert standing_orders(app.cfg.read("tasks/standing-instructions.md")) == ""


async def test_heartbeat_wakes_within_budget_and_stays_quiet(make_app):
    app = await make_app(lambda req: "NOTHING")
    app.configure({"heartbeat.consolidate_hour": 24, "heartbeat.max_wakes_per_day": 1}, "test")
    app.heartbeat.file.write_text(app.heartbeat.file.read_text() + "\n- Watch the website\n")
    wake = (await app.heartbeat.beat())["wake"]
    await wait_state(app, wake.split()[1], "completed")
    assert (await app.heartbeat.beat())["wake"] == "not due"
    assert (await app.heartbeat.beat(force_wake=True))["wake"] == "daily wake budget used"
    assert outbox(app) == []


async def test_provider_outage_alerts_once_and_recovery_wakes_work(make_app):
    app = await make_app(start=False)
    app.configure({"heartbeat.consolidate_hour": 24}, "test")
    claude = app.providers["claude"]
    await app.heartbeat.beat()
    task = app.orchestrator.submit("x")
    app.orchestrator.set(task, state="waiting", wait_reason="auth", wake_at=time.time() + 9999)
    claude.state = Health(False, "login expired", "auth")
    await app.heartbeat.beat()
    await app.heartbeat.beat()
    assert [m["text"] for m in outbox(app)] == ["claude became unavailable: login expired"]
    claude.state = Health(True, "fine")
    assert (await app.heartbeat.beat())["woken"] == 1


async def test_daily_maintenance(make_app):
    app = await make_app(start=False)
    app.db.insert("tool_calls", tool="old", args="{}", created=time.time() - 400 * 86400)
    report = await app.heartbeat.daily()
    assert not [v for v in report.values() if str(v).startswith("failed")], report
    assert report["retention"]["tool_calls"] == 1 and list(app.cfg.dir("backups").glob("*.tar.gz"))
