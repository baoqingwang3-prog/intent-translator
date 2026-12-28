"""Task-local research over admitted project snapshots. No arbitrary file or shell tool."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path


class Gap(ValueError):
    """Incomplete or unauthenticated evidence."""


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def seal(value):
    return sha(encode(value))


def quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def atomic(path, data):
    """New evidence only. Existing receipts are never overwritten."""
    with Path(path).open("xb") as dest:
        dest.write(data)


def snapshot(roots, store, *, as_of, project, admitted, max_size=16_000_000):
    """Host supplies trusted, project-owned directories. Never follow links.

    Only immediate CSVs and protocol.md are admitted. Modification time is
    a selection bound, not proof that the historical bytes haven't changed.
    """
    if admitted is not True or not project or type(as_of) is not int:
        raise PermissionError("project admission required")
    store = Path(store)
    store.mkdir(parents=True, exist_ok=True)
    files = {}
    for root in sorted(map(Path, roots)):
        if not root.is_dir() or _link(root):
            raise Gap("invalid project directory")
        for child in sorted(root.iterdir()):
            if child.suffix.lower() != ".csv" and child.name != "protocol.md":
                continue
            if _link(child) or not child.is_file():
                raise Gap("unsupported file type")
            st = child.stat()
            when = st.st_mtime_ns // 1_000_000
            if when > as_of:
                continue
            if st.st_size > max_size:
                raise Gap("oversized data")
            data = child.read_bytes()
            if st.st_mtime_ns != child.stat().st_mtime_ns or len(data) != st.st_size:
                raise Gap("snapshot changed while reading")
            token = sha(data)
            target = store / token
            if not target.exists():
                atomic(target, data)
            if _link(target) or sha(target.read_bytes()) != token:
                raise Gap("changed snapshot")
            name = root.name + "/" + child.name
            if name in files:
                raise Gap("ambiguous project")
            files[name] = dict(sha=token, at=when)
    return dict(project=project, as_of=as_of, files=files)


def _link(p):
    return p.is_symlink() or bool(getattr(p.lstat(), "st_file_attributes", 0) & 0x400)


def memory(history, scope, task, *, admitted):
    """Serialize live events only, never authorization. The latest exchange is cheap."""
    if admitted is not True:
        raise PermissionError()
    history.check(scope, task)
    active = history.active()
    return dict(project=scope.project, thread=scope.thread, task=task, cutoff=scope.as_of,
                events=[dict(id=e.ordinal, role=e.actor, body=e.text, at=e.at) for e in active])


def initial_turns(mem, *, full=False, pins=()):
    """Retain explicit dependencies, nearest request and following replies.

    Selecting more history is an inference-time tool decision. Never resume
    across a different task. Missing or superseded constraints require review.
    """
    events = mem["events"]
    ids = {e["id"] for e in events}
    if not set(pins) <= ids:
        raise Gap("missing pinned dependency")
    start = next((i for i in range(len(events)-1, -1, -1) if events[i]["role"] == "user"), 0)
    if events and start == len(events)-1:
        while start > 0 and events[start]["role"] == "user":
            start -= 1
    return [e for i, e in enumerate(events) if full or i >= start or e["id"] in pins]


def _typed(values):
    real = False
    for v in values:
        if v == "":
            continue
        if re.fullmatch(r"-?(0|[1-9][0-9]{0,14})",v):
            continue
        if re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[Ee][+-]?\d+)?",v) and (
                "." in v or "e" in v.lower()) and math.isfinite(float(v)):
            real = True
            continue
        return "TEXT"
    return "REAL" if real else "INTEGER"


def _names(header):
    if len(header) != len(set(header)) or any(not s or "\0" in s for s in header):
        raise Gap("ambiguous header")
    result, used = [], set()
    for col in header:
        name = col
        while name.casefold() in used:
            name += "_2"
        result.append(name)
        used.add(name.casefold())
    return result


FUNCTIONS = frozenset(("abs avg coalesce count count_changes dense_rank first_value floor ceil "
    "group_concat ifnull instr lag last_value lead length like lower ltrim max min nullif "
    "pow rank replace round row_number rtrim sign sqrt substr substring sum total trim upper "
    "typeof iif").split()) - {"count_changes"}


class Laboratory:
    """A fresh, local in-memory database for each execution or independent replay."""
    def __init__(self, job, store, *, expected, admitted):
        if admitted is not True or seal(job) != expected:
            raise PermissionError("unadmitted task or altered manifest")
        self.job = json.loads(encode(job))
        m, archive = self.job["memory"], self.job["snapshot"]
        if (not m["task"] or m["project"] != archive["project"] or
                any(e["at"] >= m["cutoff"] for e in m["events"]) or
                not archive["as_of"] <= job["access_until"]):
            raise Gap("cross-task or future material")
        self.store = Path(store)
        self.files = {}
        self.tables = {}
        for i,(path, meta) in enumerate(sorted(archive["files"].items()),1):
            key = ("d" if path.endswith(".md") else "t") + str(i)
            if meta["at"] > archive["as_of"] or not re.fullmatch("[0-9a-f]{64}",meta["sha"]):
                raise Gap("unavailable material")
            self.files[key] = (path, meta["sha"])
        self.db = sqlite3.connect(":memory:", cached_statements=0)
        self.db.execute("PRAGMA temp_store=MEMORY")
        self.db.execute("PRAGMA trusted_schema=OFF")

    def close(self):
        self.db.close()

    def data(self, key):
        if key not in self.files:
            raise Gap("unknown source")
        _, h = self.files[key]
        p = self.store / h
        if _link(p):
            raise Gap("source link")
        raw = p.read_bytes()
        if sha(raw) != h:
            raise Gap("source changed")
        return raw.decode("utf-8-sig")

    def _load(self, key):
        if key in self.tables:
            return
        rows = csv.reader(io.StringIO(self.data(key), newline=""), strict=True)
        header = next(rows, [])
        labels = _names(header)
        values = list(rows)
        if not labels or any(len(row) != len(labels) for row in values):
            raise Gap("invalid CSV structure")
        types = [_typed(row[i] for row in values) for i in range(len(labels))]
        ddl = ",".join(quote(s)+" "+kind for s,kind in zip(labels,types))
        self.db.execute("CREATE TABLE "+quote(key)+" ("+ddl+")")
        sql = "INSERT INTO "+quote(key)+" VALUES ("+",".join("?" for _ in labels)+")"
        self.db.executemany(sql, ([x if x != "" else None for x in r] for r in values))
        self.tables[key] = dict(columns=labels, original=header, types=types, rows=len(values))

    def _prepare(self):
        if getattr(self, "ready", False):
            return
        for key in self.files:
            if key.startswith("t"):
                self._load(key)
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")
        if hasattr(self.db,"setlimit"):
            for k,n in [("LENGTH",120000),("SQL_LENGTH",8000),("COLUMN",128),
                        ("EXPR_DEPTH",70),("COMPOUND_SELECT",16),("ATTACHED",0)]:
                self.db.setlimit(getattr(sqlite3,"SQLITE_LIMIT_"+k),n)
        self.ready = True

    def sql(self, statement):
        """SQLite admission is by operations and sources, not SQL prefixes."""
        if not isinstance(statement,str) or not statement.strip() or len(statement.encode()) > 8000:
            raise Gap("invalid statement size")
        self._prepare()
        reads = set()
        def authorize(code, table, column, database, trigger):
            if code == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if code == sqlite3.SQLITE_READ and table in self.tables and database in ("main",None):
                reads.add(table)
                return sqlite3.SQLITE_OK
            if code == sqlite3.SQLITE_FUNCTION and (column or "").lower() in FUNCTIONS:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        steps = 0
        def progress():
            nonlocal steps
            steps += 1
            return int(steps > 4000)
        self.db.set_authorizer(authorize)
        self.db.set_progress_handler(progress, 1000)
        try:
            try:
                cur = self.db.execute(statement)
            except sqlite3.Warning as exc:
                # Python 3.10 raises Warning outside the sqlite3.Error hierarchy
                # for multiple statements. Both query and probe must fail closed.
                raise Gap(str(exc)) from exc
            if not cur.description or not reads:
                raise Gap("query must consult project data")
            names = [x[0] for x in cur.description]
            out = cur.fetchmany(81)
            if len(out)>80 or len(encode(out)) > 14000:
                raise Gap("result too large; aggregate or explicitly page")
            return dict(columns=names, rows=[list(r) for r in out], sources=sorted(reads))
        finally:
            self.db.set_authorizer(None)
            self.db.set_progress_handler(None, 0)

    def perform(self, op, arg):
        if op == "discover":
            return {k:v[0] for k,v in self.files.items()}
        if op == "describe":
            if not 1 <= len(arg) <= 10:
                raise Gap("select 1 to 10 sources")
            out = {}
            for key in arg:
                if key not in self.files:
                    raise Gap("unknown source")
                if key.startswith("d"):
                    out[key] = self.data(key)[:4600]
                else:
                    self._load(key)
                    t = self.tables[key]
                    out[key] = dict(rows=t["rows"],columns=t["columns"])
                    if t["columns"] != t["original"]:
                        out[key]["original"] = t["original"]
            if len(encode(out))>34000:
                raise Gap("split this inspection")
            return out
        if op == "recall":
            events = self.job["memory"]["events"]
            ids, term = arg["ids"], arg["term"].casefold()
            if not set(ids) <= {e["id"] for e in events}:
                raise Gap("unavailable history")
            if ids:
                out = [e for e in events if e["id"] in ids]
            else:
                out = []
                for e in events:
                    i = e["body"].casefold().find(term)
                    if i >= 0:
                        out.append(dict(id=e["id"],role=e["role"],
                                        preview=e["body"][max(0,i-32):i+96]))
            if len(encode(out))>23000:
                raise Gap("narrow the memory request")
            return out
        if op == "query":
            if not isinstance(arg,list) or not 1 <= len(arg) <= 6:
                raise Gap("submit 1 to 6 statements")
            results = []
            for sql in arg:
                try:
                    results.append(self.sql(sql))
                except (ValueError, sqlite3.Error) as exc:
                    results.append({"error":str(exc)[:240]})
            if len(encode(results))>38000:
                raise Gap("split the batch")
            return results
        raise Gap("unknown research operation")
