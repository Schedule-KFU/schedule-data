"""Read the different KFU winter 2026/27 table layouts, without guessing missing dates."""
import re
from datetime import date

GROUP = re.compile(r"(?<![\d.])(?:100|\d{2}(?:[.,]\d)?)-\d{3,4}[а-яёa-z]{0,2}(?!\d)", re.I)
DAY = re.compile(r"(?<!\d)(\d{1,2})[.,]\s*(12|01)(?:\.(\d{4}|\d{2}))?(?![.\d])")
TIME = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.](\d{2})(?!\d)")
ROOM = re.compile(r"\b[аa][уyu][дd](?:итория)?[. №:-]*([а-яa-z]?\d+[а-яa-z]?(?:/\d+)?)", re.I)
NAME = re.compile(r"(?:[А-ЯЁA-Z][а-яёa-z-]{2,}\s*[А-ЯЁA-Z]\.\s*[А-ЯЁA-Z]\.?|"
                  r"[А-ЯЁA-Z]\.\s*[А-ЯЁA-Z]\.\s*[А-ЯЁA-Z][а-яёa-z-]{2,})")
FULL_NAME = re.compile(r"([А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+ [А-ЯЁ][а-яё-]+)$")
CREDIT_DOCS = {"ai6", "ecology0", "ecology2", "imo6", "ifmk0", "ifmk2", "ifmk3", "ifmk5", "ifmk7"}


def parse_day(value):
    match = DAY.search(value)
    if not match:
        return None
    day, month, year = match.groups()
    expected = 2026 if month == "12" else 2027
    if year and int(year) not in (expected, expected % 100):
        return None
    try:
        return date(expected, int(month), int(day))
    except ValueError:
        return None


def clock(value):
    if re.fullmatch(r"\d{3,4}", value):
        value = value[:-2] + ":" + value[-2:]
    match = TIME.search(value)
    if match and 7 <= int(match[1]) <= 22 and int(match[2]) < 60:
        return f"{int(match[1]):02}:{match[2]}"
    return ""


def location(value):
    value = value.strip(" ,.()")
    match = ROOM.search(value)
    if match:
        return match[1], (value[:match.start()] + value[match.end():]).strip(" ,.")
    address, sep, room = value.rpartition(",")
    if sep and re.fullmatch(r"\s*\d+[а-я]?", room) and re.search(r"\d", address):
        return room.strip(), address.strip()
    if re.match(r"^(?:ул\.|[сc]/[кk]|СК |дист)", value, re.I):
        return "", value
    return value, ""


def split_title(text, design=False):
    text = re.sub(r"^(?:экзамен|консультация|зач[её]т)\b[.:\s-]*", "", text, flags=re.I)
    text = text.strip(" ,()")
    match = NAME.search(text) or (FULL_NAME.search(text) if design else None)
    if not match:
        return text, ""
    return re.sub(r"\bпреп\.?\s*$", "", text[:match.start()]).rstrip(" ,("), text[match.start():]


def event(doc, day, subject, teacher, when, place, raw):
    if DAY.search(subject) or re.search(r"https?://", raw, re.I) or len(subject) > 180:
        return None
    if not day or len(re.findall("[А-Яа-яЁё]", subject)) < 3:
        return None
    if doc in CREDIT_DOCS or (doc.startswith(("ipo", "isfn", "imo")) and day.month == 12):
        kind = "diff_credit" if re.search(r"с оценкой|диф.*зач", raw, re.I) else "credit"
    else:
        kind = "consultation" if re.search(r"\bконсульт", raw, re.I) else "exam"
    room, building = location(place)
    start = clock(when)
    return dict(kind=kind, date=day.isoformat(), dateLabel=day.strftime("%d.%m.%Y"),
                subject=subject.strip(), teacher=teacher.strip(), time=start, timeStart=start,
                room=room, building=building, rawText=raw, isDistance="дистанц" in raw.lower())


def grid(doc, lines):
    """Group per column. Blank cells and the second date column in IMM are significant."""
    columns, day = {}, None
    for line in lines:
        cells = line.split("\t")
        header = re.sub(r"(?<=\d) +(?=[.\d-])|(?<=[.-]) +(?=\d)", "", line)
        if doc.startswith("isfn"):
            # OCR inserts spaces inside individual IDs. Keep adjacent IDs separate.
            header = re.sub(r"1 *3 *\. *[12] *- *\d *\d *\d[А-Яа-яA-Za-z]?",
                            lambda m: m[0].replace(" ", ""), line)
        if doc.startswith("iuef"):
            header = re.sub(r"(?<!\d)14([165])-(?=\d{3})", r"14.\1-", header)
        if GROUP.search(header):
            columns = {i: GROUP.findall(cell) for i, cell in enumerate(header.split("\t")) if GROUP.search(cell)}
            if doc.startswith("isfn") and len(cells) == 1:
                # The sociology table prints both subdivisions in one header.
                columns = {}
                for gid in GROUP.findall(header):
                    last = columns.get(len(columns), [])
                    if last and last[0].lower().endswith(("a", "а")) and gid[:-1] == last[0][:-1] and gid[-1] in "6бБ":
                        last.append(gid[:-1] + "Б")
                    else:
                        columns[len(columns) + 1] = [gid]
            elif doc.startswith("iuef"):
                columns = {i: ids for i, ids in columns.items() if i and len(ids) == 1}
            elif len(cells) == 1:
                ids = GROUP.findall(header)
                columns = {i: [group] for i, group in enumerate(ids, 1)} if len(ids) == len(set(ids)) else {}
            day = None
            continue
        if not columns:
            continue
        if doc.startswith("isfn") and min(columns) == 2:
            # The left border sometimes produces a phantom column in only part
            # of the page. Anchor each fragment to its own date column.
            first = min(columns)
            if max(columns) - first + 1 != len(columns):
                continue
            offset = 1 if not cells[0].strip() and len(cells) > 1 else 0
            day = parse_day(cells[offset])
            values = cells[offset+1:]
            if len(values) > len(columns):
                filled = [c for c in values if c.strip()]
                if len(filled) == len(columns):
                    values = filled
                elif any(c.strip() for c in values[len(columns):]):
                    continue
            cells = [""] * first + values
        elif doc == "imm0":
            # The second printed sheet begins with subjects, with dates down the middle.
            dates = {parse_day(c) for c in cells if re.match(r"^\d{1,2}\.01\s", c)}
            day = next(iter(dates)) if len(dates) == 1 else None
        else:
            day = parse_day(cells[0])
        if not day or max(columns) >= len(cells):
            continue
        for i, groups in columns.items():
            for part in re.split(r"\s+(?=\d{1,2}[:.]\d\d\s+)", cells[i].strip()):
                if not part or re.search(r"\.20\d\d", part):
                    continue
                if doc.startswith("iuef") and not TIME.match(part):
                    continue
                when = part
                text = TIME.sub("", part, count=1).strip()
                if doc.startswith("iuef") and not re.match(r"^(?:эк|конс)", text, re.I):
                    continue
                room = ROOM.search(text)
                if not room and doc == "imm0":
                    room = re.search(r"\b\d{3,4}[а-я]?$", text)
                title, teacher = split_title(text[:room.start()] if room else text, doc.startswith("design"))
                for group in groups:
                    yield group, event(doc, day, title, teacher, when, text[room.start():] if room else "", part)


def row_tables(doc, lines):
    """Explicit group rows and six-column lists under an individual group heading."""
    group = None
    graded = False
    for line in lines:
        if doc.startswith("ifmk"):
            # Scanned faculty codes sometimes have a zero in place of the dot.
            # Restrict correction to the three known departments in these lists.
            line = re.sub(r"(?<!\d)100([123])-(?=\d{3}\b)", r"10.\1-", line)
            line = re.sub(r"(?<!\d)10Л-(?=\d{3}\b)", "10.1-", line)
            line = re.sub(r"(?<!\d)10-?3-(?=\d{3}\b)", "10.3-", line)
            heading = " ".join(line.lower().replace("ё", "е").split())
            if re.fullmatch(r"зачеты?( с оценкой)?", heading):
                graded = "оценкой" in heading
                continue
        cells = [c.strip() for c in line.split("\t")]
        if doc.startswith(("ipo", "ifmk")):
            # Unreadable heading must invalidate the preceding group, including on the same page.
            if GROUP.search(line) or re.search(r"групп[аы]|курс,?\s*гр|10[.Л,]?-\d{3}", line, re.I):
                ids = GROUP.findall(line)
                group = ids[0] if len(ids) == 1 else None
                graded = False
                continue
        else:
            group = cells[0] if GROUP.fullmatch(cells[0]) else None
        if not group or len(cells) != 6:
            if doc.startswith("ecology") and (match := GROUP.match(line)):
                day = DAY.search(line)
                if day and (time := TIME.search(line, day.end())):
                    subject, teacher = split_title(line[match.end():day.start()].strip())
                    if teacher:
                        yield match[0], event(doc, parse_day(day[0]), subject, teacher, time[0], line[time.end():], line)
            continue
        if doc.startswith("chemistry"):
            _, dt, time, subject, teacher, place = cells
        elif doc.startswith("ifmk"):
            if parse_day(cells[2]):
                _, subject, dt, time, place, teacher = cells
            else:
                _, subject, place, teacher, dt, time = cells
        else:
            _, subject, teacher, dt, time, place = cells
        item = event(doc, parse_day(dt), subject, teacher, time, place, line)
        if item and graded and item["kind"] == "credit":
            item["kind"] = "diff_credit"
        yield group, item


def international(doc, lines):
    group, headings = None, []
    for line in lines:
        cells = line.split("\t")
        if doc == "imo7":
            if not GROUP.fullmatch(cells[0]):
                if len(cells) > 1:
                    headings = cells
                continue
            if len(cells) == len(headings):
                for title, raw in zip(headings[1:], cells[1:]):
                    if day := DAY.search(raw):
                        subject, teacher = split_title(title)
                        tail = raw[day.end():]
                        room = ROOM.search(tail)
                        yield cells[0], event(doc, parse_day(day[0]), subject, teacher, tail,
                                              tail[room.start():] if room else "", raw)
            continue
        if GROUP.search(line) or re.search(r"\bгруппа\b|04[.,]\d-", line, re.I):
            ids = GROUP.findall(line)
            group = ids[0] if len(ids) == 1 else None
            continue
        match = DAY.search(line)
        if not match or not group or len(DAY.findall(line)) != 1:
            continue
        tail = line[match.end():].strip()
        if doc == "imo6":
            title = re.sub(r"^\d+[.)]\s*", "", line[:match.start()]).rstrip(" -–")
            yield group, event(doc, parse_day(match[0]), title, tail.strip(" ()"), "", "", line)
        elif match.start() == 0:
            when = TIME.match(tail)
            text = tail[when.end():].strip() if when else tail
            room = re.match(r"\d{3,4}", text)
            text = text[room.end():].strip() if room else text
            subject, teacher = text.rsplit("\t", 1) if "\t" in text else split_title(text)
            yield group, event(doc, parse_day(match[0]), subject, teacher, when[0] if when else "",
                               room[0] if room else "", line)


def parse_document(doc, payload):
    if doc.startswith(("ipo", "ifmk", "chemistry", "ecology", "geology")):
        reader = row_tables
    elif doc.startswith("imo"):
        reader = international
    else:
        reader = grid
    for page in payload.split("===PAGE_BREAK==="):
        for group, item in reader(doc, page.splitlines()):
            if item:
                yield group.replace(",", "."), item
