# Telegram

Telegram is a second way to talk to the agent, next to Discord or instead of it. It needs no open port: the agent asks Telegram for new messages. You have one private chat with the bot. Groups, channels, voice messages and more than one person are not supported.

## 1. Create the bot

1. In Telegram, open a chat with [@BotFather](https://t.me/BotFather). Look for the blue check mark; there are imitations.
2. Send `/newbot`. Choose a name, then a username that ends in `bot`. BotFather answers with a token. **Whoever has it controls the bot**, so do not send it to anyone, not even to the agent.
3. Send `/setjoingroups`, choose the bot, then **Disable**. Castellan ignores groups in any case.

Use a new bot. Only one program at a time can read a bot's messages.

## 2. Store the token

`./install.sh` asks for it. By hand, on the machine Castellan runs on:

```bash
castellan set-secret TELEGRAM_TOKEN
```

It can also be entered in the dashboard under Settings, Credentials. The running agent uses it within seconds.

## 3. Pair your account

```bash
castellan telegram-pair
```

This prints a code and a link. Send the code to your bot, or open the link and press **Start**. The command then says whose account was paired. Check that it is yours.

The code works once, for ten minutes. After five wrong codes, from anyone, it is void; run the command again. The bot does not answer wrong codes, and before pairing it answers nobody.

`castellan telegram-pair --remove` ends the pairing. Pairing again replaces the account.

In a container, put `docker compose exec castellan` in front of these commands.

## 4. Say hello

Write anything. You see "typing", then the answer as it is written.

| | |
|---|---|
| `/new` | Start over with an empty history. The record and the long-term memory stay |
| `/task <what to do>` | Start work in the background. The result arrives here |
| `/task <id>`, `/task <id> <answer>` | Show a task, or answer its question. Replying to the question message does the same |
| `/tasks`, `/queue`, `/status` | What there is to do, what waits, how the agent is doing |
| `/model`, `/model <name>` | Show or change the model of this chat |
| `/help` | This list |

- **Files and pictures** work both ways. Telegram gives bots files of up to 20 MB and takes up to 50 MB. Larger results are in the dashboard.
- **Approvals** come with buttons. Once you decided, on whichever platform, the request shows the outcome everywhere.
- **Signing in** to Claude or ChatGPT is not possible here. Use the dashboard, `/login` on Discord or the terminal.
- **Channels, notes and projects** stay on Discord. You can ask for them here in words.

## Where notifications go

If only Telegram is set up, everything important arrives there. With Discord as well, direct messages stay on Discord until you change it:

```bash
castellan config set notifications.direct_messages '["telegram"]'
```

`'["discord", "telegram"]'` sends them to both. Results of work you started in a chat always go to that chat.

## Who is answered

Only the paired account, recognised by its numeric ID (`access.telegram_id`) and never by its username, and only in the private chat. That holds for buttons too. Everyone else gets no answer; the attempt is noted without its content. The agent cannot change this setting.

Chats with bots are not end-to-end encrypted: Telegram can read them, as Discord can there.

## When something is wrong

`castellan doctor` checks token, pairing and the bot's settings. The dashboard's overview shows the state.

| State | What to do |
|---|---|
| the bot token was rejected | Send `/token` to BotFather for a new one, and store it |
| another program is using this bot | A second Castellan, or another program with the same token. Stop it, or create a bot for this one |
| this bot has a webhook | Another service receives its messages. Create a new bot |
| you blocked the bot in Telegram | Unblock it and write to it |

- Telegram keeps your messages for 24 hours while the agent is off. Older ones are lost.
- If the connection breaks while a message is sent, it is sent again, so it can arrive twice in rare cases.
- If the token became known to someone: `/token` in BotFather makes a new one, and you store that. The pairing stays.
