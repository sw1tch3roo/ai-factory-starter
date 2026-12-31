"""Transitions shared by the text CLI and trusted Python adapters."""

from dataclasses import dataclass
import hashlib
import inspect
from importlib.resources import files
from pathlib import Path
import secrets

from . import CODE_VERSION
from .state import (
    HASH, RESPONSE_LIMIT, SPEND_LIMIT, SPEND_UNITS, TASK_ID,
    VERIFY_RUNS, Problem, decode, digest, encode, integer, matches, require, shape,
)

PROTOCOL = 1
CODE_FILES = ("__init__.py", "cli.py", "engine.py", "starter.py", "state.py")
REVIEWABLE = ("ready_for_review", "approved", "rejected")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def code_hash():
    package = files(__package__)
    return digest({name: sha(package.joinpath(name).read_bytes()) for name in CODE_FILES})


@dataclass(frozen=True)
class Runtime:
    archive_hash: str | None = None

    @property
    def identity(self):
        return {"version": CODE_VERSION, "code_hash": code_hash(), "archive_hash": self.archive_hash}

    def active(self, state):
        pin = state.pin()
        if self.archive_hash is None:
            require(pin is None, "release_mismatch", "run the release selected for this installation")
            return {"generation": None, "release": self.identity}
        require(pin is not None and pin["release"] == self.identity, "release_mismatch",
                "run the selected release or explicitly select this release for the installation")
        return pin

    def select(self, state):
        require(matches(HASH, self.archive_hash), "release_required", "select a verified release archive")
        old = state.pin()
        identity = self.identity
        if old is not None and old["release"] == identity:
            return old
        for task in state.task_ids():
            attempts = state.attempts(task)
            require(not attempts or not unfinished(attempts[-1]), "release_busy",
                    f"{task}: recover unfinished work with the previous release before switching")
        pin = {"release": identity, "generation": secrets.token_hex(16)}
        state.save_pin(pin)
        return pin


def unfinished(entry):
    status = entry["status"]
    effect = entry.get("effect")
    return (status in ("awaiting_response", "awaiting_usage", "received")
            or status == "verification_error" and len(entry["runs"]) < VERIFY_RUNS
            or effect is not None and effect["receipt"] is None)


def admit(snapshot):
    admission = snapshot["admission"]
    require(admission == "allow", f"admission_{admission}", f"task admission is {admission}")


def reserve(entries, revision, limits, bound, source, *, allow_zero=False, replace_check_error=False):
    if entries:
        require(entries[-1]["spend_unit"] == limits["spend_unit"], "spend_unit_changed",
                "Restore the recorded spend unit or use a new task ID.")
    if entries and unfinished(entries[-1]):
        require(replace_check_error and entries[-1]["status"] == "verification_error",
                "pending_request", "finish the previous request first")
    require(not entries or entries[-1]["revision"] != revision
            or entries[-1]["status"] not in ("ready_for_review", "approved"),
            "already_verified", "this task and revision already have a verified proposal")
    remaining = limits["spend"] - sum(entry["spent"] for entry in entries)
    require(remaining >= 0, "budget_exceeded", "recorded spend exceeds the task budget")
    if bound is None:
        require(allow_zero, "invalid_reserve", "supply a positive spend bound")
        bound = remaining
    require(integer(bound, 0 if allow_zero else 1, SPEND_LIMIT), "invalid_reserve",
            "supply a valid spend bound")
    require(bound <= remaining, "budget_exceeded", "the spend bound exceeds the remaining budget")
    require(len(entries) < limits["attempts"], "attempts_exhausted", "task attempt limit reached")
    entry = {"request_id": secrets.token_hex(16), "revision": revision, "source": source,
             "status": "awaiting_response", "reason": "Waiting for a proposal and confirmed spend.",
             "remaining": remaining, "reserved": bound, "spent": None, "spend_unit": limits["spend_unit"],
             "runs": []}
    entries.append(entry)
    return entry


def settle(entry, response, spent):
    require(spent is None or integer(spent, 0, SPEND_LIMIT), "invalid_spend",
            "spent must be an integer between 0 and 10^12")
    if entry["spent"] is not None:
        require(spent == entry["spent"] and digest(response) == digest(entry["response"]),
                "replay_mismatch", "Retry with the same response and spend.")
        return
    require(spent is not None, "usage_unknown", "Confirm usage before verification.")
    entry.update(status="received", reason="Recorded the proposal and spend.", response=response, spent=spent)


def within_reservation(entry):
    return entry["spent"] <= entry.get("reserved", entry["remaining"])


def start_check(entry):
    require(len(entry["runs"]) < VERIFY_RUNS, "verification_retry_limit", "verification runs exhausted")
    run = {"status": "running"}
    entry["runs"].append(run)
    return run


def has_evidence(value):
    if isinstance(value, dict):
        return any(has_evidence(item) for item in value.values())
    if isinstance(value, list):
        return any(has_evidence(item) for item in value)
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None


def proof_hash(packet):
    if "report" in packet:
        report = packet["report"]
        shape(report, "outcome evidence", "verification report")
        require(report["outcome"] == "passed" and has_evidence(report["evidence"]), "missing_evidence",
                "the passing report has no recorded observation")
    else:
        checks = packet.get("checks")
        require(isinstance(checks, list) and checks and all(
            isinstance(check, dict) and check.get("status") == "passed" and "observed" in check for check in checks
        ), "missing_evidence", "the passing report has no recorded observations")
        report = {"outcome": "passed", "evidence": checks}
    return digest({"revision": packet["revision"], "artifact_hash": packet["artifact_hash"], "report": report})


def bind_verification(packet, artifact_hash):
    packet["artifact_hash"] = artifact_hash
    packet["verification_hash"] = proof_hash(packet)


def require_proof(packet):
    require(packet["verdict"] == "ready_for_review" and matches(HASH, packet.get("artifact_hash"))
            and matches(HASH, packet.get("verification_hash")) and packet["verification_hash"] == proof_hash(packet),
            "review_mismatch", "the packet has no matching verification evidence")


def finish_check(entry, run, packet, store_packet):
    verdict = packet["verdict"]
    if verdict == "ready_for_review":
        require_proof(packet)
    packet["packet_hash"] = digest(packet)
    store_packet(packet)
    run.update(status=packet["verdict"], stage=packet["stage"], reason=packet["reason"],
               packet_hash=packet["packet_hash"])
    status = "verification_error" if verdict == "verification_not_run" else verdict
    entry.update(packet_hash=packet["packet_hash"], status=status, reason=packet["reason"])


def review_packet(entry, packet, expected_hash=None):
    packet_hash = packet.get("packet_hash")
    require(packet_hash == entry["packet_hash"]
            and packet_hash == digest({key: value for key, value in packet.items() if key != "packet_hash"}),
            "review_mismatch", "the current inputs or verification no longer match the packet")
    require_proof(packet)
    if expected_hash is not None:
        require(expected_hash == packet_hash, "review_hash", "decision requires the verified packet hash")


def revalidate_packet(entry, packet, refresh):
    review_packet(entry, packet)
    fresh = refresh()
    require(fresh["verdict"] == "ready_for_review", "review_mismatch",
            f'current verification returned {fresh["verdict"]}: {fresh["reason"]}')
    require_proof(fresh)
    require(digest(fresh) == packet["packet_hash"], "review_mismatch",
            "the current inputs or verification no longer match the packet")


def historical_attempt(entry):
    public = {key: value for key, value in entry.items() if key not in ("response", "packet")}
    if "packet_hash" in entry:
        public["verification_freshness"] = "historical"
    return public


def decide(entry, packet, decision, expected_hash):
    require(decision in ("approved", "rejected") and matches(HASH, expected_hash),
            "review_hash", "decision requires the verified packet hash")
    review_packet(entry, packet, expected_hash)
    require(entry["status"] in ("ready_for_review", decision), "already_decided", "another decision was recorded")
    entry.update(status=decision, decision={"value": decision, "packet_hash": expected_hash},
                 reason="local review decision recorded")


def json_value(value, limit, label):
    try:
        data = encode(value)
    except (ValueError, TypeError, RecursionError):
        raise Problem("invalid_json", f"{label}: expected a JSON value") from None
    require(len(data) <= limit, "file_too_large", f"{label}: max {limit} bytes")
    return decode(data, label)


class Engine:
    """Run trusted callbacks with checkpoints supplied by the installation."""

    def __init__(self, runtime, locked, adapter, *, adapter_sources=()):
        self.runtime = runtime
        self.locked = locked
        self.adapter = adapter
        main = Path(inspect.getfile(type(adapter))).resolve(strict=True)
        adapter_sources = tuple(Path(path) for path in adapter_sources)
        require(all(path.is_absolute() for path in adapter_sources), "absolute_adapter",
                "use absolute paths for adapter sources")
        self.sources = (main, *(path.resolve(strict=True) for path in adapter_sources))
        self.adapter_hash = self._adapter_hash()

    def _adapter_hash(self):
        return digest({"class": type(self.adapter).__qualname__,
                       "sources": [sha(path.read_bytes()) for path in self.sources]})

    def select(self):
        with self.locked() as state:
            return self.runtime.select(state)

    def _snapshot(self, pin, task_id):
        require(self._adapter_hash() == self.adapter_hash, "adapter_changed", "reload the trusted adapter")
        plan = self.adapter.plan(task_id)
        shape(plan, "input_version inputs handoff admission limits", "adapter plan")
        require(isinstance(plan["input_version"], str) and bool(plan["input_version"]), "invalid_plan",
                "the plan needs an input version")
        inputs = plan["inputs"]
        require(isinstance(inputs, dict) and bool(inputs) and all(
            isinstance(name, str) and type(body) is bytes for name, body in inputs.items()),
            "invalid_plan", "the plan needs named input bytes")
        require(plan["admission"] in ("allow", "deny", "unknown"), "invalid_plan", "invalid task admission")
        limits = plan["limits"]
        shape(limits, "attempts spend spend_unit", "adapter limits")
        require(integer(limits["attempts"], 1, 10) and integer(limits["spend"], 0, SPEND_LIMIT)
                and limits["spend_unit"] in SPEND_UNITS, "invalid_plan", "invalid task limits")
        handoff = json_value(plan["handoff"], RESPONSE_LIMIT, "handoff")
        revision = digest({"protocol": PROTOCOL, "release": pin, "adapter": self.adapter_hash,
                           "input_version": plan["input_version"], "task_id": task_id,
                           "inputs": {name: sha(body) for name, body in inputs.items()},
                           "handoff": handoff, "admission": plan["admission"], "limits": limits})
        return plan | {"handoff": handoff, "revision": revision}

    def _current(self, pin, task_id, entry):
        plan = self._snapshot(pin, task_id)
        admit(plan)
        require(plan["revision"] == entry["revision"], "stale_request", "the plan has changed")
        return plan

    @staticmethod
    def _entries(state, task_id):
        require(matches(TASK_ID, task_id), "invalid_task_id", "invalid task ID")
        return state.attempts(task_id)

    def _issue(self, state, pin, task_id, bound):
        entries = self._entries(state, task_id)
        snapshot = self._snapshot(pin, task_id)
        admit(snapshot)
        entry = reserve(entries, snapshot["revision"], snapshot["limits"], bound, "callback")
        entry.update(status="awaiting_usage", reason="Waiting for confirmed usage.", adapter_hash=self.adapter_hash)
        state.save_attempts(task_id, entries)
        identity = {"schema": PROTOCOL, "request_id": entry["request_id"], "task_id": task_id,
                    "revision": entry["revision"]}
        request = {"handoff": snapshot["handoff"], "spend_unit": entry["spend_unit"],
                   "reserved": entry["reserved"], "response_template": identity | {"proposal": None}}
        try:
            self._current(pin, task_id, entry)
        except (Problem, OSError):
            settle(entry, request["response_template"], 0)
            entry.update(status="interrupted", reason="Inputs changed before dispatch. No usage incurred.")
            state.save_attempts(task_id, entries)
            raise
        return request

    def issue(self, task_id, bound):
        """Reserve once and return the handoff that may be used once."""
        with self.locked() as state:
            return self._issue(state, self.runtime.active(state), task_id, bound)

    def run(self, task_id, bound, worker):
        """Call the worker once after reserving. Recover by recording usage."""
        with self.locked() as state:
            request = self._issue(state, self.runtime.active(state), task_id, bound)
            template = request["response_template"].copy()
            response, spent = worker(request)
        require(isinstance(response, dict) and all(response.get(key) == template[key]
                for key in ("schema", "task_id", "request_id", "revision")),
                "foreign_response", "worker response does not match this handoff")
        return self.record(response, spent)

    def record(self, response, spent):
        """Record a result or interruption. Unknown usage keeps the reserve."""
        response = json_value(response, RESPONSE_LIMIT, "worker response")
        shape(response, "schema request_id task_id revision proposal", "worker response")
        require(integer(response["schema"], PROTOCOL, PROTOCOL), "invalid_response", "unsupported worker protocol")
        task_id = response["task_id"]
        with self.locked() as state:
            self.runtime.active(state)
            entries = self._entries(state, task_id)
            entry = entries[-1] if entries else {}
            require(entry.get("source") == "callback"
                    and all(response[key] == entry[key] for key in ("request_id", "revision")),
                    "foreign_response", "response does not match the current request")
            require(digest(entry.get("response", response)) == digest(response), "replay_mismatch",
                    "retry with the recorded response")
            if entry["spent"] is None and spent is None:
                entry.update(response=response, reason="Usage is unknown. The reserve is still held.")
                state.save_attempts(task_id, entries)
                raise Problem("usage_unknown", "confirm usage before verification")
            first = entry["spent"] is None
            settle(entry, response, spent)
            if first:
                if not within_reservation(entry):
                    entry.update(status="budget_exceeded", reason="reported spend exceeds the reserve")
                elif response["proposal"] is None:
                    entry.update(status="interrupted", reason="recorded usage without a proposal")
                state.save_attempts(task_id, entries)
            return {"status": entry["status"], "spent": entry["spent"]}

    def verify(self, task_id):
        with self.locked() as state:
            pin = self.runtime.active(state)
            entries = self._entries(state, task_id)
            require(entries and entries[-1]["status"] in ("received", "verification_error"),
                    "not_checkable", "record confirmed usage and a proposal before verification")
            entry = entries[-1]
            require(entry["source"] == "callback", "submit_source", "finish this request using its original source")
            try:
                run = start_check(entry)
            except Problem:
                entry.update(status="verification_error", reason="verification runs exhausted")
                state.save_attempts(task_id, entries)
                raise
            state.save_attempts(task_id, entries)
            proposal = entry["response"]["proposal"]
            packet = self._verification_packet(entry)
            try:
                plan = self._current(pin, task_id, entry)
                artifact = self._artifact(proposal)
                artifact_hash = sha(artifact)
                require(entry.get("artifact_hash", artifact_hash) == artifact_hash,
                        "artifact_changed", "the staged artifact has changed")
                entry["artifact_hash"] = artifact_hash
                state.save_attempts(task_id, entries)
                self._check_artifact(pin, task_id, entry, plan, artifact, packet)
            except (Problem, OSError) as error:
                self._check_error(packet, error)
            finish_check(entry, run, packet, lambda value: entry.update(packet=value))
            state.save_attempts(task_id, entries)
            return packet

    @staticmethod
    def _verification_packet(entry):
        response = entry["response"]
        return {"task_id": response["task_id"], "request_id": entry["request_id"], "revision": entry["revision"],
                "spent": entry["spent"], "spend_unit": entry["spend_unit"], "response_hash": digest(response),
                "stage": "verification", "proposal": response["proposal"]}

    @staticmethod
    def _check_error(packet, error):
        code = error.code if isinstance(error, Problem) else "verification_io"
        stale = code in ("stale_request", "adapter_changed", "artifact_changed") or code.startswith("admission_")
        packet.update(verdict="stale" if stale else "verification_error", reason=code)

    def _check_artifact(self, pin, task_id, entry, plan, artifact, packet):
        proposal = entry["response"]["proposal"]
        try:
            report = self.adapter.verify(task_id, plan, decode(encode(proposal), "proposal"), artifact)
        except (Problem, OSError):
            raise
        except Exception:
            raise Problem("verifier_exception", "the trusted verifier failed") from None
        report = json_value(report, RESPONSE_LIMIT, "verification evidence")
        shape(report, "outcome evidence", "verification report")
        verdicts = {"passed": "ready_for_review", "rejected": "verification_failed",
                    "unavailable": "verification_error", "not_run": "verification_not_run"}
        outcome = report["outcome"]
        require(isinstance(outcome, str) and outcome in verdicts, "invalid_check", "invalid verification outcome")
        artifact_hash = sha(artifact)
        require(sha(self._artifact(proposal)) == artifact_hash, "artifact_changed", "the staged artifact has changed")
        self._current(pin, task_id, entry)
        packet.update(verdict=verdicts[outcome], reason=outcome, report=report, artifact_hash=artifact_hash)
        if outcome == "passed":
            if has_evidence(report["evidence"]):
                bind_verification(packet, artifact_hash)
            else:
                packet.update(verdict="verification_not_run", reason="missing_evidence")
        return packet

    def status(self, task_id):
        with self.locked() as state:
            self.runtime.active(state)
            return [historical_attempt(entry) for entry in self._entries(state, task_id)]

    def _artifact(self, proposal):
        artifact = self.adapter.artifact(decode(encode(proposal), "proposal"))
        require(type(artifact) is bytes, "invalid_artifact", "the adapter must return pinned artifact bytes")
        return artifact

    @staticmethod
    def _review_entry(entries):
        require(entries and entries[-1]["status"] in REVIEWABLE and entries[-1]["source"] == "callback",
                "not_ready", "there is no verified proposal to review")
        return entries[-1]

    def _review_inputs(self, pin, task_id, entry):
        packet = entry["packet"]
        artifact = self._artifact(entry["response"]["proposal"])
        require(sha(artifact) == packet.get("artifact_hash"), "artifact_changed", "the staged artifact has changed")
        return packet, self._current(pin, task_id, entry), artifact

    def _revalidate(self, pin, task_id, entry, packet, plan, artifact):
        def refresh():
            fresh = self._verification_packet(entry)
            try:
                return self._check_artifact(pin, task_id, entry, plan, artifact, fresh)
            except (Problem, OSError) as error:
                self._check_error(fresh, error)
                return fresh

        revalidate_packet(entry, packet, refresh)

    def review(self, task_id, *, decision=None, packet_hash=None):
        """An independent reviewer reads or records a decision on one packet."""
        with self.locked() as state:
            pin = self.runtime.active(state)
            entries = self._entries(state, task_id)
            entry = self._review_entry(entries)
            packet, plan, artifact = self._review_inputs(pin, task_id, entry)
            self._revalidate(pin, task_id, entry, packet, plan, artifact)
            if decision is not None:
                decide(entry, packet, decision, packet_hash)
                state.save_attempts(task_id, entries)
            return packet | {"decision": entry.get("decision")}

    def send(self, task_id, packet_hash, target):
        """Write once after a fresh permission check and a durable intent."""
        with self.locked() as state:
            pin = self.runtime.active(state)
            entries = self._entries(state, task_id)
            entry = self._review_entry(entries)
            require(entry["status"] == "approved" and entry["decision"]["packet_hash"] == packet_hash,
                    "approval_required", "approve this exact packet before sending")
            require("effect" not in entry, "effect_recorded", "use reconciliation for a recorded intent")
            require(isinstance(target, str) and target.strip() and len(target) <= 512,
                    "invalid_target", "use a nonempty target identifier of at most 512 characters")
            packet, plan, artifact = self._review_inputs(pin, task_id, entry)
            intent = {"operation_id": secrets.token_hex(16), "target": target, "packet_hash": packet_hash,
                      "task_id": task_id, "artifact_hash": packet["artifact_hash"], "revision": entry["revision"]}
            require(self.adapter.authorize(plan, dict(intent)) is True, "permission_denied",
                    "current permission does not allow this operation")
            self._revalidate(pin, task_id, entry, packet, plan, artifact)
            entry["effect"] = {"intent": intent, "receipt": None}
            state.save_attempts(task_id, entries)
            return self._receipt(state, task_id, entries, self.adapter.send(dict(intent), artifact))

    def reconcile(self, task_id, operation_id):
        """Look up one recorded operation. A missing receipt keeps it pending."""
        with self.locked() as state:
            self.runtime.active(state)
            entries = self._entries(state, task_id)
            require(entries and entries[-1].get("effect") is not None, "no_effect", "no recorded intent")
            effect = entries[-1]["effect"]
            require(operation_id == effect["intent"]["operation_id"], "foreign_effect", "operation ID does not match")
            if effect["receipt"] is not None:
                return effect
            require(self._adapter_hash() == self.adapter_hash == entries[-1]["adapter_hash"],
                    "adapter_changed", "restore the adapter that recorded this intent")
            return self._receipt(state, task_id, entries, self.adapter.lookup(dict(effect["intent"])))

    @staticmethod
    def _receipt(state, task_id, entries, receipt):
        effect = entries[-1]["effect"]
        if receipt is not None:
            receipt = json_value(receipt, RESPONSE_LIMIT, "external receipt")
            shape(receipt, "operation_id target artifact_hash outcome evidence", "external receipt")
            require(receipt["outcome"] in ("applied", "not_applied"), "invalid_receipt", "invalid receipt outcome")
            require(all(receipt[key] == effect["intent"][key] for key in ("operation_id", "target", "artifact_hash")),
                    "foreign_receipt", "receipt does not match the recorded intent")
            effect["receipt"] = receipt
            state.save_attempts(task_id, entries)
        return effect
