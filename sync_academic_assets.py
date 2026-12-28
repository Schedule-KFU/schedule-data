"""Package verified E-KSU and session snapshots into the client workspaces."""
import argparse
import gzip
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLIENTS = (
    "schedule-swift/ScheduleKFU",
    "schedule-android/core/src/main/assets",
    "schedule-windows/Raspisanie KFU/Assets",
)


def sync(check=False):
    stale = []
    for pattern in ("curriculum_*.json", "sessions_*.json", "credits_*.json"):
        for source in sorted(ROOT.glob(pattern)):
            payload = json.loads(source.read_bytes())
            is_plan = pattern.startswith("curriculum")
            if not payload.get("plans" if is_plan else "groups"):
                raise ValueError(f"Empty academic file: {source.name}")
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            name = source.name + (".gz" if is_plan else "")
            body = gzip.compress(raw, compresslevel=9, mtime=0) if is_plan else raw
            targets = CLIENTS + (("schedule-bot-and-api/curriculum",) if is_plan else ())
            for relative in targets:
                folder = ROOT.parent / relative
                dest = folder / name
                # The original Apple session resources already belong to Shared.
                if relative.endswith("/ScheduleKFU") and (folder.parent / "Shared" / name).exists():
                    dest = folder.parent / "Shared" / name
                if dest.exists():
                    existing = dest.read_bytes()
                    if json.loads(gzip.decompress(existing) if is_plan else existing) == payload:
                        continue
                if check:
                    stale.append(str(dest))
                else:
                    tmp = dest.with_suffix(dest.suffix + ".tmp")
                    tmp.write_bytes(body)
                    tmp.replace(dest)
    if stale:
        raise SystemExit("Stale assets: " + ", ".join(stale))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check", action="store_true")
    sync(cli.parse_args().check)
