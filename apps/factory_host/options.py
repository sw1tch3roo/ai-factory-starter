"""Owner preferences over each installation's existing route allowlists."""

from copy import deepcopy

from apps.factory_sessions.protocols import Failure
from apps.factory_sessions.service import Plan, key


def preferences(control):
    return control.get("route_preferences", {"installation": None, "roles": {}, "tasks": {}})


def option_plan(policy, task="selection", version="selection"):
    if policy.get("factory"):
        return Plan(task, version, reserve=policy["reserve"], spend_unit=policy["spend_unit"],
                    output_tokens=policy.get("output_tokens", 1024))
    return Plan(task, version)


class RouteOptions:
    def __init__(self, project):
        self.project = project
        self.catalog = project.service.catalog(project.name)

    def choice(self, control, role, task, version):
        settings = preferences(control)
        extension = settings["tasks"].get(task, {}).get(role, {})
        if extension.get("version") == version:
            return extension["route"], "task"
        if selected := settings["roles"].get(role):
            return selected, "role"
        policy = self.catalog["roles"][role]
        if settings["installation"] in policy["routes"]:
            return settings["installation"], "installation"
        return policy["default"], "configured"

    def check(self, control, role, route):
        policy = self.project.role(role)
        key(route)
        allowed = self.catalog["roles"][role]["routes"]
        if route not in allowed:
            raise Failure("route_denied")
        if (route in control.get("blocked_routes", ())
                or self.catalog["routes"][route]["connection"] in control.get("blocked_connections", ())):
            raise Failure("route_revoked")
        try:
            self.project.service.validate_route(self.project.name, role, option_plan(policy), route)
        except Failure as error:
            if self.project.managed and str(error) in ("ollama_model_unavailable", "ollama_cloud_model"):
                raise Failure(f"wizard_{role}_route_unavailable") from None
            raise

    @staticmethod
    def option_status(choices, route):
        return choices.get(route, {"available": False, "reason": "route_denied"})

    def route_choices(self, control, role):
        choices = {}
        for route in self.catalog["roles"][role]["routes"]:
            details = self.catalog["routes"][route]
            try:
                self.check(control, role, route)
            except Failure as error:
                choices[route] = {"available": False, "reason": str(error)}
            else:
                provider = details["provider"]
                choices[route] = {"available": True, "reason": None,
                                  "validation": "local_inventory" if provider == "ollama" else "at_dispatch"}
        return choices

    def response(self, control, tasks):
        can_change = "settings" in self.project.host.config["permissions"]
        roles = {role: self.route_choices(control, role) for role in self.catalog["roles"]}
        effective = {}
        for task in tasks:
            allowed = {}
            for role in roles:
                try:
                    self.project.require_task_role(task["task"], role)
                except Failure:
                    continue
                route, source = self.choice(control, role, task["task"], task["version"])
                allowed[role] = {"route": route, "source": source} | self.option_status(roles[role], route)
            effective[task["task"]] = {"version": task["version"], "roles": allowed}
        return {"can_change": can_change, "preferences": preferences(control),
                "blocked": control.get("blocked_routes", []), "blocked_connections": control.get("blocked_connections", []),
                "roles": roles, "effective": effective}

    def settings(self, control, data):
        from .host import shape

        if set(data) == {"route_block"}:
            block = data["route_block"]
            connection = isinstance(block, dict) and "connection" in block
            field = "connection" if connection else "route"
            names = ({route["connection"] for route in self.catalog["routes"].values()}
                     if connection else self.catalog["routes"])
            shape(block, field + " blocked")
            name = key(block[field])
            if name not in names or type(block["blocked"]) is not bool:
                raise Failure("invalid_route_block")
            bucket = "blocked_connections" if connection else "blocked_routes"
            blocked = set(control.get(bucket, ()))
            if block["blocked"]:
                blocked.add(name)
            else:
                blocked.discard(name)
            return self.project.change(control, "route_block", **{bucket: sorted(blocked)})
        shape(data, "route_selection")
        selection = data["route_selection"]
        if not isinstance(selection, dict):
            raise Failure("invalid_fields")
        scope = selection.get("scope")
        fields = {"installation": "", "role": " role", "task": " role task task_version"}
        if not isinstance(scope, str) or scope not in fields:
            raise Failure("invalid_route_scope")
        shape(selection, "scope route" + fields[scope])
        route = selection["route"]
        if route is not None:
            key(route)
        settings = deepcopy(preferences(control))
        if scope == "installation":
            if route is not None:
                choices = [self.route_choices(control, role).get(route) for role in self.catalog["roles"]]
                if not any(choice and choice["available"] for choice in choices):
                    raise Failure("route_unavailable")
            settings["installation"] = route
        else:
            role = selection["role"]
            self.project.role(role)
            if route is not None:
                self.check(control, role, route)
            if scope == "role":
                self.update(settings["roles"], role, route)
            else:
                self.project.refresh_tasks()
                task = self.project.task(selection["task"], selection["task_version"])
                self.project.require_task_role(task["task"], role)
                values = settings["tasks"].setdefault(task["task"], {})
                self.update(values, role, {"route": route, "version": task["version"]} if route else None)
        return self.project.change(control, "route_selection", route_preferences=settings)

    @staticmethod
    def update(scope, key, value):
        if value is None:
            scope.pop(key, None)
        else:
            scope[key] = value
