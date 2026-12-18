"""Run a fixed main checkout's actual legacy calendar against disposable loopback stock."""

import asyncio
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import aiohttp


MAIN_SHA = "f0e1f7bda4abdb8e333de0375c97d5e7ce49af5f"
LOOPBACK = "http://127.0.0.1:1337"


def events_payload(events):
    return sorted([
        {"uid": event.uid, "start": event.start.isoformat(), "end": event.end.isoformat(),
         "summary": event.summary, "description": event.description, "location": event.location}
        for event in events
    ], key=lambda event: (event["start"], event["uid"]))


async def run(root: Path, start: datetime, end: datetime):
    head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if head != MAIN_SHA or subprocess.check_output(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"], text=True,
    ).strip():
        raise RuntimeError("Main calendar checkout is not the reviewed clean commit")
    sys.path.insert(0, str(root))
    from custom_components.nightscout_extended import api, calendar

    if not all(Path(module.__file__).resolve().is_relative_to(root) for module in (api, calendar)):
        raise RuntimeError("Main probe imported the wrong product")
    async with aiohttp.ClientSession() as session:
        client = api.NightscoutClient(session, LOOPBACK, None)
        # No cached poll: any fallback in the historical reader must fail this comparison.
        entity = SimpleNamespace(coordinator=SimpleNamespace(client=client))
        events = await calendar.NightscoutTreatmentsCalendar.async_get_events(entity, None, start, end)
    return {"sha": head, "events": events_payload(events)}


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve(strict=True)
    start, end = (datetime.fromisoformat(value) for value in sys.argv[2:4])
    print(json.dumps(asyncio.run(run(root, start, end))))
