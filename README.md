# synergy-switcher

Detects when Synergy focus enters or leaves the local device and fires configurable actions.

## How it works

Tails the Synergy log and parses screen-switch events. When the mouse/focus enters or leaves this device, it runs whatever commands you've configured.

Synergy 3.9+ writes JSON Lines to `~/.local/state/Synergy/synergy.jsonl`; older versions wrote a plain-text `synergy.log`. Both are supported and the correct one is auto-detected, or set `log_path` / pass `--log-path`.

Synergy-switcher itself does not reach across desktops, it only acts on the device it is running on. To get custom actions on multiple computers, each device must run its own instance of synergy-switcher, with its own synergy-switcher config file.

## Install

### Option 1: pipx (recommended) — isolates the package, puts the binary on PATH

```bash
pipx install /path/to/synergy-switcher
synergy-switcher --verbose
```

### Option 2: pip in a venv

```bash
cd /path/to/synergy-switcher
python -m venv .venv
.venv/bin/pip install -e .
.venv/bin/synergy-switcher
```

### Option 3: run without installing

```bash
cd /path/to/synergy-switcher
python src/synergy_switcher/core.py
```

## Configuration

Copy the example config and edit it:

```bash
mkdir -p ~/.config/synergy-switcher

cp -ai config.EXAMPLE.toml ~/.config/synergy-switcher/config.toml
```

Then edit `~/.config/synergy-switcher/config.toml` to match your screens and desired actions. See [config.EXAMPLE.toml](config.EXAMPLE.toml) for all available options.

### Template variables

| Variable       | Description |
|----------------|-------------|
| `{local}`      | This device's screen ID |
| `{remote}`     | The other device's screen ID |
| `{local_name}` | Friendly name of this device (from `[screens]`) |
| `{remote_name}`| Friendly name of the other device (from `[screens]`) |
| `{from}`       | Originating screen ID |
| `{to}`         | Destination screen ID |
| `{from_name}`  | Friendly name of originating screen |
| `{to_name}`    | Friendly name of destination screen |
| `{kind}`       | Event kind (`entered` / `left` / `role_changed`) |
| `{timestamp}`  | Timestamp from the Synergy log |

### Optional settings

```toml
# Path to the synergy log (default: auto-detected)
log_path = "~/.local/state/Synergy/synergy.jsonl"

# Log poll interval in seconds (default: 0.5)
poll_interval = 0.5

# Role check interval in seconds (default: 5.0)
role_check_interval = 5.0

# How to detect Primary/Secondary, tried in order until one succeeds
# "ps" inspects the synergy-core process, "api" queries the Synergy service
role_methods = ["ps", "api"]

# Synergy service API base URL, used by the "api" role method
api_url = "http://127.0.0.1:24803/v1"
```

## Usage

```bash
synergy-switcher              # run (stays in foreground)
synergy-switcher --dry-run    # log what would run, don't execute
synergy-switcher --verbose    # debug logging
synergy-switcher --watch      # hot-reload the config when it changes
synergy-switcher --log-path ~/.local/state/Synergy/synergy.jsonl
synergy-switcher --version    # print version
```

## Example: auto-pause music on focus leave

```toml
[actions]
OnLeaveExec = "playerctl pause"
OnEnterExec = "playerctl play"
```

## Example: log focus changes with timestamps and screen names

```toml
[actions]
OnLeaveExec = """
  bash -c 'echo "[{timestamp}] left to {to_name}" >> ~/synergy-events.log'
"""
OnEnterExec = """
  bash -c 'echo "[{timestamp}] entered from {from_name}" >> ~/synergy-events.log'
"""
```

## Host/remote role detection

Every `role_check_interval` seconds (default 5) the tool checks whether this machine is the Primary (running `synergy-core server`) or the Secondary (running `synergy-core client`). When the role changes, it fires `OnRoleChangeExec`.

The check tries each method in `role_methods` in order and uses the first that succeeds:

| Method | How | Notes |
|--------|-----|-------|
| `ps` | greps `ps aux` for `synergy-core server` / `client` | no external dependency |
| `api` | reads `customConfig.isServer` from the Synergy service | needs the service running |

## Requirements

- Python ≥ 3.11 (stdlib `tomllib` added in 3.11)
- Synergy 3 (tested with 3.6 plain-text logs and 3.9.1 JSON Lines)

Writted with the help of OpenCode.
