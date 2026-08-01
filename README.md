# xmr-daemon

Distributed Monero mining monitor. One hub aggregates hashrate from multiple XMRig miners. Live dashboard shows combined + per-miner stats.

**Three modes, one script:**

- `serve` — aggregation hub (runs on one machine)
- `agent` — reports local XMRig stats to hub (runs on every miner)
- `watch` — live dashboard (runs anywhere)

## Architecture

```
┌─────────────┐  POST /report   ┌──────────┐  GET /stats   ┌────────────┐
│  agent      │ ───────────────→│  hub     │ ←─────────────│  watch     │
│  (miner 1)  │                 │  (serve) │               │  (dashboard)
└─────────────┘                 └──────────┘               └────────────┘
                                     ↑
┌─────────────┐                     │
│  agent      │ ────────────────────┘
│  (miner 2)  │
└─────────────┘
```

- Agents poll local XMRig HTTP API every N seconds
- Agents POST stats to hub
- Dashboard polls hub every N seconds
- Miners drop after 30s of no reports (auto-reconnect on restart)

## Requirements

- Python 3.9+
- Optional: `rich` for color dashboard (`pip install rich`)
- XMRig HTTP API enabled on every miner
- macOS or Linux

Make the script executable:

```bash
chmod +x xmr-daemon
./xmr-daemon --help
```

## Quick Start

### 1. Enable XMRig HTTP API on every miner

In each miner's `config.json`:

```json
"http": {
    "enabled": true,
    "host": "127.0.0.1",
    "port": 8080,
    "access-token": null,
    "restricted": true
}
```

**Important:** `restricted: true` means read-only WITHOUT token — the naming is inverted from intuition. Do not set `restricted: false` (that requires a token).

Restart XMRig after editing config.

### 2. Start the hub

On your primary machine:

```bash
# Safe default: localhost only
./xmr-daemon serve

# Localhost plus one LAN interface; repeat --host as needed
./xmr-daemon serve --host 127.0.0.1 --host 192.168.1.10

# or with custom port:
./xmr-daemon serve --port 12345
```

The default binds only `127.0.0.1`. Never use `--host 0.0.0.0` unless every
interface is trusted. Bind the exact LAN address instead; this avoids accidental
WAN, VPN, or container-interface exposure.

For LAN use, create one shared token and keep its file private:

```bash
mkdir -p ~/.config/xmr-daemon
umask 077
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' \
  > ~/.config/xmr-daemon/token
./xmr-daemon serve --host 127.0.0.1 --host 192.168.1.10 \
  --token-file ~/.config/xmr-daemon/token
```

Copy that token to each agent/dashboard host through a secure channel. Token
files must be mode `0600` or stricter. Tokens are read from files, never command
arguments, keeping the secret out of process listings.

### 3. Start an agent on each miner

```bash
./xmr-daemon agent --server HUB_IP:9696 --name basement-rig \
  --token-file ~/.config/xmr-daemon/token
# optionally report the last five wallet-address characters:
./xmr-daemon agent --server HUB_IP:9696 --name basement-rig \
  --wallet-suffix A1b2C \
  --token-file ~/.config/xmr-daemon/token
```

### 4. Open the dashboard

```bash
./xmr-daemon watch --server HUB_IP:9696 \
  --token-file ~/.config/xmr-daemon/token
# localhost:9696 is the default:
./xmr-daemon watch --token-file ~/.config/xmr-daemon/token
# fallback suffix for agents that do not report one yet:
./xmr-daemon watch --server HUB_IP:9696 --wallet-suffix A1b2C \
  --token-file ~/.config/xmr-daemon/token
# plain text mode (no dependencies):
./xmr-daemon watch --server HUB_IP:9696 --plain \
  --token-file ~/.config/xmr-daemon/token
```

### Optional pause/resume controls

Copy `deploy/control.example.json` outside the repository, fill in each miner's
service details, then start the Rich dashboard with it:

```bash
mkdir -p ~/.config/xmr-daemon
cp deploy/control.example.json ~/.config/xmr-daemon/control.json
chmod 600 ~/.config/xmr-daemon/control.json
./xmr-daemon watch --server HUB_IP:9696 \
  --control-config ~/.config/xmr-daemon/control.json
```

Press `P` to pause every configured miner. Press `R` to resume them. The same
operations are available without the dashboard:

```bash
./xmr-daemon control pause --config ~/.config/xmr-daemon/control.json
./xmr-daemon control resume --config ~/.config/xmr-daemon/control.json
```

Controls execute only fixed `systemd`, `launchd`, or `tmux` operations. The
hub exposes no control endpoint, so LAN clients cannot trigger commands. Keep
the local control file private because it can contain usernames, hostnames,
and private network addresses. Remote system-service methods require existing
passwordless `sudo` permission for only the service action they use.

## Privacy and trust boundary

- Hub defaults to localhost. LAN exposure requires explicit `--host LAN_IP`.
- `/report` and `/stats` require the shared token when `--token-file` is set.
  `/health` stays unauthenticated and returns only `{"status":"ok"}`.
- Agents send an alias/miner ID plus mining metrics. They do not send the local
  hostname or XMRig worker ID. Use `--name` to avoid exposing a hostname as the
  default miner ID.
- Wallet suffix reporting is opt-in. Omit `--wallet-suffix` for maximum privacy.
- HTTP is not encrypted. Shared-token authentication does not replace TLS.
  Use only a trusted wired/Wi-Fi LAN or trusted VPN; use an SSH tunnel across
  untrusted networks.
- Anyone holding the token can read stats and submit reports. Rotate the token
  after device loss or suspected disclosure.

## Dashboard Output

![Sanitized xmr-daemon dashboard showing one example miner](assets/dashboard.png)

Example identity, wallet suffix, timing, and hashrate values are synthetic. The
wallet column displays `—` when agents omit the optional `--wallet-suffix`.

## Installation

### macOS — persistent hub, agent, and miner via launchd

```bash
mkdir -p ~/bin ~/.config/xmr-daemon ~/.config/xmrig \
  ~/.local/state/xmr-daemon ~/.local/state/xmrig ~/Library/LaunchAgents
install -m 0755 xmr-daemon ~/bin/xmr-daemon
chmod 700 ~/.config/xmr-daemon ~/.config/xmrig \
  ~/.local/state/xmr-daemon ~/.local/state/xmrig
cp deploy/com.xmrdaemon.server.plist deploy/com.xmrdaemon.agent.plist \
  deploy/com.xmrig.miner.plist ~/Library/LaunchAgents/
```

Replace every `HOME_PATH` with the absolute home path and every `MINER_NAME`
with a generic public alias. In the server plist, replace `LAN_IP` with the
hub's exact private LAN address. Install XMRig at
`~/bin/xmrig`, its private config at `~/.config/xmrig/config.json`, and create
the token as shown above. Give the hub a DHCP reservation; a changed LAN address
prevents the exact-bind server from starting. Then validate and load:

On remote Mac miners, install only the agent plist, replace `MINER_NAME`, and
replace `localhost:9696` with the hub's LAN address.

```bash
plutil -lint ~/Library/LaunchAgents/com.xmrdaemon.server.plist \
  ~/Library/LaunchAgents/com.xmrdaemon.agent.plist \
  ~/Library/LaunchAgents/com.xmrig.miner.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.xmrdaemon.server.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.xmrdaemon.agent.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.xmrig.miner.plist
```

The miner plist intentionally omits `ProcessType=Background`. That launchd QoS
class can reduce RandomX hashrate by more than 90%. Hub and agent retain it.

Check or stop it:

```bash
launchctl print "gui/$(id -u)/com.xmrig.miner"
launchctl bootout "gui/$(id -u)/com.xmrig.miner"
```

### Linux — persistent agent via systemd user service

```bash
install -Dm755 xmr-daemon ~/.local/bin/xmr-daemon
mkdir -p ~/.config/systemd/user
cp deploy/xmr-reporter.service ~/.config/systemd/user/

# Replace CHANGE_ME:9696 and MINER_NAME, securely install the same token, then load:
systemctl --user daemon-reload
systemctl --user enable --now xmr-reporter.service
systemctl --user status xmr-reporter.service
```

To keep the user service running after logout, enable lingering if your Linux
distribution does not already enable it:

```bash
sudo loginctl enable-linger "$USER"
```

## Fallback Mode — Log Parsing

If XMRig HTTP API is unavailable (older version, disabled), the agent can parse XMRig's stdout log file:

```bash
./xmr-daemon agent --server HUB_IP:9696 --name basement-rig \
  --logfile ~/xmrig.log \
  --token-file ~/.config/xmr-daemon/token
```

Tell XMRig to write a log file first:

```bash
xmrig --log-file="$HOME/xmrig.log"
```

The agent tries HTTP API first, falls back to log parsing when the API is unreachable.

## Hub Endpoints

| Method | Path      | Description                |
|--------|-----------|----------------------------|
| POST   | `/report` | Agent submits miner stats  |
| GET    | `/stats`  | Dashboard fetches all data |
| GET    | `/health` | Liveness check             |

**POST /report** body:

```json
{
    "miner_id": "basement-rig",
    "hashrate": 5120.5,
    "hashrate_10s": 5200.0,
    "uptime": 3600,
    "shares_good": 144,
    "shares_bad": 0
}
```

**GET /stats** response:

```json
{
    "combined_hashrate": 15420.0,
    "miner_count": 3,
    "miners": {
        "basement-rig": {
            "miner_id": "basement-rig",
            "hashrate": 5120.5,
            "hashrate_10s": 5200.0,
            "uptime": 3600,
            "shares_good": 144,
            "last_seen": 1712345678.123
        }
    },
    "server_time": 1712345678.456
}
```

## Notes

- Hub is in-memory only — stats lost on restart
- Shared-token authentication protects reports and stats when configured
- Miners appear as their hostname by default; override with `--name`
- Agents can run on same machine as hub (use `--server localhost:9696`)
- Dashboard shows `rich` TUI if available; falls back to ANSI terminal mode

## Testing

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile xmr-daemon
```

## License

[MIT](LICENSE)
