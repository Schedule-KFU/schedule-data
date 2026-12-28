"""Offline transcriptions for specific winter 2026/27 scans with merged cells."""
import csv
from datetime import date
from pathlib import Path

from portal_session_tables import GROUP, event

# The scans have curved rules, vertical dates and merged group cells.
# Only use the page-by-page transcription for the reviewed binary.
REVIEWED = {
    "ai6": "553cb818a93dcd0f67cfc0b44dc40e5882f0708c52a133742273412437bcc0a2",
    "ai7": "cd8109b3f7a49d72b8e864f49eb53b27cf7ff01510613f848f18573f3a4a0af7",
    "chemistry0": "737944c5cb76dfcfa6fe4641258ed830b2fbed96d3d2e22e81d5a9f5a5847a56",
    "chemistry1": "a01dff88ad91de797428e376e7b0c26c07cbc1b2c88c6f8a9a568f49fc6dbd35",
    "chemistry2": "1606ba258f7b6036ac98e4835e9ce079b6a347e07db7418168be1ae11691e5ff",
    "chemistry3": "4474e7eb8e7b4d18f01a7cd414f5690efaebf9918ba8c27e1bbf12257c7ed022",
    "chemistry4": "eac9f65526ed0c63e29315c5ed095a8a9f558cc1bee6995bbabb1bd03ff98217",
}


def reviewed_pages(doc, digest):
    if doc not in REVIEWED or digest != REVIEWED[doc]:
        return None
    # The posted 04.05.01 file repeats the 04.03.01 schedule. Do not
    # substitute its groups for those of the missing specialist program.
    if doc == "chemistry1":
        doc = "chemistry0"
    pages = {}
    with (Path(__file__).parent / "reviewed" / f"{doc}.csv").open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            day = date.fromisoformat(row["date"])
            raw = " ".join(filter(None, (row["subject"], row["teacher"], row["building"], row["room"])))
            item = event(doc, day, row["subject"], row["teacher"], row["start"], "", raw)
            kinds = {"credit"} if doc == "ai6" else {"consultation", "exam"}
            if (not item or not item["timeStart"] or row["kind"] not in kinds
                    or row["distance"] not in {"0", "1"} or not row["groups"].strip()):
                raise ValueError(f"Invalid reviewed event on page {row['page']} of {doc}")
            item.update(kind=row["kind"], room=row["room"], building=row["building"],
                        isDistance=row["distance"] == "1")
            for group in row["groups"].split():
                if not GROUP.fullmatch(group):
                    raise ValueError(f"Invalid group in {doc}: {group}")
                pages.setdefault(int(row["page"]), []).append((group, item.copy()))
    return pages
