"""Durable owner commands and a single replayable feed across installations."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import sqlite3
from threading import Condition, Event, RLock, Thread
import time

from apps.factory_sessions.protocols import Failure, MODEL
from apps.factory_sessions.service import Address, Service, error_code, key, size
from .options import RouteOptions, option_plan
from .oss_ready import OSSProject, TARGET_ID
from .ready import CREATE, READY_ACTIONS, ReadyFactories
from .rules import AUTHOR, REVIEWER
from .wizard import ACTIONS, Wizard
from .setup import SOURCE, Store, bridge, dump, entry, load, setup_sessions
from .worker import EngineBridge, Worker


OPERATIONS = {"continue_draft", "open", "submit", "interrupt", "revoke", "route", "close", "pause", "resume", "settings",
              "edit", "inspect", "review", "release", "recover", "input", CREATE} | ACTIONS | READY_ACTIONS
PAGE = 100


def now():
    return time.time_ns() // 1_000_000


class APIError(Failure):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status


class Journal:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.changed = Condition(RLock())
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, digest TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, installation TEXT NOT NULL, session TEXT, source_seq INTEGER,
                body TEXT NOT NULL, UNIQUE (installation, source_seq)
            );
            CREATE TABLE IF NOT EXISTS console_owners (
                id INTEGER PRIMARY KEY, digest BLOB NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS local_console (
                slot INTEGER PRIMARY KEY CHECK(slot=1), owner INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS console_preferences (
                owner INTEGER PRIMARY KEY, theme TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS console_installations (name TEXT PRIMARY KEY, owner INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS console_sessions (
                installation TEXT NOT NULL, session TEXT NOT NULL, owner INTEGER NOT NULL,
                PRIMARY KEY (installation, session)
            );
            CREATE TABLE IF NOT EXISTS console_commands (
                id TEXT PRIMARY KEY, owner INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS console_messages (
                id TEXT PRIMARY KEY, owner INTEGER NOT NULL, installation TEXT NOT NULL,
                session TEXT NOT NULL, generation INTEGER NOT NULL, plan_version TEXT NOT NULL,
                text TEXT NOT NULL, created INTEGER NOT NULL, draft_revision INTEGER
            );
            CREATE INDEX IF NOT EXISTS console_thread ON console_messages (owner, installation, session, created);
            CREATE TABLE IF NOT EXISTS console_drafts (
                owner INTEGER NOT NULL, installation TEXT NOT NULL, session TEXT NOT NULL,
                generation INTEGER NOT NULL, plan_version TEXT NOT NULL, revision INTEGER NOT NULL, text TEXT NOT NULL,
                choice TEXT,
                PRIMARY KEY (owner, installation, session, generation, plan_version)
            );
            CREATE TABLE IF NOT EXISTS oss_hint_drafts (
                owner INTEGER NOT NULL, installation TEXT NOT NULL, task TEXT NOT NULL, attempt TEXT NOT NULL,
                revision INTEGER NOT NULL, phases TEXT NOT NULL,
                PRIMARY KEY (owner, installation, task, attempt)
            );
            CREATE INDEX IF NOT EXISTS session_cursor ON events(installation, session, source_seq);
        """)
        with self.transaction():
            if "choice" not in {row[1] for row in self.db.execute("PRAGMA table_info(console_drafts)")}:
                self.db.execute("ALTER TABLE console_drafts ADD COLUMN choice TEXT")
            for command, raw in self.db.execute("SELECT id, body FROM commands").fetchall():
                body = json.loads(raw)
                if body["status"] == "accepted":
                    body.update(status="outcome_unknown", error="host_restarted")
                    self.finish(command, body)

    @contextmanager
    def transaction(self):
        with self.changed:
            with self.db:
                yield
            self.changed.notify_all()

    def event(self, installation, event_type, data, *, session=None, source_seq=None):
        self.db.execute("INSERT OR IGNORE INTO events(installation,session,source_seq,body) VALUES (?,?,?,?)",
                        (installation, session, source_seq, dump({"type": event_type, "installation": installation,
                                                                "data": data, "observed_at": now()})))

    def cursor(self, installation, session):
        with self.changed:
            (seq,) = self.db.execute("SELECT max(source_seq) FROM events WHERE installation=? AND session=?",
                                     (installation, session)).fetchone()
            return seq or 0

    def project(self, name):
        with self.changed:
            row = self.db.execute("SELECT body FROM projects WHERE id=?", (name,)).fetchone()
            return json.loads(row[0]) if row else {"version": 1, "paused": True, "quota_threshold": 1}

    def save_project(self, name, value, action):
        with self.transaction():
            self.db.execute("INSERT OR REPLACE INTO projects VALUES(?,?)", (name, dump(value)))
            self.event(name, "project_changed", {"action": action} | value)
        return value

    def command(self, command):
        with self.changed:
            row = self.db.execute("SELECT digest,body FROM commands WHERE id=?", (command,)).fetchone()
            return (row[0], json.loads(row[1])) if row else None

    def finish(self, command, body):
        self.db.execute("UPDATE commands SET body=? WHERE id=?", (dump(body), command))
        self.event(body["installation"], "operation", body)

    def pair_console(self, previous, digest):
        with self.transaction():
            row = self.db.execute("SELECT id FROM console_owners WHERE digest=?", (previous,)).fetchone()
            if row:
                self.db.execute("UPDATE console_owners SET digest=? WHERE id=?", (digest, row[0]))
                return row[0], True
            return self.db.execute("INSERT INTO console_owners(digest) VALUES(?)", (digest,)).lastrowid, False

    def pair_local(self, digest):
        with self.transaction():
            row = self.db.execute("SELECT owner FROM local_console WHERE slot=1").fetchone()
            if row:
                if self.db.execute("UPDATE console_owners SET digest=? WHERE id=?", (digest, row[0])).rowcount != 1:
                    raise Failure("local_owner_unconfirmed")
                return row[0], True
            owner = self.db.execute("INSERT INTO console_owners(digest) VALUES(?)", (digest,)).lastrowid
            self.db.execute("INSERT INTO local_console VALUES(1,?)", (owner,))
            return owner, False

    def theme(self, owner, value=None):
        if value is not None:
            with self.transaction():
                self.db.execute("INSERT OR REPLACE INTO console_preferences VALUES (?,?)", (owner, value))
        with self.changed:
            row = self.db.execute("SELECT theme FROM console_preferences WHERE owner=?", (owner,)).fetchone()
        return row[0] if row else "system"

    def recent_sessions(self, owner):
        if owner is None:
            return []
        with self.changed:
            rows = self.db.execute("""
                SELECT c.body FROM commands c JOIN console_commands o ON o.id=c.id
                WHERE o.owner=? AND json_extract(c.body,'$.action') IN ('open','continue_draft')
                ORDER BY CASE json_extract(c.body,'$.status')
                    WHEN 'accepted' THEN 0 WHEN 'outcome_unknown' THEN 1 ELSE 2 END, c.rowid DESC LIMIT 12
            """, (owner,)).fetchall()
            return [{key: body[key] for key in ("installation", "action", "status")}
                    for (raw,) in rows if self.permits_installation(owner, (body := json.loads(raw))["installation"])]

    def permits(self, owner, *, command=None, installation=None, session=None):
        with self.changed:
            if command is not None:
                row = self.db.execute("SELECT owner FROM console_commands WHERE id=?", (command,)).fetchone()
            else:
                row = self.db.execute("SELECT owner FROM console_sessions WHERE installation=? AND session=?",
                                      (installation, session)).fetchone()
            if owner is not None and command is None and row is None:
                # Wizard trials can open internally in an already claimed installation.
                return self.db.execute("SELECT owner FROM console_installations WHERE name=?",
                                       (installation,)).fetchone() == (owner,)
            return row is None or row[0] == owner

    def claim_installation(self, name, owner):
        if owner is not None:
            with self.transaction():
                self.db.execute("INSERT OR IGNORE INTO console_installations VALUES (?,?)", (name, owner))
                if not self.permits_installation(owner, name):
                    raise Failure("installation_exists")

    def permits_installation(self, owner, name):
        with self.changed:
            row = self.db.execute("SELECT owner FROM console_installations WHERE name=?", (name,)).fetchone()
            return row is None or row[0] == owner

    def owns_installation(self, owner, installation):
        with self.changed:
            return owner is not None and self.db.execute(
                "SELECT owner FROM console_installations WHERE name=?", (installation,)
            ).fetchone() == (owner,)

    def hint_draft(self, binding):
        row = self.db.execute("""
            SELECT revision,phases FROM oss_hint_drafts WHERE owner=? AND installation=? AND task=? AND attempt=?
        """, binding).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, {})

    def save_hint_draft(self, binding, revision, phases):
        self.db.execute("""
            INSERT INTO oss_hint_drafts VALUES (?,?,?,?,?,?)
            ON CONFLICT DO UPDATE SET revision=excluded.revision,phases=excluded.phases
        """, (*binding, revision, dump(phases)))

    def saved_draft(self, binding):
        row = self.db.execute("""
            SELECT revision,text,choice FROM console_drafts
            WHERE owner=? AND installation=? AND session=? AND generation=? AND plan_version=?
        """, binding).fetchone()
        return {"revision": row[0], "text": row[1], "choice": json.loads(row[2]) if row[2] else None} if row else None

    def conversation(self, binding, draft=None):
        with self.transaction():
            if draft is not None:
                self.db.execute("""
                    INSERT INTO console_drafts
                        (owner,installation,session,generation,plan_version,revision,text,choice) VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT DO UPDATE SET revision=excluded.revision,text=excluded.text,choice=excluded.choice
                    WHERE excluded.revision > console_drafts.revision
                """, (*binding, *draft))
            saved = self.saved_draft(binding)
            if draft is not None:
                return saved
            earlier = None if saved else self.db.execute("""
                SELECT text FROM console_drafts
                WHERE owner=? AND installation=? AND session=? AND generation<? AND trim(text)!=''
                ORDER BY generation DESC, revision DESC LIMIT 1
            """, binding[:4]).fetchone()
            messages = self.db.execute("""
                SELECT m.id,m.generation,m.plan_version,m.text,m.created,c.body
                FROM console_messages m JOIN commands c ON c.id=m.id
                WHERE m.owner=? AND m.installation=? AND m.session=? AND m.text!='' ORDER BY m.created,m.id
            """, binding[:3]).fetchall()
            return {"draft": saved, "earlier_draft": earlier[0] if earlier else None,
                    "messages": [{"id": cid, "generation": generation, "plan_version": plan,
                                  "value": text, "time": created, "status": json.loads(body)["status"]}
                                 for cid, generation, plan, text, created, body in messages]}

    def remember_message(self, owner, request):
        args = request["args"]
        addr, value = args.get("address"), args.get("text")
        linked = "draft_revision" in args
        if not isinstance(addr, dict) or not isinstance(value, str):
            if linked:
                raise Failure("invalid_draft")
            return None
        key(addr.get("session"))
        key(addr.get("plan_version"))
        if type(addr.get("generation")) is not int or addr["generation"] < 1:
            raise Failure("invalid_address")
        binding = (owner, request["installation"], addr["session"], addr["generation"], addr["plan_version"])
        row = self.db.execute("""
            SELECT revision,text,choice FROM console_drafts
            WHERE owner=? AND installation=? AND session=? AND generation=? AND plan_version=?
        """, binding).fetchone()
        choice = json.loads(row[2]) if row and row[2] else None
        if linked:
            revision = args["draft_revision"]
            if (type(revision) is not int or not choice or row[0] != revision or row[1].strip() != value
                    or args.get("route") != (choice["route"] if choice["once"] else None)):
                raise Failure("draft_changed")
            claimed = self.db.execute("""
                SELECT 1 FROM console_messages m JOIN commands c ON c.id=m.id
                WHERE m.owner=? AND m.installation=? AND m.session=? AND m.generation=?
                    AND m.plan_version=? AND m.draft_revision=?
                    AND json_extract(c.body,'$.status') IN ('accepted','succeeded','outcome_unknown')
                LIMIT 1
            """, (*binding, revision)).fetchone()
            if claimed:
                raise Failure("draft_in_use")
        else:
            if choice is not None and row[1].strip() == value:
                raise Failure("draft_changed")
            if not value:
                return None
            revision = row[0] if row and row[1].strip() == value else None
        self.db.execute("INSERT INTO console_messages VALUES(?,?,?,?,?,?,?,?,?)",
                        (request["id"], *binding, size(value), now(), revision))
        return choice if linked else None

    def dispatched_message(self, command):
        row = self.db.execute("""
            SELECT owner,installation,session,generation,plan_version,draft_revision
            FROM console_messages WHERE id=? AND draft_revision IS NOT NULL
        """, (command,)).fetchone()
        if row:
            self.db.execute("""
                UPDATE console_drafts SET text='',choice=NULL
                WHERE owner=? AND installation=? AND session=? AND generation=? AND plan_version=? AND revision=?
            """, row)

    def feed(self, after, wait, owner=None):
        stop = time.monotonic() + wait
        with self.changed:
            while True:
                first, last = self.db.execute("SELECT min(seq),max(seq) FROM events").fetchone()
                if after > (last or 0) or first and after < first - 1:
                    raise APIError(409, "cursor_reset")
                rows = self.db.execute("SELECT seq,body,installation,session FROM events WHERE seq>? ORDER BY seq LIMIT ?",
                                       (after, PAGE)).fetchall()
                remaining = stop - time.monotonic()
                if rows or remaining <= 0:
                    events = []
                    for seq, raw, installation, session in rows:
                        event = json.loads(raw)
                        if (not self.permits_installation(owner, installation)
                                or session is not None and not self.permits(owner, installation=installation, session=session)
                                or event["type"] == "wizard_changed" and event["data"].pop("console_owner", None) not in (None, owner)
                                or event["type"] == "operation" and not self.permits(owner, command=event["data"]["id"])):
                            event = {"type": "private"}
                        events.append(event | {"seq": seq})
                    return {"events": events, "cursor": rows[-1][0] if rows else after, "head": last or 0}
                self.changed.wait(remaining)


class Project:
    def __init__(self, host, name, spec, *, managed=False, preparing=False):
        self.host, self.name, self.spec = host, name, spec
        self.managed = managed
        self.directory = entry(host.root, spec["directory"])
        self.product = entry(self.directory, "product") if "bridge" not in spec else (
            entry(host.root, spec["product_directory"]) if "product_directory" in spec else None)
        self.stopping = Event()
        self.tasks_lock = RLock()
        self.controller = ThreadPoolExecutor(max_workers=1, thread_name_prefix="controller")
        adapter = bridge(host.root, name, spec)
        wizard_template = name in host.config.get("wizard", ())
        installation, inventories, self.inventory = setup_sessions(
            spec, adapter, self.directory, allow_unavailable=managed or wizard_template)
        for role, policy in installation.roles.items():
            route = installation.routes[policy.default or installation.default]
            available = route.connection not in inventories or route.model in self.inventory[route.connection]
            if preparing and not available:
                raise Failure(f"wizard_{role}_route_unavailable")
        store = Store(self.directory / "engine.sqlite")
        with store.locked():
            pin = store.pin()
        release = spec["release"] if pin is None else next(
            (label for label, value in host.config["releases"].items()
             if value["sha256"] == pin["release"]["archive_hash"]), None)
        if release is None:
            raise Failure("unapproved_pinned_release")
        worker = Worker(host.root, name, release, host.config_digest, spec if managed else None)
        self.engine = EngineBridge(worker)
        try:
            self.release = worker.call("select")
            if preparing and self.release["release"]["archive_hash"] != host.config["releases"][spec["release"]]["sha256"]:
                raise Failure("activation_directory_changed")
            if pin is not None and self.release != pin:
                raise Failure("release_pin_changed")
            self.tasks = worker.call("catalog")
            if preparing and any(task["attempts"] for task in self.tasks):
                raise Failure("activation_directory_changed")
            self.service = Service(self.directory / "sessions.sqlite", {name: installation}, engines={name: self.engine},
                                   inventories={(name, key): value for key, value in inventories.items()})
            if preparing and self.service.session_states(name):
                self.service.__exit__()
                raise Failure("activation_directory_changed")
        except BaseException:
            worker.close()
            self.controller.shutdown()
            raise
        self.options = RouteOptions(self)
        self.sessions = []
        self.sessions_observed_at = self.tasks_observed_at = now()
        self.observer = Thread(target=self.observe, name="factory-feed", daemon=True)
        self.observer.start()

    def observe(self):
        last_catalog = 0.0
        while not self.stopping.wait(0.08):
            try:
                self.refresh_events()
                if time.monotonic() - last_catalog >= 0.5:
                    self.refresh_tasks()
                    last_catalog = time.monotonic()
            except (OSError, Failure, sqlite3.Error):
                self.stopping.wait(0.5)

    def refresh_events(self):
        sessions = self.service.session_states(self.name)
        collected = []
        for session in sessions:
            identity = session["session"]
            after = self.host.journal.cursor(self.name, identity)
            collected.extend(self.service.events(identity, after, PAGE))
        if collected:
            with self.host.journal.transaction():
                for event in sorted(collected, key=lambda item: item["seq"]):
                    self.host.journal.event(self.name, "session", event, session=event["session"],
                                            source_seq=event["seq"])
        self.sessions = sessions
        self.sessions_observed_at = now()

    def refresh_tasks(self):
        with self.tasks_lock:
            self.tasks = self.engine.worker.call("catalog")
            self.tasks_observed_at = now()

    def snapshot(self):
        control = self.host.journal.project(self.name)
        directory = self.directory.relative_to(self.host.root).as_posix()
        locations = {"checkout": SOURCE.name, "instance": ".", "installation": directory,
                     "product": self.product.relative_to(self.host.root).as_posix() if self.product else None,
                     "state": {"engine": directory + "/engine.sqlite", "sessions": directory + "/sessions.sqlite",
                               "operations": "host.sqlite"}}
        available = {role: self.options.option_status(self.options.route_choices(control, role),
                     self.options.choice(control, role, "", "")[0])["available"]
                     for role in self.options.catalog["roles"]}
        return {"id": self.name, "locations": locations,
                "control": control, "release": self.release,
                "catalog": self.service.catalog(self.name), "inventory": self.inventory,
                "role_route_available": available,
                "sessions": self.sessions, "sessions_observed_at": self.sessions_observed_at,
                "tasks_observed_at": self.tasks_observed_at, "tasks": [row | {"below_threshold":
                          row["remaining"] <= control["quota_threshold"]} for row in self.tasks],
                "review": bool(self.spec.get("review")), "engine_available": self.engine.worker.process.poll() is None}

    def task(self, task_id, version):
        for task in self.tasks:
            if task["task"] == task_id:
                if task["version"] != version:
                    raise Failure("stale_task")
                return task
        raise Failure("unknown_task")

    def address(self, data):
        shape(data, "session generation plan_version turn")
        if type(data["generation"]) is not int or data["generation"] < 1:
            raise Failure("invalid_address")
        key(data["session"])
        key(data["plan_version"])
        if data["turn"] is not None:
            key(data["turn"])
        addr = Address(**data)
        state = self.service.state(addr.session)
        if state["installation"] != self.name or any(state[k] != v for k, v in data.items()):
            raise Failure("stale_address")
        return addr, state

    def role(self, name):
        policy = self.spec["policy"].get(key(name))
        if policy is None:
            raise Failure("role_denied")
        return policy

    def plan(self, role, task, route=None):
        policy = self.role(role)
        control = self.host.journal.project(self.name)
        if route is None:
            route, _ = self.options.choice(control, role, task["task"], task["version"])
        self.options.check(control, role, route)
        if policy.get("factory"):
            if task["admission"] != "allow":
                raise Failure("admission_deny" if task["admission"] == "deny" else "admission_unknown")
            if policy["spend_unit"] != task["unit"]:
                raise Failure("spend_unit_mismatch")
        return replace(option_plan(policy, task["task"], task["version"]), route=route)

    def continue_draft(self, owner, control, data):
        alternative = isinstance(data, dict) and "destination_route" in data
        shape(data, "source address revision destination_route" if alternative else "source address revision")
        source, before = self.address(data["source"])
        destination, after = self.address(data["address"])
        if (owner is None or before["status"] != "detached" or before["revoked"] or after["status"] != "idle"
                or after["revoked"] or after["generation"] != 1 or source.session == destination.session
                or any(before[name] != after[name] for name in ("role", "task", "plan_version"))):
            raise Failure("draft_destination_changed")
        self.refresh_tasks()
        self.task(after["task"], destination.plan_version)
        self.require_task_role(after["task"], after["role"])
        if len(self.service.events(destination.session, limit=2)) != 1:
            raise Failure("draft_destination_occupied")
        journal = self.host.journal
        with journal.transaction():
            for item in (source, destination):
                row = journal.db.execute("SELECT owner FROM console_sessions WHERE installation=? AND session=?",
                                         (self.name, item.session)).fetchone()
                if row != (owner,):
                    raise Failure("conversation_denied")
            origin = (owner, self.name, source.session, source.generation, source.plan_version)
            target = (owner, self.name, destination.session, destination.generation, destination.plan_version)
            draft = journal.saved_draft(origin)
            existing = journal.saved_draft(target)
            if (not draft or type(data["revision"]) is not int or draft["revision"] != data["revision"]
                    or not draft["text"].strip() or not draft["choice"]):
                raise Failure("draft_changed")
            if existing:
                raise Failure("draft_destination_occupied")
            choice = draft["choice"]
            route = after["route"]
            self.options.check(control, after["role"], route)
            fields = ("connection", "model", "reasoning", "provider")
            model = self.options.catalog["routes"][route]
            destination_choice = {name: model[name] for name in fields} | {"route": route, "once": False}
            if alternative:
                if self.explicit_route({"route": data["destination_route"]}) != route:
                    raise Failure("draft_destination_changed")
                original = self.options.catalog["routes"].get(choice["route"])
                if original and all(choice[name] == original[name] for name in fields):
                    available = self.options.route_choices(control, after["role"]).get(choice["route"], {})
                    if available.get("available"):
                        raise Failure("draft_model_changed")
            elif choice != destination_choice | {"once": choice["once"]}:
                raise Failure("draft_model_changed")
            journal.db.execute("""INSERT INTO console_drafts
                (owner,installation,session,generation,plan_version,revision,text,choice) VALUES(?,?,?,?,?,?,?,?)""",
                               (*target, 1, draft["text"], dump(destination_choice)))
        return asdict(destination)

    def explicit_route(self, data):
        route = data.get("route")
        if route is not None and "settings" not in self.host.config["permissions"]:
            raise Failure("route_selection_denied")
        return key(route) if route is not None else None

    def route_catalog(self):
        control = self.host.journal.project(self.name)
        return {"id": self.name, "version": control["version"], "catalog": self.options.catalog,
                "inventory": self.inventory} | self.options.response(control, self.tasks)

    def dispatch(self, command, owner=None, draft_choice=None):
        control = self.host.journal.project(self.name)
        if command["version"] != control["version"]:
            raise Failure("stale_project")
        if command["expires_at"] <= now():
            raise Failure("expired_operation")
        action, data, cid = command["action"], command["args"], command["id"]
        if action == CREATE:
            return self.host.ready.install(self, data, owner)
        if action in ACTIONS:
            return self.host.wizard.dispatch(self, command, owner)
        if action == "input":
            shape(data, "version amount")
            if "rule" not in self.spec or self.spec["rule"]["phase"] != "active":
                raise Failure("input_unavailable")
            if control["paused"]:
                raise Failure("factory_paused")
            if any(state["turn"] for state in self.service.session_states(self.name)):
                raise Failure("task_active")
            self.task(AUTHOR, data["version"])
            updated = self.engine.worker.call("input", AUTHOR, data["version"], data["amount"])
            self.refresh_tasks()
            self.change(control, action, task=AUTHOR, task_version=updated["version"])
            return updated
        if action in ("pause", "resume"):
            shape(data, "")
            return self.change(control, action, paused=action == "pause")
        if action == "settings":
            if set(data) != {"quota_threshold"}:
                return self.options.settings(control, data)
            limit = data["quota_threshold"]
            if type(limit) is not int or not 0 <= limit <= 1_000_000:
                raise Failure("invalid_threshold")
            return self.change(control, action, quota_threshold=limit)
        if action == "release":
            shape(data, "release sha256")
            return self.select_release(control, data)
        if action == "edit":
            if "goal" in data:
                raise Failure("invalid_criterion")
            shape(data, "task version criterion")
            self.task(data["task"], data["version"])
            with self.tasks_lock:
                updated = self.engine.worker.call("edit", data["task"], data["version"], data["criterion"])
                self.tasks = [updated if row["task"] == updated["task"] else row for row in self.tasks]
            self.change(control, action, task=updated["task"], task_version=updated["version"])
            return updated
        if action == "open":
            shape(data, "role task version route" if "route" in data else "role task version")
            if control["paused"]:
                raise Failure("factory_paused")
            self.refresh_tasks()
            task = self.task(data["task"], data["version"])
            self.require_task_role(task["task"], data["role"])
            return asdict(self.service.open(self.name, data["role"],
                                            self.plan(data["role"], task, self.explicit_route(data))))
        if action == "continue_draft":
            return self.continue_draft(owner, control, data)
        if action == "recover":
            # The original turn stays addressable through its durable 5A binding after restart.
            shape(data, "address response spent confirmed")
            if data["confirmed"] is not True:
                raise Failure("confirmed_receipt_required")
            envelope = data["address"]
            shape(envelope, "session generation plan_version turn")
            if type(envelope["generation"]) is not int:
                raise Failure("invalid_address")
            return self.service.recover_factory(Address(**envelope), data["response"], data["spent"])
        addr, state = self.address(data.get("address"))
        if action == "close":
            shape(data, "address")
            self.service.close(addr)
            return {"closed": True}
        if action == "interrupt":
            shape(data, "address")
            return self.service.interrupt(addr, cid)
        if action == "revoke":
            shape(data, "address")
            self.service.revoke(addr)
            return {"revoked": True}
        if action == "route":
            shape(data, "address task version")
            self.require_task_role(data["task"], state["role"])
            self.refresh_tasks()
            task = self.task(data["task"], data["version"])
            if state["status"] == "detached" or not state.get("route"):
                raise Failure("stale_address")
            return asdict(self.service.switch(addr, self.plan(state["role"], task, state["route"])))
        if action in ("review", "inspect"):
            shape(data, "address packet decision" if action == "review" else "address packet")
            if not self.spec.get("review"):
                raise Failure("review_denied")
            self.task(state["task"], addr.plan_version)
            if addr.turn is not None or state.get("revoked") or state["status"] not in ("idle", "detached"):
                raise Failure("review_unavailable")
            if action == "inspect" or state["status"] == "detached" or "rule" in self.spec:
                self.require_packet(addr, data["packet"])
            if action == "inspect":
                packet = self.engine.review(state["task"])
                if packet["packet_hash"] != data["packet"]:
                    raise Failure("stale_review")
                public = {k: packet[k] for k in ("packet_hash", "artifact_hash", "verdict", "decision") if k in packet}
                if "bridge" not in self.spec:
                    public.update(proposal=packet.get("proposal"), evidence=packet.get("report"))
                return public
            if state["status"] == "detached":
                self.engine.review(state["task"], decision=data["decision"], packet_hash=data["packet"])
            else:
                self.service.review(addr, data["packet"], data["decision"])
            return {"decision": data["decision"], "packet": data["packet"]}
        if action != "submit":
            raise Failure("unknown_operation")
        shape(data, "address text mode" + (" route" if "route" in data else "") +
              (" draft_revision" if draft_choice is not None else ""))
        if control["paused"]:
            raise Failure("factory_paused")
        role = self.role(state["role"])
        if not role.get("submit"):
            raise Failure("role_denied")
        self.task(state["task"], addr.plan_version)
        if data["mode"] not in ("queue", "steer"):
            raise Failure("invalid_delivery_mode")
        if addr.turn and data["mode"] != "steer":
            raise Failure("turn_active")
        requested = self.explicit_route(data)
        if data["mode"] == "steer" and requested is not None:
            raise Failure("invalid_delivery_mode")
        bound = state.get("route")
        if bound is None or state["status"] == "detached":
            raise Failure("stale_address")
        effective = (state["active_route"] or bound) if data["mode"] == "steer" else requested or bound
        self.options.check(control, state["role"], effective)
        routes = self.options.catalog["routes"]
        if draft_choice is not None:
            identity = {name: routes[effective][name] for name in ("connection", "model", "reasoning", "provider")}
            if draft_choice != (identity | {"route": effective, "once": requested is not None}):
                raise Failure("draft_model_changed")
        if requested is not None and routes[effective]["connection"] != routes[bound]["connection"]:
            raise Failure("new_session_required")
        live = [item for item in self.service.session_states(self.name) if item["turn"] is not None]
        if addr.turn is None and len(live) >= 4:
            raise Failure("turn_capacity")
        text = size(data["text"])
        if role.get("factory"):
            if any(item["task"] == state["task"] for item in live):
                raise Failure("task_active")
            if len(text) > 1200 or text and ("bridge" in self.spec or "rule" in self.spec):
                raise Failure("invalid_hint")
            if addr.turn is not None or data["mode"] != "queue":
                raise Failure("invalid_delivery_mode")
            self.engine.arm(state["task"], addr.plan_version, command["expires_at"], text)
            text = ""
        try:
            result = self.service.submit(addr, cid, text, route=requested, within_turn=data["mode"])
            if draft_choice is not None:
                result["draft"] = {"address": data["address"], "revision": data["draft_revision"]}
            return result | {"route": effective}
        except BaseException:
            if role.get("factory"):
                self.engine.disarm(state["task"])
            raise

    def require_task_role(self, task, role):
        if "rule" in self.spec and {AUTHOR: "author", REVIEWER: "reviewer"}.get(task) != role:
            raise Failure("role_denied")

    def require_packet(self, address, packet_hash):
        after = 0
        while batch := self.service.events(address.session, after, PAGE):
            for row in batch:
                if (row["type"] == "factory_verification" and row["generation"] == address.generation
                        and row["plan_version"] == address.plan_version and row["data"]["verdict"] == "ready_for_review"
                        and row["data"].get("packet_hash") == packet_hash):
                    return
            after = batch[-1]["seq"]
        raise Failure("stale_review")

    def change(self, control, action, **changes):
        return self.host.journal.save_project(self.name, control | changes | {"version": control["version"] + 1},
                                              action)

    def select_release(self, control, data):
        if not control["paused"] or any(state["turn"] for state in self.service.session_states(self.name)):
            raise Failure("release_requires_idle_pause")
        spec = self.host.config["releases"].get(key(data["release"]))
        if spec is None or data["sha256"] != spec["sha256"]:
            raise Failure("release_not_approved")
        worker = Worker(self.host.root, self.name, data["release"], self.host.config_digest,
                        self.spec if self.managed else None)
        try:
            pin = worker.call("select")
        except BaseException:
            worker.close()
            raise
        previous = self.engine.worker
        changed = pin != self.release
        self.engine.worker = worker
        self.release = pin
        previous.close()
        if changed:
            for state in self.service.session_states(self.name):
                if state["status"] in ("idle", "revoked"):
                    fields = ("session", "generation", "plan_version", "turn")
                    self.service.close(Address(*(state[field] for field in fields)))
        return self.change(control, "release", release=pin, selection_changed=changed)

    def stop(self):
        self.controller.shutdown()
        self.stopping.set()
        self.observer.join()
        self.service.__exit__()
        self.engine.worker.close()


def shape(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise Failure("invalid_fields")


class Host:
    def __init__(self, root):
        import fcntl

        self.root = root.resolve(strict=True)
        if self.root.stat().st_mode & 0o077:
            raise ValueError("instance directory must be private to the owner")
        self.config, self.config_digest = load(self.root)
        if ((self.root / "local.json").is_file()
                and {"open", "submit"} <= set(self.config["permissions"])
                and "continue_draft" not in self.config["permissions"]):
            self.config["permissions"].append("continue_draft")
        if set(self.config["permissions"]) - OPERATIONS:
            raise ValueError("unknown host permission")
        self.lease = (self.root / "host.lock").open("ab")
        try:
            fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lease.close()
            raise Failure("instance_in_use") from None
        self.journal = Journal(self.root / "host.sqlite")
        self.installations = {}
        self.wizard = None
        try:
            for name, spec in self.config["installations"].items():
                self.installations[name] = Project(self, name, spec)
            self.wizard = Wizard(self)
            self.wizard.load_projects()
            self.ready = ReadyFactories(self)
        except BaseException:
            self.close()
            raise

    def state(self, owner=None):
        with self.journal.changed:
            projects = tuple(self.installations.values())
        installations = [project.snapshot() for project in projects if self.journal.permits_installation(owner, project.name)]
        for item in installations:
            if "sessions" not in item:
                continue
            item["sessions"] = [row for row in item["sessions"]
                                if self.journal.permits(owner, installation=item["id"], session=row["session"])]
        return {"api": 1, "mode": "local", "permissions": self.config["permissions"],
                "recent_sessions": self.journal.recent_sessions(owner), "theme": self.journal.theme(owner),
                "approved_releases": {name: value["sha256"] for name, value in self.config["releases"].items()},
                "installations": installations}

    def route_catalog(self, owner=None):
        with self.journal.changed:
            projects = tuple(self.installations.values())
        return {"installations": [project.route_catalog() for project in projects
                                  if isinstance(project, Project) and self.journal.permits_installation(owner, project.name)]}

    def conversation(self, owner, request, save):
        shape(request, "installation session generation plan_version" +
              (" revision text" if save else "") +
              (" choice" if save and isinstance(request, dict) and "choice" in request else ""))
        installation, session = key(request["installation"]), key(request["session"])
        project = self.installations.get(installation)
        if (owner is None or not isinstance(project, Project) or not self.journal.permits_installation(owner, installation)
                or not self.journal.permits(owner, installation=installation, session=session)):
            raise APIError(403, "conversation_denied")
        try:
            state = project.service.state(session)
        except Failure as error:
            if str(error) != "unknown_session":
                raise
            raise APIError(403, "conversation_denied") from None
        generation, version = request["generation"], key(request["plan_version"])
        if type(generation) is not int or generation != state["generation"] or version != state["plan_version"]:
            raise APIError(409, "stale_address")
        draft = None
        if save:
            revision, value = request["revision"], size(request["text"])
            if type(revision) is not int or not 0 < revision < 2**53 or len(value) > 1200:
                raise Failure("invalid_draft")
            choice = request.get("choice")
            if choice is not None:
                shape(choice, "route connection model reasoning provider once")
                key(choice["route"])
                key(choice["connection"])
                key(choice["provider"])
                if choice["reasoning"] is not None:
                    key(choice["reasoning"])
                if (type(choice["once"]) is not bool or not isinstance(choice["model"], str)
                        or not MODEL.fullmatch(choice["model"])):
                    raise Failure("invalid_draft")
            draft = revision, value, dump(choice) if choice is not None else None
        return self.journal.conversation((owner, installation, session, generation, version), draft)

    def hint_draft(self, owner, installation, task, attempt, stage, method, body=None):
        project = self.installations.get(installation)
        if (not self.journal.owns_installation(owner, installation) or not isinstance(project, OSSProject)
                or "oss_hint" not in self.config["permissions"]):
            raise APIError(403, "conversation_denied")
        if not TARGET_ID.fullmatch(task) or not TARGET_ID.fullmatch(attempt):
            raise Failure("invalid_address")
        key(stage)
        if method != "GET":
            shape(body, "revision text" if method == "PUT" else "revision")
            if type(body["revision"]) is not int or not 0 <= body["revision"] < 2**53 - 1:
                raise Failure("invalid_draft")
            if method == "PUT":
                value = size(body["text"])
                if (len(value) > 500 or any(ord(char) < 32 and char not in "\n\r\t" for char in value)):
                    raise Failure("invalid_draft")
        try:
            sendable = project.hint_target(task, attempt, stage, now() + 5000)
        except (Failure, OSError):
            if method == "PUT":
                raise APIError(503, "hint_target_unavailable") from None
            sendable = False
        binding = owner, installation, task, attempt
        with self.journal.transaction():
            revision, phases = self.journal.hint_draft(binding)
            if method != "GET":
                if body["revision"] != revision:
                    raise APIError(409, "draft_changed")
                if method == "PUT":
                    if not sendable:
                        raise APIError(409, "stale_address")
                    phases[stage] = value
                else:
                    if stage not in phases:
                        return {"text": None, "revision": revision, "sendable": sendable}
                    del phases[stage]
                revision += 1
                self.journal.save_hint_draft(binding, revision, phases)
            return {"text": phases.get(stage), "revision": revision, "sendable": sendable}

    def submit(self, request, owner=None):
        shape(request, "id installation version expires_at action args")
        cid, name, action = key(request["id"]), key(request["installation"]), key(request["action"])
        project = self.installations.get(name)
        if project is None or not self.journal.permits_installation(owner, name) or action not in self.config["permissions"]:
            raise APIError(403, "operation_denied")
        if (type(request["version"]) is not int or type(request["expires_at"]) is not int
                or not isinstance(request["args"], dict)):
            raise APIError(400, "invalid_fields")
        target = request["args"].get("address")
        target_id = target.get("session") if isinstance(target, dict) else None
        wizard_control = owner is not None and action in ("wizard_interrupt", "wizard_revoke")
        if (not wizard_control and isinstance(target_id, str)
                and not self.journal.permits(owner, installation=name, session=target_id)):
            raise APIError(403, "conversation_denied")
        digest = hashlib.sha256(dump(request).encode()).hexdigest()
        with self.journal.transaction():
            if not self.journal.permits(owner, command=cid):
                raise APIError(403, "conversation_denied")
            previous = self.journal.command(cid)
            if previous:
                if previous[1]["status"] == "not_admitted":
                    raise APIError(409, "command_closed")
                if previous[0] != digest:
                    raise APIError(409, "command_conflict")
                return 200, previous[1]
            accepted_at = now()
            if not 0 < request["expires_at"] - accepted_at <= 120_000:
                raise APIError(409, "invalid_deadline")
            if self.journal.project(name)["version"] != request["version"]:
                raise APIError(409, "stale_project")
            if wizard_control:
                args = request["args"]
                shape(args, "draft revision address")
                try:
                    row = self.wizard.draft_for(project, args, owner)
                    self.wizard.trial_control(row, target, owner)
                except Failure as error:
                    code = str(error)
                    if code in ("unknown_draft", "conversation_denied"):
                        raise APIError(403, "conversation_denied") from None
                    if code in ("stale_draft", "stale_address", "trial_unavailable", "unknown_session"):
                        raise APIError(409, "stale_address" if code == "unknown_session" else code) from None
                    raise
            pending = self.journal.db.execute(
                "SELECT count(*) FROM commands WHERE json_extract(body,'$.installation')=? "
                "AND json_extract(body,'$.status')='accepted'", (name,)).fetchone()[0]
            if pending >= 32:
                raise APIError(429, "command_queue_full")
            body = {"id": cid, "installation": name, "action": action, "status": "accepted",
                    "expires_at": request["expires_at"]}
            args = request["args"]
            if action == "oss_hint":
                if isinstance(project, OSSProject):
                    args, draft = self.prepare_hint(owner, name, args)
                    if draft:
                        body["draft"] = draft
                elif "draft" in args:
                    raise APIError(403, "conversation_denied")
            self.journal.db.execute("INSERT INTO commands VALUES(?,?,?)", (cid, digest, dump(body)))
            draft_choice = None
            if owner is not None:
                self.journal.db.execute("INSERT INTO console_commands VALUES(?,?)", (cid, owner))
                if action == "submit":
                    try:
                        draft_choice = self.journal.remember_message(owner, request)
                    except Failure as error:
                        if str(error) not in ("draft_changed", "draft_in_use"):
                            raise
                        body.update(status="failed", error=str(error))
                        self.journal.finish(cid, body)
                        return 202, body
            self.journal.event(name, "operation", body)
        project.controller.submit(self.execute, project, request | {"accepted_at": accepted_at, "args": args},
                                  body, owner, draft_choice)
        return 202, body

    def prepare_hint(self, owner, installation, args):
        """Resolve a saved note and fence its revision inside the admission transaction."""
        task, attempt = args.get("id"), args.get("attempt_id")
        valid_target = all(isinstance(value, str) and TARGET_ID.fullmatch(value) for value in (task, attempt))
        saved = "draft" in args
        if not saved and (owner is None or not valid_target):
            return args, None
        if saved and not self.journal.owns_installation(owner, installation):
            raise APIError(403, "conversation_denied")
        binding = owner, installation, task, attempt
        draft = None
        if saved:
            shape(args, "id attempt_id draft")
            shape(args["draft"], "phase revision")
            phase, revision = key(args["draft"]["phase"]), args["draft"]["revision"]
            if not valid_target or type(revision) is not int or not 0 <= revision < 2**53 - 1:
                raise Failure("invalid_draft")
        current, phases = self.journal.hint_draft(binding)
        if saved:
            if revision != current or not phases.get(phase, "").strip():
                raise APIError(409, "draft_changed")
            args = {"id": task, "attempt_id": attempt, "text": phases[phase]}
            draft = {"id": task, "attempt_id": attempt, "phase": phase, "revision": revision}
        self.journal.save_hint_draft(binding, current + 1, phases)
        return args, draft

    def close_command(self, cid, marker, owner=None):
        """Fence an expired, unclaimed command ID against a late POST."""
        shape(marker, "installation expires_at")
        name, deadline = key(marker["installation"]), marker["expires_at"]
        if name not in self.installations or not self.journal.permits_installation(owner, name):
            raise APIError(403, "operation_denied")
        if type(deadline) is not int or not 0 < deadline < 10**15:
            raise APIError(400, "invalid_deadline")
        with self.journal.transaction():
            previous = self.journal.command(cid)
            if previous:
                body = previous[1]
                if body["installation"] != name or body.get("expires_at") != deadline:
                    raise APIError(409, "operation_binding_mismatch")
                return body
            if deadline > now():
                raise APIError(409, "operation_window_open")
            body = {"id": cid, "installation": name, "status": "not_admitted", "expires_at": deadline}
            self.journal.db.execute("INSERT INTO commands VALUES(?,?,?)", (cid, "", dump(body)))
            if owner is not None:
                self.journal.db.execute("INSERT INTO console_commands VALUES(?,?)", (cid, owner))
            self.journal.event(name, "operation", body)
            return body

    def execute(self, project, request, body, owner, draft_choice):
        try:
            if draft := body.get("draft"):
                with project.channel_lock:
                    if not project.hint_target(draft["id"], draft["attempt_id"], draft["phase"],
                                               request["expires_at"]):
                        raise Failure("stale_address")
                    result = project.dispatch(request)
            else:
                result = (project.dispatch(request, owner, draft_choice) if isinstance(project, Project)
                          else project.dispatch(request))
            body = body | {"status": "succeeded", "result": result}
        except Exception as error:
            code = error_code(error, "operation_failed")
            status = "outcome_unknown" if code in ("worker_channel_lost", "worker_timeout") else "failed"
            body = body | {"status": status, "error": code}
        with self.journal.transaction():
            if owner is not None and body["status"] == "succeeded":
                if body["action"] == "open":
                    self.journal.db.execute("INSERT INTO console_sessions VALUES(?,?,?)",
                                            (body["installation"], body["result"]["session"], owner))
                if body["action"] == "submit":
                    self.journal.dispatched_message(body["id"])
            self.journal.finish(body["id"], body)

    def close(self):
        for name in self.config["installations"]:
            if name in self.installations:
                self.installations[name].controller.shutdown()
        if self.wizard:
            self.wizard.close()
        for project in self.installations.values():
            project.stop()
        self.journal.db.close()
        self.lease.close()
