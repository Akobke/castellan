import asyncio
import os
import time

import pytest

from castellan.providers.base import AgentRequest, ProviderError
from castellan.providers.claude import ClaudeProvider, classify_error


def ask(**kw):
    return AgentRequest(system="sys", messages=[{"role": "user", "content": "ping"}], **kw)


async def test_success_streams_and_drops_the_api_price_estimate(fake_cli):
    events = []
    result = await fake_cli.provider.run_agent(ask(on_event=lambda k, d: events.append((k, d))))
    assert result.text == "PONG" and result.session_id
    assert result.cost_usd is None  # the CLI reports 1.23, which is not a bill
    assert ("delta", "PONG") in events and result.input_tokens == 15


async def test_api_credentials_never_reach_the_cli(fake_cli, monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_PROFILE", "CASTELLAN_DISCORD_TOKEN"):
        monkeypatch.setenv(key, "x")
    await fake_cli.provider.run_agent(ask())
    env = fake_cli.last()["env"]
    assert not [k for k in env if k.startswith("ANTHROPIC_") and k != "ANTHROPIC_CONFIG_DIR"]
    assert "CLAUDE_CODE_USE_BEDROCK" not in env and "CASTELLAN_DISCORD_TOKEN" not in env
    assert os.listdir(env["ANTHROPIC_CONFIG_DIR"]) == []


@pytest.mark.parametrize("auth", [
    {"loggedIn": True, "authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"},
    {"loggedIn": True, "authMethod": "claude.ai", "apiKeySource": "apiKeyHelper"},
    {"loggedIn": True, "authMethod": "console"},
    {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "bedrock"},
    {"loggedIn": True, "authMethod": "something-new"},
])
async def test_refuses_any_login_that_could_bill_the_api(fake_cli, auth):
    fake_cli.scenario(auth=auth)
    with pytest.raises(ProviderError) as err:
        await fake_cli.provider.run_agent(ask())
    assert err.value.kind == "billing"


async def test_kills_a_run_that_reports_an_api_key(fake_cli):
    fake_cli.scenario(api_key_source="ANTHROPIC_API_KEY", hang=True)
    started = time.time()
    with pytest.raises(ProviderError) as err:
        await fake_cli.provider.run_agent(ask())
    assert err.value.kind == "billing" and time.time() - started < 15


async def test_stops_on_paid_usage_credits_unless_allowed(fake_cli):
    fake_cli.scenario(limits={"status": "allowed", "isUsingOverage": True, "resetsAt": time.time() + 100})
    with pytest.raises(ProviderError) as err:
        await fake_cli.provider.run_agent(ask())
    assert err.value.kind == "rate_limited" and err.value.reset_at
    fake_cli.scenario(limits={"status": "allowed_warning", "overageEnabled": True, "utilization": 0.99})
    with pytest.raises(ProviderError):
        await fake_cli.provider.run_agent(ask())
    fake_cli.cfg.data["claude"]["allow_usage_credits"] = True
    fake_cli.scenario(limits={"status": "allowed", "isUsingOverage": True})
    assert (await fake_cli.provider.run_agent(ask())).text == "PONG"


async def test_expired_login_is_detected_before_and_during_a_run(fake_cli):
    fake_cli.scenario(auth={"loggedIn": False, "authMethod": "none", "apiProvider": "firstParty"})
    assert (await fake_cli.provider.health()).kind == "auth"
    fake_cli.scenario(error="Failed to authenticate: OAuth session expired and could not be refreshed", category="authentication_failed")
    with pytest.raises(ProviderError) as err:
        await fake_cli.provider.run_agent(ask())
    assert err.value.kind == "auth"


async def test_usage_limit_blocks_until_reset(fake_cli):
    fake_cli.scenario(error="You've hit your session limit · resets 3pm", category="rate_limit")
    with pytest.raises(ProviderError) as err:
        await fake_cli.provider.run_agent(ask())
    assert err.value.kind == "rate_limited"
    assert not (await fake_cli.provider.health()).ok


async def test_missing_cli_and_crash(fake_cli, home):
    fake_cli.scenario(crash="Segmentation fault")
    with pytest.raises(ProviderError, match="Segmentation"):
        await fake_cli.provider.run_agent(ask())
    fake_cli.cfg.data["claude"]["command"] = "/nonexistent/claude"
    health = await ClaudeProvider(fake_cli.cfg).health()
    assert health.kind == "unavailable" and "not found" in health.detail


async def test_lost_session_starts_over_with_the_full_prompt(fake_cli):
    fake_cli.scenario(missing_session=True)
    result = await fake_cli.provider.run_agent(ask(session_id="gone", prompt_if_resumed="short"))
    assert result.text == "PONG"
    assert "--resume" not in fake_cli.last()["argv"] and fake_cli.last()["prompt"] == "ping"


async def test_cancel_kills_the_process(fake_cli):
    fake_cli.scenario(hang=True)
    run = asyncio.create_task(fake_cli.provider.run_agent(ask()))
    async with asyncio.timeout(10):
        while not fake_cli.pid.exists() or not fake_cli.pid.read_text():
            await asyncio.sleep(0.02)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    with pytest.raises(ProcessLookupError):
        os.kill(int(fake_cli.pid.read_text()), 0)


async def test_tools_reach_the_app_over_mcp(fake_cli, make_app):
    app = await make_app()
    app.providers["claude"] = fake_cli.provider
    fake_cli.scenario(tool={"name": "shell", "arguments": {"command": "echo from-$((40+2))"}})
    task = app.orchestrator.submit("x", kind="scheduled")
    from tests.conftest import wait_state

    done = await wait_state(app, task["id"], "completed", "failed")
    assert done["state"] == "completed" and "from-42" in done["result"]
    argv = fake_cli.last()["argv"]
    assert "bypassPermissions" not in argv and argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--tools") + 1] == "WebSearch,WebFetch"  # no native shell or file tools
    assert not app.mcp.sessions  # the run's token is gone


async def test_mcp_rejects_unknown_tokens(make_app):
    import httpx

    app = await make_app()
    async with httpx.AsyncClient() as http:
        r = await http.post(app.mcp.url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 403


def test_error_classification():
    assert classify_error("overloaded", "") == "unavailable"
    assert classify_error(None, "You've hit your weekly limit") == "rate_limited"
    assert classify_error(None, "Your credit balance is too low") == "billing"
    assert classify_error(None, "Not logged in · Please run /login") == "auth"
    assert classify_error(None, "strange") == "failed"


async def test_stopping_a_program_that_has_just_ended_keeps_the_original_error(monkeypatch):
    from castellan.providers import cli

    def refuse(pid, sig):  # what macOS answers in that moment
        raise PermissionError(1, "Operation not permitted")
    proc = await asyncio.create_subprocess_exec("true")
    monkeypatch.setattr(cli.os, "killpg", refuse)
    await cli.CliProvider._stop(proc)
    assert proc.returncode == 0
