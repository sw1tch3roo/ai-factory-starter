"""One confined process per turn, using ACP or Codex App Server over stdio."""

from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path
from queue import Empty
import selectors
import time

from .protocols import FRAME_LIMIT, Failure, Result, json_read, object_, remaining, usage


@dataclass(frozen=True)
class Agent:
    kind: str
    workspace: Path
    launch_confined: object
    timeout: float = 60
    model_provider: str | None = None

    def __post_init__(self):
        if (self.kind not in ("acp", "codex") or not self.workspace.is_absolute()
                or not self.workspace.is_dir() or not callable(self.launch_confined)
                or not 0 < self.timeout <= 3600
                or (self.kind == "codex" and not self.model_provider)
                or (self.kind == "acp" and self.model_provider is not None)):
            raise ValueError("invalid approved agent connection")

    @property
    def capabilities(self):
        base = {"queue", "interrupt", "model", "reasoning", "isolation", "restricted_rights",
                "handoff_budget"}
        return base | {"steer"} if self.kind == "codex" else base

    def run(self, route, prompt, limit, stream, controls):
        # The host launcher owns OS confinement, process-tree cleanup and the clean environment.
        with self.launch_confined(self.workspace) as process, Pipe(process, self.timeout, self.kind == "acp") as pipe:
            if self.kind == "acp":
                return self.acp(pipe, route, prompt, stream, controls)
            return self.codex(pipe, route, prompt, stream, controls)

    def acp(self, pipe, route, prompt, stream, controls):
        hello = object_(pipe.call("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                                "clientInfo": {"name": "factory-sessions", "version": "1"}}))
        if type(hello.get("protocolVersion")) is not int or hello["protocolVersion"] != 1:
            raise Failure("unsupported_protocol")
        created = object_(pipe.call("session/new", {"cwd": str(self.workspace), "mcpServers": []}))
        session = identity(created.get("sessionId"))
        options = created.get("configOptions", [])
        if not isinstance(options, list):
            raise Failure("invalid_response")
        configured = {"protocol_version": 1, "controls": ["interrupt"],
                      "host_isolation": True, "host_restricted_rights": True}
        selections = [item for item in (("model", "model", route.model),
                                        ("thought_level", "reasoning", route.reasoning)) if item[2] is not None]
        for category, _, selected in selections:
            option = selector(options, category, selected)
            if option.get("currentValue") != selected:
                changed = object_(pipe.call("session/set_config_option", {
                    "sessionId": session, "configId": identity(option.get("id")), "value": selected}))
                options = changed.get("configOptions")
                option = selector(options, category, selected)
            if option.get("currentValue") != selected:
                raise Failure("route_not_confirmed")

        def check_options(snapshot):
            for category, _, selected in selections:
                if selector(snapshot, category, selected).get("currentValue") != selected:
                    raise Failure("route_not_confirmed")

        def get_update(frame):
            if frame.get("method") == "session/update":
                params = object_(frame.get("params"))
                if params.get("sessionId") == session:
                    return object_(params.get("update"))
            return {}

        def check_available_options():
            nonlocal options
            while frame := pipe.read(poll=0):
                if not pipe.deny(frame):
                    update = get_update(frame)
                    if update.get("sessionUpdate") == "config_option_update":
                        options = update.get("configOptions")
            check_options(options)

        check_available_options()
        configured.update({key: selected for _, key, selected in selections})
        stream.emit("dispatching", {})
        try:
            check_available_options()
        except Failure:
            stream.emit("undispatched", {})
            raise
        request = pipe.send_call("session/prompt", {"sessionId": session,
                                                    "prompt": [{"type": "text", "text": prompt}]})
        stream.emit("delivered", {})
        stream.emit("confirmed", configured)

        def control(order):
            stream.send_control(order, lambda: pipe.notify("session/cancel", {"sessionId": session}, control=True))

        while True:
            frame = pipe.next(control, controls)
            if frame is None:
                continue
            if frame.get("id") == request and "method" not in frame:
                status = {"end_turn": "completed", "cancelled": "interrupted",
                          "max_tokens": "incomplete", "max_turn_requests": "incomplete",
                          "refusal": "failed"}.get(object_(reply(frame)).get("stopReason"))
                if status is None:
                    raise Failure("invalid_terminal")
                return Result(status, usage())
            if pipe.deny(frame, stream, sessionId=session):
                continue
            update = get_update(frame)
            tag = update.get("sessionUpdate")
            if tag == "config_option_update":
                try:
                    check_options(update.get("configOptions"))
                except Failure:
                    stream.emit("route_invalidated", {"reason": "acp_config_changed"})
                    raise
            elif tag == "agent_message_chunk":
                content = object_(update.get("content"))
                if content.get("type") == "text":
                    stream.text(content.get("text"))
            elif tag in ("tool_call", "tool_call_update"):
                action(stream, "tool", update.get("status", "pending"))

    def codex(self, pipe, route, prompt, stream, controls):
        pipe.call("initialize", {"clientInfo": {"name": "factory-sessions", "version": "1"},
                                 "capabilities": {"experimentalApi": False}})
        pipe.notify("initialized")
        cursor = None
        seen = set()
        models = []
        while True:
            page = object_(pipe.call("model/list", {"limit": 100} | ({"cursor": cursor} if cursor else {})))
            entries = page.get("data")
            if not isinstance(entries, list) or len(entries) > 100:
                raise Failure("invalid_response")
            models.extend(item for item in entries if isinstance(item, dict)
                          and item.get("model") == route.model and item.get("hidden") is not True)
            cursor = page.get("nextCursor")
            if cursor is None:
                break
            cursor = identity(cursor)
            if cursor in seen or len(seen) >= 15:
                raise Failure("invalid_response")
            seen.add(cursor)
        if len(models) != 1:
            raise Failure("model_unavailable")
        if route.reasoning is not None:
            efforts = models[0].get("supportedReasoningEfforts", [])
            if not isinstance(efforts, list) or not any(
                isinstance(level, dict) and level.get("reasoningEffort") == route.reasoning for level in efforts
            ):
                raise Failure("reasoning_unavailable")
        started = object_(pipe.call("thread/start", {"model": route.model, "cwd": str(self.workspace),
                                                   "approvalPolicy": "never", "sandbox": "read-only",
                                                   "ephemeral": True, "modelProvider": self.model_provider}))
        thread = identity(object_(started.get("thread")).get("id"))
        if started.get("model") != route.model or started.get("modelProvider") != self.model_provider:
            raise Failure("route_not_confirmed")
        observed = {"model": route.model, "model_provider": self.model_provider,
                    "host_isolation": True, "host_restricted_rights": True}
        if route.reasoning is not None:
            observed["reasoning_advertised"] = route.reasoning
        stream.emit("confirmed", observed)
        params = {"threadId": thread, "input": codex_input(prompt)}
        if route.reasoning is not None:
            params["effort"] = route.reasoning
        stream.emit("dispatching", {})
        request = pipe.send_call("turn/start", params)
        stream.emit("delivered", {})
        beginning = object_(pipe.wait(request, remember=True))
        turn = identity(object_(beginning.get("turn")).get("id"))
        stream.emit("accepted", {})
        stream.emit("confirmed", {"controls": ["interrupt", "steer"]})
        pending = {}

        def control(order):
            if order["kind"] == "steer":
                method = "turn/steer"
                params = {"threadId": thread, "expectedTurnId": turn, "input": codex_input(order["text"])}
            else:
                method = "turn/interrupt"
                params = {"threadId": thread, "turnId": turn}
            request_id = stream.send_control(order, lambda: pipe.send_call(method, params, control=True))
            if request_id is not None:
                pending[request_id] = order

        while True:
            frame = pipe.next(control, controls)
            if frame is None:
                continue
            if pipe.deny(frame, stream, threadId=thread, turnId=turn):
                continue
            if "method" not in frame and frame.get("id") in pending:
                order = pending.pop(frame["id"])
                ok = "error" not in frame and "result" in frame
                if order["kind"] == "steer":
                    ok = ok and isinstance(frame["result"], dict) and frame["result"].get("turnId") == turn
                stream.emit("control_ack", {"id": order["id"], "accepted": ok})
                continue
            method = frame.get("method")
            if method not in ("turn/completed", "item/agentMessage/delta", "item/started", "item/completed",
                              "thread/tokenUsage/updated"):
                continue
            data = object_(frame.get("params"))
            if data.get("threadId") != thread:
                continue
            turn_data = object_(data.get("turn")) if method == "turn/completed" else data
            if turn_data.get("id" if method == "turn/completed" else "turnId") != turn:
                continue
            if method == "turn/completed":
                status = turn_data.get("status")
                if status not in ("completed", "interrupted", "failed"):
                    raise Failure("invalid_terminal")
                return Result(status, stream.observed_usage)
            if method == "item/agentMessage/delta":
                identity(data.get("itemId"))
                stream.text(data.get("delta"))
            elif method == "thread/tokenUsage/updated":
                total = object_(object_(data.get("tokenUsage")).get("total"))
                stream.observed_usage = usage(total.get("inputTokens"), total.get("outputTokens"),
                                              total.get("cachedInputTokens"))
            else:
                item = object_(data.get("item"))
                if item.get("type") in ("commandExecution", "fileChange", "mcpToolCall", "webSearch"):
                    action(stream, item["type"], "started" if method == "item/started" else "finished")


def selector(options, category, value):
    if not isinstance(options, list):
        raise Failure("invalid_response")
    matches = [option for option in options if isinstance(option, dict) and option.get("category") == category
               and option.get("type") == "select"]
    if len(matches) != 1:
        raise Failure("route_not_advertised")
    option = matches[0]
    choices = option.get("options")
    if not isinstance(choices, list) or not any(
        isinstance(choice, dict) and choice.get("value") == value for choice in choices
    ):
        raise Failure("route_not_advertised")
    return option


def identity(value):
    if not isinstance(value, str) or not 0 < len(value) <= 512:
        raise Failure("invalid_identity")
    return value


def action(stream, kind, state):
    if state in ("pending", "in_progress", "completed", "failed", "started", "finished"):
        stream.emit("provider_action", {"kind": kind, "state": state})


def codex_input(text):
    return [{"type": "text", "text": text, "text_elements": []}]


def reply(frame):
    if "error" in frame or "result" not in frame:
        raise Failure("provider_rejected")
    return frame["result"]


class Pipe:
    def __init__(self, process, timeout, jsonrpc):
        self.envelope = {"jsonrpc": "2.0"} if jsonrpc else {}
        self.input = process.stdin.fileno()
        self.output = process.stdout.fileno()
        os.set_blocking(self.input, False)
        os.set_blocking(self.output, False)
        self.deadline = time.monotonic() + timeout
        self.sequence = 0
        self.frames_since_control = 0
        self.buffer = bytearray()
        self.saved = deque()
        self.reader = selectors.DefaultSelector()
        self.writer = selectors.DefaultSelector()

    def __enter__(self):
        self.reader.register(self.output, selectors.EVENT_READ)
        self.writer.register(self.input, selectors.EVENT_WRITE)
        return self

    def __exit__(self, *_):
        self.reader.close()
        self.writer.close()

    def send(self, body, *, control=False):
        data = memoryview(json.dumps(self.envelope | body, ensure_ascii=True).encode() + b"\n")
        if len(data) > FRAME_LIMIT:
            raise Failure("invalid_frame")
        deadline = min(self.deadline, time.monotonic() + 1) if control else self.deadline
        while data:
            if not self.writer.select(remaining(deadline)):
                raise Failure("timeout")
            try:
                data = data[os.write(self.input, data):]
            except BlockingIOError:
                continue

    def notify(self, method, params=None, *, control=False):
        self.send({"method": method} | ({"params": params} if params is not None else {}), control=control)

    def send_call(self, method, params, *, control=False):
        self.sequence += 1
        self.send({"id": self.sequence, "method": method, "params": params}, control=control)
        return self.sequence

    def call(self, method, params):
        return self.wait(self.send_call(method, params))

    def wait(self, request, remember=False):
        while True:
            frame = self.read()
            if frame is None or self.deny(frame):
                continue
            if type(frame.get("id")) is int and frame["id"] == request:
                return reply(frame)
            if remember and "method" in frame and "id" not in frame:
                self.saved.append(frame)
                if len(self.saved) > 32:
                    raise Failure("too_many_early_events")

    def next(self, handle, controls):
        if self.frames_since_control < 8:
            frame = self.saved.popleft() if self.saved else self.read(poll=0)
            if frame is not None:
                self.frames_since_control += 1
                return frame
        self.frames_since_control = 0
        try:
            order = controls.get_nowait()
        except Empty:
            return self.saved.popleft() if self.saved else self.read()
        handle(order)
        return None

    def read(self, poll=0.05):
        while True:
            wait = remaining(self.deadline)
            end = self.buffer.find(b"\n")
            if end >= 0:
                if end > FRAME_LIMIT:
                    raise Failure("invalid_frame")
                line = bytes(self.buffer[:end])
                del self.buffer[:end + 1]
                frame = object_(json_read(line))
                if frame.get("jsonrpc", None if self.envelope else "2.0") != "2.0":
                    raise Failure("invalid_response")
                if "id" in frame and type(frame["id"]) not in (int, str):
                    raise Failure("invalid_identity")
                return frame
            if len(self.buffer) > FRAME_LIMIT:
                raise Failure("invalid_frame")
            if not self.reader.select(min(wait, poll)):
                return None
            try:
                data = os.read(self.output, 8192)
            except BlockingIOError:
                return None
            if not data:
                raise Failure("stream_lost")
            self.buffer.extend(data)

    def deny(self, frame, stream=None, **scope):
        if "method" not in frame or "id" not in frame:
            return False
        method = frame["method"]
        answer = {"error": {"code": -32601, "message": "Operation unavailable"}}
        if method == "session/request_permission":
            answer = {"result": {"outcome": {"outcome": "cancelled"}}}
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            answer = {"result": {"decision": "decline"}}
        self.send({"id": frame["id"]} | answer)
        params = frame.get("params")
        if stream is not None and isinstance(params, dict) and all(params.get(k) == v for k, v in scope.items()):
            stream.emit("provider_action", {"kind": "permission_request", "state": "denied"})
        return True
