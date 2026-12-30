"""Conversation and project records, search, documents, upkeep, moving the configuration."""
import json
import tarfile
import time
import zipfile

import pytest

from castellan import backup
from castellan.access import OWNER, Denied, Principal
from castellan.tools import workspace
from tests.conftest import FakeProvider

ANN = Principal("member", "222222222222222222", "Ann")


def keeper(req):
    """Plays the model that keeps records."""
    if "summary" in (req.schema or {}).get("properties", {}):
        return {"title": "Failover plan", "objective": "Survive a database outage", "summary": "Two PostgreSQL nodes with a witness.", "decisions": ["Use a witness node"],
                "questions": ["Which region?"]}
    if "next_steps" in (req.schema or {}).get("properties", {}):
        return {"state": "Importer runs", "architecture": "One writer", "issues": ["Slow start"], "next_steps": ["Add charts"]}
    return "ok"


@pytest.fixture
async def app(make_app):
    return await make_app(keeper, ollama=FakeProvider("ollama", keeper, models=("m",)))


def talk(app, conv, *lines):
    for i, line in enumerate(lines):
        app.conversations.message(conv, "assistant" if i % 2 else "user", line)


async def test_record_is_summarized_searchable_and_history_only_grows(app):
    conv = app.conversations.open("discord", "10", "x", "thread", "owner")
    talk(app, conv, "How do we fail over PostgreSQL?", "With a replica, see https://example.org/ha")
    before = (app.conversations.folder(conv) / "events.jsonl").read_text()
    conv = await app.conversations.summarize(app.conversations.get(conv["id"]))
    text = (app.conversations.folder(conv) / "conversation.md").read_text()
    for part in ("Failover plan", "Survive a database outage", "witness node", "Which region?", "https://example.org/ha", conv["id"]):
        assert part in text, part
    after = (app.conversations.folder(conv) / "events.jsonl").read_text()
    assert after.startswith(before) and len(after) > len(before)
    assert await app.conversations.summarize(conv) == conv  # nothing new, no model call
    assert (await app.conversations.search(OWNER, "postgresql outage"))[0]["id"] == conv["id"]
    assert await app.conversations.search(ANN, "postgresql outage") == []
    with pytest.raises((Denied, ValueError)):
        app.conversations.allowed(ANN, conv["id"])


async def test_quiet_conversations_get_their_summary_later(app):
    conv = app.conversations.open("discord", "11", "x", "thread", "owner")
    talk(app, conv, "one", "two")
    assert await app.conversations.maintain() == 0
    app.db.update("conversations", {"id": conv["id"]}, updated=time.time() - 3600)
    assert await app.conversations.maintain() == 1 and app.conversations.get(conv["id"])["summary"]


async def test_project_overview_and_what_a_shared_one_reveals(app):
    project = app.projects.create("RadioTrack", OWNER, "Log songs", shared=True)
    open_, private = (app.conversations.open("discord", n, n, "channel", "owner", v) for n, v in (("20", "project"), ("21", "private")))
    for conv in (open_, private):
        app.projects.assign(project, conv)
    app.conversations.share(OWNER, app.conversations.get(private["id"]), "private")  # kept out of the shared record
    talk(app, app.conversations.get(private["id"]), "the budget is a secret", "noted")
    app.conversations.decide("Budget is 900", app.conversations.get(private["id"]), "owner")
    app.conversations.decide("Use SQLite", app.conversations.get(open_["id"]), "owner", "small")
    project = await app.projects.summarize(app.projects.get(project["id"]))
    text = app.projects.render(project)
    assert all(p in text for p in ("Log songs", "Importer runs", "One writer", "Slow start", "Add charts", "Use SQLite"))
    assert "Budget is 900" not in text  # members may read this record
    assert [p["name"] for p in app.projects.listing(ANN)] == ["RadioTrack"]
    app.projects.update(project, OWNER, visibility="private")
    assert app.projects.listing(ANN) == []
    exported = json.loads(app.projects.export(app.projects.get(project["id"]), "json"))
    assert len(exported["conversations"]) == 2 and exported["decisions"]


@pytest.mark.parametrize("visibility,shared,announced", [("server", False, True), ("private", True, False), ("project", True, True), ("project", False, False)])
async def test_only_decisions_from_shared_places_are_announced(app, visibility, shared, announced):
    project = app.projects.create("P", OWNER, "", shared)
    conv = app.conversations.open("discord", "30", "c", "channel", "owner", visibility)
    app.projects.assign(project, conv)
    app.db.update("conversations", {"id": conv["id"]}, visibility=visibility)
    app.conversations.decide("Paint it red", app.conversations.get(conv["id"]), "owner")
    assert bool(app.db.scalar("SELECT COUNT(*) FROM outbox WHERE payload LIKE '%Paint it red%'")) is announced


async def test_finished_task_threads_are_archived_and_can_be_reopened(app):
    class Surface:
        calls = []

        def connected(self):
            return True

        async def manage(self, *args, **kw):
            self.calls.append(args[:2])

        def link(self, conv):
            return ""
    app.surface = Surface()
    ids = {}
    for name, state in (("old", "completed"), ("busy", "waiting")):
        conv = app.conversations.open("discord", {"old": "41", "busy": "42"}[name], name, "thread", "owner")
        task = app.orchestrator.submit(name, conversation_id=conv["id"])
        app.db.update("tasks", {"id": task["id"]}, state=state, wait_reason="paused" if state == "waiting" else "")
        app.db.update("conversations", {"id": conv["id"]}, updated=time.time() - 99 * 3600)
        ids[name] = conv["id"]
    assert await workspace.tidy(app) == 1
    assert Surface.calls == [("archive", "41")]
    assert app.conversations.get(ids["old"])["status"] == "archived" and app.conversations.get(ids["busy"])["status"] == "active"
    app.conversations.set_status(app.conversations.get(ids["old"]), "active", "t")
    assert app.conversations.get(ids["old"])["status"] == "active"


def test_documents_are_read_not_run(tmp_path):
    word = tmp_path / "plan.docx"
    with zipfile.ZipFile(word, "w") as z:
        z.writestr("word/document.xml", "<w:p><w:t>Fish &amp; chips</w:t></w:p><w:p><w:t>Second</w:t></w:p>")
    assert workspace.document_text(word) == "Fish & chips\nSecond\n"
    from pypdf import PdfWriter
    pdf = PdfWriter()
    pdf.add_blank_page(100, 100)
    with open(tmp_path / "a.pdf", "wb") as out:
        pdf.write(out)
    assert "[page 1]" in workspace.document_text(tmp_path / "a.pdf")
    (tmp_path / "x.bin").write_bytes(b"\x00\x01")
    with pytest.raises(ValueError):
        workspace.document_text(tmp_path / "x.bin")


async def test_configuration_moves_between_machines_without_credentials(app, tmp_path):
    app.cfg.save("agent/personality.md", "Speak like a lighthouse keeper.", "t")
    app.cfg.secrets.set("OPENROUTER_API_KEY", "sk-or-v1-abcdefabcdefabcdef")
    archive = backup.export_config(app.cfg, tmp_path / "c.tar.gz")
    with tarfile.open(archive) as tar:
        assert b"abcdefabcdef" not in b"".join(tar.extractfile(m).read() for m in tar if m.isfile())
    app.cfg.save("agent/personality.md", "Something else entirely.", "t")
    assert backup.import_config(app.cfg, archive, "t") == ["agent/personality.md"] or "lighthouse" in app.cfg.read("agent/personality.md")
    assert "lighthouse" in app.cfg.read("agent/personality.md")
    with pytest.raises(ValueError):  # text that looks like a key is refused in configuration files
        app.cfg.save("agent/instructions.md", "Use sk-ant-api03-" + "a1B2" * 12, "t")


async def test_the_agent_cannot_change_protected_settings(app):
    conv = app.conversation("dashboard", "owner")
    results = []

    async def model(req):
        for path, value in (("access.members_enabled", False), ("approvals.required", []), ("overrides.locked", []), ("agent.name", "Beacon")):
            results.append((path, (await req.tools.call("settings", {"path": path, "value": value})).ok))
        results.append(("why", (await req.tools.call("explain_setting", {})).text))
        return "ok"
    app.providers["claude"].handler = model
    from tests.conftest import wait_state
    await wait_state(app, app.receive(conv, "change things")["id"], "completed", "failed")
    done = dict(results)
    assert not done["access.members_enabled"] and not done["approvals.required"] and done["agent.name"] and app.cfg.get("agent.name") == "Beacon"
    assert app.cfg.get("access.members_enabled") is True and "claude/default" in done["why"]
