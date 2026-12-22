"""Rebuildable search index and independently recoverable historical summaries."""
import bisect
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
from datetime import datetime, time as midnight, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import MIB
from .events import CATEGORIES, LEVELS, correlation, identifier, safe_details

DAY = 86400
HISTORY_DAYS = 180
SEGMENT = re.compile(r"^\d{8}-\d{20}-[0-9a-f]{32}(?:\.open|\.jsonl(?:\.gz)?)$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, eid TEXT UNIQUE, at REAL, level TEXT,
    category TEXT, module TEXT, kind TEXT, request TEXT, operation TEXT, segment TEXT, raw TEXT
);
CREATE INDEX IF NOT EXISTS times ON events(at);
CREATE INDEX IF NOT EXISTS kinds ON events(kind, seq);
CREATE INDEX IF NOT EXISTS levels ON events(level, seq);
CREATE INDEX IF NOT EXISTS categories ON events(category, seq);
CREATE INDEX IF NOT EXISTS requests ON events(request);
CREATE INDEX IF NOT EXISTS operations ON events(operation);
CREATE INDEX IF NOT EXISTS event_segments ON events(segment);
CREATE TABLE IF NOT EXISTS cursors (segment TEXT PRIMARY KEY, position INTEGER, sealed INTEGER);
CREATE TABLE IF NOT EXISTS slots (at INTEGER PRIMARY KEY, status TEXT);
CREATE TABLE IF NOT EXISTS metrics (
    at INTEGER, kind TEXT, label TEXT, count INTEGER, errors INTEGER, bins TEXT,
    PRIMARY KEY(at, kind, label)
);
CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY, fingerprint TEXT, component TEXT, kind TEXT, started REAL,
    last REAL, recovered REAL, count INTEGER, evidence TEXT
);
CREATE INDEX IF NOT EXISTS incident_state ON incidents(fingerprint, recovered);
CREATE INDEX IF NOT EXISTS incident_time ON incidents(started);
"""
TABLES = ("slots", "metrics", "incidents")
SUMMARY_COLUMNS = {"slots": 2, "metrics": 6, "incidents": 9}
CHECKPOINT_LIMIT = 20 * MIB


def reparse(path):
    flags = getattr(path.lstat(), "st_file_attributes", 0)
    return path.is_symlink() or bool(flags & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def clean_event(value):
    if (not isinstance(value, dict) or value.get("schema") != 1 or not correlation(value.get("id"))
            or not isinstance(value.get("level"), str) or value["level"] not in LEVELS
            or not isinstance(value.get("category"), str) or value["category"] not in CATEGORIES
            or type(value.get("at")) not in (int, float) or not 0 < value["at"] < 10**10):
        return None
    if value.get("producer") not in ("backend", "monitor", "supervisor"):
        return None
    event = {key: value[key] for key in ("schema", "id", "at", "level", "category", "producer")}
    for key in ("module", "event"):
        event[key] = identifier(value.get(key))
    for key in ("request", "operation", "boot"):
        event[key] = correlation(value.get(key))
    details = value.get("details")
    event["details"] = safe_details(details) if isinstance(details, dict) else {}
    error = value.get("error")
    if isinstance(error, dict):
        frames = []
        raw_frames = error.get("frames")
        for frame in raw_frames[:12] if isinstance(raw_frames, list) else ():
            if isinstance(frame, list) and len(frame) == 3 and type(frame[2]) is int:
                frames.append([identifier(frame[0]), identifier(frame[1]), frame[2]])
        event["error"] = {"type": identifier(error.get("type")), "frames": frames}
    return event


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True)


def segment_folders(root):
    root = root / "logs"
    if not root.exists() or reparse(root):
        return
    for role in ("backend", "monitor", "supervisor"):
        for lane in ("debug", "routine", "error", "critical"):
            folder = root / role / lane
            if folder.is_dir() and not reparse(folder) and not reparse(folder.parent):
                yield folder


def retained_segments(root):
    for folder in segment_folders(root):
        for path in folder.iterdir():
            if SEGMENT.fullmatch(path.name):
                try:
                    if path.is_file() and not reparse(path):
                        yield path.name.split(".")[0], path
                except FileNotFoundError:
                    pass


class Store:
    def __init__(self, root, *, free_floor=1024 * MIB):
        self.root = root
        self.free_floor = free_floor
        self.lock = threading.RLock()
        self.path = root / "state" / "search.sqlite3"
        self.history = root / "history"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.history.mkdir(parents=True, exist_ok=True)
        self.checkpoint_at = None
        self.restored_at = None
        self.recovery_ms = None
        self.recovering = False
        self.replay_fence = {}
        self.missing = 0
        self.invalid = 0
        self.indexed = 0
        self.ingest_ms = None
        self.last_indexed_at = None
        self._connect()

    def _connect(self):
        self.db = sqlite3.connect(self.path, timeout=0.15, check_same_thread=False)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA journal_mode=DELETE")
            self.db.execute("PRAGMA cache_size=-1024")
            self.db.execute("PRAGMA temp_store=MEMORY")
            # Leave half of the SQLite allocation for the rollback journal.
            page_size = self.db.execute("PRAGMA page_size").fetchone()[0]
            self.db.execute(f"PRAGMA max_page_count={56 * MIB // page_size}")
            self.db.executescript(SCHEMA)
            if self.db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("integrity check")
        except sqlite3.DatabaseError as fault:
            self.db.close()
            if getattr(fault, "sqlite_errorcode", None) not in (
                    None, sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise
            self._recover()
        self.checkpoint_at = self.checkpoint_at or self._last_checkpoint_time()

    def _last_checkpoint_time(self):
        return max((path.stat().st_mtime for path in self.history.glob("history-*.gz")), default=None)

    def close(self):
        with self.lock:
            self.db.close()

    def _has_space(self):
        return shutil.disk_usage(self.root).free > self.free_floor + MIB

    def segments(self):
        return dict(retained_segments(self.root))

    def ingest(self, max_events=600):
        if not self._has_space():
            raise OSError("monitoring volume headroom")
        found = self.segments()
        with self.lock:
            cursors = {row["segment"]: (row["position"], row["sealed"]) for row in
                       self.db.execute("SELECT * FROM cursors")}
        remaining = max_events
        for segment, path in sorted(found.items(), key=lambda pair: pair[0]):
            position, sealed = cursors.get(segment, (0, 0))
            if not remaining:
                break
            if sealed:
                continue
            items = []
            complete = False
            open_file = gzip.open if path.name.endswith(".gz") else open
            try:
                if path.name.endswith(".open") and path.stat().st_size <= position:
                    continue
                with open_file(path, "rb") as file:
                    file.seek(position)
                    for _ in range(min(remaining, 200)):
                        line = file.readline(8193)
                        if not line:
                            complete = not path.name.endswith(".open")
                            break
                        if not line.endswith(b"\n") and len(line) <= 8192:
                            if not path.name.endswith(".open"):
                                complete = True
                                position = file.tell()
                                self.invalid += 1
                            break
                        position = file.tell()
                        try:
                            record = clean_event(json.loads(line)) if len(line) <= 8192 else None
                        except (ValueError, TypeError, RecursionError):
                            record = None
                        if record:
                            items.append((position, record))
                        else:
                            self.invalid += 1
            except (FileNotFoundError, PermissionError, gzip.BadGzipFile, EOFError):
                continue
            with self.lock, self.db:
                for offset, record in items:
                    self._insert(segment, offset, record)
                self.db.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?)",
                                (segment, position, complete))
            remaining -= len(items)
        return max_events - remaining

    def _insert(self, segment, offset, event):
        cursor = self.db.execute(
            """INSERT OR IGNORE INTO events(eid,at,level,category,module,kind,request,operation,segment,raw)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (event["id"], event["at"], event["level"], event["category"], event["module"], event["event"],
             event["request"], event["operation"], segment, compact(event)),
        )
        if cursor.rowcount:
            self.indexed += 1
            self.last_indexed_at = time.time()
            self.ingest_ms = max(0, (self.last_indexed_at - event["at"]) * 1000)
            if offset > self.replay_fence.get(segment, 0):
                self._derive(event)

    def _derive(self, event):
        kind = event["event"]
        detail = event["details"]
        at = event["at"]
        if kind == "shop.observation" and detail.get("outcome") in ("available", "unavailable", "unknown", "maintenance"):
            self.db.execute("INSERT OR REPLACE INTO slots VALUES (?,?)", (int(detail["slot"]), detail["outcome"]))
        if kind in ("api.metric", "database.metric", "mongo.metric") and "bins" in detail:
            minute = int(at // 60 * 60)
            label = detail.get("route") or detail.get("command", "unknown")
            prior = self.db.execute("SELECT * FROM metrics WHERE at=? AND kind=? AND label=?",
                                    (minute, kind, label)).fetchone()
            bins = detail["bins"]
            count, errors = detail.get("count", 0), detail.get("errors", 0)
            if prior:
                bins = [a + b for a, b in zip(bins, json.loads(prior["bins"]))]
                count += prior["count"]
                errors += prior["errors"]
            self.db.execute("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?,?,?)",
                            (minute, kind, label, count, errors, compact(bins)))
        if kind in ("component.failed", "component.recovered"):
            component = detail.get("component", "unknown")
            if kind == "component.recovered":
                self.db.execute("UPDATE incidents SET recovered=?,last=? WHERE fingerprint=? AND recovered IS NULL",
                                (at, at, f"state:{component}"))
            else:
                self._incident(f"state:{component}", component, kind, event, closed=False)
        elif event["level"] == "CRITICAL":
            self._incident(f"{kind}:{event['module']}:{event.get('error', {}).get('type', '')}",
                           detail.get("component", event["producer"]), kind, event, closed=True)

    def _incident(self, fingerprint, component, kind, event, closed):
        latest = self.db.execute(
            """SELECT id, last FROM incidents WHERE fingerprint=? AND
               (recovered IS NULL OR last>=?) ORDER BY last DESC LIMIT 1""",
            (fingerprint, event["at"] - 300 if closed else 10**12),
        ).fetchone()
        if latest:
            self.db.execute("UPDATE incidents SET count=count+1,last=? WHERE id=?",
                            (event["at"], latest["id"]))
        else:
            self.db.execute("INSERT INTO incidents VALUES (?,?,?,?,?,?,?,?,?)",
                            (event["id"], fingerprint, component, kind, event["at"], event["at"],
                             event["at"] if closed else None, 1, compact(event)))

    def prune(self):
        found = self.segments()
        cutoff = time.time() - HISTORY_DAYS * DAY
        with self.lock, self.db:
            stale = [row[0] for row in self.db.execute("SELECT segment FROM cursors") if row[0] not in found]
            for segment in stale:
                self.db.execute("DELETE FROM events WHERE segment=?", (segment,))
                self.db.execute("DELETE FROM cursors WHERE segment=?", (segment,))
            for table in ("slots", "metrics"):
                self.db.execute(f"DELETE FROM {table} WHERE at < ?", (cutoff,))
            self.db.execute("DELETE FROM incidents WHERE last < ? AND recovered IS NOT NULL", (cutoff,))
            # Bound search independently of the physical log allocation.
            self.db.execute("DELETE FROM events WHERE seq < (SELECT max(seq)-40000 FROM events)")

    def compress_one(self, age=2 * DAY):
        if not self._has_space():
            return
        for segment, path in self.segments().items():
            if path.suffix != ".jsonl" or path.stat().st_mtime > time.time() - age:
                continue
            with self.lock:
                row = self.db.execute("SELECT sealed FROM cursors WHERE segment=?", (segment,)).fetchone()
            if not row or not row[0]:
                continue
            temporary = self.history / "segment-compression.tmp"
            target = path.with_suffix(".jsonl.gz")
            modified = path.stat().st_mtime
            try:
                with path.open("rb") as source, gzip.open(temporary, "wb", compresslevel=3) as archive:
                    shutil.copyfileobj(source, archive, length=65536)
                with path.open("rb") as source, gzip.open(temporary, "rb") as archive:
                    if hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(archive, "sha256").digest():
                        raise OSError("Compression validation")
                if temporary.stat().st_size >= path.stat().st_size:
                    return
                temporary.replace(target)
                os.utime(target, (modified, modified))
                path.unlink()
            finally:
                temporary.unlink(missing_ok=True)
            return

    def checkpoint(self):
        if not self._has_space():
            raise OSError("monitoring volume headroom")
        now = time.time()
        temporary = self.history / ".checkpoint.tmp"
        digest = hashlib.sha256()
        try:
            with self.lock, gzip.open(temporary, "wb", compresslevel=3) as handle:
                def write(item):
                    line = (compact(item) + "\n").encode("ascii")
                    if len(line) > 16384 or handle.tell() + len(line) > 80 * MIB or (
                            temporary.stat().st_size > CHECKPOINT_LIMIT):
                        raise OSError("history checkpoint budget")
                    digest.update(line)
                    handle.write(line)

                write(["meta", 2, now])
                for segment, position in self.db.execute("SELECT segment, position FROM cursors"):
                    write(["fence", segment, position])
                for table in TABLES:
                    for row in self.db.execute(f"SELECT * FROM {table}"):
                        write([table, list(row)])
                handle.write((compact(["sha256", digest.hexdigest()]) + "\n").encode("ascii"))
            with temporary.open("rb+") as handle:
                os.fsync(handle.fileno())
            if temporary.stat().st_size > CHECKPOINT_LIMIT or self._verify_checkpoint(temporary) is None:
                raise OSError("checkpoint validation")
            temporary.replace(self.history / f"history-{time.time_ns():020d}.gz")
            for old in sorted(self.history.glob("history-*.gz"))[:-2]:
                old.unlink()
            self.checkpoint_at = now
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _checkpoint_lines(path):
        with gzip.open(path, "rb") as handle:
            while line := handle.readline(16385):
                if len(line) > 16384 or handle.tell() > 80 * MIB or not line.endswith(b"\n"):
                    raise ValueError("history entry limit")
                yield line, json.loads(line)

    @classmethod
    def _verify_checkpoint(cls, path):
        try:
            digest = hashlib.sha256()
            at = None
            closed = False
            fence = {}
            for line, item in cls._checkpoint_lines(path):
                if closed or not isinstance(item, list) or len(item) < 2:
                    return None
                table = item[0]
                if at is None:
                    if table != "meta" or len(item) != 3 or item[1] != 2 or not 0 < item[2] < 10**10:
                        return None
                    at = item[2]
                elif table == "sha256":
                    if item[1] != digest.hexdigest():
                        return None
                    closed = True
                elif table == "fence":
                    if len(item) != 3 or not SEGMENT.fullmatch(item[1] + ".jsonl") or type(item[2]) is not int:
                        return None
                    fence[item[1]] = item[2]
                elif table not in SUMMARY_COLUMNS or not isinstance(item[1], list) or (
                        len(item[1]) != SUMMARY_COLUMNS[table]):
                    return None
                digest.update(line)
            if closed:
                return {"at": at, "fence": fence}
            return None
        except (OSError, EOFError, ValueError, KeyError, TypeError, RecursionError):
            return None

    def _recover(self):
        self.recovering = True
        started = time.perf_counter()
        result = None
        for path in sorted(self.history.glob("history-*.gz"), reverse=True):
            result = self._verify_checkpoint(path)
            if result is not None:
                break
        # The search index is derived. Preserve generations and raw log files.
        self.path.unlink(missing_ok=True)
        for suffix in ("-journal", "-wal", "-shm"):
            self.path.with_name(self.path.name + suffix).unlink(missing_ok=True)
        self._connect()
        if result:
            with self.db:
                statements = {table: f"INSERT INTO {table} VALUES ({','.join('?' for _ in range(count))})"
                              for table, count in SUMMARY_COLUMNS.items()}
                for _, item in self._checkpoint_lines(path):
                    if item[0] in statements:
                        self.db.execute(statements[item[0]], item[1])
            self.replay_fence = result["fence"]
            self.restored_at = result["at"]
            self.checkpoint_at = self.restored_at
            self.missing = sum(1 for segment in self.replay_fence if segment not in self.segments())
        while self.ingest():
            pass
        self.recovery_ms = (time.perf_counter() - started) * 1000
        self.recovering = False

    def query(self, *, limit=100, before=None, after=None, category=None, level=None, kind=None,
              module=None, start=None, end=None, text=None, trace=None, boot=None, newest_at=False):
        parts, values = [], []
        for key, operator, value in (("seq", "<", before), ("seq", ">", after), ("category", "=", category),
                                     ("level", "=", level), ("kind", "=", kind), ("module", "=", module),
                                     ("at", ">=", start), ("at", "<=", end)):
            if value is not None:
                parts.append(f"{key} {operator} ?")
                values.append(value)
        for term, filter_value in (("(request=? OR operation=? OR eid=?)", trace), ("json_extract(raw,'$.boot')=?", boot)):
            if filter_value:
                parts.append(term)
                values.extend([filter_value] * term.count("?"))
        if text:
            parts.append("instr(lower(raw), lower(?))>0")
            values.append(text)
        where = "WHERE " + " AND ".join(parts) if parts else ""
        order = "at DESC, seq DESC" if newest_at else ("seq ASC" if after is not None else "seq DESC")
        with self.lock:
            deadline = time.monotonic() + 0.18
            self.db.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
            try:
                rows = self.db.execute(f"SELECT seq,raw FROM events {where} ORDER BY {order} LIMIT ?",
                                       (*values, limit)).fetchall()
            finally:
                self.db.set_progress_handler(None, 0)
        return [{"seq": row[0], **json.loads(row[1])} for row in rows]

    def history_overview(self, now=None):
        now = now or time.time()
        start = int(now - 30 * DAY)
        with self.lock:
            first = self.db.execute("SELECT min(at) FROM slots").fetchone()[0]
            slots = self.db.execute("SELECT at,status FROM slots WHERE at>=? ORDER BY at", (start,)).fetchall()
            incidents = [dict(row) for row in self.db.execute(
                "SELECT * FROM incidents WHERE last>=? ORDER BY started DESC LIMIT 1000", (start,))]
        tz_name = os.getenv("SHOP_MONITOR_TIMEZONE")
        try:
            zone = ZoneInfo(tz_name) if tz_name else None
        except (ZoneInfoNotFoundError, ValueError):
            zone = None
        boundary = max(start, first or now)
        current = datetime.fromtimestamp(boundary, zone).date()
        last_day = datetime.fromtimestamp(now, zone).date()
        daily = {}
        while current <= last_day:
            following = current + timedelta(days=1)
            begin = datetime.combine(current, midnight.min, zone).timestamp()
            end = datetime.combine(following, midnight.min, zone).timestamp()
            daily[current.isoformat()] = {"available": 0, "unavailable": 0, "unknown": max(
                0, round(min(end, now) - max(begin, boundary))), "maintenance": 0, "incidents": 0, "crashes": 0}
            current = following
        counts = {"available": 0, "unavailable": 0, "maintenance": 0}
        for at, status in slots:
            date = datetime.fromtimestamp(at, zone).date().isoformat()
            if date in daily and status != "unknown":
                daily[date][status] += 15
                daily[date]["unknown"] = max(0, daily[date]["unknown"] - 15)
            if status in counts:
                counts[status] += 15
        eligible = max(0, now - max(start, first or now) - counts["maintenance"])
        known = counts["available"] + counts["unavailable"]
        coverage = min(1, known / eligible) if eligible else None
        crashes = sum(item["kind"] == "backend.unclean_exit" for item in incidents)
        for item in incidents:
            date = datetime.fromtimestamp(item["started"], zone).date().isoformat()
            if date in daily:
                daily[date]["incidents"] += 1
                daily[date]["crashes"] += item["kind"] == "backend.unclean_exit"
        critical = sum(json.loads(item["evidence"])["level"] == "CRITICAL" and
                       item["kind"] != "backend.unclean_exit" for item in incidents)
        shop = sorted((item for item in incidents if item["component"] == "shop"), key=lambda item: item["started"])
        times = [row[0] for row in slots]
        good, failed = [0], [0]
        for _, status in slots:
            good.append(good[-1] + (status == "available"))
            failed.append(failed[-1] + (status == "unavailable"))

        def covered(begin, end, expected):
            left = bisect.bisect_left(times, begin)
            right = bisect.bisect_left(times, end)
            return right > left and expected[right] - expected[left] == right - left and (
                (right - left) * 15 >= end - begin - 15)

        recovery = [item["recovered"] - item["started"] for item in shop if item["recovered"] is not None
                    and covered(item["started"], item["recovered"], failed)]
        between = []
        for previous, following in zip(shop, shop[1:]):
            if previous["recovered"] is not None:
                if covered(previous["recovered"], following["started"], good):
                    between.append(following["started"] - previous["recovered"])
        score = 100 - min(40, crashes * 10) - min(30, critical * 5) - min(30, counts["unavailable"] // 3600 * 2)
        return {"coverage": coverage, "availability": counts["available"] / known if known else None,
                "unknown_seconds": max(0, eligible - known), "downtime_seconds": counts["unavailable"],
                "crashes": crashes, "crashes_per_seven_observed_days": crashes * 7 * DAY / known if known else None,
                "mttr_seconds": sum(recovery) / len(recovery) if recovery else None, "mttr_samples": len(recovery),
                "mtbf_seconds": sum(between) / len(between) if between else None, "mtbf_samples": len(between),
                "score": score if eligible >= 7 * DAY and coverage is not None and coverage >= 0.8 else None,
                "daily": daily, "incidents": incidents[:100]}

    def performance(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM metrics ORDER BY at DESC LIMIT 300").fetchall()
        return [dict(row) for row in rows]

    def billing_health(self, start, end):
        names = ("billing.transaction_retry", "billing.transaction", "billing.sale_uncertain", "billing.sale_replay",
                 "billing.sale_queue_wait", "billing.sale_queue_timeout",
                 "billing.sale_committed", "billing.sale_rejected", "billing.sale_invariant", "billing.checkout_resume", "billing.checkout_abandon",
                 "billing.pricing_approve", "billing.pricing_activate", "billing.policy_denied", "billing.snapshot_render_failed",
                 "billing.snapshot_rendered", "backup.restore", "migration.import", "frontend.print_failed")
        params = (start, end, *names)
        name_parameters = ",".join("?" for _ in names)
        with self.lock:
            metrics = self.db.execute("""SELECT * FROM metrics WHERE at >= ? AND at <= ? AND label IN
                ('/api/v2/invoice-quotes', '/api/v2/invoices', 'billing.quote_prepare')
                ORDER BY at DESC LIMIT 180""", (int(start // 60) * 60, end)).fetchall()
            evidence = self.db.execute(f"""SELECT raw FROM events WHERE at BETWEEN ? AND ? AND kind IN ({name_parameters})
                ORDER BY at DESC LIMIT 80""", params).fetchall()
            counts = self.db.execute(f"""SELECT kind, json_extract(raw, '$.details.stage') AS stage, COUNT(*) AS count
               FROM events WHERE at BETWEEN ? AND ? AND kind IN ({name_parameters}) GROUP BY kind, stage""", params).fetchall()
            snapshot = self.db.execute("""SELECT raw FROM events WHERE kind = 'billing.checkout_health'
                ORDER BY at DESC, seq DESC LIMIT 1""").fetchone()
        latest = json.loads(snapshot["raw"]) if snapshot else None
        return {"metrics": [dict(row) for row in metrics], "items": [json.loads(row["raw"]) for row in evidence],
                "counts": [dict(row) for row in counts], "snapshot": latest,
                "freshness": "unavailable" if latest is None else "fresh" if time.time() - latest["at"] <= 150 else "stale"}
