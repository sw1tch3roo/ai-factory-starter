"""Addressed commands, durable public events, and Factory release integration."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
import fcntl
import hashlib
import json
from queue import Queue
import re
import sqlite3
from threading import RLock
from uuid import uuid4

from .agents import Agent
from .protocols import Chat, Failure, MODEL, OllamaInventory, Stream, count, json_read, object_, public_text, usage


NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}")
INPUT_LIMIT = 48 * 1024
QUEUE_LIMIT = 16


def key(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise Failure("invalid_identifier")
    return value


def encode(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"), sort_keys=True)


def size(text):
    try:
        if not isinstance(text, str) or len(text.encode("utf-8")) > INPUT_LIMIT:
            raise Failure("invalid_input")
    except UnicodeError as error:
        raise Failure("invalid_input") from error
    return text


@dataclass(frozen=True)
class Route:
    connection: str
    model: str
    reasoning: str | None = None


@dataclass(frozen=True)
class Role:
    routes: tuple[str, ...]
    default: str | None = None
    requires: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Installation:
    connections: dict[str, Agent | Chat]
    routes: dict[str, Route]
    default: str
    roles: dict[str, Role]


@dataclass(frozen=True)
class Plan:
    task: str
    version: str
    context: str = ""
    route: str | None = None
    output_tokens: int = 1024
    reserve: int | None = None
    spend_unit: str | None = None


@dataclass(frozen=True)
class Address:
    session: str
    generation: int
    plan_version: str
    turn: str | None


@dataclass
class Turn:
    id: str
    command: str
    text: str
    route_name: str
    route: Route
    connection: Chat | Agent
    controls: Queue = field(default_factory=Queue)
    control_status: dict = field(default_factory=dict)
    delivery: str = "none"
    request_id: str | None = None


@dataclass
class Session:
    installation: str
    role: str
    plan: Plan
    address: Address
    active: Turn | None = None
    queued: deque = field(default_factory=deque)
    revoked: bool = False


class Service:
    def __init__(self, journal, installations, *, engines=None, inventories=None, workers=4):
        self.installations = {
            key(name): Installation(dict(config.connections), dict(config.routes), config.default,
                                    {key(role): Role(tuple(policy.routes), policy.default, frozenset(policy.requires))
                                     for role, policy in config.roles.items()})
            for name, config in installations.items()
        }
        self.engines = dict(engines or {})
        for conf in self.installations.values():
            for name, connection in conf.connections.items():
                key(name)
                if not isinstance(connection, (Chat, Agent)):
                    raise ValueError("expected approved connections")
            for name, route in conf.routes.items():
                key(name)
                key(route.connection)
                if (route.connection not in conf.connections or not isinstance(route.model, str)
                        or not MODEL.fullmatch(route.model)):
                    raise ValueError("invalid route")
                if route.reasoning is not None:
                    key(route.reasoning)
                    if "reasoning" not in conf.connections[route.connection].capabilities:
                        raise ValueError("reasoning selection unavailable on this connection")
            if conf.default not in conf.routes:
                raise ValueError("invalid installation route")
            for role in conf.roles.values():
                default = role.default if role.default is not None else conf.default
                if not role.routes or not set(role.routes) <= conf.routes.keys() or default not in role.routes:
                    raise ValueError("invalid role routes")
        if not self.engines.keys() <= self.installations.keys():
            raise ValueError("unknown engine installation")
        if len({id(engine) for engine in self.engines.values()}) != len(self.engines):
            raise ValueError("each installation needs its own engine binding")
        self.inventories = dict(inventories or {})
        seen = set()
        for (installation, name), inventory in self.inventories.items():
            config = self.installations.get(installation)
            if (config is None or not isinstance(inventory, OllamaInventory) or id(inventory) in seen
                    or config.connections.get(name) is not inventory.connection
                    or inventory.connection.kind != "ollama"):
                raise ValueError("inventory must belong to one approved Ollama connection")
            seen.add(id(inventory))
        self.lock = RLock()
        self.sessions = {}
        self.lease = open(str(journal) + ".lock", "ab")
        try:
            fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lease.close()
            raise Failure("journal_in_use") from None
        try:
            self.db = sqlite3.connect(journal, check_same_thread=False)
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, session TEXT NOT NULL, event TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_session ON events(session, seq);
                CREATE TABLE IF NOT EXISTS commands (
                    session TEXT NOT NULL, id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL, turn TEXT, PRIMARY KEY (session, id)
                );
            """)
            with self.db:
                self._detach()
            self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="factory-turn")
        except BaseException:
            if hasattr(self, "db"):
                self.db.close()
            self.lease.close()
            raise
        self.stopping = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        with self.lock, self.db:
            self.stopping = True
            for session in self.sessions.values():
                self._discard_queue(session)
                self._discard_steers(session)
        self.pool.shutdown()
        self.db.close()
        self.lease.close()

    def catalog(self, installation):
        conf = self.installations[key(installation)]
        return {"default": conf.default, "roles": {
            name: {"routes": list(role.routes), "default": role.default or conf.default,
                   "requires": sorted(role.requires)} for name, role in conf.roles.items()
        }, "routes": {
            name: {"provider": conf.connections[route.connection].kind, "connection": route.connection,
                   "model": route.model, "reasoning": route.reasoning,
                   "capabilities": sorted(conf.connections[route.connection].capabilities)}
            for name, route in conf.routes.items()
        }}

    def _choose(self, installation, role, plan, override):
        conf = self.installations.get(key(installation))
        if conf is None or key(role) not in conf.roles:
            raise Failure("binding_denied")
        policy = conf.roles[role]
        name = override or plan.route or policy.default or conf.default
        if key(name) not in policy.routes:
            raise Failure("route_denied")
        route = conf.routes[name]
        connection = conf.connections[route.connection]
        supported = connection.capabilities
        if plan.spend_unit != "handoffs" or plan.reserve is None:
            supported = supported - {"handoff_budget"}
        if plan.spend_unit != "tokens" or plan.reserve is None:
            supported = supported - {"token_budget"}
        if plan.reserve is not None and "structured_output" not in supported:
            raise Failure("capability_unavailable")
        if not policy.requires <= supported:
            raise Failure("capability_unavailable")
        return name, route, connection

    def validate_route(self, installation, role, plan, route):
        """Check an approved option without opening a session or dispatching."""
        _, selected, connection = self._choose(installation, role, plan, route)
        inventory = self.inventories.get((installation, selected.connection))
        if inventory is not None:
            connection.check_local_model(selected.model, None, inventory)

    def _plan(self, installation, role, plan):
        key(plan.task)
        key(plan.version)
        if plan.route is not None:
            key(plan.route)
        size(plan.context)
        if type(plan.output_tokens) is not int or not 1 <= plan.output_tokens <= 32768:
            raise Failure("invalid_plan")
        if plan.reserve is not None:
            if (installation not in self.engines or type(plan.reserve) is not int or not 1 <= plan.reserve <= 10**12
                    or plan.spend_unit not in ("handoffs", "tokens") or plan.context):
                raise Failure("invalid_factory_plan")
        elif plan.spend_unit is not None:
            raise Failure("invalid_plan")
        self._choose(installation, role, plan, None)

    def open(self, installation, role, plan):
        with self.lock, self.db:
            if self.stopping:
                raise Failure("service_stopping")
            self._plan(installation, role, plan)
            address = Address(uuid4().hex, 1, plan.version, None)
            session = Session(installation, role, plan, address)
            self.sessions[address.session] = session
            self._save(session)
            self._emit(session, "session_opened", {"route": plan.route})
            return address

    def switch(self, address, plan):
        with self.lock, self.db:
            session = self._binding(address)
            if session.active:
                raise Failure("turn_active")
            self._plan(session.installation, session.role, plan)
            session.plan = plan
            session.address = Address(address.session, address.generation + 1, plan.version, None)
            self._save(session)
            self._emit(session, "task_changed", {"route": plan.route})
            return session.address

    def revoke(self, address):
        with self.lock, self.db:
            session = self._binding(address)
            session.revoked = True
            self._emit(session, "session_revoked")
            self._discard_queue(session)
            self._discard_steers(session)
            self._save(session)
            turn = session.active
            if (turn and "interrupt" in turn.connection.capabilities and
                    not any(kind == "interrupt" and status in ("queued", "delivered", "accepted")
                            for kind, status in turn.control_status.values())):
                turn.controls.put({"kind": "interrupt", "id": uuid4().hex, "revocation": True})

    def close(self, address):
        with self.lock, self.db:
            session = self.sessions.get(address.session)
            if session is None or address != session.address:
                raise Failure("stale_address")
            if session.active:
                raise Failure("turn_active")
            self._discard_queue(session)
            self._save(session, "closed")
            self._emit(session, "session_closed")
            del self.sessions[address.session]

    def session_states(self, installation):
        if key(installation) not in self.installations:
            raise Failure("binding_denied")
        with self.lock:
            return [json.loads(raw) for (raw,) in self.db.execute(
                "SELECT state FROM sessions WHERE json_extract(state, '$.installation') = ? ORDER BY id",
                (installation,))]

    def state(self, session):
        with self.lock:
            return self._state(session)

    def _state(self, session):
        row = self.db.execute("SELECT state FROM sessions WHERE id = ?", (key(session),)).fetchone()
        if row is None:
            raise Failure("unknown_session")
        return json.loads(row[0])

    def events(self, session, after=0, limit=100):
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise Failure("invalid_cursor")
        with self.lock:
            self._state(session)
            return [json.loads(body) | {"seq": seq} for seq, body in self.db.execute(
                "SELECT seq, event FROM events WHERE session = ? AND seq > ? ORDER BY seq LIMIT ?",
                (session, after, limit))]

    def command(self, session, command):
        with self.lock:
            row = self.db.execute("SELECT status, turn FROM commands WHERE session = ? AND id = ?",
                                  (key(session), key(command))).fetchone()
            if row is None:
                raise Failure("unknown_command")
            return {"id": command, "status": row[0], "turn": row[1]}

    def submit(self, address, command, text="", *, route=None, within_turn="queue"):
        return self._command(address, command, "submit", size(text), route, within_turn)

    def interrupt(self, address, command):
        return self._command(address, command, "interrupt", "", None, None)

    def _command(self, address, command, kind, text, requested, mode):
        key(address.session)
        key(command)
        if requested is not None:
            key(requested)
        if kind == "submit" and mode not in ("queue", "steer"):
            raise Failure("invalid_delivery_mode")
        fingerprint = hashlib.sha256(encode([asdict(address), kind, text, requested, mode]).encode()).hexdigest()
        with self.lock, self.db:
            previous = self.db.execute("SELECT fingerprint FROM commands WHERE session = ? AND id = ?",
                                       (address.session, command)).fetchone()
            if previous:
                if fingerprint != previous[0]:
                    raise Failure("command_conflict")
                return self.command(address.session, command)
            session = self._binding(address)
            active = session.active
            if kind == "interrupt" or mode == "steer":
                control = kind if kind == "interrupt" else mode
                if active is None or control not in active.connection.capabilities:
                    raise Failure("control_unavailable")
                if control == "steer" and (requested is not None or session.plan.reserve is not None or not text):
                    raise Failure("steer_denied")
                if len(active.control_status) >= QUEUE_LIMIT:
                    raise Failure("control_queue_full")
                if control == "interrupt" and any(item[0] == "interrupt" for item in active.control_status.values()):
                    raise Failure("interrupt_pending")
                self._insert(session, command, fingerprint, active.id)
                active.control_status[command] = (control, "queued")
                active.controls.put({"kind": control, "id": command, "text": text})
            else:
                name, route, connection = self._choose(session.installation, session.role, session.plan, requested)
                if session.plan.reserve is not None and (text or active):
                    raise Failure("factory_input_denied")
                if len(session.queued) >= QUEUE_LIMIT:
                    raise Failure("turn_queue_full")
                turn = Turn(uuid4().hex, command, text, name, route, connection)
                self._insert(session, command, fingerprint, turn.id)
                session.queued.append(turn)
                if active is None:
                    self._start_next(session)
            return self.command(address.session, command)

    def review(self, address, packet_hash, decision):
        if (decision not in ("approved", "rejected") or not isinstance(packet_hash, str)
                or not re.fullmatch(r"[a-f0-9]{64}", packet_hash)):
            raise Failure("invalid_review")
        with self.lock, self.db:
            session = self._binding(address)
            if session.active or session.plan.reserve is None:
                raise Failure("review_unavailable")
            # The service binding and the engine's current revision and evidence must all match.
            row = self.db.execute(
                "SELECT 1 FROM events WHERE session = ? AND json_extract(event, '$.type') = 'factory_verification' "
                "AND json_extract(event, '$.generation') = ? AND json_extract(event, '$.data.packet_hash') = ? "
                "AND json_extract(event, '$.data.verdict') = 'ready_for_review'",
                (address.session, address.generation, packet_hash)).fetchone()
            if row is None:
                raise Failure("stale_review")
            try:
                self.engines[session.installation].review(session.plan.task, decision=decision, packet_hash=packet_hash)
            except Exception as error:
                raise Failure(error_code(error, "review_failed")) from None
            self._emit(session, "factory_review", {"packet_hash": packet_hash, "decision": decision})

    def _binding(self, address):
        if type(address.generation) is not int:
            raise Failure("stale_address")
        session = self.sessions.get(address.session)
        if session is None or address != session.address:
            raise Failure("stale_address")
        if self.stopping or session.revoked:
            raise Failure("binding_revoked")
        return session

    def _insert(self, session, command, fingerprint, turn):
        self.db.execute("INSERT INTO commands VALUES (?, ?, ?, 'queued', ?)",
                        (session.address.session, command, fingerprint, turn))
        self._emit(session, "command", {"id": command, "status": "queued"}, turn=turn)

    def _mark(self, session, command, turn, status):
        self.db.execute("UPDATE commands SET status = ? WHERE session = ? AND id = ?",
                        (status, session.address.session, command))
        self._emit(session, "command", {"id": command, "status": status}, turn=turn)

    def _discard_queue(self, session):
        while session.queued:
            turn = session.queued.popleft()
            self._mark(session, turn.command, turn.id, "discarded")

    def _discard_steers(self, session):
        turn = session.active
        if turn is not None:
            for command, (kind, status) in turn.control_status.items():
                if kind == "steer" and status == "queued":
                    self._control_status(session, turn, command, "discarded")

    def _start_next(self, session):
        if not session.queued:
            return
        turn = session.queued.popleft()
        session.active = turn
        a = session.address
        session.address = Address(a.session, a.generation, a.plan_version, turn.id)
        self._save(session)
        self._emit(session, "turn_started", {"route": turn.route_name, "provider": turn.connection.kind,
                                              "connection": turn.route.connection, "model": turn.route.model,
                                              "reasoning": turn.route.reasoning,
                                              "configured": sorted(turn.connection.capabilities),
                                              "required": sorted(self.installations[session.installation]
                                                                 .roles[session.role].requires)})
        self.pool.submit(self._run, session, turn)

    def _save(self, session, status=None):
        state = asdict(session.address) | {
            "status": status or ("revoked" if session.revoked else "active" if session.active else "idle"),
            "installation": session.installation, "role": session.role, "task": session.plan.task,
            "revoked": session.revoked, "route": session.plan.route,
            "active_route": session.active.route_name if session.active and status is None else None}
        self.db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?)", (session.address.session, encode(state)))

    def _emit(self, session, kind, data=None, *, turn=None):
        metadata = asdict(session.address) | {
            "installation": session.installation, "role": session.role, "task": session.plan.task}
        if turn is not None:
            metadata["turn"] = turn
        self._event(metadata, kind, data or {})

    def _event(self, metadata, kind, data):
        self.db.execute("INSERT INTO events(session, event) VALUES (?, ?)",
                        (metadata["session"], encode(metadata | {"schema": 1, "type": kind, "data": data})))

    def _detach(self):
        rows = self.db.execute("SELECT id, state FROM sessions").fetchall()
        for session, raw in rows:
            state = json.loads(raw)
            if state["status"] in ("closed", "detached"):
                continue
            pending = self.db.execute("SELECT id, status, turn FROM commands WHERE session = ? AND "
                                      "(status = 'queued' OR (turn = ? AND status IN "
                                      "('dispatched', 'delivered', 'accepted')))", (session, state["turn"])).fetchall()
            metadata = {name: value for name, value in state.items() if name not in ("status", "revoked", "route", "active_route")}
            for command, status, turn in pending:
                status = "discarded" if status == "queued" else "delivery_unknown"
                self.db.execute("UPDATE commands SET status = ? WHERE session = ? AND id = ?",
                                (status, session, command))
                self._event(metadata | {"turn": turn}, "command", {"id": command, "status": status})
            if state["turn"]:
                self._event(metadata, "turn_finished", {"status": "delivery_unknown", "reason": "host_restarted"})
            self._event(metadata, "session_detached", {})
            self.db.execute("UPDATE sessions SET state = ? WHERE id = ?",
                            (encode(state | {"status": "detached", "turn": None, "active_route": None,
                                             "revoked": state.get("revoked", state["status"] == "revoked")}),
                             session))

    def _progress(self, session, turn, action, data):
        with self.lock, self.db:
            if action == "dispatching":
                if session.revoked or self.stopping:
                    raise Failure("binding_revoked")
                turn.delivery = "possible"
                self._mark(session, turn.command, turn.id, "dispatched")
            elif action == "undispatched":
                turn.delivery = "none"
            elif action == "delivered":
                turn.delivery = "written"
                self._mark(session, turn.command, turn.id, "delivered")
            elif action == "accepted":
                self._mark(session, turn.command, turn.id, "accepted")
            elif action == "control_ack":
                command = data["id"]
                if command in turn.control_status and turn.control_status[command][1] == "delivered":
                    self._control_status(session, turn, command, "accepted" if data["accepted"] else "rejected")
            elif not session.revoked:
                self._emit(session, action, data, turn=turn.id)

    def _control_status(self, session, turn, command, status):
        kind, _ = turn.control_status[command]
        turn.control_status[command] = (kind, status)
        self._mark(session, command, turn.id, status)

    def _send_control(self, session, turn, order, send):
        # The wire write is bounded and serialized with revoke, switch and close.
        with self.lock:
            if session.active is not turn or session.address.turn != turn.id:
                return None
            command = order["id"]
            if order.get("revocation"):
                return send()
            if turn.control_status.get(command) != (order["kind"], "queued"):
                return None
            if order["kind"] == "steer" and (session.revoked or self.stopping):
                return None
            with self.db:
                self._control_status(session, turn, command, "dispatched")
            request_id = send()
            with self.db:
                self._control_status(session, turn, command, "delivered")
            return request_id

    def _run(self, session, turn):
        plan = session.plan
        engine = self.engines[session.installation] if plan.reserve is not None else None
        request = None
        policy = self.installations[session.installation].roles[session.role]
        stream = Stream(lambda action, data: self._progress(session, turn, action, data),
                        structured=engine is not None or "structured_output" in policy.requires,
                        send_control=lambda order, send: self._send_control(session, turn, order, send))
        ending = None
        result = "failed"
        reason = None
        response = None
        try:
            with self.lock, self.db:
                if session.revoked or self.stopping:
                    raise Failure("binding_revoked")
                if engine is not None:
                    request = engine.issue(plan.task, plan.reserve)
                    template = request["response_template"]
                    turn.request_id = template["request_id"]
                    self._emit(session, "factory_reserved", {"request_id": turn.request_id,
                                                             "revision": template["revision"],
                                                             "response_schema": template["schema"],
                                                             "reserved": request["reserved"],
                                                             "spend_unit": request["spend_unit"]})
                    if request["spend_unit"] != plan.spend_unit:
                        raise Failure("spend_unit_mismatch")
            if engine is None:
                prompt = encode({"context": plan.context, "message": turn.text})
            else:
                prompt = encode(request)
            limit = min(plan.output_tokens, plan.reserve) if plan.spend_unit == "tokens" else plan.output_tokens
            options = {}
            if isinstance(turn.connection, Chat):
                options["inventory"] = self.inventories.get((session.installation, turn.route.connection))
                if "token_budget" in policy.requires:
                    options["token_budget"] = plan.reserve
            ending = turn.connection.run(turn.route, size(prompt), limit, stream, turn.controls, **options)
            result, reason = ending.status, ending.reason
            if result == "completed" and not public_text(stream.answer).strip():
                raise Failure("empty_response")
            if result == "completed" and stream.structured:
                response = object_(json_read(stream.answer))
                if engine is not None:
                    template = request["response_template"]
                    validate_response(response, template)
        except Exception as error:
            reason = error_code(error, "execution_error")
            result = "delivery_unknown" if turn.delivery != "none" and ending is None else "failed"
            response = None
        counts = ending.usage if ending is not None else stream.observed_usage
        with self.lock, self.db:
            if session.revoked:
                response = None
                if result == "completed":
                    result = "discarded"
            if request is not None:
                self._record(session, turn, engine, request, ending, response)
            if result == "completed" and engine is None:
                self._emit(session, "answer", {"text": public_text(stream.answer)}, turn=turn.id)
            self._emit(session, "usage", counts | {
                "tokens_status": "confirmed" if ending is not None and counts["input_tokens"] is not None and
                counts["output_tokens"] is not None else "partial" if any(v is not None for v in counts.values())
                else "not_dispatched" if turn.delivery == "none" else "unknown",
                "handoffs": 0 if turn.delivery == "none" else 1 if turn.delivery == "written" else None},
                turn=turn.id)
            for command, (control, status) in turn.control_status.items():
                if control == "interrupt" and status in ("delivered", "accepted"):
                    status = ("interrupted" if result == "interrupted" else "delivery_unknown"
                              if result == "delivery_unknown" else "ineffective")
                elif status == "queued":
                    status = "discarded"
                elif status in ("dispatched", "delivered"):
                    status = "delivery_unknown"
                else:
                    continue
                self._mark(session, command, turn.id, status)
            self._mark(session, turn.command, turn.id, "responded" if result == "completed" else result)
            self._emit(session, "turn_finished", {"status": result, "reason": reason}, turn=turn.id)
            a = session.address
            session.address = Address(a.session, a.generation, a.plan_version, None)
            session.active = None
            self._save(session)
            if not session.revoked and not self.stopping:
                self._start_next(session)

    def _record(self, session, turn, engine, request, ending, response):
        unit = request["spend_unit"]
        spend = None
        if turn.delivery == "none":
            spend = 0
        elif ending is not None:
            if unit == "handoffs" and turn.delivery == "written":
                spend = 1
            if unit == "tokens":
                inputs, outputs = ending.usage["input_tokens"], ending.usage["output_tokens"]
                if inputs is not None and outputs is not None:
                    spend = inputs + outputs
        data = {"request_id": turn.request_id, "spend_unit": unit, "spent": spend}
        if response is None and spend is None:
            self._emit(session, "factory_receipt", data | {"status": "usage_unknown",
                                                         "response_status": "unconfirmed"})
            return
        try:
            receipt = engine.record(response if response is not None else request["response_template"], spend)
        except Exception as error:
            self._emit(session, "factory_receipt", data | {"spent": None,
                       "status": error_code(error, "receipt_unavailable")})
            return
        self._emit(session, "factory_receipt", data | receipt)
        if not session.revoked and receipt["status"] == "received":
            packet = self._verify_receipt(engine, session.plan.task, turn.request_id)
            self._emit(session, "factory_verification", packet)

    @staticmethod
    def _verify_receipt(engine, task, request_id):
        try:
            packet = engine.verify(task)
            return verification_event(request_id, packet)
        except Exception as error:
            return {"request_id": request_id, "verdict": error_code(error, "verification_unavailable")}

    def recover_factory(self, address, response, spent):
        """Record a trusted, externally confirmed receipt for the original issued turn."""
        if address.turn is None or count(spent) is None:
            raise Failure("invalid_recovery")
        with self.lock, self.db:
            state = self._state(address.session)
            if (state["generation"] != address.generation or state["plan_version"] != address.plan_version
                    or state["status"] not in ("idle", "detached") or state.get("revoked")):
                raise Failure("stale_address")
            history = {}
            for (raw,) in self.db.execute(
                "SELECT event FROM events WHERE session = ? AND json_extract(event, '$.generation') = ? "
                "AND json_extract(event, '$.turn') = ? AND json_extract(event, '$.type') IN "
                "('factory_reserved', 'factory_receipt', 'factory_verification') ORDER BY seq",
                (address.session, address.generation, address.turn),
            ):
                event = json.loads(raw)
                history[event["type"]] = event
            event = history.get("factory_reserved")
            if event is None:
                raise Failure("unknown_factory_request")
            binding = event.pop("data")
            del event["type"]
            template = {"schema": binding.get("response_schema", 1), "task_id": event["task"],
                        "revision": binding["revision"], "request_id": binding["request_id"], "proposal": None}
            validate_response(response, template)
            engine = self.engines.get(event["installation"])
            if engine is None:
                raise Failure("binding_denied")
            try:
                receipt = engine.record(response, spent)
            except Exception as error:
                raise Failure(error_code(error, "receipt_unavailable")) from None
            previous = history.get("factory_receipt", {}).get("data", {})
            if previous.get("spent") != receipt["spent"]:
                self._event(event, "factory_receipt", receipt | {"request_id": binding["request_id"],
                             "spend_unit": binding["spend_unit"], "recovered": True})
            verification = history.get("factory_verification", {}).get("data")
            if receipt["status"] == "received":
                verification = self._verify_receipt(engine, event["task"], binding["request_id"])
                self._event(event, "factory_verification", verification)
            elif verification is None and receipt["status"] in ("ready_for_review", "approved", "rejected"):
                # Factory may have verified just before the host journal transaction was interrupted.
                try:
                    packet = engine.review(event["task"])
                except Exception as error:
                    raise Failure(error_code(error, "verification_unavailable")) from None
                verification = verification_event(binding["request_id"], packet)
                self._event(event, "factory_verification", verification)
            return {"receipt": receipt, "verification": verification}


def verification_event(request_id, packet):
    return {"request_id": request_id, "verdict": packet["verdict"],
            "packet_hash": packet.get("packet_hash"), "artifact_hash": packet.get("artifact_hash")}


def validate_response(response, template):
    if (not isinstance(response, dict) or set(response) != set(template)
            or any(type(response[k]) is not type(v) or response[k] != v
                   for k, v in template.items() if k != "proposal")):
        raise Failure("foreign_response")


def error_code(error, default):
    if isinstance(error, Failure):
        return str(error)
    if type(error).__module__ == "factory_engine.state" and type(error).__name__ == "Problem":
        code = getattr(error, "code", None)
        if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
            return code
    if isinstance(error, TimeoutError):
        return "timeout"
    return default
