"""Streaming text clients. All connections come from trusted host configuration."""

from dataclasses import dataclass, field
import http.client
import ipaddress
import json
import re
import socket
from threading import Timer
import time
from urllib.parse import urlsplit


FRAME_LIMIT = 256 * 1024
TEXT_LIMIT = 48 * 1024
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,159}")


class Failure(Exception):
    """A public error code without provider payloads or exception details."""


def object_(value):
    if not isinstance(value, dict):
        raise Failure("invalid_response")
    return value


def json_read(raw):
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate key")
        return result

    def constant(_):
        raise ValueError("non-finite number")

    try:
        return json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw,
                          object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, RecursionError, UnicodeError) as error:
        raise Failure("invalid_json") from error


def public_text(text):
    return "".join(char for char in text if char in "\t\n" or
                   (" " <= char < "\x7f" or "\xa0" <= char <= "\U0010ffff")
                   and not ("\ud800" <= char <= "\udfff" or char in "\u061c\u200e\u200f"
                            or "\u202a" <= char <= "\u202e" or "\u2066" <= char <= "\u2069"))


def count(value):
    return value if type(value) is int and 0 <= value <= 10**12 else None


def usage(input_tokens=None, output_tokens=None, cached_tokens=None):
    inputs, outputs, cached = map(count, (input_tokens, output_tokens, cached_tokens))
    if cached is not None and (inputs is None or cached > inputs):
        cached = None
    return {"input_tokens": inputs, "output_tokens": outputs, "cached_input_tokens": cached}


@dataclass(frozen=True)
class Result:
    status: str
    usage: dict
    reason: str | None = None


class Stream:
    def __init__(self, emit, structured, send_control):
        self.emit = emit
        self.structured = structured
        self.send_control = send_control
        self.observed_usage = usage()
        self.parts = []
        self.size = 0

    def text(self, value):
        if not isinstance(value, str):
            raise Failure("invalid_response")
        try:
            self.size += len(value.encode("utf-8"))
        except UnicodeError as error:
            raise Failure("invalid_response") from error
        if self.size > TEXT_LIMIT:
            raise Failure("output_limit")
        if value:
            self.parts.append(value)
            if not self.structured and (visible := public_text(value)):
                self.emit("text", {"text": visible})

    @property
    def answer(self):
        return "".join(self.parts)


def loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class OllamaInventory:
    connection: "Chat" = field(repr=False)
    local_models: frozenset[str]


@dataclass(frozen=True)
class Chat:
    kind: str
    url: str
    timeout: float = 30
    offline_ollama: bool = False
    credential: object = field(default=None, repr=False)
    confined: bool = False
    token_input_ceiling: object = field(default=None, repr=False)

    def __post_init__(self):
        endpoint = urlsplit(self.url)
        if self.token_input_ceiling is not None and not callable(self.token_input_ceiling):
            raise ValueError("expected an approved token bound callable")
        if endpoint.port == 0:
            raise ValueError("invalid approved HTTP port")
        if (self.kind not in ("ollama", "openai") or endpoint.scheme not in ("http", "https")
                or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment
                or not re.fullmatch(r"(?:/[a-zA-Z0-9_-]+)*/?", endpoint.path)
                or any(ord(char) < 33 for char in self.url) or not 0 < self.timeout <= 3600):
            raise ValueError("invalid approved HTTP endpoint")
        if self.kind == "ollama" and (not self.offline_ollama or not loopback(endpoint.hostname)
                                       or endpoint.path not in ("", "/") or self.credential is not None):
            raise ValueError("Ollama requires an approved offline loopback server")
        if self.confined and not loopback(endpoint.hostname):
            raise ValueError("a confined HTTP deployment must use loopback")
        if self.credential is not None and endpoint.scheme != "https" and not loopback(endpoint.hostname):
            raise ValueError("credentials require TLS or loopback")

    @property
    def capabilities(self):
        base = {"queue", "structured_output", "output_limit", "handoff_budget"}
        if self.token_input_ceiling is not None:
            base.add("token_budget")
        return base | {"isolation", "restricted_rights"} if self.confined else base

    def run(self, route, prompt, limit, stream, controls, *, token_budget=None, inventory=None):
        deadline = time.monotonic() + self.timeout
        headers = {}
        if self.credential is not None:
            token = self.credential()
            if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token):
                raise Failure("invalid_credential")
            headers["Authorization"] = "Bearer " + token
        if self.confined:
            stream.emit("confirmed", {"host_isolation": True, "host_restricted_rights": True})
        body = {"model": route.model, "messages": [{"role": "user", "content": prompt}], "stream": True}
        if self.kind == "ollama":
            path, parser = "/api/chat", self.ollama
            body.update(think=False, options={"num_predict": limit})
            if stream.structured:
                body["format"] = "json"
        else:
            path, parser = "/chat/completions", self.openai
            body.update(max_tokens=limit, stream_options={"include_usage": True})
            if stream.structured:
                body["response_format"] = {"type": "json_object"}
        payload = json.dumps(body, ensure_ascii=True).encode()
        if token_budget is not None:
            # The approved deployment attests to its full input bound and enforcement of the output limit.
            bound = self.token_input_ceiling(payload) if self.token_input_ceiling is not None else None
            if count(bound) is None:
                raise Failure("token_bound_unavailable")
            if bound + limit > token_budget:
                raise Failure("token_budget_exceeded")
        if self.kind == "ollama":
            self.check_local_model(route.model, deadline, inventory)
        return self.request(path, payload, headers, deadline, stream,
                            lambda response: parser(response, route.model, stream, deadline))

    def request(self, path, payload, headers, deadline, stream, consume):
        endpoint = urlsplit(self.url)
        cls = http.client.HTTPSConnection if endpoint.scheme == "https" else http.client.HTTPConnection
        connection = cls(endpoint.hostname, endpoint.port, timeout=remaining(deadline))
        timer = None
        try:
            if payload is not None:
                headers = headers | {"Content-Type": "application/json"}
            connection.connect()
            timer = Timer(remaining(deadline), stop_socket, args=(connection.sock,))
            timer.daemon = True
            timer.start()
            if payload is not None:
                stream.emit("dispatching", {})
            connection.request("GET" if payload is None else "POST", endpoint.path.rstrip("/") + path,
                               body=payload, headers=headers)
            if payload is not None:
                stream.emit("delivered", {})
            with connection.getresponse() as response:
                if response.status != 200:
                    raise Failure("provider_http_error")
                return consume(response)
        finally:
            if timer is not None:
                timer.cancel()
            connection.close()

    def inventory(self, deadline=None):
        if self.kind != "ollama":
            raise Failure("inventory_unavailable")

        def tags(response):
            raw = response.read(FRAME_LIMIT + 1)
            if len(raw) > FRAME_LIMIT:
                raise Failure("invalid_frame")
            models = object_(json_read(raw)).get("models")
            if not isinstance(models, list):
                raise Failure("invalid_response")
            seen = set()
            eligible = set()
            for item in models:
                item = object_(item)
                names = {value for field in ("name", "model")
                         if isinstance(value := item.get(field), str) and MODEL.fullmatch(value)}
                for name in names:
                    if name in seen:
                        eligible.discard(name)
                    elif (item.get("name", name) == name and item.get("model", name) == name
                          and not (item.get("remote_host") or item.get("remote_model"))):
                        eligible.add(name)
                    seen.add(name)
            return OllamaInventory(self, frozenset(eligible))

        return self.request("/api/tags", None, {}, deadline or time.monotonic() + self.timeout, None, tags)

    def check_local_model(self, model, deadline, snapshot):
        if any(part.startswith("cloud") or part.endswith("-cloud")
               for part in re.split(r"[:/@]", model.lower())):
            raise Failure("ollama_cloud_model")
        snapshot = self.inventory(deadline) if snapshot is None else snapshot
        if snapshot.connection is not self or model not in snapshot.local_models:
            raise Failure("ollama_model_unavailable")

    @staticmethod
    def ollama(response, model, stream, deadline):
        if not response.getheader("Content-Type", "").lower().startswith("application/x-ndjson"):
            raise Failure("invalid_content_type")
        confirmed = False
        while line := read_line(response, deadline):
            data = object_(json_read(line))
            if data.get("error") or data.get("model") != model:
                raise Failure("model_or_protocol_mismatch")
            if not confirmed:
                stream.emit("confirmed", {"model": model})
                confirmed = True
            message = object_(data.get("message"))
            if message.get("role") != "assistant" or message.get("tool_calls"):
                raise Failure("unsupported_response")
            stream.text(message.get("content"))
            if data.get("done") is True:
                status = {"stop": "completed", "length": "incomplete"}.get(data.get("done_reason"))
                if status is None:
                    raise Failure("invalid_terminal")
                return Result(status, usage(data.get("prompt_eval_count"), data.get("eval_count")))
            if data.get("done") is not False:
                raise Failure("invalid_terminal")
        raise Failure("stream_lost")

    @staticmethod
    def openai(response, model, stream, deadline):
        if not response.getheader("Content-Type", "").lower().startswith("text/event-stream"):
            raise Failure("invalid_content_type")
        stream_id = None
        status = None
        refused = False
        saw_usage = False
        for payload in sse(response, deadline):
            if payload == b"[DONE]":
                if status is None:
                    raise Failure("invalid_terminal")
                if refused:
                    return Result("failed", stream.observed_usage, "provider_refusal")
                return Result(status, stream.observed_usage)
            data = object_(json_read(payload))
            if data.get("error") or data.get("model") != model or not isinstance(data.get("id"), str):
                raise Failure("model_or_protocol_mismatch")
            if stream_id is None:
                stream_id = data["id"]
                stream.emit("confirmed", {"model": model})
            if data["id"] != stream_id:
                raise Failure("stream_identity_mismatch")
            choices = data.get("choices")
            if not isinstance(choices, list) or len(choices) > 1:
                raise Failure("invalid_response")
            if choices:
                choice = object_(choices[0])
                delta = object_(choice.get("delta"))
                if (status is not None or saw_usage or type(choice.get("index")) is not int or choice["index"] != 0
                        or delta.get("tool_calls") or delta.get("function_call")
                        or delta.get("role", "assistant") != "assistant"
                        or delta.keys() - {"role", "content", "refusal", "reasoning_content", "reasoning",
                                           "tool_calls", "function_call"}):
                    raise Failure("unsupported_response")
                refusal = delta.get("refusal")
                if refusal is not None and not isinstance(refusal, str):
                    raise Failure("unsupported_response")
                refused = refused or bool(refusal)
                if not refused and delta.get("content") is not None:
                    stream.text(delta["content"])
                end = choice.get("finish_reason")
                if end is not None:
                    status = {"stop": "completed", "length": "incomplete",
                              "content_filter": "failed"}.get(end)
                    if status is None:
                        raise Failure("invalid_terminal")
            if data.get("usage") is not None:
                if saw_usage or status is None:
                    raise Failure("invalid_response")
                saw_usage = True
                stats = object_(data["usage"])
                details = object_(stats.get("prompt_tokens_details") or {})
                stream.observed_usage = usage(stats.get("prompt_tokens"), stats.get("completion_tokens"),
                                              details.get("cached_tokens"))
            elif not choices:
                raise Failure("unsupported_response")
        raise Failure("stream_lost")


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise Failure("timeout")
    return seconds


def read_line(response, deadline):
    remaining(deadline)
    line = response.readline(FRAME_LIMIT + 1)
    if len(line) > FRAME_LIMIT or line and not line.endswith(b"\n"):
        raise Failure("invalid_frame")
    return line


def sse(response, deadline):
    data = []
    size = 0
    while line := read_line(response, deadline):
        line = line.rstrip(b"\r\n")
        if not line:
            if data:
                yield b"\n".join(data)
                data.clear()
                size = 0
        elif line.startswith(b"data:"):
            field = line[5:].removeprefix(b" ")
            size += len(field) + 1
            if size > FRAME_LIMIT:
                raise Failure("invalid_frame")
            data.append(field)


def stop_socket(connection):
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
