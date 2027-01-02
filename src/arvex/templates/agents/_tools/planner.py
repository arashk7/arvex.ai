"""A small calendar and task list kept as readable JSON files in the workspace."""

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

CALENDAR, TASKS = "calendar.json", "tasks.json"


def load(workspace, name):
    file = workspace / name
    if file.is_symlink():
        raise ValueError(f"{name} cannot be a symbolic link.")
    if not file.exists():
        return []
    items = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError(f"{name} must contain a list. Fix or move the file first.")
    return items


def store(workspace, name, text):
    if (workspace / name).is_symlink():
        raise ValueError(f"{name} cannot be a symbolic link.")
    with NamedTemporaryFile("w", encoding="utf-8", newline="", dir=workspace, prefix=".arvex-", delete=False) as stream:
        stream.write(text)
    os.chmod(stream.name, 0o644)
    Path(stream.name).replace(workspace / name)


def save(workspace, name, items):
    store(workspace, name, json.dumps(items, indent=2, ensure_ascii=False) + "\n")


def next_id(items):
    return max((item["id"] for item in items), default=0) + 1


def moment(value):
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("Write dates and times as YYYY-MM-DDTHH:MM.") from None
    if parsed.tzinfo is not None:
        raise ValueError("Use local times without a timezone.")
    return parsed


def stamp(value):
    return value.isoformat(timespec="minutes")


def today(*, workspace):
    now = datetime.now().astimezone()
    return {"now": stamp(now.replace(tzinfo=None)), "weekday": now.strftime("%A"), "timezone": str(now.tzinfo)}


def overlapping(events, start, end):
    return [event for event in events if moment(event["start"]) < end and start < moment(event["end"])]


def list_events(*, workspace, start, end):
    events = overlapping(load(workspace, CALENDAR), moment(start), moment(end))
    return {"events": sorted(events, key=lambda event: event["start"])}


def add_event(*, workspace, title, start, end, notes="", allow_overlap=False):
    begins, ends = moment(start), moment(end)
    if ends <= begins:
        raise ValueError("The event must end after it starts.")
    events = load(workspace, CALENDAR)
    clash = overlapping(events, begins, ends)
    if clash and not allow_overlap:
        raise ValueError("This time overlaps: " + "; ".join(f"{event['title']} ({event['start']} to {event['end']})" for event in clash[:5]))
    event = {"id": next_id(events), "title": title, "start": stamp(begins), "end": stamp(ends), "notes": notes}
    save(workspace, CALENDAR, [*events, event])
    return {"added": event}


def remove_event(*, workspace, id):
    events = load(workspace, CALENDAR)
    removed = [event for event in events if event["id"] == id]
    if not removed:
        raise ValueError("There is no event with that id.")
    save(workspace, CALENDAR, [event for event in events if event["id"] != id])
    return {"removed": removed[0]}


def find_free_time(*, workspace, start, end, minutes, day_start="09:00", day_end="17:00"):
    """List free slots inside working hours on weekdays."""
    begins, ends, length = moment(start), moment(end), timedelta(minutes=minutes)
    if ends <= begins or ends - begins > timedelta(days=62):
        raise ValueError("Choose a period of up to 62 days that ends after it starts.")
    events = sorted(overlapping(load(workspace, CALENDAR), begins, ends), key=lambda event: event["start"])
    free, day = [], begins.date()
    while day <= ends.date() and len(free) < 40:
        opens = max(begins, moment(f"{day}T{day_start}"))
        closes = min(ends, moment(f"{day}T{day_end}"))
        if day.weekday() < 5:
            for event in events:
                if moment(event["start"]) >= closes:
                    break
                if moment(event["start"]) - opens >= length:
                    free.append({"start": stamp(opens), "end": stamp(moment(event["start"]))})
                opens = max(opens, moment(event["end"]))
            if closes - opens >= length:
                free.append({"start": stamp(opens), "end": stamp(closes)})
        day += timedelta(days=1)
    return {"free": free}


def export_calendar(*, workspace):
    """Write calendar.ics, which calendar apps can import."""
    def escape(text):
        text = str(text).replace("\r", "")
        for plain in ("\\", ";", ","):
            text = text.replace(plain, "\\" + plain)
        return text.replace("\n", "\\n")

    def fold(line):
        # Continuation lines start with a space. Limits count bytes, and characters stay whole.
        parts, current = [], ""
        for character in line:
            if len((current + character).encode()) > 73:
                parts.append(current)
                current = ""
            current += character
        return "\r\n ".join([*parts, current])

    events = load(workspace, CALENDAR)
    now = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Arvex//Planner//EN"]
    for event in events:
        lines += ["BEGIN:VEVENT", f"UID:{event['id']}-{moment(event['start']):%Y%m%dT%H%M}@arvex.local", f"DTSTAMP:{now}",
                  f"DTSTART:{moment(event['start']):%Y%m%dT%H%M%S}", f"DTEND:{moment(event['end']):%Y%m%dT%H%M%S}",
                  "SUMMARY:" + escape(event["title"])]
        if event.get("notes"):
            lines.append("DESCRIPTION:" + escape(event["notes"]))
        lines.append("END:VEVENT")
    store(workspace, "calendar.ics", "\r\n".join(map(fold, [*lines, "END:VCALENDAR"])) + "\r\n")
    return {"path": "calendar.ics", "events": len(events)}


def list_tasks(*, workspace, include_done=False):
    return {"tasks": [task for task in load(workspace, TASKS) if include_done or not task["done"]]}


def add_task(*, workspace, title, due="", owner=""):
    if due:
        moment(due)
    tasks = load(workspace, TASKS)
    task = {"id": next_id(tasks), "title": title, "due": due, "owner": owner, "done": False}
    save(workspace, TASKS, [*tasks, task])
    return {"added": task}


def complete_task(*, workspace, id):
    tasks = load(workspace, TASKS)
    task = next((task for task in tasks if task["id"] == id), None)
    if task is None:
        raise ValueError("There is no task with that id.")
    task["done"] = True
    save(workspace, TASKS, tasks)
    return {"completed": task}
