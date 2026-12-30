import time

import pytest

from castellan.providers.base import AgentRequest, ProviderError
from castellan.providers.chatgpt import OFF, classify_error, drop_nulls, strict_schema
from tests.conftest import FakeProvider, wait_state

SCHEMA = {"type": "object", "required": ["a"], "properties": {"a": {"type": "string"}, "b": {"type": "array", "items": {"type": "object", "properties": {"c": {"type": "string"}}}}}}


def ask(**kw):
    return AgentRequest(system="sys", messages=[{"role": "user", "content": "ping"}], **kw)


async def test_success_uses_the_plan_and_keeps_codex_harmless(fake_codex, monkeypatch):
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(key, "x")
    events = []
    result = await fake_codex.provider.run_agent(ask(on_event=lambda k, d: events.append((k, d))))
    assert result.text == "PONG" and result.session_id.startswith("chatgpt:") and result.cost_usd is None and result.input_tokens == 20
    assert ("message_end", "PONG") in events
    run = fake_codex.last()
    assert not [k for k in run["env"] if "API_KEY" in k or "BASE_URL" in k] and run["system"] == "sys" and run["prompt"] == "ping"
    off = {run["argv"][i + 1] for i, a in enumerate(run["argv"]) if a == "--disable"}
    assert off == set(OFF) and 'sandbox_mode="read-only"' in run["argv"] and "--ignore-user-config" in run["argv"]
    assert run["argv"][run["argv"].index("--web-search") + 1] == "disabled"


@pytest.mark.parametrize("account,kind", [(None, "auth"), ({"type": "apiKey"}, "billing"), ({"type": "chatgpt", "planType": "self_serve_business_usage_based"}, "billing")])
async def test_only_a_chatgpt_plan_is_accepted(fake_codex, account, kind):
    fake_codex.scenario(account=account)
    with pytest.raises(ProviderError) as err:
        await fake_codex.provider.run_agent(ask())
    assert err.value.kind == kind


async def test_bought_credits_are_not_spent_unless_allowed(fake_codex):
    reset = int(time.time()) + 900
    for state in ({"credits": True, "used": 98, "resets_at": reset}, {"credits": True, "included": False}):
        fake_codex.scenario(**state)
        health = await fake_codex.provider.health()
        assert health.kind == "rate_limited" and "credits" in health.detail
    fake_codex.scenario(credits=True, used=98, resets_at=reset)
    assert (await fake_codex.provider.health()).reset_at == reset
    fake_codex.scenario(used=98)  # without credits nothing can be charged, so the plan may be used up
    assert (await fake_codex.provider.health()).ok
    fake_codex.provider.cfg.get = lambda path, get=fake_codex.cfg.get: True if path == "chatgpt.allow_credits" else get(path)
    fake_codex.scenario(credits=True, included=False)
    assert (await fake_codex.provider.health()).ok


async def test_a_limit_during_a_run_waits_for_the_reported_reset(fake_codex):
    reset = int(time.time()) + 900
    fake_codex.scenario()
    await fake_codex.provider.health()
    (fake_codex.folder / "scenario.json").write_text('{"error": "You\\u2019ve hit your usage limit. Try again at 2:46 PM.", "used": 100, "resets_at": %d}' % reset)
    with pytest.raises(ProviderError) as err:
        await fake_codex.provider.run_agent(ask())
    assert err.value.kind == "rate_limited" and err.value.reset_at == reset


async def test_sessions_resume_and_a_lost_one_starts_over(fake_codex):
    await fake_codex.provider.run_agent(ask(session_id="chatgpt:abc", prompt_if_resumed="only the news"))
    run = fake_codex.last()
    assert run["argv"][:2] == ["exec", "resume"] and run["argv"][-2:] == ["abc", "-"] and run["prompt"] == "only the news"
    fake_codex.scenario(missing_session=True)
    assert (await fake_codex.provider.run_agent(ask(session_id="chatgpt:abc", prompt_if_resumed="only the news"))).text == "PONG"
    assert fake_codex.last()["prompt"] == "ping"


async def test_structured_answers_and_pictures(fake_codex):
    fake_codex.scenario(text='{"a": "x", "b": null}')
    request = ask(schema=SCHEMA)
    request.messages[0]["images"] = [("image/png", "aGk=")]
    assert (await fake_codex.provider.run_agent(request)).structured == {"a": "x"}
    run = fake_codex.last()
    assert run["schema"]["required"] == ["a", "b"] and "--image" in run["argv"]


def test_strict_schema_round_trip():
    strict = strict_schema(SCHEMA)
    inner = strict["properties"]["b"]["anyOf"][0]["items"]
    assert strict["additionalProperties"] is False and inner["additionalProperties"] is False and inner["required"] == ["c"]
    assert drop_nulls({"a": "x", "b": [{"c": None}]}, SCHEMA) == {"a": "x", "b": [{}]}


async def test_its_own_shell_is_never_used(fake_codex):
    fake_codex.scenario(item={"type": "command_execution", "command": "ls"})
    with pytest.raises(ProviderError, match="switched off"):
        await fake_codex.provider.run_agent(ask())


async def test_models_and_effort_come_from_the_account(fake_codex):
    assert [m.ref for m in await fake_codex.provider.models()] == ["chatgpt/default", "chatgpt/gpt-big"]
    await fake_codex.provider.run_agent(ask(effort="high"))
    assert 'model_reasoning_effort="high"' in fake_codex.last()["argv"]
    await fake_codex.provider.run_agent(ask(effort="max"))  # not offered by this model
    assert not [a for a in fake_codex.last()["argv"] if a.startswith("model_reasoning_effort")]
    assert fake_codex.provider.plan_usage()[0] | {"seen": 0, "resets_at": 0} == {"window": "5-hour", "percent": 20, "resets_at": 0, "seen": 0}


@pytest.mark.parametrize("text,kind", [
    ("You’ve hit your usage limit. Upgrade to Pro or try again at 2:46 PM.", "rate_limited"), ("unexpected status 401 Unauthorized: Your session has expired", "auth"),
    ("unexpected status 503 Service Unavailable", "unavailable"), ("error sending request for url", "network"), ("odd", "failed")])
def test_errors(text, kind):
    assert classify_error(text) == kind


async def test_tools_run_through_castellan(make_app, fake_codex):
    app = await make_app(chatgpt=fake_codex.provider)
    app.providers["claude"].state = type(app.providers["claude"].state)(False, "off", "unavailable")
    fake_codex.scenario(tool={"name": "shell", "arguments": {"command": "echo from-castellan"}})
    task = app.receive(app.conversation("dashboard", "owner"), "run it")
    done = await wait_state(app, task["id"], "completed", "failed")
    assert done["model_used"] == "chatgpt/default" and "from-castellan" in done["result"], done["error"]
    assert app.db.one("SELECT ok FROM tool_calls WHERE tool='shell'")["ok"]


async def test_claude_comes_first_and_sessions_stay_with_their_provider(make_app):
    app = await make_app(lambda req: "from claude", chatgpt=FakeProvider("chatgpt", lambda req: "from chatgpt", billing="subscription"))
    for category, refs in app.cfg.get("routing.policies").items():
        assert category in ("embeddings", "image_generation") or refs[0].startswith("claude/"), category
    conv = app.conversation("dashboard", "owner")
    for text in ("hello", "hello again"):
        await wait_state(app, app.receive(conv, text)["id"], "completed")
    assert app.providers["claude"].calls[-1].session_id == "s1" and not app.providers["chatgpt"].calls
    app.set_model("chatgpt", "test")
    await wait_state(app, app.receive(conv, "and now")["id"], "completed")
    call = app.providers["chatgpt"].calls[-1]
    assert call.session_id is None and any("hello again" in m["content"] for m in call.messages)  # the history instead of Claude's session


def test_a_plan_is_never_for_members(make_app):
    from castellan.schema import MEMBER_PROVIDERS
    assert not {"claude", "chatgpt"} & set(MEMBER_PROVIDERS)
