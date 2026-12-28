"""Offline checks of the dated portal sessions. No client snapshots are edited."""
import argparse
import collections
import csv
import hashlib
import json
import os
import re
from datetime import date, time
from pathlib import Path
from urllib.parse import quote

from portal_session_review import reviewed_pages
from session_parser_portal import (ROOT, SOURCES, engineering_events, extract_document,
                                   group_index, group_key, journalism_events, parse_document, reviewed_payload)

GROUP = re.compile(r"(?<!\d)(\d{2}(?:[.,]?\d)?)[-–—](\d{3,4}[а-яa-z]{0,2})", re.I)
DATE = re.compile(r"(?<!\d)([0-3]?\d)[.,](01|12)(?:[.,](202[67]|2[67]))?(?!\d)")
CLOCK = re.compile(r"(?<![\d.])([0-2]?\d)[:.](\d\d)(?![\d.])")
GRID = {"imm", "design", "isfn", "iuef", "ai", "journalism"}
BLOCK = {"ipo", "ifmk", "imo"}
FIELDS = ("group", "date", "timeStart", "subject", "teacher", "room", "building")
LOOKALIKES = str.maketrans("ёacekopmxytbh", "еасекормхутвн")


def norm(text):
    return re.sub(r"[^а-яa-z0-9]", "", text.lower().translate(LOOKALIKES))


def source_key(group, event):
    return group, event["date"], event["timeStart"], event["kind"], event["subject"], event["rawText"]


def track_pages(pages, cursor):
    for i, page in enumerate(pages, 1):
        cursor[0] = i
        yield page


def source_rows(slug, doc, payload, page_count):
    # Replay the first extraction solely to locate candidates in the PDFs.
    if isinstance(payload, dict):
        for n, entries in payload.items():
            for group, item in entries:
                yield n, group, item
    elif isinstance(payload, list):
        cursor = [0]
        parser = engineering_events if slug == "ai" else journalism_events
        for group, item in parser(doc, track_pages(payload, cursor)):
            yield cursor[0], group, item
    else:
        pages = payload.split("===PAGE_BREAK===")
        for i, text in enumerate(pages, 1):
            for group, item in parse_document(doc, text):
                # Older grid caches skip blank pages. Try each possible page offset.
                for offset in range(max(0, page_count - len(pages)) + 1):
                    yield i + offset, group, item


def load_pages(doc, pdf, folder):
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    result = []
    count = json.loads((folder / f"{doc}-1.json").read_bytes())["pages"]
    for n in range(1, count + 1):
        data = json.loads((folder / f"{doc}-{n}.json").read_bytes())
        if data["sha256"] != digest or data["pages"] != count:
            raise ValueError(f"Stale OCR cache for {doc} page {n}")
        result.append(data["lines"])
    return result


def locations(slug, known, args):
    origins = collections.defaultdict(list)
    page_total = 0
    for doc in SOURCES[slug]["documents"]:
        pdf = args.pdf_dir / (doc + ".pdf")
        pages = load_pages(doc, pdf, args.ocr)
        page_total += len(pages)
        cache = None
        if args.grid_cache:
            suffix = (".boxes" if slug in {"ai", "journalism"} else ".wide" if slug == "iuef"
                      else ".ocr" if slug == "ipo" or doc == "isfn1" else ".tsv")
            cache = args.grid_cache / (doc + suffix)
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        payload = reviewed_pages(doc, digest)
        if payload is None:
            if cache and cache.exists():
                payload = json.loads(cache.read_bytes()) if suffix == ".boxes" else cache.read_text()
            else:
                payload = extract_document(doc, pdf.read_bytes())
        payload = reviewed_payload(doc, payload, digest)
        # The first OCR omitted the blank fourth page of this exact scan.
        if doc == "ipo7" and digest == "4f8b59c1a4209aaa79d7497214dd0fd1f99cb487e3c41313864d46f0468f4f65":
            parts = payload.split("===PAGE_BREAK===")
            if len(parts) == 5:
                parts.insert(3, "")
                payload = "===PAGE_BREAK===".join(parts)
        for page, name, event in source_rows(slug, doc, payload, len(pages)):
            record = known.get(group_key(name))
            if record and page <= len(pages):
                reviewed = event if isinstance(payload, dict) else None
                origins[source_key(record["group"], event)].append((doc, page, pages[page-1], reviewed))
    return origins, page_total


def check_source(row, doc, n, lines, reviewed):
    if reviewed is None:
        hits, hints = compare(row, doc, lines)
        return hits, hints, doc, n, False
    # Group and date already match the origin key. Compare every exported
    # field to the manual transcript separately from OCR corroboration.
    hits = {"group"} | {k for k in FIELDS[1:] if row[k] == reviewed[k]}
    if len(hits) != len(FIELDS) or any(row[k] != reviewed[k] for k in ("kind", "isDistance")):
        raise ValueError(f"Review mismatch for {row['id']} on {doc} p. {n}")
    return hits, {}, doc, n, True


def group_labels(lines):
    for x, y, text in lines:
        for match in GROUP.finditer(re.sub(r"\s*([-–—])\s*", r"\1", text)):
            yield x, y, norm(match[0])


def dates(lines, short=False):
    for x, y, text in lines:
        for m in DATE.finditer(text):
            if not m[3] and not short:
                continue
            year = 2027 if m[2] == "01" else 2026
            if m[3] and int(m[3]) % 100 != year % 100:
                continue
            try:
                day = date(year, int(m[2]), int(m[1]))
            except ValueError:
                continue
            yield x, y, day.isoformat()


def contains(text, value):
    return bool(norm(value)) and norm(value) in norm(text)


def compare(row, doc, lines):
    """Look for local corroboration. Never treat a whole-page token hit as a verified row."""
    slug = row["institute"]
    grid = slug in GRID
    horizontal = doc == "imo7"
    group = norm(row["group"])
    if slug == "imo":
        group = group.rstrip("вл")
    labels = list(group_labels(lines))
    matching = [(x, y) for x, y, label in labels if label == group]
    days = list(dates(lines, slug in {"imm", "ai"}))
    subject = norm(row["subject"])
    candidates = []
    for x, y, text in lines:
        token = norm(text)
        if len(token) < 4:
            continue
        if subject in token or (len(token) >= 7 and token in subject):
            candidates.append((x, y))
        elif len(subject) >= 12 and subject[:12] in token:
            candidates.append((x, y))
    if not candidates:
        return set(), {}
    best = set()
    alternate = {}
    for x, y in candidates:
        matches = set()
        hints = {}
        if grid:
            tolerance = .019 if slug == "imm" else .055
            header = min(labels, key=lambda p: abs(p[0]-x), default=None)
            if any(abs(a-x) <= tolerance and b < y for a,b in matching):
                matches.add("group")
            elif header and abs(header[0]-x) <= tolerance and header[1] < y:
                if header[2] == group:
                    matches.add("group")
                else:
                    hints["group"] = header[2]
            radius = {"imm": .022, "design": .025, "iuef": .015, "isfn": .041}.get(slug, .052)
            near = [(a,b,t) for a,b,t in lines if abs(a-x) <= tolerance and abs(b-y) <= radius]
            valid_days = [d for d in days if d[0] < .25 or slug == "imm"]
        elif horizontal:
            if not matching:
                continue
            center = min(matching, key=lambda p: abs(p[1]-y))[1]
            if abs(center-y) > .24:
                continue
            matches.add("group")
            valid_days = [d for d in days if abs(d[0]-x) < .065 and abs(d[1]-center) < .07]
            near = [(a,b,t) for a,b,t in lines if abs(a-x) < .07 and min(y, center)-.06 <= b <= center+.07]
            y = center
            radius = .07
        else:
            if slug in BLOCK:
                prior = [p for p in labels if p[1] < y + .003]
                if prior:
                    label = max(prior, key=lambda p: p[1])[2]
                    if label == group:
                        matches.add("group")
                    else:
                        hints["group"] = label
            elif any(abs(b-y) < (.014 if slug == "ecology" else .075) for a,b in matching):
                matches.add("group")
            radius = .009 if slug in {"ifmk","ipo","imo"} else .013
            near = [(a,b,t) for a,b,t in lines if abs(b-y) <= radius]
            valid_days = days
        nearest = min(valid_days, key=lambda d: abs(d[1]-y), default=None)
        if nearest and abs(nearest[1]-y) <= radius:
            if nearest[2] == row["date"]:
                matches.add("date")
            else:
                hints["date"] = nearest[2]
        nearby = " ".join(t for _,_,t in sorted(near, key=lambda p: (round(p[1], 2),p[0])))
        for field in ("subject","teacher","building"):
            if contains(nearby, row[field]):
                matches.add(field)
        room = norm(row["room"])
        if room and any(re.search(r"(?<!\d)" + re.escape(room) + r"(?!\d)", norm(t))
                        for _,_,t in near):
            matches.add("room")
        times = {f"{int(m[1]):02}:{m[2]}" for m in CLOCK.finditer(nearby) if 7 <= int(m[1]) <= 22}
        if row["timeStart"] and row["timeStart"] in times:
            matches.add("timeStart")
        elif row["timeStart"] and len(times) == 1:
            hints["timeStart"] = next(iter(times))
        if (len(matches) + 2 * ("group" in matches) > len(best) + 2 * ("group" in best)
                or (not best and not alternate)):
            best, alternate = matches, hints
    return best, alternate


def flags_for(row, valid_names, ids):
    flags = []
    if row["group"] not in valid_names:
        flags.append("unknown_group")
    if not row["id"] or row["id"] in ids:
        flags.append("invalid_id")
    ids.add(row["id"])
    try:
        day = date.fromisoformat(row["date"])
        if not date(2026, 12, 1) <= day <= date(2027, 1, 31):
            flags.append("outside_term")
        if row["dateLabel"] != day.strftime("%d.%m.%Y"):
            flags.append("date_label")
    except ValueError:
        flags.append("bad_date")
    if row["timeStart"]:
        try:
            if time.fromisoformat(row["timeStart"]).strftime("%H:%M") != row["timeStart"]:
                flags.append("bad_time")
        except ValueError:
            flags.append("bad_time")
    if not norm(row["subject"]):
        flags.append("empty_subject")
    return flags


def conflicts(rows):
    slots = collections.defaultdict(list)
    for r in rows:
        if not r["timeStart"]:
            continue
        slot = r["date"], r["timeStart"]
        slots["group", r["group"], slot].append(r)
        if r["building"] and r["room"]:
            slots["room", (norm(r["building"]), norm(r["room"])), slot].append(r)
        teacher = norm(r["teacher"])
        if teacher and re.fullmatch(r"[а-яa-z]{5,}",teacher) and r["room"]:
            slots["teacher", teacher, slot].append(r)
    for (kind, _, _), events in slots.items():
        distinct = {(norm(e["subject"]), norm(e["teacher"])) for e in events}
        if kind == "teacher":
            distinct = {(norm(e["building"]), norm(e["room"])) for e in events}
        if len(distinct) > 1:
            for event in events:
                event["conflicts"].add(kind)


def write_report(args, rows, fields, pages):
    overview = [
        "# Winter 2026/27 portal sessions",
        "",
        "| Institute | Events | Group, date and subject matched | From transcription | OCR alternatives | Overlaps | Missing start | Missing room | Unlocated | Errors |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for slug in [*SOURCES, "Total"]:
        subset = [r for r in rows if slug == "Total" or r["institute"] == slug]
        counts = [len(subset), *(sum(bool(r[k]) for r in subset) for k in ("core", "reviewed", "other", "conflicts")),
                  *(sum(not r[k] for r in subset) for k in ("timeStart", "room", "page")),
                  sum(bool(r["errors"]) for r in subset)]
        overview.append("| " + slug + " | " + " | ".join(map(str, counts)) + " |")
    overview.extend([
        "",
        f"Compared the exported events to local OCR across {pages} PDF pages. Categories may overlap.",
        "Matches include rows compared with the hash-bound transcription. Other rows use nearby OCR text.",
        "An OCR match means nearby text supports the fields. It does not verify the exact cell, event type or completeness.",
        "Alternatives are possible other dates, times or groups nearby. Check the PDF before changing any data.",
        "Overlaps use equal start times. Parallel subgroups and shared rooms can produce legitimate overlaps.",
        "Errors cover group membership, IDs, subject presence and date/time format and range.",
    ])
    (args.output / "summary.md").write_text("\n".join(overview) + "\n", encoding="utf-8")
    records = []
    for r in rows:
        entry = {k: r[k] for k in fields}
        if r["page"]:
            path = args.pdf_dir / (r["source"] + ".pdf")
            entry["local"] = quote(Path(os.path.relpath(path, args.output)).as_posix())
        records.append(entry)
    data = json.dumps(dict(rows=records, pages=pages, names={s: s.upper() for s in SOURCES}),
                      ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    template = (ROOT / "tools/session_report.html").read_text(encoding="utf-8")
    (args.output / "index.html").write_text(template.replace("__DATA__", data), encoding="utf-8")


def audit(args):
    groups = json.loads((ROOT / "schedule_combined.json").read_bytes())["groups"]
    rows, ids, pages = [], set(), 0
    for slug in SOURCES:
        known = group_index(groups, slug)
        valid = {g["group"] for g in known.values()}
        origins, count = locations(slug, known, args)
        pages += count
        for prefix in ("credits", "sessions"):
            source = ROOT / f"{prefix}_{slug}.json"
            if not source.exists():
                continue
            for group in json.loads(source.read_bytes())["groups"]:
                for e in group["events"]:
                    row = dict(institute=slug, group=group["group"], **e)
                    row["errors"] = ",".join(flags_for(row, valid, ids))
                    row["conflicts"] = set()
                    options = origins.get(source_key(row["group"], e), [])
                    scores = [check_source(row, *option) for option in options]
                    hits, hints, doc, n, reviewed = max(
                        scores, key=lambda p: len(p[0]), default=(set(), {}, "", 0, False))
                    row["reviewed"] = reviewed
                    row["source"] = doc
                    row["page"] = n
                    row["url"] = SOURCES[slug]["documents"].get(doc, "")
                    row["missing"] = ",".join(k for k in FIELDS if not row[k])
                    row["unmatched"] = ",".join(k for k in FIELDS if row[k] and k not in hits)
                    row["other"] = ",".join(f"{k}={v}" for k,v in hints.items())
                    row["core"] = {"group","date","subject"} <= hits
                    rows.append(row)
    conflicts(rows)
    for r in rows:
        r["conflicts"] = ",".join(sorted(r["conflicts"]))
    rows.sort(key=lambda r: (not r["errors"], not r["other"], not r["conflicts"], r["institute"],
                             r["source"], r["page"], r["group"], r["date"]))
    args.output.mkdir(exist_ok=True, parents=True)
    with (args.output / "events.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        fields = ["institute","kind",*FIELDS,"errors","conflicts","missing","other","unmatched",
                  "core","reviewed","source","page","url","id"]
        writer = csv.DictWriter(stream, fields, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: "'" + v if isinstance(v,str) and v.startswith(("=","+","-","@")) else v
                             for k,v in r.items()})
    write_report(args, rows, fields, pages)
    print("Pages:", pages, "Events:", len(rows))
    for name in ("errors","missing","conflicts","unmatched","other"):
        print(name, collections.Counter(x.split("=")[0] for r in rows for x in r[name].split(",") if x))
    print("Core:",sum(r["core"] for r in rows),"unlocated:",sum(not r["page"] for r in rows))
    return rows


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("pdf_dir", type=Path)
    cli.add_argument("--grid-cache", type=Path)
    cli.add_argument("--ocr", type=Path, default=ROOT / ".codex/session-ocr")
    cli.add_argument("--output", type=Path, default=ROOT / ".codex/session-audit")
    audit(cli.parse_args())
