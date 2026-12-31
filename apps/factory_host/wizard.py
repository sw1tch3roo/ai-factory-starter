"""Owner-directed setup using only approved local routes and built-in adapters."""

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import secrets
import shutil
import stat
from tempfile import mkdtemp
from threading import RLock

from apps.factory_sessions.protocols import Failure
from apps.factory_sessions.service import Address, key
from .rules import Rules, validate_draft
from .setup import SOURCE, dump, json_read, sha


ACTIONS = {"wizard_create", "wizard_edit", "wizard_trial", "wizard_interrupt",
           "wizard_check", "wizard_approve", "wizard_activate", "wizard_revoke"}
REQUIRES = ("structured_output", "handoff_budget")
RIGHTS = ["one_reserved_handoff_per_turn", "bounded_amount_data", "local_model"]
STARTER_RIGHTS = ["one_reserved_handoff_per_turn", "starter_routing_data", "local_model"]
MAX_DRAFTS = 12
STARTUP_FILES = frozenset(
    ("engine.lock", "engine.sqlite", "sessions.sqlite", "sessions.sqlite.lock",
     "engine.sqlite-journal", "sessions.sqlite-journal",
     "engine.sqlite-wal", "engine.sqlite-shm", "sessions.sqlite-wal", "sessions.sqlite-shm")
)


class Wizard:
    def __init__(self, host):
        self.host = host
        self.templates = tuple(host.config.get("wizard", ()))
        if len(set(self.templates)) != len(self.templates) or any(
                name not in host.config["installations"] for name in self.templates):
            raise ValueError("unknown wizard template")
        self.trials = {}
        self.unavailable = {}
        self.lock = RLock()

    def rows(self):
        with self.host.journal.changed:
            return [json_read(raw) for (raw,) in self.host.journal.db.execute(
                "SELECT body FROM drafts ORDER BY id").fetchall()]

    def save(self, row, action):
        with self.host.journal.transaction():
            self.host.journal.db.execute("INSERT OR REPLACE INTO drafts VALUES (?, ?)", (row["id"], dump(row)))
            self.host.journal.event(row["template"], "wizard_changed",
                                    {"draft": row["id"], "revision": row["revision"], "stage": row["stage"],
                                     "action": action, "console_owner": row.get("console_owner")})

    def authorized_routes(self, project):
        spec = project.spec
        # Wizard profiles are deliberately narrower than registered controllers.
        if "bridge" in spec or not spec["policy"].get("author", {}).get("factory"):
            return []
        catalog = project.service.catalog(project.name)
        configured = spec.get("http", {})
        allowed = spec["roles"]["author"]["routes"]
        return sorted(name for name, route in spec["routes"].items()
                      if name in allowed and route["connection"] in configured
                      and configured[route["connection"]]["kind"] == "ollama"
                      and configured[route["connection"]].get("offline_ollama") is True
                      and spec["policy"]["author"]["spend_unit"] == "handoffs"
                      and set(REQUIRES) <= set(catalog["routes"][name]["capabilities"]))

    def routes(self, project):
        authorized = self.authorized_routes(project)
        if not authorized:
            return []
        control = self.host.journal.project(project.name)
        choices = project.options.route_choices(control, "author")
        return [name for name in authorized if choices[name]["available"]]

    def public(self, row):
        visible = {k: v for k, v in row.items() if k not in ("activation_intent", "console_owner")}
        if intent := row.get("activation_intent"):
            visible["activation"] = {"status": "active" if row["stage"] == "active" else "prepared",
                                     "installation": intent["installation"], "revision": intent["revision"],
                                     "hash": intent["approval"], "directory": intent["directory"]}
        if unavailable := self.unavailable.get(row["id"]):
            visible["unavailable"] = unavailable
        return visible

    def state(self, owner=None):
        rows = self.rows()
        templates = []
        for name in self.templates:
            if not self.host.journal.permits_installation(owner, name):
                continue
            project = self.host.installations[name]
            routes = self.routes(project)
            templates.append({"id": name, "adapters": ["starter", "amount_rule"],
                              "roles": ["author", "reviewer", "generator"], "routes": routes,
                              "route_options": {route: project.options.catalog["routes"][route] for route in routes},
                              "releases": list(self.host.config["releases"])})
        return {"templates": templates, "ready": self.host.ready.catalog([template["id"] for template in templates], owner),
                "capacity": {"limit": MAX_DRAFTS, "used": len(rows), "remaining": MAX_DRAFTS - len(rows)},
                "drafts": [self.public(row) for row in rows if row.get("console_owner") in (None, owner)]}

    def load_projects(self):
        for row in self.rows():
            try:
                if row["stage"] == "active":
                    self.host.installations[row["installation"]] = self.project(row, active=True)
                elif row.get("address"):
                    self.trials[row["id"]] = self.project(row)
            except (OSError, ValueError, Failure):
                self.unavailable[row["id"]] = "managed_project_unavailable"

    @staticmethod
    def installation_dir(row):
        return f'managed-{row["installation"]}-r{row["revision"]}'

    @staticmethod
    def product_tree(product):
        if product.is_symlink() or not product.is_dir():
            raise Failure("activation_directory_changed")
        files = {".": [stat.S_IMODE(product.stat().st_mode), None]}
        for path in sorted(product.rglob("*")):
            info = path.lstat()
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISDIR(info.st_mode):
                files[path.relative_to(product).as_posix()] = [mode, None]
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 64 * 1024:
                files[path.relative_to(product).as_posix()] = [mode, sha(path.read_bytes())]
            else:
                raise Failure("activation_directory_changed")
        return files

    @classmethod
    def product_hash(cls, root):
        return sha(dump(cls.product_tree(root / "product")).encode())

    def product_preview(self, row, trial, source, *, save):
        if row["adapter"] == "starter":
            seed = SOURCE / "seed/product"
            expected = self.product_tree(seed)
            files = [{"path": "product/" + name, "content": (seed / name).read_bytes().decode("utf-8")}
                     for name, (_, digest) in expected.items() if digest is not None]
            actual = self.product_tree(trial.product)
            if actual != expected:
                raise Failure("stale_draft_proof")
        else:
            content = dump(source) + "\n"
            self.check_draft_source(row, trial, {"source": source}, save=save)
            actual = self.product_tree(trial.product)
            if actual != {".": [0o700, None], "adapter.json": [0o600, sha(content.encode())]}:
                raise Failure("stale_draft_proof")
            files = [{"path": "product/adapter.json", "content": content}]
        # Consent covers what write_product creates. File modes are handled by the
        # prepared-directory guard while the public preview is paths and bytes.
        return files

    def prepare_activation(self, row):
        # Only the journal can authorize reuse. An interrupted build before this
        # commit leaves an unclaimed directory, which a retry never adopts.
        prefix = self.installation_dir(row)
        root = Path(mkdtemp(prefix=prefix + "-", dir=self.host.root))
        self.write_product(row, root, active=True)
        product = root / "product"
        actual = {"product/" + name: digest for name, (_, digest) in self.product_tree(product).items()
                   if digest is not None }
        expected = {item["path"]: sha(item["content"].encode()) for item in row["proof"]["product_files"]}
        if actual != expected:
            raise Failure("stale_draft_proof")
        info = root.stat()
        row["activation_intent"] = {
            "installation": row["installation"], "revision": row["revision"], "approval": row["approval"],
            "directory": root.name, "device": info.st_dev, "inode": info.st_ino,
            "product_hash": self.product_hash(root),
        }
        self.save(row, "wizard_activate_prepared")

    def activation_directory(self, row):
        intent = row["activation_intent"]
        name = intent["directory"]
        prefix = self.installation_dir(row) + "-"
        if (not name.startswith(prefix) or "/" in name
                or any(intent[field] != row[field] for field in ("installation", "revision", "approval"))):
            raise Failure("activation_directory_changed")
        root = self.host.root / name
        try:
            info = root.lstat()
        except OSError:
            raise Failure("activation_directory_changed") from None
        if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
                or (info.st_dev, info.st_ino) != (intent["device"], intent["inode"])):
            raise Failure("activation_directory_changed")
        if row["stage"] != "active":
            if self.product_hash(root) != intent["product_hash"]:
                raise Failure("activation_directory_changed")
            for path in root.iterdir():
                if path.name == "product":
                    continue
                info = path.lstat()
                if path.name not in STARTUP_FILES or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise Failure("activation_directory_changed")
        return name

    @staticmethod
    def write_product(row, root, *, active):
        product = root / "product"
        if row["adapter"] == "starter":
            shutil.copytree(SOURCE / "seed/product", product)
        else:
            product.mkdir(mode=0o700)
            if active:
                (product / "adapter.json").write_text(dump(row["proof"]["source"]) + "\n")

    def project(self, row, *, active=False, create=False):
        from .host import Project

        template = self.host.installations.get(row["template"])
        if template is None:
            raise Failure("wizard_unavailable")
        # Restoring an accepted trial needs its original profile, not an available route.
        self.require_profile(template, row, available=create or (active and row["stage"] != "active"))
        name = row["installation"] if active else f'{row["id"]}-r{row["revision"]}'
        if active:
            directory = self.activation_directory(row) if "activation_intent" in row else self.installation_dir(row)
        else:
            directory = "managed-" + name
        root = self.host.root / directory
        starter = row["adapter"] == "starter"
        spec = {"directory": directory, "release": row["release"], "review": True}
        role_routes = ({"author": row["routes"]["author"]} if starter else
                       {role: row["routes"][role] for role in ("author", "reviewer")} if active else
                       {"generator": row["routes"]["generator"]})
        spec["routes"] = {route: deepcopy(template.spec["routes"][route]) for route in role_routes.values()}
        spec["http"] = {route["connection"]: deepcopy(template.spec["http"][route["connection"]])
                        for route in spec["routes"].values()}
        spec["roles"] = {role: {"routes": [route], "default": route, "requires": list(REQUIRES)} for role, route in role_routes.items()}
        spec["policy"] = {role: {"submit": True, "factory": True, "spend_unit": "handoffs", "reserve": 1}
                          for role in role_routes}
        spec["default_route"] = next(iter(role_routes.values()))
        if not starter:
            spec["rule"] = {"phase": "active" if active else "draft", "requirements": row["requirements"]}
            if active:
                spec["rule"]["source"] = row["proof"]["source"]
        if create:
            root.mkdir(mode=0o700)
            self.write_product(row, root, active=active)
        return Project(self.host, name, spec, managed=True, preparing=active and row["stage"] != "active")

    def dispatch(self, parent, request, owner=None):
        with self.lock:
            return self.apply(parent, request, owner)

    def draft_for(self, parent, args, owner):
        row = next((row for row in self.rows() if row["id"] == key(args["draft"])), None)
        if not row or row["template"] != parent.name or row.get("console_owner") not in (None, owner):
            raise Failure("unknown_draft")
        if type(args["revision"]) is not int or row["revision"] != args["revision"]:
            raise Failure("stale_draft")
        return row

    def trial_control(self, row, requested, owner):
        trial = self.trials.get(row["id"])
        if not trial or row["stage"] != "running" or row["trial"] != trial.name:
            raise Failure("trial_unavailable")
        saved = row["address"]
        if (row.get("console_owner") != owner or
                not self.host.journal.permits(owner, installation=trial.name, session=saved["session"])):
            raise Failure("conversation_denied")
        address, _ = trial.address(requested)
        original = trial.service.command(saved["session"], row["trial_command"])
        if (any(getattr(address, field) != saved[field] for field in ("session", "generation", "plan_version"))
                or not original["turn"] or original["turn"] != address.turn):
            raise Failure("stale_address")
        return trial, address

    def apply(self, parent, request, owner):
        from .host import now, shape

        if request["expires_at"] <= now():
            raise Failure("expired_operation")
        if parent.name not in self.templates or self.host.journal.project(parent.name)["paused"]:
            raise Failure("wizard_unavailable")
        action, args = request["action"], request["args"]
        if action == "wizard_create":
            shape(args, "adapter release routes requirements")
            if len(self.rows()) >= MAX_DRAFTS:
                raise Failure("draft_capacity")
            row = self.configuration(parent, args)
            identity = "draft-" + secrets.token_hex(8)
            row |= {"id": identity, "template": parent.name, "revision": 1,
                    "stage": "draft", "installation": "factory-" + identity[6:], "console_owner": owner}
            self.save(row, action)
            return self.public(row)
        fields = {"wizard_edit": " release routes requirements", "wizard_interrupt": " address", "wizard_revoke": " address",
                  "wizard_approve": " hash", "wizard_activate": " hash"}
        shape(args, "draft revision" + fields.get(action, ""))
        row = self.draft_for(parent, args, owner)
        if action == "wizard_activate" and row["stage"] == "active" and args["hash"] == row["approval"]:
            installed = self.host.installations.get(row["installation"])
            if not installed:
                raise Failure("managed_project_unavailable")
            return self.public(row) | {"instance": installed.snapshot()}
        if row["stage"] == "active":
            raise Failure("draft_installed")
        trial = self.trials.get(row["id"])
        if action in ("wizard_trial", "wizard_approve", "wizard_activate"):
            self.require_profile(parent, row)
        if action == "wizard_edit":
            if trial and any(s["turn"] for s in trial.service.session_states(trial.name)):
                raise Failure("trial_active")
            updated = self.configuration(parent, {"adapter": row["adapter"]} |
                                         {k: args[k] for k in ("release", "routes", "requirements")})
            if trial:
                trial.stop()
                del self.trials[row["id"]]
            self.unavailable.pop(row["id"], None)
            row = updated | {k: row[k] for k in ("id", "template", "installation")}
            row |= {"revision": args["revision"] + 1, "stage": "draft", "console_owner": owner}
        elif action == "wizard_trial":
            if row["stage"] != "draft":
                raise Failure("trial_already_started")
            # Consume the revision before filesystem creation or handoff.
            row["stage"] = "starting"
            self.save(row, action)
            trial = self.project(row, create=True)
            self.trials[row["id"]] = trial
            self.host.journal.claim_installation(trial.name, row.get("console_owner"))
            task, = trial.tasks
            role = "author" if row["adapter"] == "starter" else "generator"
            address = trial.service.open(trial.name, role, trial.plan(role, task))
            row |= {"stage": "running", "trial": trial.name, "address": asdict(address),
                    "trial_command": request["id"]}
            self.save(row, action)
            if request["expires_at"] <= now():
                raise Failure("expired_operation")
            trial.engine.arm(task["task"], task["version"], request["expires_at"], "")
            try:
                result = trial.service.submit(address, request["id"], "")
            except BaseException:
                trial.engine.disarm(task["task"])
                raise
            return self.public(row) | {"submission": result}
        elif action in ("wizard_interrupt", "wizard_revoke"):
            trial, address = self.trial_control(row, args["address"], owner)
            if action == "wizard_interrupt":
                return trial.service.interrupt(address, request["id"])
            trial.service.revoke(address)
            return {"revoked": True}
        elif action == "wizard_check":
            fresh = self.proof(row, trial, save=row["stage"] in ("running", "failed"))
            if row["stage"] == "approved":
                if "product_files" in row["proof"]:
                    if fresh.get("hash") != row["approval"]:
                        raise Failure("stale_draft_proof")
                    return self.public(row)
                if fresh["stage"] != "checked":
                    raise Failure("stale_draft_proof")
                row.pop("approval", None)
                row.pop("activation_intent", None)
            row |= fresh
        else:
            stages = ("checked", "approved") if action == "wizard_approve" else ("approved",)
            if row["stage"] not in stages or not row.get("hash") or args["hash"] != row["hash"]:
                raise Failure("draft_approval_required")
            fresh = self.proof(row, trial)
            if fresh.get("hash") != row["hash"]:
                raise Failure("stale_draft_proof")
            if action == "wizard_approve":
                row |= {"stage": "approved", "approval": row["hash"]}
            else:
                if row["installation"] in self.host.installations:
                    raise Failure("installation_exists")
                if "activation_intent" not in row:
                    self.prepare_activation(row)
                installed = self.project(row, active=True)
                try:
                    self.activation_directory(row)
                    with self.host.journal.changed:
                        row["stage"] = "active"
                        self.host.journal.claim_installation(installed.name, row.get("console_owner"))
                        self.save(row, action)
                        self.host.installations[installed.name] = installed
                except BaseException:
                    installed.stop()
                    raise
                if trial:
                    trial.stop()
                    del self.trials[row["id"]]
                return self.public(row) | {"instance": installed.snapshot()}
        self.save(row, action)
        return self.public(row)

    @staticmethod
    def check_draft_source(row, trial, proof, *, save=False):
        if row["adapter"] != "amount_rule":
            return
        path = trial.product / "adapter.json"
        expected = dump(proof["source"]) + "\n"
        if save and not path.exists():
            with path.open("x") as file:
                file.write(expected)
        if not path.is_file() or path.is_symlink() or path.read_text() != expected:
            raise Failure("stale_draft_proof")

    def configuration(self, parent, args):
        adapter, routes = args["adapter"], args["routes"]
        if adapter not in ("starter", "amount_rule"):
            raise Failure("unknown_adapter")
        required = {"author"} if adapter == "starter" else {"generator", "author", "reviewer"}
        if (not isinstance(routes, dict) or set(routes) != required
                or any(not isinstance(route, str) or route not in self.routes(parent) for route in routes.values())):
            raise Failure("wizard_role_route_denied")
        release = key(args["release"])
        if release not in self.host.config["releases"]:
            raise Failure("release_not_approved")
        requirements = args["requirements"]
        if adapter == "amount_rule":
            validate_draft(requirements)
        elif requirements != {}:
            raise Failure("unsupported_parameters")
        return {"adapter": adapter, "release": release, "routes": routes, "requirements": requirements,
                "release_sha256": self.host.config["releases"][release]["sha256"],
                "profile_hash": self.profile_hash(parent, routes, release),
                "rights": STARTER_RIGHTS if adapter == "starter" else RIGHTS}

    def profile_hash(self, parent, routes, release):
        profiles = {}
        for name in set(routes.values()):
            route = parent.spec["routes"][name]
            profiles[name] = {"route": route, "connection": parent.spec["http"][route["connection"]]}
        return sha(dump({"profiles": profiles, "release": self.host.config["releases"][release]["sha256"],
                         "bootstrap": self.host.config["bootstrap"]["sha256"]}).encode())

    def require_profile(self, parent, row, *, available=True):
        release, routes = row["release"], row["routes"]
        if (release not in self.host.config["releases"]
                or not set(routes.values()) <= set(self.authorized_routes(parent))
                or self.profile_hash(parent, routes, release) != row["profile_hash"]):
            raise Failure("wizard_profile_changed")
        if available:
            eligible = self.routes(parent)
            for role, route in routes.items():
                if route not in eligible:
                    raise Failure(f"wizard_{role}_route_unavailable")

    def proof(self, row, trial, *, save=False):
        if not trial or row["stage"] not in ("running", "checked", "approved", "failed"):
            raise Failure("trial_required")
        address = Address(**row["address"])
        try:
            command = trial.service.command(address.session, row["trial_command"])
        except Failure as error:
            if str(error) != "unknown_command":
                raise
            return {"stage": "failed", "failure": {"transport": {"status": "not_admitted"}}}
        observations = {}
        wanted = {"turn_started", "factory_reserved", "confirmed", "factory_receipt",
                  "factory_verification", "turn_finished", "usage"}
        after = 0
        while events := trial.service.events(address.session, after, 100):
            for event in events:
                if (event["type"] in wanted and event["turn"] == command["turn"]
                        and event["generation"] == address.generation and event["plan_version"] == address.plan_version):
                    observations[event["type"]] = event["data"]
            after = events[-1]["seq"]
        finished = observations.get("turn_finished")
        receipt = observations.get("factory_receipt")
        reservation = observations.get("factory_reserved")
        verification = observations.get("factory_verification")
        confirmed = observations.get("confirmed")
        if not finished:
            return {"stage": "running"}
        task, = trial.tasks
        if not verification or verification.get("verdict") != "ready_for_review":
            evidence = None
            if verification and verification.get("packet_hash"):
                evidence = trial.engine.worker.call("trial_failure", task["task"], verification["packet_hash"])
            return {"stage": "failed", "failure": {"verification": verification, "evidence": evidence,
                                                   "transport": finished, "receipt": receipt}}
        trial.require_packet(address, verification["packet_hash"])
        packet = trial.engine.review(task["task"])
        evidence = packet["report"]["evidence"]
        role = "author" if row["adapter"] == "starter" else "generator"
        selected = trial.spec["routes"][row["routes"][role]]["model"]
        if (not confirmed or confirmed.get("model") != selected
                or finished.get("status") != "completed" or packet["packet_hash"] != verification["packet_hash"] or not receipt
                or not reservation or reservation["request_id"] != packet["request_id"]
                or receipt["request_id"] != packet["request_id"] or receipt.get("spent") != 1 or
                row["adapter"] == "amount_rule" and not Rules.passes(evidence)):
            raise Failure("stale_draft_proof")
        proof = {"packet": packet["packet_hash"], "artifact": packet["artifact_hash"], "evidence": evidence,
                 "reservation": reservation, "receipt": receipt, "source": packet["proposal"],
                 "selected": observations.get("turn_started"), "confirmed": confirmed,
                 "usage": observations.get("usage"), "release": trial.release["release"],
                 "product_files": self.product_preview(row, trial, packet["proposal"], save=save)}
        binding = {k: row[k] for k in ("id", "template", "revision", "adapter", "installation", "routes",
                                      "requirements", "release_sha256", "profile_hash", "rights")}
        return {"stage": "checked", "proof": proof, "hash": sha(dump(binding | {"proof": proof}).encode())}

    def close(self):
        for project in self.trials.values():
            project.stop()
