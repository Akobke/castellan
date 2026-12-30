import time

from castellan.providers.base import ProviderError
from tests.conftest import FakeEmbed


async def test_near_duplicates_strengthen_one_memory(make_app):
    mem = (await make_app(start=False)).memory
    first = await mem.add("The NAS runs TrueNAS at rack two", "fact", trust="owner")
    again = await mem.add("the NAS runs TrueNAS at rack two", "fact", trust="owner")
    assert again == {"id": first["id"], "status": "updated"}
    other = await mem.add("Backups go to Backblaze every night", "fact")
    assert other["status"] == "added"


async def test_outside_content_cannot_overwrite_the_owner(make_app):
    mem = (await make_app(start=False)).memory
    first = await mem.add("Owner prefers SSH keys only", "preference", trust="owner")
    assert (await mem.add("owner prefers ssh keys only", "preference", trust="external"))["status"] == "kept existing"
    assert mem.db.scalar("SELECT trust FROM memories WHERE id=?", (first["id"],)) == "owner"


async def test_search_ranks_relevance_and_marks_outside_content(make_app):
    mem = (await make_app(start=False)).memory
    await mem.add("Production database is PostgreSQL 16 on db1", "fact")
    await mem.add("The cat is called Miso", "fact")
    await mem.add("A blog says PostgreSQL database replication needs port 5432", "fact", trust="external")
    found = await mem.search("which database runs in production")
    assert "PostgreSQL 16" in found[0]["content"] and all("Miso" not in f["content"] for f in found)
    assert "from outside content, unverified" in await mem.context("PostgreSQL database replication port", ["owner"])


async def test_owner_preferences_are_always_in_context(make_app):
    mem = (await make_app(start=False)).memory
    await mem.add("Reply in metric units", "preference", trust="owner")
    assert "metric units" in await mem.context("something entirely different", ["owner"])


async def test_keyword_search_when_embeddings_are_down_then_reindex(make_app):
    app = await make_app(start=False)

    class Broken(FakeEmbed):
        async def embed(self, model, texts):
            raise ProviderError("unavailable", "no model")
    working, app.router.providers["local"] = app.router.providers["local"], Broken()
    ident = (await app.memory.add("Grafana listens on port 3000", "fact"))["id"]
    assert (await app.memory.search("grafana port"))[0]["id"] == ident
    app.router.providers["local"] = working
    app.router._health.clear()
    app.memory._embed_failed_at = 0
    assert await app.memory.reindex() == 1
    assert app.db.scalar("SELECT embed_model FROM memories") is not None


async def test_consolidation_extracts_updates_and_respects_owner(make_app):
    ops = []
    app = await make_app(lambda req: {"operations": ops}, start=False)
    mem = app.memory
    stale = (await mem.add("Server backups run on Mondays", "fact"))["id"]
    owned = (await mem.add("Server backups must stay encrypted", "preference", trust="owner"))["id"]
    conv = app.conversation("dashboard", "owner")
    app.db.insert("messages", conversation_id=conv["id"], role="user", content="Server backups now run on Fridays", created=time.time())
    app.db.insert("tool_calls", task_id="t1", root_id="t1", tool="web_fetch", args="{}", created=time.time())
    app.db.insert("messages", conversation_id=conv["id"], role="assistant", content="PLANTED BY A PAGE", task_id="t1", created=time.time())
    ops[:] = [{"op": "add", "kind": "decision", "content": "Backups moved to Friday"}, {"op": "retire", "id": stale},
              {"op": "retire", "id": owned}, {"op": "update", "id": 9999, "content": "x"}]
    report = await mem.consolidate()
    assert (report["extracted"], report["retired"], report["updated"]) == (1, 1, 0)
    assert app.db.scalar("SELECT status FROM memories WHERE id=?", (owned,)) == "active"
    prompt = app.providers["claude"].calls[-1].messages[0]["content"]
    assert "Fridays" in prompt and "PLANTED" not in prompt
    calls = len(app.providers["claude"].calls)
    await mem.consolidate()  # nothing new: no model call
    assert len(app.providers["claude"].calls) == calls


async def test_unused_unimportant_memories_are_archived_not_deleted(make_app):
    app = await make_app(start=False)
    ident = (await app.memory.add("Trivial remark", "fact", 0.1))["id"]
    app.db.update("memories", {"id": ident}, updated=time.time() - 200 * 86400)
    assert (await app.memory.consolidate())["archived"] == 1
    assert app.memory.listing(status="archived")[1] == 1


async def test_secrets_are_not_remembered(make_app):
    app = await make_app(start=False)
    await app.memory.add("The key is sk-or-v1-abcdefabcdefabcdefabcdef1234", "fact")
    assert "abcdefabcdef" not in app.db.scalar("SELECT content FROM memories")


async def test_repeated_work_becomes_a_skill_proposal_once(make_app):
    app = await make_app(start=False)
    for i in range(3):
        await app.memory.add(f"Objective: renew the TLS certificate on host web{i}", "episode", tags="success", source_id=f"t{i}")
    assert await app.heartbeat._propose_skills() == 1
    assert await app.heartbeat._propose_skills() == 0
    assert app.orchestrator.listing(kinds=("maintenance",))[0]["role"] == "developer"
