# Providers and billing

Researched in December 2026 from Anthropic's documentation. Check it again when terms change.

## Claude, with your plan (default)

Castellan runs the official Claude Code CLI (`claude -p`) with your own sign-in. It comes first for all text work, small background jobs included (those use Haiku).

- [Agent SDK and `claude -p` with a Claude plan](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan): this use counts against the plan's normal limits. A change to separate credits, announced for June 2026, was paused.
- [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance): the sign-in is for ordinary use by the subscriber. Products may not offer the Claude.ai sign-in or route other people's requests through it.

So: Castellan never reads, copies or stores the login. Requests from **other server members never use your plan**. You run your own copy on your own machine. Running it around the clock is still subject to what Anthropic considers ordinary use; if you want to be careful, set lower limits in `tasks/tasks.yaml`.

Each of these has a gap by itself, so all are in place to keep usage off API billing:

1. The CLI gets a short list of environment variables. API keys, cloud switches and custom endpoints are not on it.
2. It gets an empty `ANTHROPIC_CONFIG_DIR`. Otherwise a stored `ant` sign-in could take over, with API billing, after the plan's sign-in expires.
3. `claude auth status` must report a claude.ai sign-in before a run.
4. A run is stopped at once if it reports an API key as its source.
5. Usage credits (paid use beyond the plan) stop the run unless `claude.allow_usage_credits` is on. They are also controlled in your Claude account.

Claude Code's own file and shell tools are switched off. It gets Castellan's tools through a local MCP endpoint with a token that is valid for that run only, so permissions, logging and output limits are the same for every model.

Shown usage is what the CLI reports: tokens, and the share of the limit once it says so. Costs in dollars are not shown for the plan, because there are none.

## ChatGPT, with your plan (second)

Castellan runs OpenAI's official Codex CLI (`codex exec`), signed in with your ChatGPT plan. It is used when Claude cannot be, or when you choose it: `/model chatgpt`. Without Codex installed, it is skipped.

- Install: `./install.sh` offers it, or see [github.com/openai/codex](https://github.com/openai/codex).
- OpenAI documents `codex exec` for scripts and recommends API keys for automation. We found no rule against using a personal plan this way, and none that promises it. Other server members never use your plan.
- Only a ChatGPT sign-in is accepted. If Codex is signed in with an API key or a plan billed by use, Castellan refuses to run it. API keys are not passed on.
- **Credits:** Codex can continue on credits you bought when the plan's included use is spent. Castellan reads the limits before a run and every two minutes during it, and stops at 97% if your account has credits (`chatgpt.stop_at_utilization`). This is a check at intervals, not a guarantee: a very fast run can pass the line. `chatgpt.allow_credits: true` permits it. Without credits on the account, nothing extra can be charged.
- Codex's own shell, file and other tools are switched off and its sandbox is read-only. It works through Castellan's tools, like every model.

## Signing in again

When a sign-in has expired, the bot sends you a message with a **Sign in** button, at most once a day. `/login` and the dashboard (Models) do the same.

1. Castellan starts the provider's own program on the host: `claude auth login` or `codex login --device-auth`.
2. You get the link to the provider's page and sign in there, on any device.
3. Claude shows a code. Paste it into the form behind **Enter code**. For ChatGPT it is the other way round: the bot shows a code and you enter it on OpenAI's page.
4. Waiting work continues.

Only the owner can do this. Your password and the resulting login never pass through Castellan. Claude's one-time code does: it goes through Discord (or the dashboard) to the waiting program, and Castellan neither stores nor logs it. It works only with the sign-in it was made for. A code pasted as a normal direct message is accepted too, but stays visible in your Discord chat; the form does not leave it there.

**Terms.** Anthropic does not let products offer the Claude.ai sign-in to others or handle their credentials; signing in to the unmodified Claude Code with your own plan is allowed. This is your own copy, starting the official program for you alone. The terms do not mention passing the code on through a private bot. If you prefer to avoid that, run `claude auth login` on the host over SSH.

For ChatGPT, device code sign-in must be turned on once in ChatGPT under Settings > Security.

## Anthropic API (off)

Billed per token to a Console account, separately from the plan. It is used only when **all** of this is true: you stored `ANTHROPIC_API_KEY`, asked to enable it (`/provider-enable-api`, dashboard or `castellan api-billing enable`), confirmed the request that states the limits, and selected an `anthropic/...` model yourself. Routing policies cannot contain it, and no limit, error or fallback leads to it. `/provider-disable-api` turns it off at once. Limits per run, day and month apply.

## OpenRouter (off)

`castellan set-secret OPENROUTER_API_KEY`, then `openrouter.enabled: true`. Free models work at once. Paid ones must be listed in `openrouter.allowed_models`; the daily and monthly limits are checked before each call, using the cost OpenRouter reports. When a paid model would be a fallback, you are asked first (`metered_provider` in `approvals.required`). `anthropic/*` is blocked there by default, so that Claude does not run at API prices by accident.

## Ollama

Found at `http://127.0.0.1:11434`. What a model can do is read from Ollama. Free, local, and the usual choice for server members.

## Choosing

Each kind of work has an ordered list in `providers/routing.yaml`. The first model that is healthy, able and allowed is used, and the reason is stored with every run (dashboard > Models). When Claude's limit is reached, only the kinds of work in `routing.fallback_categories` move on; everything else waits. Switches are named in the answer.

A new provider is one class with `health`, `models`, `run_agent` and optionally `embed` and `generate_image` (`providers/base.py`), registered in `providers/__init__.py`.
