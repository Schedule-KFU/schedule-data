"""Shared C++20 + PyMuPDF + RapidOCR bridge for parsing KFU session/credit PDFs.

Pipeline per PDF page:
1. Render 8-bit grayscale bitmap (and RGB for OCR when needed) via PyMuPDF.
2. If the PDF page already has an embedded text layer (>= 15 words), extract
   normalized word bounding boxes directly (fast, ~100% exact, zero OCR).
3. Otherwise (scanned PDF), run RapidOCR PP-OCRv5 East-Slavic (Cyrillic + Latin)
   mobile ONNX model to obtain normalized bounding boxes.
4. Feed (grayscale bitmap + boxes) into the shared C++20 `vpare_reconstruct_grid_page`
   to recover table rows/columns from pixel grid lines.
5. Pass the combined structured payload into C++20 `vpare_parse_text_payload` to
   produce a Rule-4 / client-contract `SessionDatabase` JSON object.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from base_parser import is_private_meeting_url, sanitize_meeting_links_in_text

ROOT = Path(__file__).resolve().parent
NATIVE_DIR = ROOT / "native_parser"
NATIVE_SRC = NATIVE_DIR / "src" / "vpare_parser.cpp"
NATIVE_INC = NATIVE_DIR / "include"
NATIVE_SOURCES = (
    NATIVE_SRC,
    NATIVE_INC / "vpare_parser.h",
    NATIVE_DIR / "src" / "miniz_inflate.hpp",
)

VPARE_IMPORT_SCHEDULE = 0
VPARE_IMPORT_CREDITS = 1
VPARE_IMPORT_EXAMS = 2


class _VpareParseResult(ctypes.Structure):
    _fields_ = [
        ("ok", ctypes.c_int32),
        ("json_utf8", ctypes.c_void_p),
        ("json_len", ctypes.c_size_t),
        ("error_utf8", ctypes.c_void_p),
        ("groups_count", ctypes.c_int32),
        ("items_count", ctypes.c_int32),
        ("warnings_count", ctypes.c_int32),
    ]


class _VpareOcrBox(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_float),
        ("y", ctypes.c_float),
        ("width", ctypes.c_float),
        ("height", ctypes.c_float),
        ("text_utf8", ctypes.c_char_p),
    ]


_cached_lib = None
_cached_ocr = None


def _private_cache_dir() -> Path:
    """Return a private 0700 per-user cache directory (never world-writable /tmp)."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    cache_dir = base / "vpare_parser"
    cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(cache_dir, 0o700)
    except OSError:
        pass
    st = os.lstat(cache_dir)
    if not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"Refusing non-directory cache path: {cache_dir}")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise RuntimeError(f"Refusing cache directory not owned by current user: {cache_dir}")
    if os.name != "nt" and (stat.S_IMODE(st.st_mode) & 0o077) != 0:
        raise RuntimeError(f"Refusing cache directory with permissive mode {oct(stat.S_IMODE(st.st_mode))}: {cache_dir}")
    return cache_dir


def _native_source_digest() -> str:
    h = hashlib.sha256()
    for p in NATIVE_SOURCES:
        if p.exists():
            h.update(p.name.encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    return h.hexdigest()[:16]


def _default_lib_path() -> Path:
    ext = ".dylib" if platform.system() == "Darwin" else ".so"
    return _private_cache_dir() / f"libvpare_parser_{_native_source_digest()}{ext}"


def get_native_parser_lib() -> ctypes.CDLL:
    """Load (or compile on demand) the shared C++20 libvpare_parser library."""
    global _cached_lib
    if _cached_lib is not None:
        return _cached_lib

    env_path = os.environ.get("VPARE_PARSER_LIB")
    lib_path = Path(env_path) if env_path else _default_lib_path()

    newest_src_mtime = max((p.stat().st_mtime for p in NATIVE_SOURCES if p.exists()), default=0.0)
    needs_build = not lib_path.exists()
    if not needs_build and newest_src_mtime > 0.0:
        needs_build = newest_src_mtime > lib_path.stat().st_mtime

    if needs_build:
        lib_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        cxx = os.environ.get("CXX", "g++")
        ext = lib_path.suffix or (".dylib" if platform.system() == "Darwin" else ".so")
        fd, tmp_name = tempfile.mkstemp(prefix=".libvpare_tmp_", suffix=ext, dir=str(lib_path.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            cmd = [
                cxx,
                "-O2",
                "-std=c++20",
                "-shared",
                "-fPIC",
                f"-I{NATIVE_INC}",
                str(NATIVE_SRC),
                "-o",
                str(tmp_path),
            ]
            print(f"[native_pdf_bridge] Compiling C++20 parser: {' '.join(cmd)}")
            subprocess.run(cmd, check=True)
            try:
                os.chmod(tmp_path, 0o700)
            except OSError:
                pass
            os.replace(tmp_path, lib_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    lib = ctypes.CDLL(str(lib_path))
    lib.vpare_parse_text_payload.argtypes = [
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.c_int32,
        ctypes.c_char_p,
    ]
    lib.vpare_parse_text_payload.restype = _VpareParseResult

    lib.vpare_reconstruct_grid_page.argtypes = [
        ctypes.POINTER(ctypes.c_uint8),
        ctypes.c_size_t,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.POINTER(_VpareOcrBox),
        ctypes.c_size_t,
    ]
    lib.vpare_reconstruct_grid_page.restype = ctypes.c_void_p

    lib.vpare_free_string.argtypes = [ctypes.c_void_p]
    lib.vpare_free_string.restype = None

    lib.vpare_free_result.argtypes = [ctypes.POINTER(_VpareParseResult)]
    lib.vpare_free_result.restype = None

    _cached_lib = lib
    return lib


def _get_ocr_engine():
    global _cached_ocr
    if _cached_ocr is not None:
        return _cached_ocr
    from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

    _cached_ocr = RapidOCR(
        params={
            "Rec.lang_type": LangRec.ESLAV,
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Rec.model_type": ModelType.MOBILE,
        }
    )
    return _cached_ocr


def _reconstruct_grid_page(gray_bytes: bytes, width: int, height: int, boxes: list[tuple[float, float, float, float, str]]) -> str:
    if not boxes:
        return ""
    lib = get_native_parser_lib()
    c_boxes = (_VpareOcrBox * len(boxes))()
    encoded_texts = []
    for idx, (x, y, w, h, text) in enumerate(boxes):
        enc = text.encode("utf-8")
        encoded_texts.append(enc)
        c_boxes[idx].x = x
        c_boxes[idx].y = y
        c_boxes[idx].width = w
        c_boxes[idx].height = h
        c_boxes[idx].text_utf8 = enc

    if gray_bytes and width > 0 and height > 0:
        gray_len = len(gray_bytes)
        gray_buf = (ctypes.c_uint8 * gray_len).from_buffer_copy(gray_bytes)
        gray_ptr = ctypes.cast(gray_buf, ctypes.POINTER(ctypes.c_uint8))
    else:
        gray_ptr = ctypes.POINTER(ctypes.c_uint8)()
        gray_len = 0
        width = 0
        height = 0

    ptr = lib.vpare_reconstruct_grid_page(gray_ptr, gray_len, width, height, c_boxes, len(boxes))
    if not ptr:
        return ""
    try:
        return ctypes.string_at(ptr).decode("utf-8", errors="replace")
    finally:
        lib.vpare_free_string(ptr)


def extract_pdf_payload(pdf_bytes: bytes, dpi: int = 200, *, force_ocr: bool = False, box_pages: list | None = None) -> tuple[str, int, int]:
    """Extract structured table/text payload from any PDF (text or scanned).

    Returns (payload_utf8, page_count, ocr_pages_count). When box_pages is
    supplied it receives normalized OCR coordinates instead of flattened text.
    """
    import numpy as np
    import pymupdf

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    page_payloads: list[str] = []
    ocr_pages = 0

    try:
        for page_idx, page in enumerate(doc):
            rect = page.rect
            pw = max(1.0, float(rect.width))
            ph = max(1.0, float(rect.height))

            # Cap rendered bitmap at ~2400px longest side to keep OCR fast & crisp
            max_side = max(pw, ph)
            scale = min(dpi / 72.0, 2400.0 / max_side)
            mat = pymupdf.Matrix(scale, scale)

            words = page.get_text("words") or []
            meaningful_words = [w for w in words if str(w[4]).strip()]

            gray_pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csGRAY, alpha=False)
            gray_bytes = gray_pix.samples
            gw, gh = gray_pix.width, gray_pix.height

            boxes: list[tuple[float, float, float, float, str]] = []
            if not force_ocr and len(meaningful_words) >= 15:
                for x0, y0, x1, y1, text, *_ in meaningful_words:
                    cleaned = " ".join(str(text).split())
                    if not cleaned:
                        continue
                    nx = max(0.0, min(1.0, float(x0) / pw))
                    ny = max(0.0, min(1.0, float(y0) / ph))
                    nw = max(0.002, min(1.0 - nx, float(x1 - x0) / pw))
                    nh = max(0.004, min(1.0 - ny, float(y1 - y0) / ph))
                    boxes.append((nx, ny, nw, nh, cleaned))
            else:
                ocr_pages += 1
                rgb_pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB, alpha=False)
                img = np.frombuffer(rgb_pix.samples, dtype=np.uint8).reshape(rgb_pix.height, rgb_pix.width, 3)
                ocr = _get_ocr_engine()
                res = ocr(img)
                if res and res.boxes is not None and res.txts:
                    rw = float(rgb_pix.width)
                    rh = float(rgb_pix.height)
                    for quad, txt in zip(res.boxes, res.txts):
                        cleaned = " ".join(str(txt).split())
                        if not cleaned:
                            continue
                        xs = [float(pt[0]) for pt in quad]
                        ys = [float(pt[1]) for pt in quad]
                        x0, x1 = min(xs), max(xs)
                        y0, y1 = min(ys), max(ys)
                        nx = max(0.0, min(1.0, x0 / rw))
                        ny = max(0.0, min(1.0, y0 / rh))
                        nw = max(0.002, min(1.0 - nx, (x1 - x0) / rw))
                        nh = max(0.004, min(1.0 - ny, (y1 - y0) / rh))
                        boxes.append((nx, ny, nw, nh, cleaned))

            if box_pages is not None:
                box_pages.append(boxes)
                continue
            reconstructed = _reconstruct_grid_page(gray_bytes, gw, gh, boxes)
            if reconstructed.strip():
                page_payloads.append(reconstructed.strip())
            elif boxes:
                # Fallback to line-sorted raw text
                boxes.sort(key=lambda b: (round(b[1] * 40), b[0]))
                page_payloads.append("\n".join(b[4] for b in boxes))
    finally:
        page_count = len(doc)
        doc.close()

    return "\n===PAGE_BREAK===\n".join(page_payloads), page_count, ocr_pages


def parse_text_payload_native(payload: str, session_kind: str, filename: str) -> dict:
    """Invoke C++20 vpare_parse_text_payload and return the parsed SessionDatabase dict."""
    lib = get_native_parser_lib()
    kind_enum = VPARE_IMPORT_CREDITS if session_kind == "credits" else VPARE_IMPORT_EXAMS
    payload_bytes = payload.encode("utf-8")
    fname_bytes = filename.encode("utf-8")

    res = lib.vpare_parse_text_payload(payload_bytes, len(payload_bytes), kind_enum, fname_bytes)
    try:
        if not res.ok:
            err = ctypes.string_at(res.error_utf8).decode("utf-8", errors="replace") if res.error_utf8 else "Unknown native parser error"
            raise ValueError(f"Native parser failed for {filename}: {err}")
        raw_json = ctypes.string_at(res.json_utf8, res.json_len).decode("utf-8")
        return json.loads(raw_json)
    finally:
        lib.vpare_free_result(ctypes.byref(res))


def parse_pdf_session_bytes(pdf_bytes: bytes, session_kind: str, filename: str, dpi: int = 200) -> dict:
    """End-to-end PDF (text or scanned) -> C++20 SessionDatabase dict."""
    payload, page_count, ocr_pages = extract_pdf_payload(pdf_bytes, dpi=dpi)
    print(f"  [PDF] {filename}: {page_count} pages ({ocr_pages} OCR, {page_count - ocr_pages} text), payload={len(payload)} chars")
    if not payload.strip():
        raise ValueError(f"Empty extracted payload from {filename}")
    return parse_text_payload_native(payload, session_kind=session_kind, filename=filename)


def merge_session_databases(
    databases: list[dict],
    session_kind: str,
    source_file: str,
    source_url: str,
    academic_year: str,
    semester: str,
) -> dict:
    """Merge multiple parsed SessionDatabase dicts into one deterministic client-contract DB."""
    groups_by_id: dict[str, dict] = {}
    for db in databases:
        for grp in db.get("groups", []):
            gid = str(grp.get("group") or grp.get("id") or "").strip()
            if not gid:
                continue
            target = groups_by_id.setdefault(
                gid,
                {
                    "id": gid,
                    "group": gid,
                    "course": str(grp.get("course") or ""),
                    "major": str(grp.get("major") or ""),
                    "events": [],
                },
            )
            if not target["course"] and grp.get("course"):
                target["course"] = str(grp["course"])
            if not target["major"] and grp.get("major"):
                target["major"] = str(grp["major"])

            seen_ids = {ev["id"] for ev in target["events"]}
            for ev in grp.get("events", []):
                iso_date = str(ev.get("date") or "").strip()
                subject = str(ev.get("subject") or "").strip()
                if not iso_date or not subject:
                    continue
                kind = str(ev.get("kind") or ("credit" if session_kind == "credits" else "exam"))
                time_start = str(ev.get("timeStart") or "")
                teacher = str(ev.get("teacher") or "")
                room = str(ev.get("room") or "")
                subgroup = ev.get("subgroup")
                stable_key = f"{gid}|{iso_date}|{time_start}|{kind}|{subject.lower()}|{subgroup or ''}|{teacher.lower()}|{room.lower()}"
                event_id = hashlib.sha1(stable_key.encode("utf-8")).hexdigest()[:16]
                if event_id in seen_ids:
                    continue
                seen_ids.add(event_id)
                raw_text_orig = str(ev.get("rawText") or "")
                safe_raw_text = sanitize_meeting_links_in_text(raw_text_orig)
                safe_subject = sanitize_meeting_links_in_text(subject, replacement="").strip() or subject
                had_private_link = (safe_raw_text != raw_text_orig) or is_private_meeting_url(raw_text_orig)
                is_distance = bool(ev.get("isDistance", False)) or had_private_link

                target["events"].append(
                    {
                        "id": event_id,
                        "kind": kind,
                        "date": iso_date,
                        "dateLabel": str(ev.get("dateLabel") or ""),
                        "time": str(ev.get("time") or ""),
                        "timeStart": time_start,
                        "timeEnd": str(ev.get("timeEnd") or ""),
                        "subject": safe_subject,
                        "teacher": teacher,
                        "room": room,
                        "building": str(ev.get("building") or ""),
                        "isDistance": is_distance,
                        "subgroup": subgroup,
                        "isElective": bool(ev.get("isElective", False)),
                        "rawText": safe_raw_text,
                    }
                )

    groups_list = sorted(
        (g for g in groups_by_id.values() if g["events"]),
        key=lambda g: g["group"],
    )
    for grp in groups_list:
        grp["events"].sort(key=lambda e: (e["date"], e["timeStart"], e["kind"], e["subject"], e["teacher"], e["room"]))

    return {
        "version": 1,
        "kind": session_kind,
        "sourceFile": source_file,
        "sourceUrl": source_url,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "academicYear": academic_year,
        "semester": semester,
        "groups": groups_list,
    }
