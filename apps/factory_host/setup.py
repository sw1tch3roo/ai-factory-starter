"""Trusted instance configuration and the Starter routing adapter."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import fcntl
import hashlib
from http.client import HTTPException
import io
import json
from pathlib import Path
import shutil
import sqlite3
import stat
from types import ModuleType
from urllib.parse import urlsplit

from apps.factory_sessions.agents import Agent
from apps.factory_sessions.protocols import Chat, Failure, FRAME_LIMIT, OllamaInventory, Result, json_read, loopback, usage
from apps.factory_sessions.service import Installation, Role, Route, key


SOURCE = Path(__file__).resolve().parents[2]
DATA = "product/data/routes.json"
APPROVED = SOURCE.parent / "approved"
BOOT_SHA = "5f6aeecea243a2a80baf5b1d3f9b8e13ba701560bb4d913218ff769f85c3dfa7"
RELEASE_SHA = "84be7155fa3839a25eb655d462223f54be41455118cab975ba68464a575af628"
LOCAL_FILES = {"@approved/factory.py": ("factory.py", BOOT_SHA),
               "@approved/factory-1.0.1.pyz": ("factory-1.0.1.pyz", RELEASE_SHA)}


def dump(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def checked(path, digest, limit):
    with Path(path).open("rb") as file:
        body = file.read(limit + 1)
    if len(body) > limit or sha(body) != digest:
        raise ValueError("approved file digest mismatch")
    return body


def entry(root, name):
    if not isinstance(name, str) or Path(name).is_absolute():
        raise ValueError("expected an instance-relative path")
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("path outside instance")
    return path


def load_module(path, digest, name):
    import sys

    source = checked(path, digest, 256 * 1024)
    module = ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module
    try:
        exec(compile(source, str(path), "exec"), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def read_json(path, limit=64 * 1024):
    with path.open("rb") as file:
        body = file.read(limit + 1)
    if len(body) > limit:
        raise ValueError("configuration too large")
    return json_read(body)


def load(root, expected=None):
    path = entry(root, "host.json")
    if path.stat().st_mode & 0o077:
        raise ValueError("host.json must be private to the owner")
    with path.open("rb") as source:
        raw = source.read(64 * 1024 + 1)
    digest = sha(raw)
    if len(raw) > 64 * 1024 or expected is not None and expected != digest:
        raise ValueError("private host configuration changed")
    config = json_read(raw)
    if not config.get("installations") or not config.get("releases") or not config.get("permissions"):
        raise ValueError("missing approved installations, releases or permissions")
    stores = []
    for name, spec in config["installations"].items():
        key(name)
        key(spec["release"])
        if spec["release"] not in config["releases"]:
            raise ValueError("unknown initial release")
        stores.append(entry(root, spec["directory"]))
    if len(set(stores)) != len(stores):
        raise ValueError("installations must have independent directories")
    for label, release in config["releases"].items():
        key(label)
        for item in (config["bootstrap"], release):
            if item["path"] in LOCAL_FILES:
                filename, expected = LOCAL_FILES[item["path"]]
                if item["sha256"] != expected:
                    raise ValueError("unapproved local release")
                item["path"] = str((APPROVED / filename).resolve())
            if not Path(item["path"]).is_absolute() or len(item["sha256"]) != 64:
                raise ValueError("provide approved absolute release paths and SHA-256 digests")
    return config, digest


class Store:
    """Owner-private checkpoints for the approved Engine contract."""

    def __init__(self, path):
        self.path = path
        with self.locked():
            self.db.execute("CREATE TABLE IF NOT EXISTS checkpoints (name TEXT PRIMARY KEY, body TEXT)")
            self.db.commit()

    @contextmanager
    def locked(self):
        with self.path.with_suffix(".lock").open("ab") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            with closing(sqlite3.connect(self.path)) as db:
                self.db = db
                try:
                    yield self
                finally:
                    self.db = None

    def read(self, name, default=None):
        row = self.db.execute("SELECT body FROM checkpoints WHERE name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def save(self, name, body):
        self.db.execute("INSERT OR REPLACE INTO checkpoints VALUES (?, ?)", (name, dump(body)))
        self.db.commit()

    def pin(self):
        return self.read("@pin")

    def save_pin(self, pin):
        self.save("@pin", pin)

    def attempts(self, task):
        return self.read(task, [])

    def save_attempts(self, task, attempts):
        self.save(task, attempts)

    def task_ids(self):
        return [name for (name,) in self.db.execute("SELECT name FROM checkpoints WHERE name NOT LIKE '@%'")]


class Starter:
    """Use the Starter task, input files, check scenario and trusted observer."""

    def __init__(self, directory, store):
        self.directory = directory
        self.store = store
        product = directory / "product"
        self.config = read_json(product / "factory.json")
        self.tasks = tuple(key(task) for task in self.config["tasks"])
        self.verifier = __import__("seed.product.verify", fromlist=["observe"])
        self.sources = (Path(self.verifier.__file__).resolve(),)

    def plan(self, task):
        if task not in self.tasks:
            raise Failure("unknown_task")
        definition = read_json(entry(self.directory, f"product/tasks/{task}.json"))
        scenario = read_json(entry(self.directory, f"product/checks/{task}.json"))
        routes = read_json(entry(self.directory, DATA))
        edit = self.store.read("@criterion:" + task)
        legacy_goal = edit is None and self.store.read("@goal:" + task) is not None
        defect = scenario["defect"]
        allowed = sorted(self.verifier.QUEUES - {defect["before"]})
        expected = defect["after"]
        valid_edit = True
        if edit is not None:
            valid_edit = (isinstance(edit, dict) and set(edit) == {"number", "queue"}
                          and type(edit["number"]) is int and edit["number"] > 0)
            expected = edit["queue"] if valid_edit else None
        confirmed = (valid_edit and not legacy_goal and isinstance(expected, str) and expected in allowed
                     and defect["input"] != "default" and defect["input"] in routes)
        criterion = {"kind": "route_queue", "topic": defect["input"],
                     "queue": expected if isinstance(expected, str) else None,
                     "before": defect["before"], "preserve_other_routes": True,
                     "allowed_queues": allowed, "confirmed": confirmed}
        snapshot = {"routes": routes, "scenario": scenario, "definition": definition,
                    "edit": edit, "criterion": criterion}
        version = sha(dump(snapshot).encode())
        limits = self.config["limits"]
        goal = f"Set {defect['input']} to {expected}. Preserve every other entry and the default queue."
        return {"input_version": version, "inputs": {"starter": dump(snapshot).encode()},
                "handoff": {"goal": goal, "routes": routes, "artifact_format": "routing-table",
                            "criterion": criterion},
                "admission": definition["admission"] if confirmed else "deny",
                "limits": {name: limits[name] for name in ("spend", "attempts", "spend_unit")}}

    def edit(self, task, criterion):
        current = self.plan(task)["handoff"]["criterion"]
        if (not isinstance(criterion, dict) or set(criterion) != {"kind", "queue"}
                or criterion["kind"] != "route_queue" or criterion["queue"] not in current["allowed_queues"]):
            raise Failure("invalid_criterion")
        if current["topic"] == "default" or criterion["queue"] == current["before"]:
            raise Failure("invalid_criterion")
        old = self.store.read("@criterion:" + task)
        number = old.get("number") if isinstance(old, dict) else None
        number = number if type(number) is int and number > 0 else 0
        self.store.save("@criterion:" + task, {"number": number + 1, "queue": criterion["queue"]})

    def artifact(self, proposal):
        return dump(proposal).encode()

    def verify(self, task, plan, proposal, artifact):
        snapshot = json_read(plan["inputs"]["starter"])
        scenario = snapshot["scenario"]
        baseline = snapshot["routes"]
        criterion = snapshot["criterion"]
        topic, expected = criterion["topic"], criterion["queue"]
        try:
            routes = json_read(artifact)
            if not isinstance(routes, dict):
                raise ValueError("expected a routing table")
            control = scenario["control"]
            before = self.verifier.observe(baseline, topic)
            after = self.verifier.observe(routes, topic)
            baseline_control = self.verifier.observe(baseline, control["input"])
            candidate_control = self.verifier.observe(routes, control["input"])
        except (ValueError, Failure):
            return {"outcome": "rejected", "evidence": {"check": "invalid_routing_table"}}
        preserved = {key: queue for key, queue in routes.items() if key != topic} == {
            key: queue for key, queue in baseline.items() if key != topic}
        passed = (criterion["confirmed"] and topic != "default" and topic in baseline and topic in routes
                  and expected in self.verifier.QUEUES and expected != before and before == criterion["before"]
                  and baseline_control == candidate_control == control["expected"] and after == expected and preserved)
        return {"outcome": "passed" if passed else "rejected",
                "evidence": {"topic": topic, "before": before, "expected": expected, "after": after,
                             "baseline_control": baseline_control, "control": candidate_control,
                             "other_routes_preserved": preserved}}


@dataclass(frozen=True)
class LocalOllama(Chat):
    observed: dict = field(default_factory=dict, init=False, repr=False)

    def request(self, path, payload, headers, deadline, stream, consume):
        def capture(response):
            raw = response.read(FRAME_LIMIT + 1)
            inventory = consume(io.BytesIO(raw))
            for item in json_read(raw)["models"]:
                for name in (item.get("name"), item.get("model")):
                    if isinstance(name, str) and name in inventory.local_models:
                        value = item.get("size")
                        self.observed[name] = value if type(value) is int and value >= 0 else None
            return inventory

        return super().request(path, payload, headers, deadline, stream, capture if path == "/api/tags" else consume)


def bridge(root, name, spec):
    approved = spec.get("bridge")
    if approved is None:
        return None
    return load_module(entry(root, approved["path"]), approved["sha256"], "approved_host_" + name)


class StarterDemo(Chat):
    """A fixed local exercise using the normal handoff and verification."""

    def __post_init__(self):
        pass

    @property
    def capabilities(self):
        return {"queue", "structured_output", "handoff_budget"}

    def run(self, route, prompt, limit, stream, controls, **options):
        request = json_read(prompt)
        if stream.structured:
            handoff = request.get("handoff", {})
            criterion = handoff.get("criterion", {})
            if (handoff.get("artifact_format") != "routing-table" or criterion.get("topic") != "return"
                    or criterion.get("queue") != "returns" or criterion.get("confirmed") is not True):
                raise Failure("demo_unsupported")
            answer = dump(request["response_template"] | {"proposal": handoff["routes"] | {"return": "returns"}})
        elif "return" in request.get("message", "").casefold():
            answer = "Send returns to the returns queue. Keep billing and the default queue as they are."
        else:
            answer = "This demo can help with return routing. Other tasks need an approved executor."
        stream.emit("dispatching", {})
        stream.emit("delivered", {})
        stream.text(answer)
        return Result("completed", usage())


def setup_sessions(spec, module, directory, *, allow_unavailable=False):
    registry = module.connections(directory) if module and hasattr(module, "connections") else {}
    for name, config in spec.get("http", {}).items():
        if config == {"kind": "starter_demo"} and name not in registry:
            registry[name] = StarterDemo("demo", "http://127.0.0.1")
            continue
        if "fixture" in config:
            from .local_registration import DEMO_CONNECTION, WizardDemo

            if config != DEMO_CONNECTION or name in registry:
                raise ValueError("invalid scripted wizard connection")
            registry[name] = WizardDemo("scripted-demo", "http://127.0.0.1")
            continue
        endpoint = urlsplit(config["url"])
        if not endpoint.hostname or not loopback(endpoint.hostname):
            raise ValueError("only numeric loopback transport is enabled")
        if name in registry:
            raise ValueError("duplicate approved connection")
        kind = config["kind"]
        cls = LocalOllama if kind == "ollama" else Chat
        registry[name] = cls(kind, config["url"], timeout=config["timeout"],
                             offline_ollama=config.get("offline_ollama", False))
    inventories, public = {}, {}
    for name, connection in registry.items():
        if isinstance(connection, Chat) and not loopback(urlsplit(connection.url).hostname or ""):
            raise ValueError("only numeric loopback transport is enabled")
        if not isinstance(connection, (Chat, Agent)):
            raise ValueError("unsupported approved connection")
        if isinstance(connection, Chat) and connection.kind == "ollama":
            try:
                snapshot = connection.inventory()
            except (Failure, OSError, HTTPException):
                if not allow_unavailable:
                    raise
                # An empty bound inventory prevents fallback discovery on a later turn.
                snapshot = OllamaInventory(connection, frozenset())
            inventories[name] = snapshot
            allowed = {route["model"] for route in spec["routes"].values() if route["connection"] == name}
            public[name] = {}
            for model in sorted(allowed):
                try:
                    connection.check_local_model(model, None, snapshot)
                except Failure:
                    continue
                public[name][model] = connection.observed.get(model) if isinstance(connection, LocalOllama) else None
    installation = Installation(
        registry, {name: Route(**route) for name, route in spec["routes"].items()}, spec["default_route"],
        {name: Role(tuple(role["routes"]), role.get("default"), frozenset(role.get("requires", ())))
         for name, role in spec["roles"].items()},
    )
    if set(spec["policy"]) != set(installation.roles):
        raise ValueError("each role needs an explicit policy")
    for name, policy in spec["policy"].items():
        if policy.get("factory"):
            unit = policy["spend_unit"]
            capability = {"tokens": "token_budget", "handoffs": "handoff_budget"}.get(unit)
            if capability not in installation.roles[name].requires:
                raise ValueError("Factory roles must require enforcement for their exact spend unit")
    return installation, inventories, public


def init_instance(root, bootstrap, bootstrap_sha, release, release_sha, endpoint, *, node_tools=None, demo=False):
    if not demo and not loopback(urlsplit(endpoint).hostname or ""):
        raise ValueError("provide an explicit numeric loopback fixture endpoint")
    Path(bootstrap).resolve(strict=True)
    Path(release).resolve(strict=True)
    root.mkdir(mode=0o700)
    directory = root / "routes"
    directory.mkdir(mode=0o700)
    shutil.copytree(SOURCE / "seed/product", directory / "product")
    product = directory / "product"
    conf = read_json(product / "factory.json")
    if not demo:
        conf["tasks"].append("route-control")
    (product / "factory.json").write_text(dump(conf))
    extra = read_json(product / "tasks/route-return.json") | {"id": "route-control"}
    (product / "tasks/route-control.json").write_text(dump(extra))
    shutil.copyfile(product / "checks/route-return.json", product / "checks/route-control.json")
    from .wizard import ACTIONS

    config = {
        "wizard": ["routes"],
        "bootstrap": {"path": str(Path(bootstrap).resolve()), "sha256": bootstrap_sha},
        "releases": {"accepted": {"path": str(Path(release).resolve()), "sha256": release_sha}},
        "permissions": ["open", "submit", "interrupt", "revoke", "route", "close", "pause", "resume", "settings",
                        "edit", "inspect", "review", "release", "recover", "input", *sorted(ACTIONS)],
        "installations": {"routes": {
            "directory": "routes", "release": "accepted", "default_route": "fixture",
            "http": {"fixture": {"url": endpoint, "kind": "ollama", "offline_ollama": True, "timeout": 10}},
            "routes": {"fixture": {"connection": "fixture", "model": "starter:local"}},
            "roles": {"author": {"routes": ["fixture"], "requires": ["structured_output", "handoff_budget"]},
                      "conversation": {"routes": ["fixture"]}},
            "policy": {"author": {"submit": True, "factory": True, "spend_unit": "handoffs", "reserve": 1},
                       "conversation": {"submit": True, "factory": False}},
            "review": True,
        }},
    }
    if demo:
        config["permissions"].append("continue_draft")
        config["bootstrap"]["path"] = "@approved/factory.py"
        config["releases"]["accepted"]["path"] = "@approved/factory-1.0.1.pyz"
        spec = config["installations"]["routes"]
        spec["http"]["fixture"] = {"kind": "starter_demo"}
        spec["routes"]["fixture"]["model"] = "starter-demo"
    if node_tools:
        from .ready import CREATE, NODE_ACTIONS

        config["node_demo"] = [str(path.absolute()) for path in node_tools]
        config["permissions"].extend(sorted(NODE_ACTIONS | {CREATE}))
    fd = (root / "host.json").open("x")
    with fd:
        (root / "host.json").chmod(stat.S_IRUSR | stat.S_IWUSR)
        fd.write(dump(config) + "\n")
