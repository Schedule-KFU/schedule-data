"""Read journalistic profiles from multi-page exam timetables in the original OCR coordinates."""
from collections import Counter
import re

from portal_session_tables import GROUP, ROOM, TIME, clock, event, parse_day, split_title


def journalism_events(doc, pages):
    columns = {}
    for boxes in pages:
        points = [(x + w / 2, y + h / 2, text) for x, y, w, h, text in boxes]
        headers = []
        for x, y, text in points:
            if not text.startswith("13.3-"):
                continue
            match = GROUP.match(text.split("(")[0].replace(" ", ""))
            if match:
                headers.append((match[0], x))
        if headers:
            counts = Counter(group for group, x in headers)
            # OCR can read both Б and В as a Latin B. Omit ambiguous columns.
            columns = {group: x for group, x in headers if counts[group] == 1 and "B" not in group}
        elif any(t.startswith("Дата") for x, y, t in points):
            columns = {}
        dates = [(y, parse_day(t)) for x, y, t in points if x < .24 and parse_day(t)]
        if not dates:
            continue
        for group, center in columns.items():
            lines = sorted((y, t) for x, y, t in points if abs(x - center) < .062)
            for i, (top, first) in enumerate(lines):
                if not TIME.match(first) or not clock(first):
                    continue
                parts = [first]
                end = top
                for y, text in lines[i + 1:]:
                    if y - end > .05 or y - top > .23 or TIME.match(text):
                        break
                    parts.append(text)
                    end = y
                near = sorted((abs(y - (top + end) / 2), day) for y, day in dates)
                if near[0][0] > .05 or (len(near) > 1 and near[1][0] - near[0][0] < .015):
                    continue
                raw = " ".join(parts)
                room = ROOM.search(raw)
                if not room:
                    continue
                title = raw[TIME.match(raw).end():room.start()].strip()
                subject, teacher = split_title(title)
                item = event(doc, near[0][1], subject, teacher, first, raw[room.start():], raw)
                if item:
                    yield group, item
