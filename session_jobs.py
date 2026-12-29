"""Build the session update matrix without installing the OCR stack."""
import argparse
import json
import shutil
from pathlib import Path

LEGACY = ("ivmiit", "physics", "ifmib", "itis")
PORTAL = tuple(json.loads(Path(__file__).with_name("portal_session_sources.json").read_bytes()))
CREDITS = {"ivmiit", "physics", "ifmib", "ecology", "imo", "ifmk", "ipo", "isfn", "ai"}


def outputs(slug):
    names = [f"sessions_{slug}.json"]
    if slug in CREDITS:
        names.append(f"credits_{slug}.json")
    return names


def matrix(target):
    selected = []
    for slug in (*LEGACY, *PORTAL):
        portal = slug in PORTAL
        if target in ("all", f"sessions_{slug}") or (target == "sessions_portal" and portal):
            selected.append({"slug": slug, "portal": portal})
    if not selected:
        raise ValueError(f"Unknown session target: {target}")
    return {"include": selected}


def collect(target, artifacts, root):
    """Keep the previous institute snapshot if any part of its job is missing."""
    completed = []
    for job in matrix(target)["include"]:
        slug = job["slug"]
        names = outputs(slug)
        if not all((artifacts / name).is_file() for name in names):
            print(f"::warning::No complete result for {slug}. Keeping previous data.")
            continue
        for name in names:
            shutil.copyfile(artifacts / name, root / name)
        completed.append(slug)
    if not completed:
        raise ValueError("No complete session results to publish")
    print("Completed institutes:", ", ".join(completed))
    return completed


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("target")
    cli.add_argument("--collect", type=Path)
    args = cli.parse_args()
    if args.collect:
        collect(args.target, args.collect, Path(__file__).resolve().parent)
    else:
        print(json.dumps(matrix(args.target), separators=(",", ":")))
