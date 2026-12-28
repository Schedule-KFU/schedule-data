"""Pack the combined schedule for sibling app repositories without network access."""
import argparse
import gzip
import json
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parent
BUNDLES = (
    "schedule-swift/Shared/schedule_data.json.gz",
    "schedule-android/core/src/main/assets/schedule_data.json.gz",
    "schedule-windows/Raspisanie KFU/Assets/schedule_data.json.gz",
)


def sync(source=ROOT / "schedule_combined.json", workspace=ROOT.parent, *, check=False):
    database = json.loads(source.read_bytes())
    groups = database["groups"]
    if database["version"] < 4 or not groups or len({g["id"] for g in groups}) != len(groups):
        raise ValueError("Missing, duplicate or invalid schedule groups")
    pending = []
    for relative in BUNDLES:
        path = workspace / relative
        previous = json.loads(gzip.decompress(path.read_bytes()))
        if previous == database:
            continue
        if check:
            pending.append(path)
            continue
        if previous["updatedAt"] > database["updatedAt"]:
            raise ValueError(f"Newer bundle at {relative}")
        if previous["semester"] == database["semester"] and len(groups) < len(previous["groups"]) * 0.7:
            raise ValueError(f"Unexpected loss of groups at {relative}")
        pending.append(path)
    if check and pending:
        raise ValueError(f"Stale schedule bundles: {', '.join(map(str, pending))}")
    if pending:
        packed = gzip.compress(json.dumps(database, ensure_ascii=False, separators=(",", ":")).encode(),
                               compresslevel=9, mtime=0)
        for path in pending:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temp = Path(stream.name)
                stream.write(packed)
            try:
                temp.chmod(path.stat().st_mode)
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
    print(f"{len(BUNDLES)} bundles verified, {len(groups)} groups each, {len(pending)} updated")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check", action="store_true", help="Report stale bundles without writing files")
    sync(check=cli.parse_args().check)
