"""Engineering PDFs have merged day cells, with group columns continuing across pages."""
import re

from portal_session_tables import GROUP, TIME, clock, event, parse_day, split_title

START = re.compile(r"^(зач[её]т|экзамен|консультация)[.,: ]*", re.I)
AUD = re.compile(r"[аa][уyu][дd][. №:-]*([a-zа-я]?\d{2,4})", re.I)


def engineering_events(doc, pages):
    columns = {}
    for boxes in pages:
        # Work with the original OCR coordinates. Flattening the table loses
        # the distinction between adjacent columns when a border is missing.
        points = [(x + w / 2, y + h / 2, text) for x, y, w, h, text in boxes]
        headings = [(x, t) for x, y, t in points if y < .35 and "16-" in t]
        if headings or any("МИНИСТЕРСТВО" in t for x, y, t in points):
            columns = {t: x for x, t in headings if GROUP.fullmatch(t)}
        dates = [(y, parse_day(t)) for x, y, t in points if x < .16 and parse_day(t)]
        if not columns or not dates:
            continue
        times = [(y, clock(t)) for x, y, t in points if x < .19 and TIME.match(t)
                 and clock(t) and (doc == "ai7" or "-" in t)]
        for group, cx in columns.items():
            lines = sorted((y, text) for x, y, text in points if abs(x - cx) < .064)
            for i, (top, text) in enumerate(lines):
                if not START.match(text):
                    continue
                parts, end = [text], top
                for y, continuation in lines[i + 1:]:
                    if y - end > .019 or y - top > .059 or START.match(continuation):
                        break
                    parts.append(continuation)
                    end = y
                center = (top + end) / 2
                near = sorted((abs(y - center), day) for y, day in dates)
                if near[0][0] > .086 or (len(near) > 1 and near[1][0] - near[0][0] < .015):
                    continue
                day = near[0][1]
                credit = doc == "ai6"
                if credit != (day.month == 12) or credit != text.lower().startswith("зач"):
                    continue
                distance, when = min(((abs(y - center), t) for y, t in times), default=(1, ""))
                raw = " ".join(parts)
                title = START.sub("", raw)
                place = AUD.search(title)
                address = ""
                if place:
                    address = "ауд. " + place[1] + title[place.end():]
                    title = title[:place.start()]
                fields = re.split(r"преп[., ]*", title, maxsplit=1, flags=re.I)
                subject, teacher = fields if len(fields) == 2 else split_title(title)
                item = event(doc, day, subject, teacher, when if distance < .016 else "", address, raw)
                if item:
                    yield group, item
