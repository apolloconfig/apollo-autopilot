"""Transactional local state. One database per deployment or replay."""

import json
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .model import add, canonical, digest, item_id, iso, repo_name, require, timestamp
from .policy import classify

SCHEMA = """
CREATE TABLE IF NOT EXISTS repositories(
 repo TEXT PRIMARY KEY, watermark TEXT, metadata TEXT, error TEXT, attempted TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observations(
 item TEXT NOT NULL, fingerprint TEXT NOT NULL, first_seen TEXT NOT NULL, data TEXT NOT NULL,
 PRIMARY KEY(item,fingerprint));
CREATE TABLE IF NOT EXISTS tasks(
 item TEXT PRIMARY KEY, repo TEXT NOT NULL, fingerprint TEXT NOT NULL,
 bucket TEXT NOT NULL, worker TEXT NOT NULL, reason TEXT NOT NULL, revision TEXT NOT NULL,
 changed TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
 seq INTEGER PRIMARY KEY, at TEXT NOT NULL, event TEXT NOT NULL, object TEXT NOT NULL,
 detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS leases(
 resource TEXT PRIMARY KEY, holder TEXT NOT NULL, fence TEXT NOT NULL, expires TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pauses(
 scope TEXT PRIMARY KEY, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions(
 id TEXT PRIMARY KEY, item TEXT NOT NULL, revision TEXT NOT NULL, action TEXT NOT NULL,
 plan TEXT NOT NULL, issued TEXT NOT NULL, expires TEXT NOT NULL, used TEXT, message TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS effects(
 operation TEXT PRIMARY KEY, item TEXT NOT NULL, revision TEXT NOT NULL, action TEXT NOT NULL,
 state TEXT NOT NULL, receipt TEXT, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS findings(
 item TEXT NOT NULL, fingerprint TEXT NOT NULL, worker TEXT NOT NULL,
 result TEXT NOT NULL, created TEXT NOT NULL,
 PRIMARY KEY(item,fingerprint,worker));
"""


class Store:
    def __init__(self, path):
        if str(path) != ":memory:":
            db = Path(path)
            db.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            require(not db.is_symlink(), "database must be a private regular file")
            db.touch(mode=0o600, exist_ok=True)
            require(
                db.is_file() and not db.stat().st_mode & 0o077,
                "database permissions must be 0600",
            )
        self.con = sqlite3.connect(path, isolation_level=None, timeout=15)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=FULL")
        self.con.executescript(SCHEMA)

    def close(self):
        self.con.close()

    @contextmanager
    def transaction(self):
        self.con.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.con.rollback()
            raise
        else:
            self.con.commit()

    def one(self, sql, *args):
        return self.con.execute(sql, args).fetchone()

    def record(self, at, event, obj, detail):
        self.con.execute(
            "INSERT INTO audit(at,event,object,detail) VALUES(?,?,?,?)",
            (at, event, obj, canonical(detail)),
        )

    def watermark(self, name):
        r = self.one("SELECT watermark FROM repositories WHERE repo=?", name)
        return r["watermark"] if r else None

    def failed(self, name, at, reason):
        with self.transaction():
            self.con.execute(
                """INSERT INTO repositories(repo,attempted,error) VALUES(?,?,?)
                ON CONFLICT(repo) DO UPDATE SET error=excluded.error,attempted=excluded.attempted
                WHERE attempted<=excluded.attempted""",
                (repo_name(name), at, reason),
            )
            self.record(at, "scan_failed", name, reason)

    def rows(self, repo=None):
        where = " WHERE t.repo=?" if repo else ""
        return [
            dict(r)
            for r in self.con.execute(
                """SELECT t.*,o.data,r.error,r.watermark
        FROM tasks t JOIN observations o USING(item,fingerprint)
        JOIN repositories r ON t.repo=r.repo"""
                + where
                + " ORDER BY t.item",
                (repo,) if repo else (),
            )
        ]

    def apply(self, snapshot):
        require(snapshot["schema"] == 1, "unknown snapshot schema")
        name = repo_name(snapshot["repo"])
        at = iso(timestamp(snapshot["at"]))
        meta = {k: snapshot[k] for k in ("branch", "oid", "releases", "discussions")}
        with self.transaction():
            prior = self.one("SELECT * FROM repositories WHERE repo=?", name)
            require(not prior or prior["attempted"] <= at, "late scan")
            previous = {r["item"]: json.loads(r["data"]) for r in self.rows(name)}
            current = {}
            for i in snapshot["items"]:
                key = item_id(name, i["kind"], i["number"])
                require(
                    i["repo"] == name and i["id"] == key and key not in current,
                    "foreign or duplicate item",
                )
                require(i["state"] in ("OPEN", "CLOSED", "MERGED"), "unsupported state")
                require(
                    key not in previous or i["updated"] >= previous[key]["updated"],
                    "stale object",
                )
                current[key] = i
            missing = [
                k
                for k, i in previous.items()
                if i["state"] == "OPEN" and i["kind"] != "discussion" and k not in current
            ]
            require(not missing, "open object disappeared, refresh before acting")
            self.con.execute(
                """INSERT INTO repositories VALUES(?,?,?,NULL,?)
                ON CONFLICT(repo) DO UPDATE SET watermark=excluded.watermark,metadata=excluded.metadata,
                error=NULL,attempted=excluded.attempted""",
                (name, at, canonical(meta), at),
            )
            merged = {**previous, **current}
            linked = {}
            for pr in merged.values():
                if not pr.get("private") and pr["kind"] == "pr" and pr["state"] != "CLOSED":
                    for number in pr["issues"]:
                        linked.setdefault(number, []).append(pr)
            changes = 0
            for key, i in merged.items():
                related = {p["number"]: p for p in linked.get(i["number"], [])}
                for number in i.get("linked", []):
                    p = merged.get(item_id(name, "pr", number))
                    if p:
                        related[number] = p
                bucket, worker, reason = classify(i, meta, at, list(related.values()))
                fp = digest(i)
                base = meta["oid"] if bucket in ("decision", "development") else None
                rev = digest(
                    [
                        fp,
                        bucket,
                        worker,
                        reason,
                        base,
                        sorted(digest(p) for p in related.values()),
                        meta["releases"] if bucket == "release" else None,
                    ]
                )
                self.con.execute(
                    "INSERT OR IGNORE INTO observations VALUES(?,?,?,?)",
                    (key, fp, at, canonical(i)),
                )
                old = self.one("SELECT revision FROM tasks WHERE item=?", key)
                if not old or old["revision"] != rev:
                    self.con.execute(
                        "INSERT OR REPLACE INTO tasks VALUES(?,?,?,?,?,?,?,?)",
                        (key, name, fp, bucket, worker, reason, rev, at),
                    )
                    self.record(
                        at,
                        "route",
                        key,
                        {"revision": rev, "worker": worker, "bucket": bucket, "reason": reason},
                    )
                    changes += 1
            return changes

    def pause(self, scope, reason, at):
        with self.transaction():
            if reason:
                self.con.execute("INSERT OR REPLACE INTO pauses VALUES(?,?)", (scope, reason))
            else:
                self.con.execute("DELETE FROM pauses WHERE scope=?", (scope,))
            self.record(at, "pause" if reason else "resume", scope, reason)

    def valid_task(self, item, action, at):
        task = self.one(
            """SELECT t.*,r.error,r.watermark FROM tasks t
                         JOIN repositories r USING(repo) WHERE item=?""",
            item,
        )
        require(task and not task["error"], "missing or failed repository")
        require(add(at, hours=-12) <= task["watermark"] <= at, "refresh stale data")
        require(
            not self.one(
                "SELECT 1 FROM pauses WHERE scope IN ('*',?,?,?)", task["repo"], item, action
            ),
            "operation paused",
        )
        return task

    def acquire(self, resource, holder, at, seconds=300):
        require(0 < seconds <= 3600, "invalid lease length")
        with self.transaction():
            row = self.one("SELECT expires FROM leases WHERE resource=?", resource)
            require(not row or row["expires"] <= at, "resource busy")
            fence = secrets.token_hex(16)
            self.con.execute(
                "INSERT OR REPLACE INTO leases VALUES(?,?,?,?)",
                (resource, holder, fence, add(at, seconds=seconds)),
            )
            self.record(at, "lease", resource, holder)
            return fence

    def check_lease(self, resource, fence, at):
        require(
            self.one(
                "SELECT 1 FROM leases WHERE resource=? AND fence=? AND expires>?",
                resource,
                fence,
                at,
            ),
            "lease expired or reassigned",
        )

    def release(self, resource, fence):
        with self.transaction():
            self.con.execute(
                "DELETE FROM leases WHERE resource=? AND fence=?", (resource, fence)
            )

    def finish(self, row, result, resource, fence, at):
        with self.transaction():
            self.check_lease(resource, fence, at)
            t = self.valid_task(row["item"], row["worker"], at)
            require(t["revision"] == row["revision"], "task changed")
            new = self.con.execute(
                "INSERT OR IGNORE INTO findings VALUES(?,?,?,?,?)",
                (row["item"], row["revision"], row["worker"], canonical(result), at),
            )
            if new.rowcount:
                self.record(
                    at,
                    "finding",
                    row["item"],
                    {"revision": row["revision"], "result": digest(result)},
                )
            return new.rowcount
