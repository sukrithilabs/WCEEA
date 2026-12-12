"""Replay student-kit events through local callbacks or validate them with --check."""
import argparse
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
from typing import Callable, Optional


@dataclass(frozen=True)
class Event:
    number: int
    kind: str
    at: datetime
    phone: Optional[str] = None
    text: Optional[str] = None
    profile: Optional[str] = None
    image: Optional[Path] = None


def load_events(scenario: Path, media: Path) -> list[Event]:
    manifest = json.loads((media / "_media_manifest.json").read_text(encoding="utf-8-sig"))
    fixture = json.loads(scenario.read_text(encoding="utf-8-sig"))
    events = []
    for step in fixture["steps"]:
        kind = step["t"]
        if kind not in ("msg", "report", "end"):
            raise ValueError(f"{scenario.name}: unsupported event {kind}")
        image = None
        if media_id := step.get("image"):
            image = (media / manifest[media_id]["filename"]).resolve()
            if not image.is_relative_to(media.resolve()) or not image.is_file():
                raise ValueError(f"{scenario.name}: invalid screenshot for {media_id}")
        events.append(Event(
            number=step["n"], kind=kind, at=datetime.fromisoformat(step["at"]),
            phone=step["phone"] if kind == "msg" else None,
            text=step["text"] if kind == "msg" else None,
            profile=step.get("profile"), image=image,
        ))
    return events


def replay(
    events: list[Event],
    receive: Callable[[Event], object],
    report: Callable[[Event], object],
    finish: Callable[[Event], object],
) -> list[tuple[Event, object]]:
    """Each callback receives the fixture input and returns its own actual result."""
    handlers = {"msg": receive, "report": report, "end": finish}
    return [(event, handlers[event.kind](event)) for event in events]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--check", type=Path, required=True, nargs="+",
                        help="Scenario JSON file(s) to validate before wiring app callbacks")
    args = parser.parse_args()
    media = args.kit / "simulator" / "media"
    for scenario in args.check:
        events = load_events(scenario, media)
        messages = sum(event.kind == "msg" for event in events)
        screenshots = sum(event.image is not None for event in events)
        reports = sum(event.kind == "report" for event in events)
        print(f"{scenario.stem}: {len(events)} events, {messages} messages, "
              f"{screenshots} screenshots, {reports} report requests")


if __name__ == "__main__":
    main()
