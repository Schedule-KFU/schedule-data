"""Offline second OCR pass. Requires pymupdf, tesserocr and rus.traineddata."""
import argparse
import hashlib
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def recognize(job):
    import cv2
    import numpy as np
    import pymupdf
    import tesserocr

    cv2.setNumThreads(1)
    path, dest, tessdata = job
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pymupdf.open(path) as pdf, tesserocr.PyTessBaseAPI(
        path=str(tessdata), lang="rus", psm=tesserocr.PSM.SPARSE_TEXT
    ) as api:
        for n, page in enumerate(pdf, 1):
            out = dest / f"{path.stem}-{n}.json"
            if out.exists() and json.loads(out.read_bytes()).get("version") == [digest, 2]:
                continue
            scale = 4700 / max(page.rect.width, page.rect.height)
            raster = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY)
            # Thin ruling lines otherwise join digits and break date columns.
            image = np.frombuffer(raster.samples, np.uint8).reshape(raster.height, raster.width)
            ink = cv2.threshold(image, 190, 255, cv2.THRESH_BINARY_INV)[1]
            for size in ((86, 1), (1, 86)):
                rule = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, size))
                ink[cv2.dilate(rule, np.ones((3, 3), np.uint8)) > 0] = 0
            api.SetImageBytes((255 - ink).tobytes(), raster.width, raster.height, 1, raster.stride)
            api.Recognize()
            lines = []
            it = api.GetIterator()
            if it:
                level = tesserocr.RIL.TEXTLINE
                for item in tesserocr.iterate_level(it, level):
                    box = item.BoundingBox(level)
                    if box:
                        x, y, r, b = box
                        lines.append([round((x+r)/2/raster.width, 4), round((y+b)/2/raster.height, 4),
                                      item.GetUTF8Text(level).strip()])
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(sha256=digest, version=[digest, 2], pages=len(pdf), lines=lines), ensure_ascii=False))
            tmp.replace(out)
    return path.name


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("pdf_dir", type=Path)
    cli.add_argument("tessdata", type=Path)
    cli.add_argument("--output", type=Path, default=ROOT / ".codex/session-ocr")
    cli.add_argument("--jobs", type=int, default=4)
    args = cli.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    os.environ["OMP_THREAD_LIMIT"] = "1"
    sources = json.loads((ROOT / "portal_session_sources.json").read_bytes())
    jobs = [(args.pdf_dir / f"{key}.pdf", args.output, args.tessdata)
            for spec in sources.values() for key in spec["documents"]]
    with ProcessPoolExecutor(args.jobs) as pool:
        for name in pool.map(recognize, sorted(jobs, key=lambda j: -j[0].stat().st_size)):
            print(name, flush=True)
