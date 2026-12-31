# Changes

What you notice when you update. The database upgrades itself; a backup is made first.

## 0.1.0 (not yet released)

The first numbered version, and the first container image.

- **Outside MCP servers:** agents can use the tools of programs and services you name. None is set up at first, and a new server offers nothing until you list its tools. [docs/MCP.md](docs/MCP.md)
- **Telegram** as a second chat platform, next to Discord or instead of it. Nothing changes until you store a bot token and pair your account. [docs/TELEGRAM.md](docs/TELEGRAM.md)
- **Other servers over SSH:** one Castellan can look after other machines, each with its own key, a confirmed identity and rights: look only, ask first, or full. None is set up at first. [docs/SERVERS.md](docs/SERVERS.md)
- **Learning after tasks:** after a larger task, Castellan looks whether it is worth a new skill or a better version of one it wrote, at most three times a day. This uses a little of your plan; `learning.enabled: false` turns it off.
- **Skills the agent writes from work with outside content wait for your approval.** Until now they were used at once. `learning.approval` changes that.
- **Approvals decided elsewhere** lose their buttons on Discord and show the outcome. This applies to requests sent after the update.
- **Container image** for amd64 and arm64, with and without a browser. [docs/DOCKER.md](docs/DOCKER.md)
- **Undoing this update** (`./update.sh --rollback`) also brings back the configuration from before it, because the version before cannot read the new one. The newer files stay in a folder next to it.
- **Every upgrade of the database is preceded by a backup** (`before-upgrade-from-v...`), whichever way you update. An older version still refuses a newer database, and now says how to go back.
- The installer sets up the browser on a minimal Debian too, and `castellan doctor` no longer crashes when the browser cannot start.
- **Without Discord, notifications no longer pile up.** They are marked as dropped, and are not sent all at once when you set Discord up later. Results and approvals are in the dashboard as before.
- `install.sh`, `update.sh` and `uninstall.sh` only touch the service of their own installation, and the test suite cannot reach a real one.
