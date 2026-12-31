# Other servers

One Castellan can look after other machines over SSH. Nothing is installed there. Each server gets its own key, and you decide for each what may happen on it.

## Adding one

1. In the dashboard under **Servers**, choose **Add server**: a name, the address, the rights and the agents that may use it.
2. Run the shown setup command on that server, as root or with an account that may use `sudo`. It creates the account if there is none, without a password, and allows the key. For an account that exists already it only adds the key.
3. Ask for the server's identity, compare the fingerprint with what the shown command prints on the server, and confirm it. Before that there is no connection.
4. Test the connection.

The same in a terminal, once the server is in `tools/servers.yaml`:

```bash
castellan servers setup web
castellan servers trust web
castellan servers test web
```

The setup command is written for Linux with `useradd`. Elsewhere, create the account yourself and add the key to its `authorized_keys`.

## Rights

| | What happens | Who enforces it |
|---|---|---|
| `look` (default) | Commands run at once, in an account that cannot become root. | The other server. Castellan checks at least once a day that the account has no way to root through `sudo` without a password or groups such as `docker`, and refuses to work if it has. |
| `ask` | Every command waits until you approve it with a button. You see the exact command and its input. | Castellan |
| `full` | Commands run at once, as root where the account may. | Nobody |

Two limits you should know:

- **"Look only" is not "read only".** The account can change files it may write, start programs, and reach what the server can reach. If that is too much, restrict the account there.
- **"Ask first" is a rule Castellan keeps, not a wall.** An agent with the shell of the machine Castellan runs on could read the keys there and connect on its own. It is told not to, but a determined or misled model is not stopped by that. The firm boundary is what the account may do on the other server.

New accounts for `ask` and `full` may use `sudo` for everything without a password. `root` as the account works too, if the server allows it to sign in with a key.

If you lower the rights to `look` later, the account keeps its `sudo` until you take it away there (the setup command put it in `/etc/sudoers.d/castellan-<name>`). Until then Castellan refuses to connect.

## Keys

- Castellan makes a key for each server. The private part is a file under `secrets/ssh` in the data folder that only Castellan's account can read. It is never shown, and it is **not in a backup**: after moving to another machine, run the setup commands again.
- You can use a key of your own, without a passphrase: in the dashboard, or `castellan servers key web < file`.
- **Passwords are not supported**, neither for SSH nor for `sudo`.
- The key is entered with `restrict`: commands only, no terminal and no forwarding.

## If the identity changes

Castellan then refuses to connect and tells you. That happens after a server was set up anew, or if something else answers in its place. If you know the reason, ask for the identity again and confirm it.

## The entries

`tools/servers.yaml`:

```yaml
servers:
  hosts:
    web:
      address: web.example.org
      rights: ask
      agents: [devops]
      note: Web server of the shop. Runs nginx and PostgreSQL.
```

| Key | Default | Meaning |
|---|---|---|
| `address` | | Host name or IP address. Required. |
| `port` | `22` | SSH port. |
| `user` | `castellan` | The account there. |
| `rights` | `look` | `look`, `ask` or `full`. |
| `agents` | `["*"]` | Agents that may use it, by name. `"*"` means all that have the shell of this machine. |
| `host_key` | | The server's public key, written when you confirm it. |
| `enabled` | `true` | `false` keeps the settings but does not connect. |
| `note` | | What it is for. The agents read this. |

The agent cannot change these entries by itself. It can file a request, which you approve.

## Good to know

- What a server prints counts as content from outside, like a web page: it cannot give instructions, and a skill learned from such work waits for your approval.
- An agent waits `servers.wait_minutes` for your approval and then goes on without it. If you approve later, the command runs then, and you see the result.
- Commands that contain something like a credential, invisible characters or more than 6000 characters are not put to you but refused.
- After a time limit the connection is closed. The command may still be running there.
- Commands are recorded in the audit log.
