"""Protocol peer used only by the isolated tests."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import time


def dumps(value):
    return json.dumps(value, separators=(",", ":"))


def read():
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return json.loads(line)


def send(value, *, acp=False):
    print(dumps(({"jsonrpc": "2.0"} if acp else {}) | value), flush=True)


def codex():
    def call(method):
        frame = read()
        assert frame["method"] == method and "jsonrpc" not in frame, frame
        return frame

    def respond(frame, result):
        send({"id": frame["id"], "result": result})

    def notify(method, params):
        send({"method": method, "params": params})

    respond(call("initialize"), {"userAgent": "synthetic-codex"})
    call("initialized")
    first = call("model/list")
    respond(first, {"data": [], "nextCursor": "last"})
    next_page = call("model/list")
    assert next_page["params"]["cursor"] == "last"
    entries = [{"id": "model-id", "model": "fixture-codex",
                "supportedReasoningEfforts": [{"reasoningEffort": "high"}]}]
    route_options = Path("route-options").exists()
    if route_options:
        entries += [{"id": "custom", "model": "fixture/custom@2026",
                     "supportedReasoningEfforts": [{"reasoningEffort": "medium"}]},
                    {"id": "hidden", "model": "fixture-hidden", "hidden": True}]
    respond(next_page, {"data": entries, "nextCursor": None})
    thread = call("thread/start")
    assert thread["params"]["ephemeral"] and thread["params"]["sandbox"] == "read-only"
    assert thread["params"]["approvalPolicy"] == "never"
    assert thread["params"]["modelProvider"] == "fixture-provider"
    respond(thread, {"thread": {"id": "t"}, "model": thread["params"]["model"],
                     "modelProvider": "fixture-provider"})
    start = call("turn/start")
    expected = "medium" if thread["params"]["model"] == "fixture/custom@2026" else "high"
    assert start["params"]["threadId"] == "t" and start["params"]["effort"] == expected
    prompt = json.loads(start["params"]["input"][0]["text"])
    message = prompt["message"]
    if route_options:
        with Path("native-selections").open("a") as trace:
            print(dumps({"model": thread["params"]["model"], "effort": start["params"]["effort"],
                         "prompt": prompt}), file=trace)
    if message == "revoke-before-id":
        Path("start-pending").touch()
        deadline = time.monotonic() + 5
        while not Path("release-start").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    respond(start, {"turn": {"id": "u", "status": "inProgress", "items": []}})
    good = {"threadId": "t", "turnId": "u"}
    notify("item/agentMessage/delta", good | {"threadId": "foreign", "itemId": "m", "delta": "wrong-thread"})
    notify("item/agentMessage/delta", good | {"turnId": "old", "itemId": "m", "delta": "wrong-turn"})
    notify("item/reasoning/textDelta", good | {"delta": "private reasoning"})
    notify("item/agentMessage/delta", good | {"itemId": "m", "delta": "first"})
    send({"id": "approval", "method": "item/commandExecution/requestApproval",
          "params": good | {"command": "private command"}})
    assert read()["result"] == {"decision": "decline"}
    if message in ("steer", "revoke-after-steer"):
        steer = call("turn/steer")
        assert steer["params"]["expectedTurnId"] == "u" and steer["params"]["threadId"] == "t"
        assert steer["params"]["input"][0]["text"] == "follow-up"
        respond(steer, {"turnId": "u"})
        notify("item/agentMessage/delta", good | {"itemId": "m", "delta": " steered"})
    if message in ("interrupt", "lost-after-interrupt", "interrupt-ineffective",
                   "revoke-before-id", "revoke-after-steer"):
        cancel = read()
        if cancel["method"] != "turn/interrupt":
            Path("unexpected-steer").touch()
            return
        assert cancel["params"] == good
        respond(cancel, {})
        notify("turn/completed", {"threadId": "wrong", "turn": {"id": "u", "status": "interrupted"}})
        if message == "lost-after-interrupt":
            return
        if message == "interrupt":
            deadline = time.monotonic() + 5
            while not Path("codex-terminal").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
    if message == "lost-after-delta":
        return
    notify("thread/tokenUsage/updated", good | {"tokenUsage": {
        "total": {"inputTokens": 7, "outputTokens": 3, "cachedInputTokens": 2}}})
    if message == "lost-after-usage":
        return
    notify("turn/completed", {"threadId": "t", "turn": {
        "id": "u", "status": "interrupted" if message.startswith("revoke-") or message == "interrupt" else "completed"}})


def acp():
    def call(method):
        frame = read()
        assert frame["method"] == method and frame["jsonrpc"] == "2.0", frame
        return frame

    def respond(frame, result):
        send({"id": frame["id"], "result": result}, acp=True)

    def update_frame(session, params):
        return {"method": "session/update", "params": {"sessionId": session, "update": params}}

    def update(session, params):
        send(update_frame(session, params), acp=True)

    def batch(frames):
        payload = "".join(dumps({"jsonrpc": "2.0"} | frame) + "\n" for frame in frames).encode()
        assert len(payload) <= 8192
        assert os.write(sys.stdout.fileno(), payload) == len(payload)

    def config(model, thought):
        return [{"id": "model-select", "name": "Model", "type": "select", "category": "model",
                 "currentValue": model, "options": [{"value": "fixture-acp", "name": "Fixture"}]},
                {"id": "thought-select", "name": "Thought", "type": "select", "category": "thought_level",
                 "currentValue": thought, "options": [{"value": "low", "name": "Low"}]}]

    def option_updates(order, state):
        mode = update_frame("s", {"sessionUpdate": "current_mode_update", "currentModeId": "alternate"})
        if state == "mode-only":
            return [mode]
        model = "other-model" if state in ("model-drift", "foreign") else "fixture-acp"
        thought = "high" if state == "thought-drift" else "low"
        options = config(model, thought)
        snapshot = update_frame("other" if state == "foreign" else "s", {
            "sessionUpdate": "config_option_update", "configOptions": options[:1] if state == "missing" else options})
        return [mode, snapshot] if order == "mode-first" else [snapshot, mode]

    init = call("initialize")
    assert init["params"]["clientCapabilities"] == {}
    respond(init, {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}})
    session = call("session/new")
    assert session["params"]["mcpServers"] == [] and session["params"]["cwd"] == str(Path.cwd())
    respond(session, {"sessionId": "s", "configOptions": config("initial", "default")})
    model = call("session/set_config_option")
    assert model["params"] == {"sessionId": "s", "configId": "model-select", "value": "fixture-acp"}
    respond(model, {"configOptions": config("fixture-acp", "default")})
    thought = call("session/set_config_option")
    assert thought["params"] == {"sessionId": "s", "configId": "thought-select", "value": "low"}
    if Path("acp-missing-snapshot").exists():
        respond(thought, {"configOptions": config("fixture-acp", "low")[1:]})
    else:
        model = "other-model" if Path("acp-pre-drift").exists() else "fixture-acp"
        response = {"configOptions": config(model, "low")}
        pre_batch = Path("acp-pre-batch")
        if pre_batch.exists():
            order, state = pre_batch.read_text().split(":")
            batch([{"id": thought["id"], "result": response}, *option_updates(order, state)])
        else:
            respond(thought, response)
    prompt = call("session/prompt")
    Path("acp-prompt-received").touch()
    assert prompt["params"]["sessionId"] == "s"
    message = json.loads(prompt["params"]["prompt"][0]["text"])["message"]
    if message.startswith("batch:"):
        _, order, state = message.split(":")
        reply_id = prompt["id"] + 1 if state == "wrong-reply" else prompt["id"]
        batch([*option_updates(order, state),
               update_frame("other", {"sessionUpdate": "agent_message_chunk",
                                      "content": {"type": "text", "text": "wrong-session"}}),
               update_frame("s", {"sessionUpdate": "agent_message_chunk",
                                  "content": {"type": "text", "text": "ACP reply"}}),
               {"id": reply_id, "result": {"stopReason": "end_turn"}}])
        return
    for scope, tag, text in (("other", "agent_message_chunk", "wrong-session"),
                              ("s", "agent_thought_chunk", "private reasoning"),
                              ("s", "agent_message_chunk", "ACP reply")):
        update(scope, {"sessionUpdate": tag, "content": {"type": "text", "text": text}})
    if message == "drift":
        update("other", {"sessionUpdate": "config_option_update", "configOptions": []})
        update("s", {"sessionUpdate": "config_option_update", "configOptions": config("other-model", "low")})
        respond(prompt, {"stopReason": "end_turn"})
        return
    update("s", {"sessionUpdate": "tool_call", "status": "pending", "title": "private title",
                 "rawInput": {"path": "/private-data"}})
    send({"id": "req", "method": "session/request_permission",
          "params": {"sessionId": "s", "toolCall": {}, "options": []}}, acp=True)
    assert read()["result"] == {"outcome": {"outcome": "cancelled"}}
    send({"id": "fs", "method": "fs/read_text_file", "params": {"path": "never-read"}}, acp=True)
    assert read()["error"]["code"] == -32601
    if message.startswith("cancel"):
        cancel = call("session/cancel")
        assert "id" not in cancel and cancel["params"] == {"sessionId": "s"}
        if message == "cancel-lost":
            return
    respond(prompt, {"stopReason": "cancelled" if message == "cancel" else "end_turn"})


class HTTP(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *_):
        pass

    def do_GET(self):
        assert self.path == "/api/tags" and "Authorization" not in self.headers
        with Path("http-tags").open("ab") as log:
            log.write(b"GET\n")
        models = [{"name": "fixture:local", "model": "fixture:local"},
                  {"name": "fixture:cloud", "model": "fixture:cloud"},
                  {"name": "fixture:remote", "model": "fixture:remote", "remote_host": "example.invalid"}]
        self.body("application/json", (dumps({"models": models}) + "\n").encode())

    def do_POST(self):
        assert self.path in ("/api/chat", "/v1/chat/completions")
        with Path("http-requests").open("ab") as log:
            log.write((self.path + "\n").encode())
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        data = json.loads(raw)
        if (expected := Path("certified-request")).exists():
            assert expected.read_bytes() == raw
        assert data["stream"] is True and set(data["messages"][0]) == {"role", "content"}
        prompt = json.loads(data["messages"][0]["content"])
        model = data["model"]
        if self.path == "/api/chat":
            assert model == "fixture:local" and "Authorization" not in self.headers
            assert data["options"]["num_predict"] > 0 and data["think"] is False
            self.ollama(data, prompt)
        else:
            assert model in ("fixture-api", "another-api") and data["stream_options"]["include_usage"]
            assert data["max_tokens"] > 0
            self.openai(data, prompt)

    def body(self, content_type, payload):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            return

    def model_output(self, data, prompt):
        if "response_template" in prompt:
            assert set(prompt) == {"handoff", "reserved", "spend_unit", "response_template"}
            assert data.get("format") == "json" or data.get("response_format") == {"type": "json_object"}
            mode = prompt["handoff"]["goal"]
            result = dumps(prompt["response_template"] | {"proposal": {"value": "candidate"}})
            Path("provider-result.json").write_text(result)
            return mode, result
        assert set(prompt) == {"context", "message"}
        return prompt["message"], prompt["context"] + "|" + prompt["message"]

    def ollama(self, data, prompt):
        mode, content = self.model_output(data, prompt)
        if mode.startswith("hold"):
            deadline = time.monotonic() + 5
            while not Path(mode).exists() and time.monotonic() < deadline:
                time.sleep(0.01)
        model = "wrong" if mode == "wrong-model" else data["model"]
        message = {"role": "assistant", "content": content, "thinking": "private reasoning"}
        first = {"model": model, "message": message, "done": False}
        terminal = {"model": model, "message": {"role": "assistant", "content": ""}, "done": True,
                    "done_reason": "stop"}
        if mode != "unknown-usage":
            terminal |= {"prompt_eval_count": 6, "eval_count": 4}
        frames = (dumps(first) + "\n").encode()
        if mode == "bad-json":
            frames += b"{invalid}\n"
        elif mode != "cut":
            frames += (dumps(terminal) + "\n").encode()
        self.body("application/x-ndjson", frames)

    def openai(self, data, prompt):
        mode, content = self.model_output(data, prompt)
        shared = {"id": "chat-1", "model": data["model"]}
        delta = {"content": content, "reasoning_content": "private reasoning"}
        if mode == "refused":
            delta = {"refusal": "Private refusal text"}
        elif mode == "empty":
            delta = {"content": "  "}
        elif mode == "unsupported":
            delta = {"audio": {"data": "private fixture"}}
        frames = [shared | {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}]
        if mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/unexpected-proxy")
            self.end_headers()
            return
        frames.append(shared | {"id": "other-chat" if mode == "wrong-id" else shared["id"],
                                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        frames.append(shared | {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3,
                       "prompt_tokens_details": {"cached_tokens": 2}}})
        stream = b"".join(("data: " + dumps(frame) + "\n\n").encode() for frame in frames)
        if mode != "cut":
            stream += b"data: [DONE]\n\n"
        self.body("text/event-stream", stream)


def crash_service(url, journal):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from apps.factory_sessions.protocols import Chat
    from apps.factory_sessions.service import Address, Installation, Plan, Role, Route, Service

    approved = Installation({"local": Chat("ollama", url, timeout=8, offline_ollama=True)},
                            {"local": Route("local", "fixture:local")}, "local", {"chat": Role(("local",))})
    service = Service(journal, {"install": approved})
    address = service.open("install", "chat", Plan("task", "v1"))
    job = service.submit(address, "running", "hold-crash")
    deadline = time.monotonic() + 5
    while service.command(address.session, "running")["status"] != "delivered":
        if time.monotonic() >= deadline:
            raise TimeoutError("dispatch did not arrive")
        time.sleep(0.01)
    active = Address(address.session, address.generation, address.plan_version, job["turn"])
    service.submit(active, "queued", "no replay")
    print(address.session, flush=True)
    os._exit(0)


if __name__ == "__main__":
    try:
        if sys.argv[1] == "http":
            with ThreadingHTTPServer(("127.0.0.1", 0), HTTP) as server:
                print(server.server_port, flush=True)
                server.serve_forever()
        elif sys.argv[1] == "crash-service":
            crash_service(*sys.argv[2:])
        elif sys.argv[1] == "codex":
            codex()
        else:
            acp()
    except EOFError:
        pass
