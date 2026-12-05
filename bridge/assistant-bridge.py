#!/usr/bin/env python3
"""Assistant bridge: lets Assistant run commands and read files on this computer.

It only connects out to Assistant's server, so nothing here is opened to the
internet, and it only acts while it's running: stop it (Ctrl+C) and the
assistant can't reach this computer. Every action is printed here as it happens.

    python3 assistant-bridge.py pair CODE   first time: pair with the code from the Plugins page
    python3 assistant-bridge.py             afterwards: start the bridge
    python3 assistant-bridge.py --ask       also ask here before each command or file write

Plain Python 3.8+, no packages to install. Linux and macOS.
"""

import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SERVER = os.environ.get("ASSISTANT_SERVER", "{{SERVER}}")  # filled in when downloaded
TOKEN_FILE = Path.home() / ".config" / "assistant-bridge" / "token"
OUTPUT_CHARS = 8000   # longer command output keeps its start and end
READ_CHARS = 20000    # how much of a file the assistant gets to read
LIST_ENTRIES = 200


# ---------- Talking to the server ----------


def request(method, path, body=None, token=None, timeout=40):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(SERVER + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "assistant-bridge/1")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def pair(code):
    name = socket.gethostname()
    try:
        token = request("POST", "/api/bridge/pair", {"code": code, "name": name})["token"]
    except urllib.error.HTTPError as err:
        sys.exit("Pairing failed: " + json.loads(err.read()).get("detail", str(err)))
    # Only this user can read the token: it lets the assistant act on this computer.
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    TOKEN_FILE.touch(mode=0o600)
    TOKEN_FILE.write_text(token)
    print("Paired as '%s'. The token is saved in %s" % (name, TOKEN_FILE))
    return token


# ---------- Doing the jobs ----------


def confirm(what):
    answer = input("  Allow %s? [y/N] " % what).strip().lower()
    return answer in ("y", "yes")


def run_shell(job, ask):
    command = job["command"]
    print("$ " + command)
    if ask and not confirm("this command"):
        return {"error": "The user declined this command on their computer."}
    shell = os.environ.get("SHELL", "/bin/sh")
    try:
        done = subprocess.run(
            [shell, "-c", command], cwd=str(Path.home()), timeout=120,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {"error": "The command was stopped after 120 seconds."}
    output = done.stdout.decode("utf-8", errors="replace")
    if len(output) > OUTPUT_CHARS:
        half = OUTPUT_CHARS // 2
        output = output[:half] + "\n[... output cut ...]\n" + output[-half:]
    return {"output": output, "exit_code": done.returncode}


def read_file(job, ask):
    path = Path(job["path"]).expanduser()
    print("read " + str(path))
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read(READ_CHARS + 1)
    if len(text) > READ_CHARS:
        text = text[:READ_CHARS] + "\n[... file continues ...]"
    return {"output": text}


def list_files(job, ask):
    path = Path(job.get("path") or "~").expanduser()
    print("list " + str(path))
    entries = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    lines = [p.name + ("/" if p.is_dir() else "") for p in entries[:LIST_ENTRIES]]
    if len(entries) > LIST_ENTRIES:
        lines.append("... and %d more" % (len(entries) - LIST_ENTRIES))
    return {"output": "\n".join(lines) or "(empty folder)"}


def write_file(job, ask):
    path = Path(job["path"]).expanduser()
    print("write " + str(path))
    if ask and not confirm("writing this file"):
        return {"error": "The user declined this write on their computer."}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(job["content"])
    return {"output": "Wrote %d characters to %s" % (len(job["content"]), path)}


HANDLERS = {"shell": run_shell, "read": read_file, "list": list_files, "write": write_file}


def handle(job, ask):
    handler = HANDLERS.get(job.get("type"))
    if handler is None:
        return {"error": "This bridge doesn't know how to do '%s'. Update it." % job.get("type")}
    try:
        return handler(job, ask)
    except OSError as err:  # a missing file, no permission, ...
        return {"error": str(err)}


# ---------- Main loop ----------


def serve(token, ask):
    print("Connected to %s as %s. Waiting for the assistant... (Ctrl+C to stop)" % (SERVER, socket.gethostname()))
    failures = 0
    while True:
        try:
            # Waits up to ~25 s on the server for a job, then asks again.
            job = request("GET", "/api/bridge/jobs", token=token)["job"]
            failures = 0
        except urllib.error.HTTPError as err:
            if err.code == 401:
                TOKEN_FILE.unlink(missing_ok=True)
                sys.exit("This computer was disconnected on the Plugins page. Pair it again to reconnect.")
            failures += 1
        except (urllib.error.URLError, OSError):
            failures += 1
        else:
            if job:
                result = handle(job, ask)
                try:
                    request("POST", "/api/bridge/jobs/" + job["id"], result, token=token)
                except (urllib.error.URLError, OSError):
                    print("  (couldn't send the result back)")
            continue
        # The server is unreachable (asleep at night, or the network dropped): back off.
        wait = min(60, 5 * failures)
        print("Can't reach the server, trying again in %d s..." % wait)
        time.sleep(wait)


def main():
    sys.stdout.reconfigure(line_buffering=True)  # show each action at once, even in a log file
    args = sys.argv[1:]
    if "{{" in SERVER:
        sys.exit("Set ASSISTANT_SERVER, or download this file from your Assistant's /bridge.py.")
    if platform.system() not in ("Linux", "Darwin"):
        sys.exit("The bridge supports Linux and macOS for now.")
    ask = "--ask" in args
    if args[:1] == ["pair"] and len(args) >= 2:
        token = pair(args[1])
    elif TOKEN_FILE.exists():
        token = TOKEN_FILE.read_text().strip()
    else:
        sys.exit(__doc__)
    try:
        serve(token, ask)
    except KeyboardInterrupt:
        print("\nStopped. The assistant can't reach this computer now.")


if __name__ == "__main__":
    main()
