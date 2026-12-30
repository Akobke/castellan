"""Related earlier conversations in a chat, through the whole path from message to model."""
import json

import pytest

from castellan.access import OWNER
from tests.conftest import wait_state


async def earlier(app, key="old", summary="Two PostgreSQL nodes with a witness node survive an outage."):
    conv = app.conversations.open("dashboard", key, "PostgreSQL outage", "dashboard", "owner")
    app.conversations.message(conv, "user", "PostgreSQL outage")
    app.db.update("conversations", {"id": conv["id"]}, summary=summary)
    return conv


async def chat(app, conv, text):
    return await wait_state(app, app.receive(conv, text)["id"], "completed", "failed")


async def test_a_chat_with_a_matching_earlier_conversation_is_answered(make_app):
    app = await make_app(lambda req: "answer")
    old, conv = await earlier(app), app.conversation("dashboard", "owner")
    done = await chat(app, conv, "PostgreSQL outage")
    assert done["state"] == "completed", done["error"]
    assert f"[{old['id']}]" in app.providers["claude"].calls[-1].messages[-1]["content"]
    assert json.loads(app.db.scalar("SELECT related FROM conversations WHERE id=?", (conv["id"],))) == [old["id"]]


async def test_related_stays_a_short_list_without_duplicates(make_app):
    app = await make_app(lambda req: "answer")
    old, conv = await earlier(app), app.conversation("dashboard", "owner")
    app.db.update("conversations", {"id": conv["id"]}, related=[f"c{i}" for i in range(9)] + [old["id"]])
    for _ in range(3):
        assert (await chat(app, conv, "PostgreSQL outage"))["state"] == "completed"
    stored = json.loads(app.db.scalar("SELECT related FROM conversations WHERE id=?", (conv["id"],)))
    assert stored[0] == old["id"] and len(stored) == len(set(stored)) == 10
    for i in range(3):
        await earlier(app, f"more{i}")
    assert (await chat(app, conv, "PostgreSQL outage again"))["state"] == "completed"
    stored = json.loads(app.db.scalar("SELECT related FROM conversations WHERE id=?", (conv["id"],)))
    assert len(stored) == len(set(stored)) == 10


async def test_background_tasks_use_the_same_lookup(make_app):
    app = await make_app(lambda req: "answer")
    await earlier(app)
    conv = app.conversation("dashboard", "owner")
    task = app.orchestrator.submit("Check the PostgreSQL outage plan", conversation_id=conv["id"])
    assert (await wait_state(app, task["id"], "completed", "failed"))["state"] == "completed"


async def test_a_failing_lookup_does_not_block_the_reply(make_app, monkeypatch, caplog):
    app = await make_app(lambda req: "answer")
    conv = app.conversation("dashboard", "owner")

    async def broken(*_, **__):
        raise RuntimeError("index damaged")
    monkeypatch.setattr(app.conversations, "search", broken)
    done = await chat(app, conv, "PostgreSQL outage")
    assert done["state"] == "completed", done["error"]


async def test_the_place_of_a_task_is_a_decoded_record_or_none(make_app):
    app = await make_app(start=False)
    conv = app.conversation("dashboard", "owner")
    place = app.orchestrator._place(app.orchestrator.submit("x", conversation_id=conv["id"]))
    assert all(isinstance(place[k], list) for k in ("related", "links", "questions"))
    assert app.orchestrator._place(app.orchestrator.submit("y")) is None
    with pytest.raises(ValueError):
        app.conversations.allowed(OWNER, "missing")
