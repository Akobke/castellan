import pytest
from tests.conftest import FakeEmbed, FakeProvider

from castellan.providers.base import IMAGE_GEN, TEXT, TOOLS, VISION, AgentRequest, Health, ProviderError
from castellan.routing import classify


def ask():
    return AgentRequest("s", [{"role": "user", "content": "hi"}])


@pytest.mark.parametrize("text, category", [
    ("Generate a picture of a lighthouse", "image_generation"), ("Fix the bug in parser.py", "coding"), ("restart the nginx container", "infrastructure"),
    ("research the latest LTS releases", "research"), ("how are you today?", "conversation"), ("Evaluate the trade-offs of both", "reasoning")])
def test_classification(text, category):
    assert classify(text)[0] == category


def test_role_and_images_win():
    assert classify("hello", "infrastructure")[0] == "infrastructure"
    assert classify("what is this", has_images=True)[0] == "image_analysis"


async def test_capability_mismatch_is_skipped_and_explained(make_app):
    app = await make_app(start=False, ollama=FakeProvider("ollama", caps=(TEXT,), models=("tiny",)))
    app.configure({"routing.policies.coding": ["ollama/auto", "claude/default"]}, "test")
    choice = await app.router.choose("coding", {TEXT, TOOLS})
    assert choice.model.ref == "claude/default" and "tools" in choice.reason


async def test_manual_choice_wins_but_not_for_work_it_cannot_do(make_app):
    painter = FakeProvider("openrouter", caps=(IMAGE_GEN,), models=("paint",))
    app = await make_app(start=False, ollama=FakeProvider("ollama", caps=(TEXT, TOOLS), models=("m",)), openrouter=painter)
    assert app.set_model("ollama/m", "test") == "ollama/m"
    assert (await app.router.choose("conversation", {TEXT})).model.ref == "ollama/m"
    assert (await app.router.choose("image_generation", {IMAGE_GEN})).model.ref == "openrouter/paint"
    with pytest.raises(ValueError):
        app.set_model("nope/x", "test")


async def test_fallback_records_both_attempts(make_app):
    def fail(req):
        raise ProviderError("unavailable", "overloaded")

    app = await make_app(fail, start=False, ollama=FakeProvider("ollama", models=("m",)))
    result, choice = await app.router.run("conversation", ask())
    assert choice.model.ref == "ollama/m"
    rows = app.db.all("SELECT provider, ok, error, billing FROM routing_history ORDER BY id")
    assert [(r["provider"], r["ok"]) for r in rows] == [("claude", 0), ("ollama", 1)]
    assert "overloaded" in rows[0]["error"] and rows[0]["billing"] == "subscription"


async def test_background_work_waits_instead_of_degrading(make_app):
    app = await make_app(start=False, ollama=FakeProvider("ollama", models=("m",)))
    app.providers["claude"].state = Health(False, "limit", "rate_limited", 123.0)
    with pytest.raises(ProviderError) as err:
        await app.router.run("coding", ask(), wait=("rate_limited",))
    assert err.value.kind == "rate_limited" and err.value.reset_at == 123.0
    assert (await app.router.run("coding", ask()))[1].model.ref == "ollama/m"


async def test_no_capable_model_gives_reasons(make_app):
    app = await make_app(start=False)
    with pytest.raises(ProviderError, match="No usable model for image_generation"):
        await app.router.image("a cat")


async def test_auto_never_picks_remote_metered_models(make_app):
    app = await make_app(start=False, ollama=FakeProvider("ollama", models=("x-cloud",), paid=True))
    app.providers["claude"].state = Health(False, "down", "unavailable")
    with pytest.raises(ProviderError, match="metered"):
        await app.router.choose("conversation", {TEXT})
    assert (await app.router.choose("conversation", {TEXT}, "ollama/x-cloud")).model.paid


async def test_learned_routing_prefers_what_worked(make_app):
    app = await make_app(start=False, ollama=FakeProvider("ollama", models=("default",)))
    app.configure({"routing.learned": True, "routing.policies.coding": ["claude/default", "ollama/default"]}, "test")
    for provider, ok in (("claude", 0), ("ollama", 1)):
        for _ in range(8):
            app.db.execute("INSERT INTO routing_history(category,provider,model,reason,ok,billing,created) VALUES('coding',?,'default','',?,'local',strftime('%s','now'))", (provider, ok))
    assert (await app.router.choose("coding", {TEXT})).model.ref == "ollama/default"
