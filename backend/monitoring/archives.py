"""Read bounded, sealed log segments from the trusted retention catalog."""
import gzip
import json
import time
from heapq import nlargest

from .config import MIB
from .store import SEGMENT, clean_event, compact, reparse, retained_segments, segment_folders

SEGMENT_LIMIT = 8 * MIB
SCAN_LIMIT = 512 * 1024


def archives(root, before=None):
    sources = ((key, path) for key, path in retained_segments(root)
               if path.suffix != ".open" and (before is None or key < before)
               and (path.suffix == ".gz" or not path.with_suffix(".jsonl.gz").exists()))
    selected = nlargest(81, sources)
    rows = [{"id": key, "day": f"{key[:4]}-{key[4:6]}-{key[6:8]}",
             "producer": path.parent.parent.name, "lane": path.parent.name, "compressed": path.suffix == ".gz"}
            for key, path in selected[:80]]
    return {"items": rows, "next": rows[-1]["id"] if len(selected) > 80 else None}


def _sealed_path(root, segment):
    if SEGMENT.fullmatch(f"{segment}.jsonl"):
        for folder in segment_folders(root):
            for suffix in (".jsonl.gz", ".jsonl"):
                path = folder / f"{segment}{suffix}"
                try:
                    if path.is_file() and not reparse(path):
                        return path
                except FileNotFoundError:
                    pass
    raise FileNotFoundError("Archived segment is unavailable")


def read_archive(root, segment, offset=0, *, limit=100, text=None, trace=None, filters=None):
    path = _sealed_path(root, segment)
    if not 0 <= offset <= SEGMENT_LIMIT:
        raise ValueError("Invalid archive position")
    filters = filters or {}
    items = []
    scanned = 0
    read_limit = min(SEGMENT_LIMIT, offset + SCAN_LIMIT)
    finish = False
    deadline = time.monotonic() + 1.3
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as handle:
        if offset:
            handle.seek(offset - 1)
            if handle.read(1) != b"\n":
                raise ValueError("Invalid archive position")
        while len(items) < limit and handle.tell() < read_limit and time.monotonic() < deadline:
            line = handle.readline(min(8193, SEGMENT_LIMIT - handle.tell()))
            if not line or not line.endswith(b"\n"):
                finish = True
                break
            scanned += 1
            try:
                event = clean_event(json.loads(line)) if len(line) <= 8192 else None
            except (ValueError, TypeError, RecursionError):
                continue
            if not event or event["producer"] != path.parent.parent.name:
                continue
            if any(event[name] != value for name, value in filters.items() if value is not None):
                continue
            if trace and trace not in (event["request"], event["operation"], event["id"]):
                continue
            if text and text.casefold() not in compact(event).casefold():
                continue
            items.append(event)
        cursor = handle.tell()
    return {"items": items, "scanned": scanned, "next": cursor if not finish and cursor < SEGMENT_LIMIT else None}
