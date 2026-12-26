"""Deterministic SQLite models, not implementations of third-party systems."""
from contextlib import closing
import sqlite3
from harness import Case, Check


class Store:
    def __init__(self, db: sqlite3.Connection, fault: str = ""):
        self.db, self.fault = db, fault
        db.executescript("""
            CREATE TABLE docs (id TEXT PRIMARY KEY, revision INTEGER);
            CREATE TABLE generation (id TEXT PRIMARY KEY, epoch INTEGER NOT NULL);
            CREATE TABLE seen (id TEXT, revision INTEGER, PRIMARY KEY(id, revision));
            CREATE TABLE idx (id TEXT, revision INTEGER, chunk INTEGER);
        """)

    def epoch(self, doc: str) -> int:
        row = self.db.execute("SELECT epoch FROM generation WHERE id=?", (doc,)).fetchone()
        return row[0] if row else 0

    def begin(self, doc: str, revision: int) -> tuple[str, int, bool, int]:
        old = self.db.execute("SELECT revision FROM docs WHERE id=?", (doc,)).fetchone()
        skip = self.db.execute("SELECT 1 FROM seen WHERE id=? AND revision=?",
                               (doc, revision)).fetchone() is not None
        if self.fault == "eager-delete" and old and not skip:
            self.db.execute("DELETE FROM idx WHERE id=?", (doc,))
            self.db.execute("DELETE FROM docs WHERE id=?", (doc,))
        if self.fault == "eager-hash":
            self.db.execute("INSERT OR IGNORE INTO seen VALUES (?,?)", (doc, revision))
        return doc, revision, skip, self.epoch(doc)

    def finish(self, job: tuple[str, int, bool, int]):
        doc, revision, skip, epoch = job
        if skip:
            return
        if epoch != self.epoch(doc):
            if self.fault == "late-write":
                self._write_index(doc, revision)
            return
        with self.db:
            self.db.execute("DELETE FROM idx WHERE id=?", (doc,))
            self._write_index(doc, revision)
            self.db.execute("INSERT OR REPLACE INTO docs VALUES (?,?)", (doc, revision))
            self.db.execute("INSERT OR IGNORE INTO seen VALUES (?,?)", (doc, revision))

    def fail(self, job):
        # Work was aborted before index insertion.
        pass

    def delete(self, doc):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO generation VALUES (?,?)",
                            (doc, self.epoch(doc) + 1))
            self.db.execute("DELETE FROM docs WHERE id=?", (doc,))
            self.db.execute("DELETE FROM idx WHERE id=?", (doc,))
            self.db.execute("DELETE FROM seen WHERE id=?", (doc,))

    def _write_index(self, doc, revision):
        self.db.executemany("INSERT INTO idx VALUES (?,?,?)",
                            [(doc, revision, chunk) for chunk in range(3)])

    def indexed(self, doc, revision):
        return self.db.execute("SELECT COUNT(*) FROM idx WHERE id=? AND revision=?",
                               (doc, revision)).fetchone()[0]

    def orphans(self):
        return self.db.execute("""SELECT COUNT(*) FROM idx i LEFT JOIN docs d
            ON i.id=d.id AND i.revision=d.revision WHERE d.id IS NULL""").fetchone()[0]

    def retrieve(self, top_k):
        # Equal-scoring synthetic candidates, insertion order breaks ties.
        # Top-k selection precedes filtering against the document manifest.
        return self.db.execute("""SELECT COUNT(*) FROM
            (SELECT * FROM idx ORDER BY rowid LIMIT ?) i JOIN docs d
            ON i.id=d.id AND i.revision=d.revision""", (top_k,)).fetchone()[0]


def failed_update(s: Store):
    s.finish(s.begin("synthetic", 1))
    before = s.indexed("synthetic", 1)
    s.fail(s.begin("synthetic", 2))
    return [Check("initial index", 3, before),
            Check("previous chunks survive failed update", 3, s.indexed("synthetic", 1)),
            Check("failed revision is absent", 0, s.indexed("synthetic", 2))]


def retry(s: Store):
    s.fail(s.begin("synthetic", 1))
    absent = s.indexed("synthetic", 1)
    s.finish(s.begin("synthetic", 1))
    recovered = s.indexed("synthetic", 1)
    s.finish(s.begin("synthetic", 1))
    return [Check("failed insert has no chunks", 0, absent),
            Check("retry indexes all chunks", 3, recovered),
            Check("repeated retry is idempotent", 3, s.indexed("synthetic", 1))]


def delete_race(s: Store):
    job = s.begin("deleted", 1)
    s.delete("deleted")
    s.finish(job)
    orphans = s.orphans()
    s.finish(s.begin("replacement", 1))
    return [Check("orphaned chunks after delete", 0, orphans),
            Check("replacement retrieval top-k", 3, s.retrieve(3))]


def cases(mutants=False):
    def wrapped(scenario, fault):
        def run():
            with closing(sqlite3.connect(":memory:")) as db:
                return scenario(Store(db, fault if mutants else ""))
        return run
    return [Case("failed-update", wrapped(failed_update, "eager-delete")),
            Case("failed-first-ingestion-retry", wrapped(retry, "eager-hash")),
            Case("delete-mid-index", wrapped(delete_race, "late-write"))]
