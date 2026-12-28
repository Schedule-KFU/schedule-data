"""Import the published, dated winter session documents of the E-KSU institutes."""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from base_parser import HEADERS, safe_http_get
from native_pdf_bridge import extract_pdf_payload, merge_session_databases
from portal_session_tables import parse_document
from portal_session_engineering import engineering_events
from portal_session_journalism import journalism_events
from session_parser_itis import _download_bytes, _resolve_yandex_pdfs
from session_parser_ivmiit import save_session_database

ROOT = Path(__file__).resolve().parent
SOURCES = json.loads((ROOT / "portal_session_sources.json").read_text())
SEMESTER = "1 семестр 2026/2027"
PREFIXES = dict(imm="05-", chemistry="07-", geology="03-", ecology="02-", iuef="14.",
                imo="04.", ifmk="10.", ipo="17.", isfn=("13.1-", "13.2-"),
                journalism="13.3-", design=("12-", "100-"), ai="16-")


def group_key(name):
    return name.casefold().translate(str.maketrans("akcg", "аксг")).rstrip(".")


def group_index(groups, slug):
    index = defaultdict(list)
    for group in groups:
        name = group["group"]
        if not name.startswith(PREFIXES[slug]):
            continue
        key = group_key(name)
        index[key].append(group)
        if slug == "imo":
            # The regular schedule appends department letters В and Л, unlike session PDFs.
            short = re.sub(r"[вл]+$", "", key)
            if short != key:
                index[short].append(group)
    return {key: matches[0] for key, matches in index.items() if len(matches) == 1}


def read_document(doc, url):
    if url.startswith("https://disk.yandex.ru/"):
        files = _resolve_yandex_pdfs(url)
        if len(files) != 1:
            raise ValueError(f"Expected a single published PDF for {doc}")
        data = _download_bytes(files[0][1])
    else:
        data, _ = safe_http_get(url, headers=HEADERS, timeout=(20, 60),
                                allowed_hosts={"kpfu.ru", "drive.usercontent.google.com"},
                                allowed_host_suffixes=("googleusercontent.com",),
                                max_bytes=110 * 1024**2)
    if not data.startswith(b"%PDF"):
        raise ValueError(f"Invalid PDF for {doc}")
    if doc.startswith("iuef"):
        # The department wraps landscape scans in portrait pages with large
        # margins. Crop to the scan so the OCR pixel budget goes to the text.
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            for page in pdf:
                images = page.get_images()
                if len(images) == 1 and not page.get_text().strip():
                    rects = page.get_image_rects(images[0][0])
                    if len(rects) == 1 and not (rects[0] & page.rect).is_empty:
                        page.set_cropbox(rects[0] & page.rect)
            return extract_pdf_payload(pdf.tobytes(), dpi=300)[0]
    if doc in ("ai6", "ai7", "journalism0"):
        pages = []
        extract_pdf_payload(data, box_pages=pages)
        return pages
    # Some scanned PDFs contain a corrupted Latin text layer over Cyrillic text.
    return extract_pdf_payload(data, force_ocr=doc.startswith("ipo") or doc == "isfn1")[0]


def databases(slug, groups, read=read_document):
    spec = SOURCES[slug]
    known = group_index(groups, slug)
    result = defaultdict(dict)
    sources = defaultdict(set)
    parse = {"ai": engineering_events, "journalism": journalism_events}.get(slug, parse_document)
    for doc, url in spec["documents"].items():
        for group, item in parse(doc, read(doc, url)):
            record = known.get(group_key(group))
            if not record:
                continue
            kind = "credits" if item["kind"] in ("credit", "diff_credit") else "exams"
            sources[kind].add(doc)
            row = result[kind].setdefault(record["group"], {
                "group": record["group"], "major": record.get("major", ""),
                "course": record.get("course", ""), "events": [],
            })
            row["events"].append(item)
    expected = {"exams"}
    if slug in {"ecology", "imo", "ifmk", "ipo", "isfn", "ai"}:
        expected.add("credits")
    if not expected.issubset(result):
        raise ValueError(f"Missing {expected.difference(result)} for {slug}")
    for kind, rows in result.items():
        database = merge_session_databases(
            [{"groups": list(rows.values())}], kind, ", ".join(sorted(sources[kind])),
            spec["page"], "2026/2027", SEMESTER)
        yield f"{'credits' if kind == 'credits' else 'sessions'}_{slug}.json", database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("institutes", nargs="*", help=", ".join(SOURCES))
    args = parser.parse_args()
    schedule = json.loads((ROOT / "schedule_combined.json").read_bytes())
    if schedule["semester"] != SEMESTER:
        raise SystemExit("Update the session source manifest and dates for the new semester first.")
    for slug in args.institutes or SOURCES:
        for name, db in databases(slug, schedule["groups"]):
            save_session_database(db, str(ROOT / name))


if __name__ == "__main__":
    main()
