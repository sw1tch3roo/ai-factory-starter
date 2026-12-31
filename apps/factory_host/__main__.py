"""Run the local owner API or initialize a separate Starter example."""

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
from pathlib import Path
import secrets
import sys
import time
from urllib.parse import parse_qs, urlsplit

from apps.factory_sessions.protocols import Failure, json_read
from apps.factory_sessions.service import error_code, key
from .host import APIError, Host, shape
from .setup import checked, dump, entry, init_instance


PREFIX = "/api/v1"
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/screen.js": ("screen.js", "text/javascript; charset=utf-8"),
          "/operations.js": ("operations.js", "text/javascript; charset=utf-8"),
          "/oss-work.js": ("oss-work.js", "text/javascript; charset=utf-8"),
          "/node-work.js": ("node-work.js", "text/javascript; charset=utf-8"),
          "/workflow.js": ("workflow.js", "text/javascript; charset=utf-8"),
          "/assets/console.css": ("assets/console.css", "text/css; charset=utf-8"),
          "/assets/icons.svg": ("assets/icons.svg", "image/svg+xml")}
ASSET_MIME = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png",
              ".webp": "image/webp", ".woff2": "font/woff2"}
BODY_LIMIT = 96 * 1024


def hash_text(value):
    return hashlib.sha256(value.encode()).digest()


class HttpServer(ThreadingHTTPServer):
    def __init__(self, port, host, *, local=False):
        self.host = host
        self.local = local
        builtin = Path(__file__).resolve().parent
        self.assets = {url: ((builtin / name).read_bytes(), content) for url, (name, content) in ASSETS.items()}
        for url, asset in host.config.get("assets", {}).items():
            content = ASSETS[url][1] if url in ASSETS else None
            if content is None and re.fullmatch(r"/assets/[A-Za-z0-9_-]+\.[A-Za-z0-9]+", url):
                content = ASSET_MIME.get(Path(url).suffix)
            if content is None:
                raise ValueError("invalid approved asset URL")
            self.assets[url] = (checked(entry(host.root, asset["path"]), asset["sha256"], 1024 * 1024), content)
        self.scope = secrets.token_hex(16) if local else None
        if local:
            body, content = self.assets["/"]
            markup = f'<body data-demo="true" data-launch-scope="{self.scope}">'.encode()
            self.assets["/"] = (body.replace(b"<body>", markup), content)
        self.pair_code = "" if local else secrets.token_urlsafe(24)
        self.pair_digest = hash_text(self.pair_code)
        self.pair_expiry = 0 if local else time.monotonic() + 600
        self.token = None
        self.console_owner = None
        self.token_expiry = 0
        from threading import BoundedSemaphore, RLock

        self.auth = RLock()
        self.slots = BoundedSemaphore(24)
        super().__init__(("127.0.0.1", port), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.authority

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def handle_error(self, request, client_address):
        # Keep request data and URLs out of process logs.
        return

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(8)
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def local_code(self):
        with self.auth:
            code = secrets.token_hex(8)
            self.pair_digest = hash_text(code)
            self.pair_expiry = time.monotonic() + 120
            return code

    def pair(self, body):
        console = isinstance(body, dict) and "previous_token" in body
        shape(body, "code previous_token" if console else "code")
        previous = body.get("previous_token")
        if previous is not None and (not isinstance(previous, str) or len(previous) > 128):
            raise APIError(401, "pairing_denied")
        code = body["code"]
        if not isinstance(code, str) or len(code) > 128:
            raise APIError(401, "pairing_denied")
        with self.auth:
            if time.monotonic() >= self.pair_expiry or not secrets.compare_digest(hash_text(code), self.pair_digest):
                raise APIError(401, "pairing_denied")
            token = secrets.token_urlsafe(32)
            credential = hash_text(self.scope + token).hex() if self.local else token
            digest = hash_text(credential)
            extra = {}
            if self.local:
                self.console_owner, resumed = self.host.journal.pair_local(digest)
                extra = {"resumed": resumed}
            elif console:
                self.console_owner, resumed = self.host.journal.pair_console(hash_text(previous) if previous else None, digest)
                extra = {"resumed": resumed}
            self.pair_expiry = 0
            self.token = digest
            self.token_expiry = time.monotonic() + 8 * 3600
        return {"token": token, "expires_in": 8 * 3600} | extra

    def authorization(self, header):
        with self.auth:
            valid = (isinstance(header, str) and header.startswith("Bearer ") and len(header) <= 128
                    and time.monotonic() < self.token_expiry
                    and secrets.compare_digest(hash_text(header[7:]), self.token))
            return valid, self.console_owner


class Handler(BaseHTTPRequestHandler):
    server_version = "FactoryHost"
    sys_version = ""

    def log_message(self, *_):
        return

    def do_GET(self):
        self.handle_api(False)

    def do_POST(self):
        self.handle_api(True)

    def do_PUT(self):
        self.handle_api(True)

    def do_DELETE(self):
        self.handle_api(True)

    def do_OPTIONS(self):
        self.reply(405, {"error": "method_denied"})

    def headers_for(self, status, length, content):
        self.send_response(status)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
                         "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()

    def reply(self, status, body):
        data = dump(body).encode()
        self.headers_for(status, len(data), "application/json")
        self.wfile.write(data)

    def header(self, name):
        values = self.headers.get_all(name, [])
        if len(values) > 1:
            raise APIError(400, "duplicate_header")
        return values[0] if values else None

    def body(self):
        if self.header("Transfer-Encoding") is not None or self.header("Content-Type") != "application/json":
            raise APIError(415, "json_required")
        value = self.header("Content-Length")
        if value is None or len(value) > 8 or not value.isascii() or not value.isdecimal():
            raise APIError(400, "invalid_length")
        length = int(value)
        if not 0 < length <= BODY_LIMIT:
            raise APIError(413, "body_too_large")
        return json_read(self.rfile.read(length))

    def handle_api(self, mutate):
        try:
            self.dispatch(mutate)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except APIError as error:
            self.safe_reply(error.status, str(error))
        except (ValueError, Failure) as error:
            self.safe_reply(400, error_code(error, "invalid_request"))
        except Exception:
            self.safe_reply(500, "host_error")

    def safe_reply(self, status, code):
        try:
            self.reply(status, {"error": code})
        except OSError:
            return

    def dispatch(self, mutate):
        server = self.server
        if self.header("Host") != server.authority:
            raise APIError(421, "host_denied")
        origin = self.header("Origin")
        if (origin is not None and origin != server.origin or mutate and origin != server.origin
                or self.header("Sec-Fetch-Site") not in (None, "none", "same-origin")):
            raise APIError(403, "origin_denied")
        target = urlsplit(self.path)
        if target.scheme or target.netloc or target.fragment or len(self.path) > 256:
            raise APIError(400, "invalid_target")
        path = target.path
        if not mutate and not target.query and path in server.assets:
            asset, content = server.assets[path]
            self.headers_for(200, len(asset), content)
            self.wfile.write(asset)
            return
        if target.query and (mutate or path != PREFIX + "/events"):
            raise APIError(400, "invalid_query")
        if server.local and self.header("X-Switchyard-Launch") != server.scope:
            raise APIError(401, "authentication_required")
        draft_prefix = PREFIX + "/oss-hint-drafts/"
        if self.command in ("PUT", "DELETE") and not path.startswith(draft_prefix):
            raise APIError(405, "method_denied")
        if mutate and path == PREFIX + "/pair":
            self.reply(201, server.pair(self.body()))
            return
        authorized, owner = server.authorization(self.header("Authorization"))
        if not authorized:
            raise APIError(401, "authentication_required")
        if path.startswith(draft_prefix):
            parts = path.removeprefix(draft_prefix).split("/")
            if len(parts) != 4:
                raise APIError(404, "not_found")
            if self.command not in ("GET", "PUT", "DELETE"):
                raise APIError(405, "method_denied")
            self.reply(200, server.host.hint_draft(owner, *parts, self.command,
                                                   self.body() if mutate else None))
        elif mutate and path == PREFIX + "/console/theme":
            if owner is None:
                raise APIError(403, "conversation_denied")
            body = self.body()
            shape(body, "theme")
            if body["theme"] not in ("system", "light", "dark"):
                raise APIError(400, "invalid_theme")
            self.reply(200, {"theme": server.host.journal.theme(owner, body["theme"])})
        elif mutate and path in (PREFIX + "/console/thread", PREFIX + "/console/draft"):
            self.reply(200, server.host.conversation(owner, self.body(), save=path.endswith("/draft")))
        elif mutate and path == PREFIX + "/commands":
            self.reply(*server.host.submit(self.body(), owner))
        elif mutate and path.startswith(PREFIX + "/commands/") and path.endswith("/close"):
            cid = key(path.split("/")[-2])
            if path != PREFIX + "/commands/" + cid + "/close":
                raise APIError(404, "not_found")
            if not server.host.journal.permits(owner, command=cid):
                raise APIError(403, "conversation_denied")
            self.reply(200, server.host.close_command(cid, self.body(), owner))
        elif not mutate and path == PREFIX + "/routes":
            self.reply(200, server.host.route_catalog(owner))
        elif not mutate and path == PREFIX + "/wizard":
            self.reply(200, server.host.wizard.state(owner))
        elif not mutate and path == PREFIX + "/state":
            self.reply(200, server.host.state(owner))
        elif not mutate and path.startswith(PREFIX + "/commands/"):
            cid = key(path.split("/")[-1])
            if path != PREFIX + "/commands/" + cid:
                raise APIError(404, "not_found")
            if not server.host.journal.permits(owner, command=cid):
                raise APIError(403, "conversation_denied")
            row = server.host.journal.command(cid)
            if not row:
                raise APIError(404, "unknown_command")
            self.reply(200, row[1])
        elif not mutate and path == PREFIX + "/events":
            query = parse_qs(target.query, strict_parsing=bool(target.query), max_num_fields=2)
            if set(query) - {"after", "wait"}:
                raise APIError(400, "invalid_query")

            def number(field):
                (value,) = query.get(field, ["0"])
                if not value.isascii() or not value.isdecimal() or len(value) > 15:
                    raise APIError(400, "invalid_query")
                return int(value)

            after, wait = number("after"), number("wait")
            if not 0 <= wait <= 2000:
                raise APIError(400, "invalid_wait")
            self.reply(200, server.host.journal.feed(after, wait / 1000, owner))
        else:
            raise APIError(404, "not_found")


def main():
    parser = argparse.ArgumentParser(prog="factory-host")
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser("init")
    initialize.add_argument("root", type=Path)
    for flag in ("bootstrap", "bootstrap-sha", "release", "release-sha", "fixture-url"):
        initialize.add_argument("--" + flag, required=True)
    initialize.add_argument("--node-base-bin", type=Path)
    initialize.add_argument("--node-target-bin", type=Path)
    listen = commands.add_parser("serve")
    listen.add_argument("root", type=Path)
    listen.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "init":
            tools = (args.node_base_bin, args.node_target_bin)
            if any(tools) and not all(tools):
                raise ValueError("provide both Node bundle paths")
            init_instance(args.root, args.bootstrap, args.bootstrap_sha, args.release, args.release_sha,
                          args.fixture_url, node_tools=tools if all(tools) else None)
            return 0
        if (args.root / "local.json").exists():
            raise ValueError("use the local launcher for this instance")
        host = Host(args.root)
        try:
            with HttpServer(args.port, host) as server:
                print(dump({"mode": "local", "address": server.origin, "pairing_code": server.pair_code,
                            "pairing_expires_in": 600}), flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
        finally:
            host.close()
    except (OSError, ValueError, Failure):
        print("Host setup failed. Check the private instance configuration and approved release files.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
