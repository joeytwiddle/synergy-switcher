"""Tests for the Synergy 3.9+ JSON Lines log format."""
import json
import os
import tempfile
from pathlib import Path

from src.synergy_switcher.core import LogWatcher, parse_jsonl_line


def rec(msg, ts="2026-12-14T00:00:00.000Z", source="core"):
    return json.dumps({"ts": ts, "source": source, "level": "INFO", "msg": msg})


def test_parse():
    switch = parse_jsonl_line(rec('switch from "a" to "b" at 1511,454'))
    assert switch.kind == "switched", switch
    assert switch.from_screen == "a"
    assert switch.to_screen == "b"
    assert switch.timestamp == "2026-12-14T00:00:00.000Z"

    assert parse_jsonl_line(rec("entering screen")).kind == "entered"
    assert parse_jsonl_line(rec("leaving screen")).kind == "left"

    # Non-core sources and noise must be ignored
    assert parse_jsonl_line(rec("leaving screen", source="service")) is None
    assert parse_jsonl_line(rec("service event: message screenStatus", source="gui-backend")) is None
    assert parse_jsonl_line("not json") is None
    assert parse_jsonl_line("") is None

    print("parse tests passed")


def test_rotation():
    tmp = Path(tempfile.mkdtemp())
    path = tmp / "synergy.jsonl"

    path.write_text(rec("entering screen") + "\n")
    watcher = LogWatcher(path, local_screen="local")
    watcher.seek_to_end()
    assert watcher.read_new_events() == []

    with open(path, "a") as f:
        f.write(rec('switch from "a" to "b" at 1,2') + "\n")
        f.write(rec("leaving screen") + "\n")

    events = watcher.read_new_events()
    assert [e.kind for e in events] == ["switched", "left"], events
    assert events[1].to_screen == "b"

    # Rotate: old content moves to .1, a fresh file appears
    os.rename(path, tmp / "synergy.jsonl.1")
    path.write_text(rec("entering screen") + "\n" + rec('switch from "b" to "a" at 3,4') + "\n")

    assert watcher.read_new_events() == [], "rotation must not replay the new file"

    with open(path, "a") as f:
        f.write(rec("entering screen") + "\n")
    assert [e.kind for e in watcher.read_new_events()] == ["entered"]

    print("rotation tests passed")


if __name__ == "__main__":
    test_parse()
    test_rotation()
