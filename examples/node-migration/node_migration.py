"""Register the Node.js migration adapter with the approved Factory release."""

from contextlib import contextmanager
from datetime import date, timedelta
from functools import cached_property
from pathlib import Path
import subprocess
import sys
import types

import fixtures
import migration
import mirror
from store import Inbox, Store
from support import (
    HERE, Refusal, Runner, Tool, Unavailable, decode, encode, fingerprint, identifier, need, object_keys,
    read, releases, sha, version,
)

BOOTSTRAP_SHA = "5f6aeecea243a2a80baf5b1d3f9b8e13ba701560bb4d913218ff769f85c3dfa7"
RELEASE_SHA = "84be7155fa3839a25eb655d462223f54be41455118cab975ba68464a575af628"
HELPERS = ("fixtures.py", "migration.py", "support.py", "store.py", "node.sb", "reviewer.py", "mirror.py")
RECIPES = ("util-is-boolean", "local-dependency")
AUTO_REVIEWER = "fixture-independent-reviewer"
REVIEW_SOURCE_MISMATCH = "artifact or actual source does not match the reviewed task"
TERMINAL = {"delivered", "already_delivered", "already_current", "baseline_failed", "empty_check",
            "isolated_scope_refused", "blocked_review"}


def pair(data):
    object_keys(data, ("node", "npm"))
    version(data["node"])
    version(data["npm"])
    return data


def bounded_integer(value, low, high):
    need(type(value) is int and low <= value <= high, f"expected an integer from {low} through {high}")
    return value


def absolute(path):
    value = Path(path)
    need(value.is_absolute() and value == value.resolve(strict=True), "use an absolute, canonical path")
    return value


def config(root):
    cfg = decode(read(root / "instance.json"))
    object_keys(cfg, ("schema", "mode", "installation", "roles", "policy", "tools", "projects", "mirror"))
    need(type(cfg["schema"]) is int and cfg["schema"] == 1 and cfg["mode"] == "synthetic",
         "unknown projects require a separately approved runner")
    identifier(cfg["installation"])
    object_keys(cfg["mirror"], ("provider", "max_age_days"))
    identifier(cfg["mirror"]["provider"])
    bounded_integer(cfg["mirror"]["max_age_days"], 1, 30)
    roles = cfg["roles"]
    object_keys(roles, ("owner", "reviewer", "operator", "executor"))
    need(len({identifier(value) for value in roles.values()}) == 4 and AUTO_REVIEWER not in roles.values(),
         "use four distinct principals outside the host reviewer identity")
    policy = cfg["policy"]
    object_keys(policy, ("npm_tag", "support_days", "plan_days", "wave_size", "recipes", "review_mode"))
    need(policy["review_mode"] in ("automatic", "manual"), "invalid review mode")
    identifier(policy["npm_tag"])
    bounded_integer(policy["support_days"], 1, 365)
    bounded_integer(policy["plan_days"], 1, 30)
    bounded_integer(policy["wave_size"], 1, 10)
    need(isinstance(policy["recipes"], list) and all(recipe in RECIPES for recipe in policy["recipes"]) and
         len(set(policy["recipes"])) == len(policy["recipes"]), "unknown migration technique")
    scope = cfg["projects"]
    need(isinstance(scope, list) and 1 <= len(scope) <= 48, "declare the exact project scope")
    ids = set()
    pilots = 0
    for project in scope:
        object_keys(project, ("id", "fixture", "team", "base", "pilot", "executor"))
        project_id = identifier(project["id"])
        need(project_id not in ids and project["fixture"] in fixtures.NAMES, "duplicate or unreviewed project")
        ids.add(project_id)
        identifier(project["team"])
        pair(project["base"])
        need(type(project["pilot"]) is bool and type(project["executor"]) is bool, "invalid project flags")
        need(not project["executor"] or project["fixture"] == "number", "project has no reviewed executor scope")
        pilots += project["pilot"]
    need(pilots == 1, "select exactly one pilot")
    need(isinstance(cfg["tools"], list) and 1 <= len(cfg["tools"]) <= 8, "declare up to eight approved tool bundles")
    tools = {}
    for item in cfg["tools"]:
        object_keys(item, ("bin", "node", "npm", "node_sha256", "npm_tree_sha256"))
        pair({key: item[key] for key in ("node", "npm")})
        bin_dir = absolute(item["bin"])
        need(bin_dir.name == "bin" and item["node"] not in tools and not bin_dir.is_relative_to(root),
             "use distinct trusted tool bundles outside the installation data")
        tool = Tool(bin_dir.parent, item["node"], item["npm"])
        identity = tool.identity()
        need(all(item[key] == value for key, value in identity.items()), "tool bytes differ from the approved bundle")
        tools[tool.node] = tool
    return cfg, tools


@contextmanager
def register(root, *, bootstrap_path, release_path, today=date.today):
    """Register an owner-configured installation in a fresh Python process."""
    root = absolute(root)
    bootstrap_path = absolute(bootstrap_path)
    release_path = absolute(release_path)
    bootstrap = read(bootstrap_path)
    need(sha(bootstrap) == BOOTSTRAP_SHA, "bootstrap bytes differ from the approved release")
    need(sha(read(release_path)) == RELEASE_SHA, "archive bytes differ from the approved release")
    module = types.ModuleType("_approved_factory_bootstrap")
    module.__file__ = str(bootstrap_path)
    exec(compile(bootstrap, str(bootstrap_path), "exec"), module.__dict__)
    scratch = root / "scratch"
    scratch.mkdir(mode=0o700, exist_ok=True)
    need(scratch.resolve() == scratch, "scratch directory must be inside the installation")
    with module.load_release(release_path, RELEASE_SHA) as Engine:
        from factory_engine.state import Problem
        yield Service(root, Engine, Problem, today)


class Adapter:
    def __init__(self, service):
        self.host = service

    def plan(self, task):
        context = self.host.store.load("context:" + task)
        need(context is not None, "unknown migration task")
        current, files = self.host.current_inputs(context)
        inputs = {name: body for name, body in files.items()} | {"@plan": encode(context)}
        if current:
            slot = self.host.store.load(self.host.slot_key(task), {})
            if slot.get("retry_of"):
                inputs["@retry"] = encode(slot["retry_of"])
            if slot.get("recheck_of"):
                inputs["@recheck"] = encode(slot["recheck_of"])
        return {
            "input_version": "node-migration-v1", "admission": "allow" if current else "deny",
            "inputs": inputs,
            "handoff": {"task": task, "campaign": context["campaign"], "revision": context["source_revision"],
                        "project": context["project"]["id"], "base": context["project"]["base"],
                        "target": context["target"]["actual"],
                        "executor_scope": {"path": "index.cjs", "max_edits": 1} if
                        context["project"]["executor"] else None},
            # The Engine requires a positive reservation even for a zero-cost local operation.
            "limits": {"attempts": 10, "spend": 10, "spend_unit": "handoffs"},
        }

    def artifact(self, proposal):
        stored = self.host.store.load("stage:" + fingerprint(proposal))
        return b"" if stored is None else encode(stored)

    def verify(self, task, plan, proposal, artifact):
        context = decode(plan["inputs"]["@plan"])
        files = {name: body for name, body in plan["inputs"].items() if not name.startswith("@")}
        return migration.assess(self.host.runner, self.host.tools, context, files, proposal, artifact)

    def authorize(self, plan, intent):
        context = decode(plan["inputs"]["@plan"])
        review = self.host.store.load("review:" + intent["packet_hash"])
        return bool(review and review["decision"] == "approved" and
                    review["reviewer"] in (self.host.cfg["roles"]["reviewer"], AUTO_REVIEWER) and
                    self.host.actor == self.host.cfg["roles"]["operator"] and intent["target"] == context["project"]["team"] and
                    self.host.wave_admits(context, intent))

    def send(self, intent, artifact):
        try:
            allowed = self.host.wave_admits(decode(artifact)["plan"], intent)
        except (OSError, ValueError):
            allowed = False
        if not allowed:
            return self.host.inbox.decline_stale(intent)
        entry = self.host.store.load("task:" + intent["task_id"])[-1]
        reviewer = self.host.store.load("review:" + intent["packet_hash"])
        return self.host.inbox.accept(intent, entry["packet"], artifact, reviewer)

    def lookup(self, intent):
        return self.host.inbox.lookup(intent)


class Service:
    def __init__(self, root, Engine, Problem, today):
        self.root = root
        self.today = today
        self.store = Store(root)
        self.inbox = Inbox(root, self.store)
        self.Problem = Problem
        self.engine = Engine(self.store.locked, Adapter(self), adapter_sources=[HERE / name for name in HELPERS])
        self.cfg = self.tools = self.campaign = self.actor = None

    @cached_property
    def runner(self):
        return Runner(self.root / "scratch")

    def role(self, role):
        need(self.actor == self.cfg["roles"][role], f"{role} principal required")

    def select(self):
        self.cfg, self.tools = config(self.root)
        self.role("owner")
        old = self.store.load("@installation")
        registration = {"id": self.cfg["installation"], "roles": self.cfg["roles"]}
        need(old is None or old == registration, "the installation identity and principals are fixed")
        pin = self.engine.select()
        self.store.save("@installation", registration)
        return pin

    def registered_role(self, role):
        registration = self.store.load("@installation")
        need(registration and registration["roles"][role] == self.actor, f"registered {role} principal required")

    def reconcile(self, task, operation):
        self.registered_role("operator")
        for entry in self.store.load("task:" + task, [])[:-1]:
            effect = entry.get("effect")
            if effect and effect["intent"]["operation_id"] == operation:
                need(effect["receipt"] and self.inbox.lookup(effect["intent"]) == effect["receipt"],
                     "historical receipt could not be confirmed")
                return effect
        return self.engine.reconcile(task, operation)

    def reconcile_pending(self, task, operation):
        self.registered_role("operator")
        need(any(item["task_id"] == task and item["operation_id"] == operation for item in self.pending_receipts()),
             "pending_operation_required")
        return self.reconcile(task, operation)

    def handoff(self, operation):
        self.registered_role("operator")
        result = self.inbox.get(operation)
        need(result is not None, "local operation not found")
        return result

    def operations(self):
        self.registered_role("operator")
        return self.operation_history()

    def operation_history(self):
        return {"pending_receipts": self.pending_receipts(), "local_operations": self.inbox.operations()}

    def raw_inputs(self):
        cfg = read(self.root / "instance.json")
        publication, catalog = mirror.current(self.root, decode(cfg)["mirror"], self.today(), self.store.load("@mirror"))
        return cfg, catalog, publication

    def manifest_digest(self, cfg, catalog):
        return fingerprint({"config": sha(cfg), "catalog": {name: sha(body) for name, body in catalog.items()},
                            "adapter": {name: sha(read(HERE / name)) for name in ("node_migration.py", *HELPERS)}})

    def discover(self):
        self.cfg, self.tools = config(self.root)
        need(self.store.load("@installation") == {"id": self.cfg["installation"], "roles": self.cfg["roles"]},
             "select the approved release and preserve the registered installation identity and principals")
        today = self.today()
        active_id = self.store.load("@active")
        active = self.store.load("campaign:" + active_id) if active_id else None
        try:
            before = self.raw_inputs()
            need(decode(before[0]) == self.cfg, "configuration changed before discovery")
            observations = releases(before[1], self.tools, self.runner, self.cfg["policy"], today)
            need(self.raw_inputs() == before, "configuration changed during catalog discovery")
        except (OSError, TypeError, ValueError, KeyError) as error:
            previous = self.store.load("@usable-mirror")
            self.campaign = None
            return {"id": None, "decision": None, "releases": active["releases"] if active else None,
                    "blockers": [f"release mirror unavailable: {error}"],
                    "mirror": {"freshness": "stale" if previous else "unavailable",
                               "last_usable": mirror.summary(previous) if previous else None}}
        inputs = self.manifest_digest(*before[:2])
        publication = before[2]
        if publication != self.store.load("@mirror"):
            self.store.save("@mirror", publication)
        source = {"freshness": "fresh", **mirror.summary(publication)}
        if active and active["inputs"] == inputs and active["releases"] == observations and (
            active["created"] <= today.isoformat() <= active["expires"]
        ):
            self.campaign = active
            if not active["blockers"] and publication != self.store.load("@usable-mirror"):
                self.store.save("@usable-mirror", publication)
            return active | {"mirror": source}
        policy = self.cfg["policy"]
        expiry = today + timedelta(days=policy["plan_days"])
        candidate = observations["target"]
        usable = {item["actual"]["node"]: item for item in observations["approved"]}
        reasons = []
        if not candidate:
            reasons.append("no supported LTS pair with the selected npm tag and an approved local tool bundle")
        for project in self.cfg["projects"]:
            base = project["base"]
            baseline = usable.get(base["node"])
            if baseline is None or baseline["actual"]["npm"] != base["npm"]:
                reasons.append(f'{project["id"]}: configured baseline tool is unavailable or unsupported')
            if candidate and (version(candidate["actual"]["node"]) < version(base["node"]) or
                              version(candidate["actual"]["npm"]) < version(base["npm"])):
                reasons.append(f'{project["id"]}: target would downgrade the declared baseline')
        facts = {"inputs": inputs, "created": today.isoformat(), "expires": expiry.isoformat(), "previous": active_id,
                 "releases": observations, "scope": self.cfg["projects"], "policy": policy, "blockers": reasons}
        campaign_id = fingerprint(facts)
        self.campaign = facts | {"id": campaign_id, "decision": None}
        self.store.save("campaign:" + campaign_id, self.campaign)
        self.store.save("@active", campaign_id)
        if not reasons:
            self.store.save("@usable-mirror", publication)
        return self.campaign | {"mirror": source}

    def current_inputs(self, context):
        if self.campaign is None or self.campaign["id"] != context["campaign"] or not self.campaign["decision"] or (
            self.campaign["decision"]["value"] != "approved"
        ) or (
            not self.campaign["created"] <= self.today().isoformat() <= self.campaign["expires"]
        ):
            return False, {}
        try:
            if self.manifest_digest(*self.raw_inputs()[:2]) != self.campaign["inputs"]:
                return False, {}
        except (OSError, TypeError, ValueError, KeyError):
            return False, {}
        files = self.files(context["project"])
        return migration.revision(files) == context["source_revision"], files

    def files(self, project):
        directory = self.root / "projects" / project["id"]
        need(directory.resolve() == directory, "project must stay inside the installation")
        return migration.snapshot(directory, project["fixture"])

    def context(self, project, files):
        target = self.campaign["releases"]["target"]
        rev = migration.revision(files)
        task = migration.task_id(project, rev, target["actual"])
        return {"task": task, "campaign": self.campaign["id"], "source_revision": rev, "project": project,
                "target": target, "base_support": next(item for item in self.campaign["releases"]["approved"]
                                                     if item["actual"]["node"] == project["base"]["node"]),
                "recipes": self.campaign["policy"]["recipes"],
                "installation": self.cfg["installation"], "plan_expires": self.campaign["expires"]}

    def slot_key(self, task):
        return "slot:" + self.campaign["id"] + ":" + task

    def update(self, task, **fields):
        key = self.slot_key(task)
        slot = self.store.load(key, {"task": task})
        slot.update(fields)
        self.store.save(key, slot)
        return slot

    def approve_pair(self, campaign, decision):
        self.discover()
        self.role("owner")
        need(self.campaign and campaign == self.campaign["id"] and not self.campaign["blockers"],
             "no matching actionable pair plan")
        need(decision in ("approved", "rejected"), "invalid pair decision")
        record = {"value": decision, "owner": self.actor}
        need(self.campaign["decision"] in (None, record), "a different pair decision is already recorded")
        self.campaign["decision"] = record
        self.store.save("campaign:" + campaign, self.campaign)
        return self.campaign

    def scope_waves(self):
        scope = self.campaign["scope"]
        pilot = [project for project in scope if project["pilot"]]
        rest = [project for project in scope if not project["pilot"]]
        size = self.campaign["policy"]["wave_size"]
        return [pilot, *(rest[offset:offset + size] for offset in range(0, len(rest), size))]

    def latest(self, task):
        entries = self.store.load("task:" + task, [])
        return entries[-1] if entries else None

    def matching_delivery(self, context, files):
        project = context["project"]
        target = context["target"]["actual"]
        task = context["task"]
        legacy = migration.task_id(project, context["source_revision"], target, legacy=True)
        for task_id in (task, legacy):
            for entry in reversed(self.store.load("task:" + task_id, [])):
                effect = entry.get("effect") or {}
                receipt = effect.get("receipt")
                if not receipt or receipt["outcome"] != "applied":
                    continue
                if effect["intent"]["target"] != project["team"]:
                    need(task_id == legacy, "recorded recipient differs from the routed task")
                    continue
                if self.campaign["decision"] != {"value": "approved", "owner": self.cfg["roles"]["owner"]}:
                    return None
                accepted = self.inbox.get(effect["intent"]["operation_id"])
                need(accepted and accepted["intent"] == effect["intent"] and
                     self.inbox.applied_receipt(accepted) == receipt, "stored receipt differs from the accepted operation")
                self.require_same_material(context, files, accepted["proposal"], accepted["packet"]["proposal"])
                return effect, accepted["plan"]["campaign"] == context["campaign"]
        return None

    @staticmethod
    def require_same_material(context, files, artifact, proposal):
        plan = artifact["plan"]
        need(plan["installation"] == context["installation"] and
             all(plan["project"][key] == context["project"][key] for key in ("id", "team", "base", "fixture")) and
             plan["source_revision"] == context["source_revision"] and
             plan["target"]["actual"] == context["target"]["actual"],
             "operation differs from the current project or pair")
        migration.require_strategy(context, proposal["strategy"])
        need(encode(artifact) == migration.proposal_artifact(plan, files, proposal),
             "operation patch differs from the current content")

    def _status_for(self, project):
        try:
            files = self.files(project)
            context = self.context(project, files)
        except (OSError, ValueError) as error:
            return {"project": project["id"], "status": "isolated_scope_refused", "reason": str(error)}
        task = context["task"]
        slot = self.store.load(self.slot_key(task), {"task": task, "status": "queued"})
        entry = self.latest(task)
        receipt = entry and (entry.get("effect") or {}).get("receipt")
        try:
            previous = self.matching_delivery(context, files)
        except (OSError, ValueError, KeyError) as error:
            previous = None
            slot = slot | {"status": "delivery_conflict", "reason": str(error)}
        if previous:
            effect, current = previous
            slot = slot | {"status": "delivered" if current else "already_delivered", "effect": effect}
        elif slot["status"] == "delivered":
            slot = slot | {"status": "delivery_conflict", "reason": "delivery checkpoint has no matching operation"}
        elif receipt and receipt["outcome"] == "not_applied":
            effect = entry["effect"]
            if slot.get("retry_of") != effect["intent"]["operation_id"]:
                slot = slot | {"status": "retry_required", "effect": effect}
        return slot | {"project": project["id"], "source_revision": context["source_revision"]}

    def status(self):
        current = self.discover()
        return {"campaign": current, "waves": [] if current["blockers"] else [
            [self._status_for(project) for project in wave] for wave in self.scope_waves()],
                **self.operation_history(),
                "usage": {"unit": "handoffs",
                          "spent": sum(entry["spent"] or 0 for task in self.store.tasks()
                                       for entry in self.store.load("task:" + task)),
                          "pending": sum(entry["spent"] is None for task in self.store.tasks()
                                         for entry in self.store.load("task:" + task))}}

    def stage(self, context, files, proposal):
        task = context["task"]
        artifact = migration.proposal_artifact(context, files, proposal)
        need(decode(artifact)["replacements"], "the pair is already current")
        self.store.save("stage:" + fingerprint(proposal), decode(artifact))
        self.update(task, status="staged", proposal=proposal)
        return artifact

    def resumable(self, task, entry, proposal, spent):
        identity = {key: entry[key] for key in ("request_id", "revision")}
        return self.engine.record(identity | {"schema": 1, "task_id": task, "proposal": proposal}, spent)

    def finish_check(self, task):
        packet = self.engine.verify(task)
        name = {"ready_for_review": "review", "verification_failed": "blocked_candidate",
                "verification_not_run": "empty_check", "verification_error": "blocked_shared",
                "stale": "stale"}[packet["verdict"]]
        self.update(task, status=name, packet_hash=packet["packet_hash"], report=packet.get("report"))
        return packet

    def handle_staged(self, task, slot):
        proposal = slot["proposal"]
        entry = self.latest(task)
        previous = entry and entry["status"] == "awaiting_usage" and entry.get("response")
        need(not previous or previous["proposal"] == proposal, "prior executor usage requires recovery")
        if slot.get("recheck_of") and entry and entry["status"] == "awaiting_response":
            self.resumable(task, entry, proposal, 0)
        elif not entry or entry["status"] not in ("awaiting_usage", "received"):
            request = self.engine.issue(task, 1)
            self.engine.record(request["response_template"] | {"proposal": proposal},
                               int(proposal["strategy"] == "executor"))
        elif entry["status"] == "awaiting_usage":
            self.resumable(task, entry, proposal, int(proposal["strategy"] == "executor"))
        return self.finish_check(task)

    def start(self, project):
        files = self.files(project)
        context = self.context(project, files)
        task = context["task"]
        prior_context = self.store.load("context:" + task)
        entry = self.latest(task)
        if prior_context != context and entry:
            if entry["status"] == "awaiting_usage":
                prior = self.store.load("slot:" + prior_context["campaign"] + ":" + task, {}).get("proposal")
                if not prior or prior["strategy"] == "executor":
                    return self.update(task, status="pending_executor_usage")
                self.resumable(task, entry, prior, 0)
                entry = self.latest(task)
            if entry["status"] in ("received", "verification_error"):
                try:
                    self.engine.verify(task)
                except self.Problem as error:
                    if error.code != "verification_retry_limit":
                        raise
        self.store.save("context:" + task, context)
        slot = self.store.load(self.slot_key(task), {})
        if slot.get("status") == "staged":
            latest = self.latest(task)
            if (latest and not latest.get("effect") and
                    latest.get("packet_hash") != slot.get("recheck_of", "") and
                    latest.get("response", {}).get("proposal") == slot["proposal"] and "packet" in latest):
                packet = latest["packet"]
                return self.update(task, status="review" if packet["verdict"] == "ready_for_review" else
                                   "blocked_shared", packet_hash=packet["packet_hash"], report=packet.get("report"))
            return self.handle_staged(task, slot)
        try:
            evidence = migration.diagnose(self.runner, self.tools, context, files)
        except (OSError, ValueError) as error:
            status = "blocked_shared" if isinstance(error, (Unavailable, OSError)) else "isolated_scope_refused"
            return self.update(task, status=status, reason=str(error))
        baseline = evidence["base"]["result"]
        if baseline != "passed":
            return self.update(task, status={"failed": "baseline_failed", "not_run": "empty_check",
                                           "unavailable": "blocked_shared"}[baseline], observations=evidence)
        target = evidence["target_metadata_only"]
        if target["result"] == "unavailable":
            return self.update(task, status="blocked_shared", observations=evidence)
        self.update(task, observations=evidence)
        if target["result"] == "passed":
            if project["base"] == {key: context["target"]["actual"][key] for key in ("node", "npm")}:
                return self.update(task, status="already_current")
            strategy, edit = "metadata", None
        elif target["failure"] in context["recipes"]:
            strategy = target["failure"]
            edit = migration.source_patch(strategy) if strategy == "util-is-boolean" else None
        elif target["failure"] == "executor" and project["executor"]:
            return self.update(task, status="needs_proposal")
        else:
            return self.update(task, status="blocked_no_executor", failure=target["failure"])
        proposal = {"task": task, "campaign": context["campaign"], "strategy": strategy, "edit": edit}
        self.stage(context, files, proposal)
        return self.handle_staged(task, self.store.load(self.slot_key(task)))

    def pending_receipts(self):
        pending = []
        for task in self.store.tasks():
            effect = self.latest(task).get("effect")
            if effect and effect["receipt"] is None:
                pending.append(effect["intent"])
        return pending

    def wave_frontier(self):
        campaign = self.campaign
        if not campaign or campaign["blockers"]:
            return {"state": "pair_unavailable"}
        if campaign["decision"] is None:
            return {"state": "awaiting_pair_decision"}
        if campaign["decision"] != {"value": "approved", "owner": self.cfg["roles"]["owner"]}:
            return {"state": "pair_rejected"}
        shared_rejections = set()
        waves = self.scope_waves()
        for number, wave in enumerate(waves):
            states = [self._status_for(project) for project in wave]
            position = {"wave": number, "projects": states}
            for item in states:
                issue = item.get("shared_issue") if item["status"] == "blocked_review" else None
                if issue:
                    if issue in shared_rejections:
                        return position | {"state": "shared_failure", "shared_issue": issue}
                    shared_rejections.add(issue)
            if all(item["status"] in TERMINAL for item in states):
                if number == 0 and states[0]["status"] not in ("delivered", "already_delivered"):
                    return position | {"state": "pilot_blocked"}
                continue
            if any(item["status"] == "blocked_shared" for item in states):
                return position | {"state": "shared_failure"}
            return position | {"state": "active"}
        return {"state": "complete", "waves": len(waves), "operations": self.inbox.operations()}

    def wave_admits(self, context, intent):
        if any(pending != intent for pending in self.pending_receipts()) or not self.current_inputs(context)[0]:
            return False
        frontier = self.wave_frontier()
        return frontier["state"] == "active" and any(
            item.get("task") == intent["task_id"] and item["status"] == "approved" and
            item.get("packet_hash") == intent["packet_hash"] for item in frontier["projects"])

    def cycle(self):
        self.registered_role("operator")
        pending = self.pending_receipts()
        if pending:
            for intent in pending:
                try:
                    self.engine.reconcile(intent["task_id"], intent["operation_id"])
                except self.Problem as error:
                    if error.code != "adapter_changed":
                        raise
                    return {"state": "waiting_for_receipt", "pending": self.pending_receipts(), "reason": error.code}
            if self.pending_receipts():
                return {"state": "waiting_for_receipt", "pending": self.pending_receipts()}
        current = self.discover()
        self.role("operator")
        frontier = self.wave_frontier()
        if frontier["state"] in ("pair_unavailable", "awaiting_pair_decision", "pair_rejected"):
            return frontier | {"campaign": current}
        if frontier["state"] != "active":
            return frontier
        number = frontier["wave"]
        wave = self.scope_waves()[number]
        progressed = False
        for project, state in zip(wave, frontier["projects"], strict=True):
            if state["status"] in ("queued", "staged"):
                self.start(project)
                progressed = True
                state = self._status_for(project)
            if state["status"] == "review" and current["policy"]["review_mode"] == "automatic":
                state = self.automatic_review(state["task"])
                progressed = True
            if state["status"] == "approved":
                result = self.deliver(state["task"], state["packet_hash"], discover=False)
                progressed = True
                if not result["receipt"] or result["receipt"]["outcome"] == "not_applied":
                    break
            if self._status_for(project)["status"] == "blocked_shared":
                break
        return {"state": "advanced" if progressed else "waiting", "wave": number,
                "projects": [self._status_for(project) for project in wave]}

    def require_current_task(self, task):
        context = self.store.load("context:" + task)
        need(context is not None, "unknown migration task")
        current, files = self.current_inputs(context)
        need(current, "the task scope, source revision or approval is stale")
        return context, files

    def review(self, task, packet_hash=None, decision=None, shared_issue=None):
        self.discover()
        self.role("reviewer")
        self.require_current_task(task)
        if shared_issue is not None:
            need(decision == "rejected", "only a rejection can identify a shared issue")
            identifier(shared_issue)
        if decision is None:
            packet = self.engine.review(task)
            return {"packet": packet, "artifact": decode(self.engine.adapter.artifact(packet["proposal"]))}
        need(decision in ("approved", "rejected"), "invalid project decision")
        return self.record_review(task, packet_hash, decision, self.actor, shared_issue=shared_issue)

    def record_review(self, task, packet_hash, decision, principal, *, shared_issue=None):
        # A replay repairs a crash between the Engine decision and the reviewer checkpoint.
        entry = self.latest(task)
        need(entry and entry.get("packet_hash") == packet_hash, "decision requires the exact current packet")
        slot = self.store.load(self.slot_key(task), {})
        need(not self.store.load("review-refusal:" + str(packet_hash)) and not (
            slot.get("status") == "review_required" and slot.get("reason") == REVIEW_SOURCE_MISMATCH),
            "a refused packet requires a fresh check")
        reviewer = self.review_record(entry["packet"], decision, principal)
        if shared_issue is not None:
            reviewer["shared_issue"] = shared_issue
        need(not self.store.load("review:" + str(packet_hash)) or
             self.store.load("review:" + str(packet_hash)) == reviewer, "another reviewer decision is recorded")
        packet = self.engine.review(task, decision=decision, packet_hash=packet_hash)
        self.store.save("review:" + packet_hash, reviewer)
        self.update(task, status="approved" if decision == "approved" else "blocked_review", packet_hash=packet_hash,
                    shared_issue=shared_issue)
        return packet

    @staticmethod
    def review_record(packet, decision, principal):
        return {"reviewer": principal, "decision": decision, **{
            key: packet[key] for key in ("packet_hash", "artifact_hash", "verification_hash")}}

    def automatic_review(self, task):
        self.require_current_task(task)
        packet = self.latest(task)["packet"]
        if packet["proposal"]["strategy"] == "executor":
            return self.update(task, status="review_required", reason="executor changes require an authorized reviewer")
        request = {"campaign": self.campaign, "packet": packet,
                   "artifact": decode(self.engine.adapter.artifact(packet["proposal"]))}
        with self.runner.workspace({}) as work:
            env = {"HOME": str(work / "home"), "TMPDIR": str(work / "tmp"), "PATH": "/usr/bin:/bin",
                   "XDG_CACHE_HOME": str(work / "cache"), "LC_ALL": "C"}
            try:
                result = subprocess.run([sys.executable, "-IB", str(HERE / "reviewer.py"), str(self.root), str(work)],
                                        input=encode(request), capture_output=True, env=env, cwd=work,
                                        timeout=120, check=True)
                decision = decode(result.stdout)
            except (OSError, ValueError, subprocess.SubprocessError):
                return self.update(task, status="blocked_shared", reason="independent reviewer unavailable")
        if "unavailable" in decision:
            return self.update(task, status="blocked_shared", reason=decision["unavailable"])
        if decision != self.review_record(packet, "approved", AUTO_REVIEWER):
            reason = decision.get("refused", "independent review did not match")
            slot = self.store.load(self.slot_key(task))
            recheckable = reason == REVIEW_SOURCE_MISMATCH and not slot.get("recheck_of")
            self.store.save("review-refusal:" + packet["packet_hash"], {
                "reviewer": AUTO_REVIEWER, "reason": reason, "packet_hash": packet["packet_hash"]})
            return self.update(task, status="review_required", reason=reason, recheckable=recheckable)
        self.record_review(task, packet["packet_hash"], "approved", AUTO_REVIEWER)
        return self.store.load(self.slot_key(task))

    def deliver(self, task, packet_hash, *, discover=True):
        if discover:
            self.discover()
        self.role("operator")
        context, _ = self.require_current_task(task)
        result = self.engine.send(task, packet_hash, context["project"]["team"])
        if result["receipt"]:
            self.update(task, status="delivered" if result["receipt"]["outcome"] == "applied" else "retry_required")
        return result

    def issue_proposal(self, task):
        self.discover()
        self.role("executor")
        _, files = self.require_current_task(task)
        slot = self.store.load(self.slot_key(task))
        latest = self.latest(task)
        need(slot["status"] == "needs_proposal" and (latest is None or
             latest["status"] not in ("awaiting_usage", "received")), "no new executor request is available")
        request = self.engine.issue(task, 1)
        return request | {"handoff": request["handoff"] | {
            "observations": slot["observations"], "source": files["index.cjs"].decode(),
            "proposal_shape": {"task": task, "campaign": self.campaign["id"], "strategy": "executor",
                               "edit": {"path": "index.cjs", "old": "<expression>", "new": "<expression>"}}}}

    def request_status(self, task):
        self.discover()
        need(self.actor in (self.cfg["roles"]["operator"], self.cfg["roles"]["executor"]),
             "operator or executor principal required")
        return self.engine.status(task)

    def record_proposal(self, response):
        self.discover()
        self.role("executor")
        object_keys(response, ("schema", "task_id", "request_id", "revision", "proposal"))
        task = response["task_id"]
        need(isinstance(task, str), "invalid executor task")
        entry = self.latest(task)
        need(entry and type(response["schema"]) is int and response["schema"] == 1 and
             all(response[key] == entry[key] for key in ("request_id", "revision")), "response does not match a request")
        if entry["spent"] is not None:
            need(entry["response"] == response, "replay must use the original response")
            return entry.get("packet") or {"status": entry["status"], "spent": entry["spent"]}
        choice = response["proposal"]
        if choice is None:
            result = self.engine.record(response, 1)
            context = self.store.load("context:" + task)
            return self.update(task, status="blocked_no_executor" if context["campaign"] == self.campaign["id"]
                               else "queued", usage=result)
        context, files = self.require_current_task(task)
        need(choice == {"task": task, "campaign": context["campaign"], "strategy": "executor",
                        "edit": migration.source_patch("util-is-number")} and context["project"]["executor"],
             "the proposed edit is outside the reviewed surface")
        self.stage(context, files, choice)
        self.engine.record(response, 1)
        return self.finish_check(task)

    def cancel_undispatched(self, task, request):
        self.registered_role("operator")
        entry = self.latest(task)
        need(entry and entry["request_id"] == request and entry["status"] == "awaiting_usage" and
             entry.get("response") is None, "no matching unused executor request")
        context = self.store.load("context:" + task)
        slot = self.store.load("slot:" + context["campaign"] + ":" + task)
        need(slot and slot["status"] == "needs_proposal", "only an unused executor request can be cancelled")
        self.resumable(task, entry, None, 0)
        self.store.save("slot:" + context["campaign"] + ":" + task, slot | {"status": "blocked_no_executor"})
        active = self.store.load("@active")
        if active != context["campaign"]:
            newer_key = "slot:" + active + ":" + task
            newer = self.store.load(newer_key, {"task": task})
            self.store.save(newer_key, newer | {"status": "queued"})
        return {"status": "interrupted", "spent": 0}

    def retry_declined(self, task, operation):
        need(self.campaign and self.campaign["decision"] == {"value": "approved", "owner": self.cfg["roles"]["owner"]},
             "retry requires a current approved campaign")
        result = {"task": task, "retry_of": operation, "status": "retry_scheduled"}
        if self.store.load(self.slot_key(task), {}).get("retry_of") == operation:
            return result
        need(not self.pending_receipts(), "reconcile unresolved operations before retrying")
        frontier = self.wave_frontier()
        need(frontier["state"] == "active", "retry requires an eligible wave")
        item = next((item for item in frontier["projects"] if item.get("task") == task), None)
        need(item and item["status"] == "retry_required", "retry requires the declined task in the eligible wave")
        effect = item["effect"]
        intent = effect["intent"]
        need(intent["operation_id"] == operation and self.inbox.lookup(intent) == effect["receipt"],
             "retry requires confirmed absence of the exact declined operation")
        project = next(project for project in self.campaign["scope"] if project["id"] == item["project"])
        files = self.files(project)
        context = self.context(project, files)
        proposal = self.latest(task)["packet"]["proposal"]
        artifact = self.engine.adapter.artifact(proposal)
        need(context["task"] == task and sha(artifact) == intent["artifact_hash"], "declined artifact changed")
        self.require_same_material(context, files, decode(artifact), proposal)
        self.update(task, status="queued", retry_of=operation)
        return result

    def retry(self, task, operation=None):
        self.discover()
        self.role("operator")
        if operation is not None:
            return self.retry_declined(task, operation)
        self.require_current_task(task)
        slot = self.store.load(self.slot_key(task))
        need(slot["status"] == "blocked_shared", "retry requires a shared check failure or a declined operation ID")
        entry = self.latest(task)
        if entry and entry["status"] == "verification_error":
            return self.finish_check(task)
        if entry and not entry.get("effect") and entry["status"] in ("ready_for_review", "approved"):
            return self.update(task, status="review")
        return self.update(task, status="queued")

    def recheck(self, campaign, task, packet_hash):
        self.discover()
        self.role("operator")
        need(self.campaign and self.campaign["id"] == campaign and self.cfg["policy"]["review_mode"] == "automatic",
             "stale_campaign")
        need(not self.pending_receipts(), "node_recheck_unavailable")
        frontier = self.wave_frontier()
        need(frontier["state"] == "active", "node_recheck_unavailable")
        item = next((item for item in frontier["projects"] if item.get("task") == task), None)
        need(item and item["status"] == "review_required" and not item.get("recheck_of") and
             item["packet_hash"] == packet_hash, "node_recheck_unavailable")
        entry = self.latest(task)
        note = self.store.load("review-refusal:" + packet_hash)
        # Older exercises recorded this refusal in the slot alone.
        need(item.get("reason") == REVIEW_SOURCE_MISMATCH and
             (not note or note["reason"] == REVIEW_SOURCE_MISMATCH) and entry and
             entry["status"] == "ready_for_review" and entry["packet_hash"] == packet_hash and
             not entry.get("effect") and not self.store.load("review:" + packet_hash), "node_recheck_unavailable")
        context, files = self.require_current_task(task)
        packet = entry["packet"]
        artifact = self.engine.adapter.artifact(packet["proposal"])
        need(sha(artifact) == packet["artifact_hash"], "node_recheck_unavailable")
        material = decode(artifact)
        need(material["plan"] == context and packet["proposal"]["campaign"] == campaign, "node_recheck_unavailable")
        self.require_same_material(context, files, material, packet["proposal"])
        if not note:
            self.store.save("review-refusal:" + packet_hash, {
                "reviewer": AUTO_REVIEWER, "reason": item["reason"], "packet_hash": packet_hash})
        self.update(task, status="staged", recheck_of=packet_hash, recheckable=False, reason=None, packet_hash=None)
        return {"status": "recheck_scheduled", "task": task, "prior_packet_hash": packet_hash}

    def dispatch(self, action, payload, *, actor):
        """JSON-shaped entry point for a trusted browser host, CLI or local loop."""
        name, required, optional = ACTIONS.get(action, (None, (), ()))
        need(name is not None, "unknown migration action")
        object_keys(payload, required, optional)
        with self.store.guard("service.lock"):
            self.actor = identifier(actor)
            if action != "select":
                enrollment = self.store.load("@installation")
                need(enrollment and self.actor in enrollment["roles"].values(), "registered principal required")
            return getattr(self, name)(**payload)


ACTIONS = {
    "select": ("select", (), ()),
    "discover": ("discover", (), ()),
    "decide-pair": ("approve_pair", ("campaign", "decision"), ()),
    "status": ("status", (), ()),
    "cycle": ("cycle", (), ()),
    "review": ("review", ("task",), ("packet_hash", "decision", "shared_issue")),
    "deliver": ("deliver", ("task", "packet_hash"), ()),
    "reconcile": ("reconcile", ("task", "operation"), ()),
    "reconcile-pending": ("reconcile_pending", ("task", "operation"), ()),
    "handoff": ("handoff", ("operation",), ()),
    "operations": ("operations", (), ()),
    "issue-proposal": ("issue_proposal", ("task",), ()),
    "request-status": ("request_status", ("task",), ()),
    "record-proposal": ("record_proposal", ("response",), ()),
    "cancel-undispatched": ("cancel_undispatched", ("task", "request"), ()),
    "retry": ("retry", ("task",), ("operation",)),
    "recheck": ("recheck", ("campaign", "task", "packet_hash"), ()),
}
