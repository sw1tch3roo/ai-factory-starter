"""Launch or reconnect to an explicitly selected private local instance."""

import argparse
import errno
import fcntl
import json
import os
from pathlib import Path
import shutil
import socket
from socketserver import StreamRequestHandler, UnixStreamServer
import stat
import subprocess
import sys
from threading import Thread
import time
from urllib.parse import urlsplit

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from apps.factory_sessions.protocols import Failure
from apps.factory_host.__main__ import HttpServer
from apps.factory_host.host import Host
from apps.factory_host.local_registration import (check_workspace, executor_profile, finish_setup,
                                                  paired_tools, verify_tools)
from apps.factory_host.setup import APPROVED, BOOT_SHA, RELEASE_SHA, SOURCE, checked, init_instance

MARKER = "local.json"
SOCKET = ".switchyard.sock"
FORMAT = '{"version":1}\n'
ACTIONS = ("Continue my instance", "New workspace", "Stop my instance", "New workspace with options")


def doctor():
    if sys.version_info < (3, 11) or sys.platform not in ("darwin", "linux"):
        raise ValueError("Switchyard needs Python 3.11 or newer on macOS or Linux.")
    boot = APPROVED / "factory.py"
    release = APPROVED / "factory-1.0.1.pyz"
    checked(boot, BOOT_SHA, 256 * 1024)
    checked(release, RELEASE_SHA, 4 * 1024 * 1024)
    return boot, release


def choose_root(path, *, existing=True):
    path = Path(path).expanduser()
    if not path.is_absolute():
        raise ValueError("Choose an absolute instance path.")
    if path.is_symlink():
        raise ValueError("Choose the actual instance folder instead of a symbolic link.")
    root = path.resolve(strict=existing)
    protected = next((parent for parent in SOURCE.parents if parent.suffix == ".app"), SOURCE)
    if root.is_relative_to(protected) or protected.is_relative_to(root):
        raise ValueError("Choose a separate folder outside the application and its source tree.")
    if existing:
        info = root.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("The selected instance folder must be private and owned by this system account.")
        fd = os.open(root / MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
                    or info.st_nlink != 1 or file.read(64) != FORMAT.encode()):
                raise ValueError("This folder is not a confirmed local Switchyard instance.")
    return root


def receive(stream):
    data = stream.readline(8193)
    if len(data) > 8192 or not data.endswith(b"\n"):
        raise ValueError("Invalid local control response.")
    return json.loads(data)


class ControlHandler(StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(2)
        try:
            request = receive(self.rfile)
            server = self.server
            if request == {"action": "pair", "root": str(server.root)}:
                response = {"address": server.http.origin, "code": server.http.local_code()}
            elif request == {"action": "stop", "root": str(server.root)}:
                response = {"stopping": True}
                server.http.shutdown()
            else:
                response = {"error": "The selected instance moved while running or its owner could not be confirmed."}
            self.wfile.write((json.dumps(response) + "\n").encode())
        except (OSError, ValueError):
            return


class Control(UnixStreamServer):
    def handle_error(self, *_):
        pass


def serve(path):
    doctor()
    root = choose_root(path)
    check_workspace(root)
    os.chdir(root)
    host = Host(root)
    try:
        if os.path.lexists(SOCKET):
            info = Path(SOCKET).lstat()
            if info.st_uid != os.geteuid() or not stat.S_ISSOCK(info.st_mode):
                raise ValueError("The local control path is not an owned socket.")
            Path(SOCKET).unlink()
        with HttpServer(0, host, local=True) as http:
            with Control(SOCKET, ControlHandler) as control:
                try:
                    Path(SOCKET).chmod(0o600)
                    control.root, control.http = root, http
                    thread = Thread(target=control.serve_forever, daemon=True)
                    thread.start()
                    try:
                        http.serve_forever()
                    finally:
                        control.shutdown()
                        thread.join()
                finally:
                    Path(SOCKET).unlink()
    finally:
        host.close()


def exchange(root, action):
    os.chdir(root)
    info = Path(SOCKET).lstat()
    if info.st_uid != os.geteuid() or not stat.S_ISSOCK(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("The selected instance does not have a private control socket.")
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(3)
        client.connect(SOCKET)
        client.sendall((json.dumps({"action": action, "root": str(root)}) + "\n").encode())
        with client.makefile("rb") as stream:
            response = receive(stream)
    if "error" in response:
        raise ValueError(response["error"])
    return response


def contact(root, *, stop=False):
    action = "stop" if stop else "pair"
    try:
        response = exchange(root, action)
    except OSError as error:
        if error.errno not in (errno.ENOENT, errno.ECONNREFUSED):
            raise
        if stop:
            return {"stopping": False}
    else:
        if stop:
            deadline = time.monotonic() + 5
            with (root / "host.lock").open("rb") as lease:
                while time.monotonic() < deadline:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        time.sleep(0.05)
                    else:
                        return {"stopped": True}
        return response

    child = subprocess.Popen([sys.executable, "-IB", str(Path(__file__).resolve()), "_serve", str(root)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             cwd=root, start_new_session=True)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        child.poll()
        try:
            return exchange(root, action)
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ECONNREFUSED):
                raise
        time.sleep(0.05)
    raise ValueError("The local host did not start. Check that its folder is still private and run the readiness check.")


class MacDialog:
    @staticmethod
    def script(source):
        result = subprocess.run(["/usr/bin/osascript", "-"], input=source, text=True, capture_output=True)
        if result.returncode and "(-128)" not in result.stderr:
            raise ValueError("The macOS dialog could not be opened.")
        return result.stdout.rstrip("\n") if not result.returncode else ""

    def select(self, options, prompt, default):
        choices = "{" + ", ".join(map(json.dumps, options)) + "}"
        return self.script(f'''set picked to choose from list {choices} with title "Switchyard" with prompt {json.dumps(prompt)} default items {{{json.dumps(default)}}}
if picked is false then return ""
return item 1 of picked''')

    def select_action(self):
        return self.select(ACTIONS, "Continue in an existing private folder, or create a separate workspace.", ACTIONS[0])

    def options(self):
        demo, approved, starter = "Scripted demo executors", "Load an approved executor profile", "Starter executor only"
        selection = self.select((demo, approved, starter), "Choose executors for the new workspace.", demo)
        if not selection:
            return None
        profile = None
        if selection == approved:
            file = self.script('return POSIX path of (choose file with prompt "Choose the approved loopback executor profile.")')
            if not file:
                return None
            digest = self.script('''set panel to display dialog "Paste the SHA-256 provided by the operator who approved this profile." default answer "" with title "Approve executor profile" buttons {"Cancel", "Use profile"} default button 2 cancel button 1
return text returned of panel''')
            if not digest:
                return None
            profile = executor_profile(file, digest.strip())
        otherwise, choose = "Continue without training tools", "Choose Node/npm folder"
        selection_tools = self.select((otherwise, choose), "Node and OSS training are optional.", otherwise)
        if not selection_tools:
            return None
        paths, oss = None, False
        if selection_tools == choose:
            folder = self.script('return POSIX path of (choose folder with prompt "Choose the folder that contains both approved Node/npm distributions.")')
            if not folder:
                return None
            try:
                paths = verify_tools(paired_tools(folder))
            except (OSError, ValueError) as error:
                self.show(str(error) if isinstance(error, ValueError) else
                          "The training folder could not be opened. Starter can still run.")
            if paths:
                node, both, skip = "Use Node training", "Use Node and OSS training", "Continue without training tools"
                tools = self.select((node, both, skip),
                    "Verified Node 22.24.0 with npm 10.9.9 and Node 24.24.0 with npm 11.21.3. "
                    "OSS uses synthetic data and fixes this workspace to its original folder.", skip)
                if not tools:
                    return None
                oss = tools == both
                if tools == skip:
                    paths = None
        return {"demos": selection == demo, "profile": profile, "tools": paths, "oss": oss}

    def select_path(self, create):
        dialog = ('choose file name with prompt "Name a new private Switchyard state folder. Choose a location outside the application." default name "Switchyard State"'
                  if create else 'choose folder with prompt "Choose your existing private Switchyard state folder."')
        return self.script(f"return POSIX path of ({dialog})")

    def show(self, message):
        self.script(f'display dialog {json.dumps(message, ensure_ascii=False)} with title "Switchyard" buttons {{"OK"}} default button 1')

    def connect(self, address, code):
        message = "Copy this code into the browser within two minutes."
        response = self.script(f'''set panel to display dialog "{message}" default answer "{code}" with title "Connect to Switchyard" buttons {{"Cancel", "Open browser"}} default button 2
return button returned of panel''')
        if response == "Open browser":
            subprocess.run(["/usr/bin/open", address], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class TkDialog:
    def __init__(self):
        import tkinter
        from tkinter import filedialog, messagebox, simpledialog

        self.window = tkinter.Tk()
        self.window.withdraw()
        self.file, self.message, self.dialog = filedialog, messagebox, simpledialog

    def select_action(self):
        value = self.dialog.askstring("Switchyard", "Enter 1 to continue, 2 for a new workspace, or 3 to stop.")
        return ACTIONS[int(value) - 1] if value in ("1", "2", "3") else ""

    def select_path(self, create):
        return (self.file.asksaveasfilename(title="Name a new private state folder", initialfile="Switchyard State")
                if create else self.file.askdirectory(title="Choose your private state folder"))

    def show(self, message):
        self.message.showinfo("Switchyard", message)

    def connect(self, address, code):
        import webbrowser

        if self.dialog.askstring("Connect to Switchyard", "Copy this code, then press OK to open the browser.",
                                 initialvalue=code) is not None:
            webbrowser.open(address)


def operate(action, path, dialog, tools=None, *, demos=True, profile=None, oss=False):
    boot, release = doctor()
    create = action in (ACTIONS[1], ACTIONS[3])
    root = choose_root(path, existing=not create)
    if not create and (tools or profile or oss):
        raise ValueError("Register executors and training tools when creating a new workspace.")
    if oss and not tools:
        raise ValueError("OSS training needs the approved Node/npm folder.")
    if create:
        init_instance(root, boot, BOOT_SHA, release, RELEASE_SHA, None, node_tools=tools, demo=True)
        try:
            finish_setup(root, profile=profile, demos=demos, oss_node=tools[1] / "node" if oss else None)
            (root / MARKER).write_text(FORMAT, encoding="ascii")
        except BaseException:
            shutil.rmtree(root)
            raise
    elif action == ACTIONS[0]:
        check_workspace(root)
    result = contact(root, stop=action == ACTIONS[2])
    if result.get("stopped"):
        dialog.show("The local host stopped.")
    elif "stopping" in result:
        dialog.show("Stop requested. The host is closing its work." if result["stopping"] else "The host is already stopped.")
    else:
        address, code = result["address"], result["code"]
        target = urlsplit(address)
        if (target.scheme != "http" or target.netloc != f"127.0.0.1:{target.port}" or not target.port
                or target.path or target.query or target.fragment
                or len(code) != 16 or any(char not in "0123456789abcdef" for char in code)):
            raise ValueError("The local service returned an invalid connection.")
        dialog.connect(address, code)


def main(argv=None, *, dialog=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--doctor", action="store_true")
    tools = parser.add_mutually_exclusive_group()
    tools.add_argument("--node-tools", nargs=2, type=Path, metavar=("BASE_BIN", "TARGET_BIN"))
    tools.add_argument("--tools-folder", type=Path)
    parser.add_argument("--oss-demo", action="store_true")
    parser.add_argument("--executor-profile", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("internal", nargs="*", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.internal:
        if len(args.internal) != 2 or args.internal[0] != "_serve":
            parser.error("unexpected command")
        serve(args.internal[1])
        return 0
    if args.doctor:
        try:
            doctor()
        except (OSError, ValueError) as error:
            parser.exit(1, f"Readiness check failed: {error}\n")
        print("Ready: approved Factory release and supported Python.")
        return 0
    try:
        dialog = dialog or (MacDialog() if sys.platform == "darwin" else TkDialog())
        if args.node_tools and not all(path.is_absolute() for path in args.node_tools):
            raise ValueError("Node/npm pairs need explicit absolute bin paths.")
        action = dialog.select_action()
        if action not in ACTIONS:
            return 0
        if action == ACTIONS[3]:
            if not isinstance(dialog, MacDialog):
                raise ValueError("Workspace options are available in the macOS launcher.")
            if args.node_tools or args.tools_folder or args.oss_demo or args.executor_profile:
                raise ValueError("Use New workspace with the command-line registration options.")
            options = dialog.options()
            if options is None:
                return 0
        else:
            paths = verify_tools(paired_tools(args.tools_folder)) if args.tools_folder else args.node_tools
            if args.oss_demo and paths and not args.tools_folder:
                paths = verify_tools(paths)
            profile = executor_profile(*args.executor_profile) if args.executor_profile else None
            options = {"tools": paths, "oss": args.oss_demo, "profile": profile, "demos": profile is None}
        if path := dialog.select_path(action in (ACTIONS[1], ACTIONS[3])):
            operate(action, path, dialog, **options)
    except (OSError, ValueError, Failure, ImportError) as error:
        if dialog:
            dialog.show(str(error))
        else:
            print("A graphical session with Tk is required for this launcher.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
