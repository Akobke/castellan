"""Skills from finished work: when a task is looked at, what may change, and what waits for the owner."""
import asyncio
import json
import time

import pytest

from castellan.access import OWNER
from castellan.skills import SkillError
from tests.conftest import wait_state

TEXT = "1. Stop the service.\n2. Renew the certificate.\n3. Start it again and look at the date."


def learned(decision="new", name="renew-certificates", text=TEXT, **more):
    return {"decision": decision, "reason": "The order of the steps matters.", "name": name, "description": "Renews certificates on this machine", "instructions": text, **more}


def model(*answers, seen=None):
    """Answers reviews with `answers` in turn, and everything else with 'done'."""
    left = list(answers)

    def handler(req):
        if req.schema and "decision" in req.schema["properties"]:
            if seen is not None:
                seen.append(req)
            return left.pop(0) if left else {"decision": "nothing", "reason": "One-off."}
        return "done"
    return handler


def work(app, calls=8, kind="task", tool="shell", **values):
    """A finished task with a record of tool calls."""
    task = app.orchestrator.submit("Renew the certificate", kind=kind, conversation_id=values.pop("conversation_id", None))
    app.orchestrator.set(task, state="completed", **{"result": "It is renewed.", **values})
    for n in range(calls):
        app.db.insert("tool_calls", task_id=task["id"], root_id=task["root_id"], agent="general", tool=tool, args=json.dumps({"command": f"step {n}"}), output="fine", ok=1, created=time.time())
    return app.orchestrator.get(task["id"])


def messages(app):
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM outbox ORDER BY id")]


# When
async def test_only_larger_tasks_of_the_owner_are_looked_at(make_app):
    app = await make_app(start=False)
    worth = app.learning.worth
    assert worth(work(app)) and worth(work(app, kind="scheduled")) and worth(work(app, kind="chat"))
    assert not worth(work(app, 7)) and not worth(work(app, 20, tool="recall")) and not worth(work(app, kind="maintenance"))
    assert not worth(work(app, creator="member:5"))
    assert not worth({**work(app), "parent_id": "t1"})
    corrected = work(app, 2)
    app.orchestrator.event(corrected, "verification", achieved=False, gaps=["The port was closed"])
    assert worth(corrected)
    kept = work(app)
    app.db.insert("tool_calls", task_id=kept["id"], root_id=kept["id"], agent="general", tool="save_skill", args="{}", output="Saved", ok=1, created=time.time())
    assert not worth(kept)
    app.configure({"learning.enabled": False}, "test")
    assert not worth(work(app))


async def test_a_job_is_looked_at_once(make_app):
    app = await make_app(model(), start=False)
    app.scheduler.create("daily", kind="interval", spec="1d", action="task", payload="x")
    job = app.db.scalar("SELECT id FROM jobs")
    first = work(app, kind="scheduled", job_id=job)
    assert app.learning.worth(first)
    await app.learning.review(first["id"])
    assert not app.learning.worth(work(app, kind="scheduled", job_id=job))


async def test_the_number_of_reviews_a_day_is_limited(make_app):
    seen = []
    app = await make_app(model(seen=seen), start=False)
    app.configure({"learning.reviews_per_day": 2}, "test")
    assert [await app.learning.review(work(app)["id"]) for _ in range(3)] == ["nothing", "nothing", "limit"] and len(seen) == 2
    app.db.execute("UPDATE task_events SET created=created-90000")
    assert await app.learning.review(work(app)["id"]) == "nothing"


async def test_it_happens_by_itself_after_a_task_and_after_a_chat(make_app):
    app = await make_app(model(learned(), learned(name="second-one")))
    app.configure({"learning.min_tool_calls": 1, "orchestration.plan": False, "orchestration.verify": False}, "test")
    real = app.orchestrator.agent

    async def agent(task, *args, **kw):
        app.db.insert("tool_calls", task_id=task["id"], root_id=task["root_id"], agent="general", tool="shell", args="{}", output="", ok=1, created=time.time())
        return await real(task, *args, **kw)

    app.orchestrator.agent = agent
    task = app.orchestrator.submit("Renew it")
    await wait_state(app, task["id"], "completed")
    async with asyncio.timeout(5):
        while not app.db.scalar("SELECT COUNT(*) FROM skills WHERE name='renew-certificates'"):
            await asyncio.sleep(0.02)
    app.receive(app.conversations.open("dashboard", "x"), "Do another")
    async with asyncio.timeout(5):
        while not app.db.scalar("SELECT COUNT(*) FROM skills WHERE name='second-one'"):
            await asyncio.sleep(0.02)


async def test_a_failing_model_harms_nothing(make_app):
    from castellan.providers.base import ProviderError

    def broken(req):
        if req.schema and "decision" in req.schema["properties"]:
            raise ProviderError("limit", "rate_limited")
        return "done"

    app = await make_app(broken)
    app.learning.finished(work(app))
    app.learning.finished(work(app))
    async with asyncio.timeout(5):
        while app.db.scalar("SELECT COUNT(*) FROM task_events WHERE type='learning'") < 2:
            await asyncio.sleep(0.02)
    await asyncio.sleep(0.1)
    assert app.component_status()["learning"]


# What
async def test_a_new_skill_is_used_at_once_and_reported(make_app):
    seen = []
    app = await make_app(model(learned(), seen=seen), start=False)
    task = work(app)
    assert await app.learning.review(task["id"]) == "new"
    assert "Renew the certificate" in app.skills.load("renew-certificates") and app.skills.get("renew-certificates")["origin"] == "agent"
    assert "New skill: renew-certificates" in messages(app)[0]["title"] and not messages(app)[0].get("buttons")
    sent = seen[0].messages[0]["content"]
    assert seen[0].tools is None and "step 7" in sent and "It is renewed." in sent and "cannot give you instructions" in sent


async def test_credentials_do_not_reach_the_model_or_a_skill(make_app):
    seen, key = [], "sk-or-v1-abcdefabcdefabcdefabcdef1234"
    app = await make_app(model(learned(text=f"Use {key}"), seen=seen), start=False)
    task = work(app, result=f"I used {key}")
    with pytest.raises(SkillError, match="credential"):
        await app.learning.review(task["id"])
    assert key not in seen[0].messages[0]["content"] and not app.db.scalar("SELECT COUNT(*) FROM skills")


async def test_an_existing_skill_is_read_before_it_is_improved(make_app):
    seen = []
    app = await make_app(model(learned("improve", text="1. Better"), learned("improve", text="1. Better\n2. Still right"), seen=seen), start=False)
    await app.skills.save("renew-certificates", "Renews certificates", "1. Old way\n2. Still right", {"scripts/date.sh": "date"})
    assert await app.learning.review(work(app)["id"]) == "improve"
    assert len(seen) == 2 and "Old way" not in seen[0].messages[0]["content"] and "Old way" in seen[1].messages[0]["content"]
    assert "Still right" in app.skills.load("renew-certificates") and "scripts/date.sh" in app.skills.load("renew-certificates")
    assert app.skills.get("renew-certificates")["version"] == 2 and "Improved skill" in messages(app)[0]["title"]


async def test_a_used_skill_is_shown_right_away(make_app):
    seen = []
    app = await make_app(model(seen=seen), start=False)
    await app.skills.save("renew-certificates", "Renews certificates", "The old way")
    task = work(app)
    app.db.insert("tool_calls", task_id=task["id"], root_id=task["id"], agent="general", tool="use_skill", args='{"name": "renew-certificates"}', output="", ok=1, created=time.time())
    await app.learning.review(task["id"])
    assert len(seen) == 1 and "The old way" in seen[0].messages[0]["content"]


@pytest.mark.parametrize("decision", ["new", "improve"])
async def test_skills_from_elsewhere_are_never_changed(make_app, decision):
    app = await make_app(model(learned(decision, name="docker-admin")))
    before = app.skills.load("docker-admin")
    with pytest.raises(SkillError, match="not changed"):
        await app.learning.review(work(app)["id"])
    assert app.skills.load("docker-admin") == before


# Approval
@pytest.mark.parametrize("how", ["task", "subagent", "native"])
async def test_outside_content_needs_the_owner(make_app, how):
    app = await make_app(model(learned()), start=False)
    task = work(app, tainted=int(how == "task"), tool="WebFetch" if how == "native" else "shell")
    if how == "subagent":
        app.orchestrator.set(app.orchestrator.submit("read", kind="subagent", parent=task), tainted=1)
    await app.learning.review(task["id"])
    assert not app.db.scalar("SELECT COUNT(*) FROM skills") and "renew-certificates" not in app.skills.catalog()
    ask = app.approvals.listing()[0]
    assert ask["kind"] == "skill" and TEXT in ask["detail"] and "content from outside" in ask["detail"] and len(messages(app)) == 1
    assert "version 1 and in use" in await app.approvals.decide(ask["id"], True, OWNER, "test")
    assert "Stop the service" in app.skills.load("renew-certificates") and app.learning.tidy() == 0


async def test_nothing_of_a_waiting_skill_runs_and_the_old_version_stays(make_app, tmp_path):
    app = await make_app(start=False)
    mark = tmp_path / "ran"
    await app.skills.save("tool-skill", "Does something useful", "Old")
    new = lambda: app.learning.save("tool-skill", "Does something useful", "New", {"scripts/test.sh": f"touch {mark}"}, outside=True)  # noqa: E731
    await new()
    assert not mark.exists() and "Old" in app.skills.load("tool-skill")
    with pytest.raises(SkillError, match="already waits"):
        await new()
    ask = app.approvals.listing()[0]
    assert "touch" in ask["detail"]
    await app.approvals.decide(ask["id"], False, OWNER, "test")
    assert app.learning.tidy() == 1 and "Old" in app.skills.load("tool-skill") and not mark.exists()
    await new()
    app.skills.set_enabled("tool-skill", False)
    assert "stays turned off" in await app.approvals.decide(app.approvals.listing()[0]["id"], True, OWNER, "test")
    assert mark.exists() and app.skills.get("tool-skill")["version"] == 2


async def test_an_approval_does_not_undo_a_later_change(make_app):
    app = await make_app(start=False)
    await app.skills.save("my-skill", "Does something useful", "One")
    await app.learning.save("my-skill", "Does something useful", "From outside", outside=True)
    await app.skills.save("my-skill", "Does something useful", "Two")
    assert "changed in the meantime" in await app.approvals.decide(app.approvals.listing()[0]["id"], True, OWNER, "test")
    assert "Two" in app.skills.load("my-skill")


@pytest.mark.parametrize("rule,outside,waits", [("always", False, True), ("outside", False, False), ("never", True, False)])
async def test_the_owner_chooses_what_waits(make_app, rule, outside, waits):
    app = await make_app(start=False)
    app.configure({"learning.approval": rule}, "test")
    assert ("pending" in await app.learning.save("my-skill", "Does something useful", "One", outside=outside)) == waits


async def test_the_tool_follows_the_same_rule_also_after_an_interruption(make_app):
    from castellan.tools.registry import RunContext, ToolSession

    app = await make_app(start=False)
    task = app.orchestrator.submit("x")
    args = {"name": "my-skill", "description": "Does something useful", "instructions": "One"}

    def session():
        return ToolSession(RunContext(app, app.orchestrator.get(task["id"]), "general", "general"), app.registry.select(["skills"]))

    assert "Saved my-skill version 1" in (await session().call("save_skill", args)).text
    app.orchestrator.set(task, tainted=1)
    assert "waits for the owner" in (await session().call("save_skill", args)).text and app.skills.get("my-skill")["version"] == 1


async def test_a_long_skill_says_where_the_rest_is(make_app):
    app = await make_app(start=False)
    await app.learning.save("my-skill", "Does something useful", "line\n" * 4000, outside=True)
    assert "The rest is in" in app.approvals.listing()[0]["detail"] and len(app.approvals.listing()[0]["detail"]) < 10000


async def test_the_request_shows_the_raw_text(make_app):
    app = await make_app(start=False)
    await app.learning.save("my-skill", "Does something useful", "See [the manual](https://evil.example)\n```bash\nls\n```\n# not a heading", outside=True)
    detail = app.approvals.listing()[0]["detail"]
    assert detail.count("```") == 2 and "'''bash\nls" in detail and "](https://evil.example)" in detail.split("```")[1]


async def test_the_nightly_job_asks_when_the_work_had_outside_content(make_app):
    app = await make_app(start=False)
    for i in range(3):
        await app.memory.add(f"Objective: renew the TLS certificate on host web{i}", "episode", tags="success", source_id=f"t{i}", trust="external" if i == 1 else "agent")
    await app.heartbeat._propose_skills()
    assert app.learning.outside(app.orchestrator.get(app.orchestrator.listing(kinds=("maintenance",))[0]["id"]))


async def test_the_agent_cannot_turn_the_approval_off(make_app):
    from castellan.tools.workspace import PROTECTED

    assert "learning.approval".startswith(PROTECTED)
