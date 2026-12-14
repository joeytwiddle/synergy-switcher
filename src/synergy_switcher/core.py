import os
import re
import sys
import json
import time
import signal
import tomllib
import logging
import argparse
import subprocess
import shlex
import urllib.request
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("synergy-switcher")

VERSION = "0.2.0"

# --- Default paths ---

XDG_CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
XDG_STATE_HOME = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))

CONFIG_FILE = XDG_CONFIG_HOME / "synergy-switcher" / "config.toml"

SYNERGY_STATE_DIR = XDG_STATE_HOME / "Synergy"
SYNERGY_CONFIG_DIR = XDG_CONFIG_HOME / "Synergy"
SYNERGY_JSONL = SYNERGY_STATE_DIR / "synergy.jsonl"
SYNERGY_TEXT_LOG = SYNERGY_STATE_DIR / "synergy.log"
SYNERGY_LOCAL_JSON = SYNERGY_CONFIG_DIR / "local.json"
SYNERGY_CONF = SYNERGY_CONFIG_DIR / "synergy.conf"
SYNERGY_CORE_CONF = SYNERGY_CONFIG_DIR / "synergy-core.conf"

DEFAULT_API_URL = "http://127.0.0.1:24803/v1"

def default_log_path() -> Path:
    """Synergy 3.9+ writes JSON Lines; older versions wrote a plain-text log."""
    if SYNERGY_JSONL.exists():
        return SYNERGY_JSONL
    if SYNERGY_TEXT_LOG.exists():
        return SYNERGY_TEXT_LOG
    return SYNERGY_JSONL

# --- Event ---

@dataclass
class Event:
    kind: str
    from_screen: Optional[str] = None
    to_screen: Optional[str] = None
    timestamp: Optional[str] = None

# --- Config ---

@dataclass
class ActionConfig:
    commands: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d) -> "ActionConfig":
        if isinstance(d, str):
            return cls(commands=[d])
        if isinstance(d, list):
            return cls(commands=[str(cmd) for cmd in d])
        if isinstance(d, dict):
            raw = d.get("command", d.get("commands", ""))
            if isinstance(raw, str):
                return cls(commands=[raw])
            if isinstance(raw, list):
                return cls(commands=[str(cmd) for cmd in raw])
        return cls()

@dataclass
class Config:
    log_path: Path = field(default_factory=default_log_path)
    poll_interval: float = 0.5
    role_check_interval: float = 5.0
    role_methods: list[str] = field(default_factory=lambda: ["ps", "api"])
    api_url: str = DEFAULT_API_URL
    OnEnterExec: ActionConfig = field(default_factory=ActionConfig)
    OnLeaveExec: ActionConfig = field(default_factory=ActionConfig)
    OnEnterIfPrimaryExec: ActionConfig = field(default_factory=ActionConfig)
    OnLeaveIfPrimaryExec: ActionConfig = field(default_factory=ActionConfig)
    OnEnterIfSecondaryExec: ActionConfig = field(default_factory=ActionConfig)
    OnLeaveIfSecondaryExec: ActionConfig = field(default_factory=ActionConfig)
    OnRoleChangeExec: ActionConfig = field(default_factory=ActionConfig)
    screens: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()

        if not CONFIG_FILE.exists():
            log.info("no config at %s, using defaults", CONFIG_FILE)
            return cfg

        log.info("loading config from %s", CONFIG_FILE)
        raw = CONFIG_FILE.read_bytes()
        try:
            data = tomllib.loads(raw.decode())
        except Exception as e:
            log.warning("failed to parse config: %s", e)
            return cfg

        if "log_path" in data:
            cfg.log_path = Path(data["log_path"]).expanduser()
        if "poll_interval" in data:
            cfg.poll_interval = float(data["poll_interval"])
        if "role_check_interval" in data:
            cfg.role_check_interval = float(data["role_check_interval"])
        if "role_methods" in data:
            if isinstance(data["role_methods"], str):
                cfg.role_methods = [data["role_methods"]]
            else:
                cfg.role_methods = [str(m) for m in data["role_methods"]]
        if "api_url" in data:
            cfg.api_url = str(data["api_url"])
        if "screens" in data:
            cfg.screens = data["screens"]

        actions = data.get("actions", {})
        for key in ("OnEnterExec", "OnLeaveExec",
                     "OnEnterIfPrimaryExec", "OnLeaveIfPrimaryExec",
                     "OnEnterIfSecondaryExec", "OnLeaveIfSecondaryExec",
                     "OnRoleChangeExec"):
            if key in actions:
                setattr(cfg, key, ActionConfig.from_dict(actions[key]))

        return cfg

# --- Synergy environment ---

def detect_synergy_role(methods: list[str], api_url: str) -> str:
    for method in methods:
        if method == "ps":
            role = _role_from_ps()
        elif method == "api":
            role = _role_from_api(api_url)
        else:
            log.warning("unknown role detection method: %s", method)
            continue

        if role != "unknown":
            log.debug("role %s detected via %s", role, method)
            return role

        log.debug("role detection via %s failed", method)

    return "unknown"

def _role_from_ps() -> str:
    try:
        result = subprocess.run(["ps", "aux"], capture_output=True, text=True, timeout=5)
        for line in result.stdout.splitlines():
            if "synergy-core" not in line:
                continue
            if " server " in line:
                return "host"
            if " client " in line:
                return "remote"
    except Exception:
        pass
    return "unknown"

def _role_from_api(api_url: str) -> str:
    try:
        url = api_url.rstrip("/") + "/settings"
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            data = json.loads(resp.read().decode())
        is_server = data["data"]["customConfig"]["isServer"]
        return "host" if is_server else "remote"
    except Exception:
        return "unknown"

def detect_local_screen_name() -> Optional[str]:
    # Synergy 3.9+ stores it here; the --name flag is gone from the core process
    if SYNERGY_CORE_CONF.exists():
        try:
            text = SYNERGY_CORE_CONF.read_text()
            m = re.search(r'^\s*computerName\s*=\s*(\S+)', text, re.MULTILINE)
            if m:
                return m.group(1)
        except Exception:
            pass

    try:
        result = subprocess.run(["ps", "aux"], capture_output=True, text=True, timeout=5)
        for line in result.stdout.splitlines():
            m = re.search(r'--name\s+(\S+)', line)
            if m:
                return m.group(1)
    except Exception:
        pass

    if SYNERGY_CONF.exists():
        try:
            text = SYNERGY_CONF.read_text()
            m = re.search(r'(?:^|\n)\s+(\S+):\s*$', text, re.MULTILINE)
            if m:
                return m.group(1)
        except Exception:
            pass

    return None

def detect_other_screen_names() -> list[str]:
    if not SYNERGY_CONF.exists():
        return []
    try:
        text = SYNERGY_CONF.read_text()
        m = re.search(r'section:\s+screens\s*\n(.+?)^end', text, re.MULTILINE | re.DOTALL)
        if not m:
            return []
        local = detect_local_screen_name() or ""
        screens = re.findall(r'^\s+(\S+):', m.group(1), re.MULTILINE)
        return [s for s in screens if s != local]
    except Exception:
        return []

def get_display_name(screen_name: str, screens_map: dict[str, str]) -> str:
    return screens_map.get(screen_name, screen_name)

# --- Log parsing ---

SWITCH_RE = re.compile(r'switch from "([^"]+)" to "([^"]+)" at \d+,\d+')
ENTER_RE = re.compile(r'entering screen')
LEAVE_RE = re.compile(r'leaving screen')
TIMESTAMP_RE = re.compile(r'\[([^\]]+)\]')

def _event_from_msg(msg: str, timestamp: Optional[str]) -> Optional[Event]:
    m = SWITCH_RE.search(msg)
    if m:
        return Event(kind="switched", from_screen=m.group(1), to_screen=m.group(2), timestamp=timestamp)

    if ENTER_RE.search(msg):
        return Event(kind="entered", timestamp=timestamp)

    if LEAVE_RE.search(msg):
        return Event(kind="left", timestamp=timestamp)

    return None

def parse_text_line(line: str) -> Optional[Event]:
    """Parse a line from the pre-3.9 plain-text log."""
    if " - " not in line:
        return None

    ts_match = TIMESTAMP_RE.search(line)
    timestamp = ts_match.group(1) if ts_match else None

    parts = line.split(" - ", 2)
    if len(parts) < 3:
        return None

    return _event_from_msg(parts[2], timestamp)

def parse_jsonl_line(line: str) -> Optional[Event]:
    """Parse a line from the 3.9+ JSON Lines log, ignoring non-core sources."""
    line = line.strip()
    if not line:
        return None

    try:
        record = json.loads(line)
    except Exception:
        return None

    if record.get("source") != "core":
        return None

    return _event_from_msg(record.get("msg") or "", record.get("ts"))

# --- Log watcher ---

class LogWatcher:
    def __init__(self, path: Path, local_screen: Optional[str]):
        self.path = path
        self.local_screen = local_screen
        self._pos = 0
        self._ino: Optional[int] = None
        self._pending_switch: Optional[tuple[str, str]] = None
        self._parse = parse_jsonl_line if path.suffix == ".jsonl" else parse_text_line

    def seek_to_end(self):
        if self.path.exists():
            st = self.path.stat()
            self._pos = st.st_size
            self._ino = st.st_ino

    def read_new_events(self) -> list[Event]:
        try:
            st = self.path.stat()
        except OSError:
            return []

        if self._ino is None:
            self._ino = st.st_ino

        # Rotation: new file, so pick up from its end rather than replaying it
        if st.st_ino != self._ino:
            log.info("log rotated, resuming at end of %s", self.path)
            self._pos = st.st_size
            self._ino = st.st_ino
            self._pending_switch = None
            return []

        if st.st_size < self._pos:
            self._pos = 0

        if st.st_size <= self._pos:
            self._pos = st.st_size
            return []

        try:
            with open(self.path, "r") as f:
                f.seek(self._pos)
                new_data = f.read()
                self._pos = f.tell()
        except OSError:
            return []

        events = []
        for line in new_data.splitlines():
            raw = self._parse(line)
            if not raw:
                continue

            if raw.kind == "switched":
                self._pending_switch = (raw.from_screen, raw.to_screen)
                events.append(raw)
                continue

            if raw.kind in ("entered", "left") and self._pending_switch:
                raw.from_screen, raw.to_screen = self._pending_switch

            events.append(raw)

        return events

# --- Action execution ---

@dataclass
class QueuedEvent:
    event: Event
    cfg: Config
    current_role: str
    dry_run: bool

# Queue for synchronous event processing
_event_queue: list[QueuedEvent] = []

def _try_run(action_cfg: ActionConfig, event: Event, cfg: Config, dry_run: bool):
    for cmd in action_cfg.commands:
        cmd_str = _render_command(cmd, event, cfg)
        if dry_run:
            log.info("[DRY-RUN] would run: %s", cmd_str)
        else:
            _run_command(cmd_str)

def run_actions(event: Event, cfg: Config, current_role: str, dry_run: bool = False):
    action_map = {
        "entered": cfg.OnEnterExec,
        "left": cfg.OnLeaveExec,
        "role_changed": cfg.OnRoleChangeExec,
    }
    action_cfg = action_map.get(event.kind)
    if action_cfg is not None:
        _try_run(action_cfg, event, cfg, dry_run)

    if current_role == "host":
        if event.kind == "entered":
            _try_run(cfg.OnEnterIfPrimaryExec, event, cfg, dry_run)
        elif event.kind == "left":
            _try_run(cfg.OnLeaveIfPrimaryExec, event, cfg, dry_run)
    elif current_role == "remote":
        if event.kind == "entered":
            _try_run(cfg.OnEnterIfSecondaryExec, event, cfg, dry_run)
        elif event.kind == "left":
            _try_run(cfg.OnLeaveIfSecondaryExec, event, cfg, dry_run)

def _process_event_queue():
    while _event_queue:
        qe = _event_queue.pop(0)
        _handle_event(qe.event, qe.cfg, qe.current_role, qe.dry_run)

def _handle_event(event: Event, cfg: Config, current_role: str, dry_run: bool):
    screen_map = cfg.screens or {}
    parts = [f"event: {event.kind}"]
    if event.from_screen:
        parts.append(f"from={get_display_name(event.from_screen, screen_map)}")
    if event.to_screen:
        parts.append(f"to={get_display_name(event.to_screen, screen_map)}")
    log.info(" ".join(parts))
    run_actions(event, cfg, current_role, dry_run)

def _render_command(template: str, event: Event, cfg: Config) -> str:
    screen_map = cfg.screens or {}
    local = detect_local_screen_name() or ""
    others = detect_other_screen_names()
    other_default = others[0] if others else ""
    from_screen = event.from_screen or ""
    to_screen = event.to_screen or ""

    # to_name = destination of the mouse movement
    # from_name = origin of the mouse movement
    # entering → mouse arrived here, so destination = local, origin = other
    # leaving  → mouse went elsewhere, so destination = other, origin = local
    if not to_screen and event.kind == "entered":
        to_screen = local
    elif not to_screen and event.kind == "left":
        to_screen = other_default

    if not from_screen and event.kind == "entered":
        from_screen = other_default
    elif not from_screen and event.kind == "left":
        from_screen = local

    other_screen = from_screen if event.kind == "entered" else to_screen
    if not other_screen:
        other_screen = to_screen or from_screen or local or other_default

    ctx = {
        "local": local,
        "local_name": get_display_name(local, screen_map),
        "remote": other_screen,
        "remote_name": get_display_name(other_screen, screen_map),
        "from": from_screen,
        "to": to_screen,
        "from_name": get_display_name(from_screen, screen_map),
        "to_name": get_display_name(to_screen, screen_map),
        "kind": event.kind,
        "timestamp": event.timestamp or "",
    }

    try:
        return template.format(**ctx)
    except Exception as e:
        log.error("failed to expand template %r: %s", template, e)
        return ""

def _run_command(cmd_str: str):
    if not cmd_str:
        return
    try:
        log.info("running: %s", cmd_str)
        subprocess.Popen(shlex.split(cmd_str), start_new_session=True)
    except Exception as e:
        log.error("failed to run command: %s", e)

# --- Main ---

_should_run = True

def _signal_handler(signum, frame):
    global _should_run
    _should_run = False
    log.info("shutting down...")

def print_startup_banner(cfg: Config, role: str, local: Optional[str]):
    log.info("  role: %s", role)
    log.info("  local screen: %s", local)
    log.info("  watching: %s", cfg.log_path)
    for name in ("OnEnterExec", "OnLeaveExec",
                  "OnEnterIfPrimaryExec", "OnLeaveIfPrimaryExec",
                  "OnEnterIfSecondaryExec", "OnLeaveIfSecondaryExec",
                  "OnRoleChangeExec"):
        cmds = getattr(cfg, name, ActionConfig()).commands
        if cmds:
            log.info("  %s: %s", name, cmds if len(cmds) > 1 else cmds[0])

def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="synergy-switcher")
    p.add_argument("--version", action="version", version=f"synergy-switcher {VERSION}")
    p.add_argument("--dry-run", action="store_true", help="Log what would be run without executing")
    p.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")
    p.add_argument("--watch", "-w", action="store_true",
                   help="Watch config file for changes and hot-reload")
    p.add_argument("--log-path", type=Path,
                   help="Synergy log file to watch (.jsonl or .log); overrides config")
    return p.parse_args(argv)

def main():
    args = parse_args(sys.argv[1:])

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    log.info("synergy-switcher v%s starting", VERSION)

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    cfg = Config.load()
    if args.log_path:
        cfg.log_path = args.log_path.expanduser()
    local_screen = detect_local_screen_name()
    current_role = detect_synergy_role(cfg.role_methods, cfg.api_url)
    watcher = LogWatcher(cfg.log_path, local_screen)
    watcher.seek_to_end()

    print_startup_banner(cfg, current_role, local_screen)

    if args.dry_run:
        log.info("dry-run mode enabled, no commands will execute")

    config_mtime = CONFIG_FILE.stat().st_mtime if CONFIG_FILE.exists() else 0
    last_role_check = 0.0

    while _should_run:
        now = time.monotonic()

        if args.watch:
            try:
                new_mtime = CONFIG_FILE.stat().st_mtime
                if new_mtime != config_mtime:
                    log.info("------------------------------------------------------------")
                    log.info("config changed, reloading")
                    cfg = Config.load()
                    config_mtime = new_mtime
                    watcher = LogWatcher(cfg.log_path, local_screen)
                    watcher.seek_to_end()
                    log.info("reloaded config")
                    for name in ("OnEnterExec", "OnLeaveExec",
                                  "OnEnterIfPrimaryExec", "OnLeaveIfPrimaryExec",
                                  "OnEnterIfSecondaryExec", "OnLeaveIfSecondaryExec",
                                  "OnRoleChangeExec"):
                        cmds = getattr(cfg, name, ActionConfig()).commands
                        if cmds:
                            log.info("  %s: %s", name, cmds if len(cmds) > 1 else cmds[0])
            except OSError:
                pass

        events = watcher.read_new_events()
        for event in events:
            _event_queue.append(QueuedEvent(event, cfg, current_role, args.dry_run))

        _process_event_queue()

        if now - last_role_check >= cfg.role_check_interval:
            last_role_check = now
            new_role = detect_synergy_role(cfg.role_methods, cfg.api_url)
            if new_role != current_role:
                log.info("role changed: %s -> %s", current_role, new_role)
                old_role = current_role
                current_role = new_role
                event = Event(kind="role_changed", from_screen=old_role, to_screen=new_role)
                _event_queue.append(QueuedEvent(event, cfg, current_role, args.dry_run))

        time.sleep(cfg.poll_interval)

    _process_event_queue()
    log.info("goodbye")


if __name__ == "__main__":
    main()
