"""Installation checkpoints and a separate idempotent local team inbox."""

from contextlib import closing, contextmanager
import fcntl
import sqlite3

from support import Refusal, decode, encode, fingerprint, need, sha


class Store:
    def __init__(self, root):
        self.root = root
        with closing(self.connect()) as db:
            db.execute("CREATE TABLE IF NOT EXISTS journal (key TEXT PRIMARY KEY, value BLOB NOT NULL)")
            db.commit()

    def connect(self):
        return sqlite3.connect(self.root / "journal.sqlite3")

    @contextmanager
    def guard(self, name):
        with (self.root / name).open("ab") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield

    @contextmanager
    def locked(self):
        with self.guard("engine.lock"), closing(self.connect()) as db:
            yield Journal(db)

    def load(self, key, default=None):
        with closing(self.connect()) as db:
            return Journal(db).load(key, default)

    def save(self, key, value):
        with closing(self.connect()) as db:
            Journal(db).save(key, value)

    def tasks(self):
        with closing(self.connect()) as db:
            return Journal(db).task_ids()


class Journal:
    def __init__(self, db):
        self.db = db

    def load(self, key, default):
        row = self.db.execute("SELECT value FROM journal WHERE key = ?", (key,)).fetchone()
        return decode(row[0]) if row else default

    def save(self, key, value):
        self.db.execute("INSERT INTO journal VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, encode(value)))
        self.db.commit()

    def attempts(self, task_id):
        return self.load("task:" + task_id, [])

    def save_attempts(self, task_id, entries):
        self.save("task:" + task_id, entries)

    def task_ids(self):
        return [key[5:] for key, in self.db.execute("SELECT key FROM journal WHERE key LIKE 'task:%' ORDER BY key")]

    def pin(self):
        return self.load("@pin", None)

    def save_pin(self, pin):
        self.save("@pin", pin)


class Inbox:
    def __init__(self, root, authority):
        self.path = root / "team-inbox.sqlite3"
        self.authority = authority
        self.after_accept = None
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS inbox (
                        operation TEXT PRIMARY KEY, task TEXT UNIQUE NOT NULL, packet BLOB NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS declines (
                        operation TEXT PRIMARY KEY, intent BLOB NOT NULL)""")
            db.commit()

    def release_entry(self, intent):
        entries = self.authority.load("task:" + intent["task_id"], [])
        entry = next((entry for entry in entries if (entry.get("effect") or {}).get("intent") == intent), None)
        need(entry is not None, "operation differs from the journaled intent")
        return entry

    def envelope(self, intent, packet, artifact, reviewer):
        from factory_engine.engine import review_packet
        from factory_engine.state import Problem

        entry = self.release_entry(intent)
        packet_hash = intent["packet_hash"]
        try:
            review_packet(entry, packet, packet_hash)
        except Problem as error:
            raise Refusal(f"inbox packet proof failed: {error.code}") from error
        need(packet == entry["packet"] and sha(artifact) == packet["artifact_hash"] == intent["artifact_hash"] and
             packet["revision"] == intent["revision"] == entry["revision"] and
             entry.get("decision") == {"value": "approved", "packet_hash": packet_hash} and
             reviewer == self.authority.load("review:" + packet_hash) and
             reviewer.get("decision") == "approved" and reviewer.get("packet_hash") == packet_hash and
             reviewer.get("artifact_hash") == packet["artifact_hash"] and
             reviewer.get("verification_hash") == packet["verification_hash"],
             "inbox requires the verified packet, exact artifact and approved reviewer decision")
        body = decode(artifact)
        need(intent["target"] == body["plan"]["project"]["team"] and
             intent["task_id"] == body["plan"]["task"] and packet["task_id"] == intent["task_id"],
             "inbox target does not match the project plan")
        return {"schema": 1, "intent": intent, "plan": body["plan"], "proposal": body,
                    "packet": packet, "verification": packet["report"], "reviewer": reviewer,
                    "links": {"task": intent["task_id"], "packet_sha256": packet["packet_hash"],
                              "artifact_sha256": intent["artifact_hash"]}, "kind": "local-team-handoff"}

    def accept(self, intent, packet, artifact, reviewer):
        envelope = self.envelope(intent, packet, artifact, reviewer)
        with closing(sqlite3.connect(self.path)) as db:
            need(db.execute("SELECT 1 FROM declines WHERE operation = ?", (intent["operation_id"],)).fetchone() is None,
                 "operation was already declined")
            db.execute("INSERT INTO inbox VALUES (?, ?, ?) ON CONFLICT(operation) DO NOTHING",
                       (intent["operation_id"], intent["task_id"], encode(envelope)))
            stored = db.execute("SELECT packet FROM inbox WHERE operation = ?", (intent["operation_id"],)).fetchone()
            need(stored is not None and decode(stored[0]) == envelope, "operation already accepted with different data")
            db.commit()
        if self.after_accept:
            self.after_accept()
        return self.lookup(intent)

    def get(self, operation):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT packet FROM inbox WHERE operation = ?", (operation,)).fetchone()
        if row is None:
            return None
        accepted = decode(row[0])
        need(accepted["intent"]["operation_id"] == operation and accepted == self.envelope(
            accepted["intent"], accepted["packet"], encode(accepted["proposal"]), accepted["reviewer"]),
            "stored envelope differs from the approved operation")
        return accepted

    def decline_stale(self, intent):
        self.release_entry(intent)
        with closing(sqlite3.connect(self.path)) as db:
            need(db.execute("SELECT 1 FROM inbox WHERE operation = ?", (intent["operation_id"],)).fetchone() is None,
                 "operation was already accepted")
            db.execute("INSERT INTO declines VALUES (?, ?)", (intent["operation_id"], encode(intent)))
            db.commit()
        return self.lookup(intent)

    def lookup(self, intent):
        self.release_entry(intent)
        accepted = self.get(intent["operation_id"])
        if accepted is None:
            with closing(sqlite3.connect(self.path)) as db:
                row = db.execute("SELECT intent FROM declines WHERE operation = ?", (intent["operation_id"],)).fetchone()
            if row is None:
                return None
            need(decode(row[0]) == intent, "declined receipt does not match the original intent")
            return {key: intent[key] for key in ("operation_id", "target", "artifact_hash")} | {
                "outcome": "not_applied", "evidence": {"kind": "stale_source_or_plan"}}
        need(accepted["intent"] == intent, "inbox receipt does not match the original intent")
        return self.applied_receipt(accepted)

    @staticmethod
    def applied_receipt(accepted):
        return {key: accepted["intent"][key] for key in ("operation_id", "target", "artifact_hash")} | {
            "outcome": "applied", "evidence": {"kind": "local-team-handoff", "envelope_sha256": fingerprint(accepted)}}

    def operations(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [operation for operation, in db.execute("SELECT operation FROM inbox ORDER BY operation")]
