"""What the long tests put into mailcow, and where they remember it between the stages (~/e2e-state.json)."""
import json
from pathlib import Path

STATE = Path.home() / "e2e-state.json"
DOMAIN = "keep.test"
OUTSIDE = "paula@peer.test"
CALENDAR = "Calendar/personal/e2e.ics"
EVENT = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//mailcow-tests//EN", "BEGIN:VEVENT", "UID:e2e-event",
                     "DTSTAMP:20270101T080000Z", "DTSTART:20270104T090000Z", "DTEND:20270104T100000Z",
                     "SUMMARY:Meeting that must survive", "END:VEVENT", "END:VCALENDAR", ""])


def save(state):
    STATE.touch(mode=0o600)
    STATE.write_text(json.dumps(state))


def load():
    return json.loads(STATE.read_text())
