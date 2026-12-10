#!/usr/bin/env python3
"""Assistant bridge: lets Assistant run commands, use files and see and use the screen of this computer.

It only connects out to Assistant's server, so nothing here is opened to the
internet, and it only acts while it's running: stop it (Ctrl+C) and the
assistant can't reach this computer. Every action is printed here as it happens.

A command that is still running is stopped, with everything it started, when it
passes its time limit, when you press Ctrl+C here, or when the reply that asked
for it is stopped in the chat (noticed within a couple of seconds). What a command
did before that moment stays done, and so does a file write, click or key press,
which is over the moment it starts: stopping can't take those back.

    python3 assistant-bridge.py pair CODE   first time: pair with the code from the Plugins page
    python3 assistant-bridge.py             afterwards: start the bridge
    python3 assistant-bridge.py --ask       also ask here before each command, write or screen action
    python3 assistant-bridge.py --no-screen never let it see or use the screen

Plain Python 3.8+, no packages to install. Linux and macOS. Screen control needs
grim and wtype on sway, or cliclick on macOS.
"""

import base64
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SERVER = os.environ.get("ASSISTANT_SERVER", "{{SERVER}}")  # filled in when downloaded
TOKEN_FILE = Path.home() / ".config" / "assistant-bridge" / "token"
OUTPUT_CHARS = 8000   # longer command output keeps its start and end
SHELL_SECONDS = 120   # a command still running after this is stopped
CHECK_EVERY = 2       # seconds between asking the server whether a running command is still wanted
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


class Clip:
    """The start and the end of a command's output, however much there is in
    between. Output is read as it comes and the middle thrown away at once, so a
    command that prints gigabytes costs a few kilobytes of memory here."""

    def __init__(self, limit):
        self.half = limit // 2
        self.head = b""
        self.tail = b""
        self.total = 0

    def add(self, data):
        self.total += len(data)
        room = self.half - len(self.head)
        if room > 0:
            self.head, data = self.head + data[:room], data[room:]
        if data:
            self.tail = (self.tail + data)[-self.half:]

    def text(self):
        cut = self.total - len(self.head) - len(self.tail)
        middle = b"\n[... %d bytes of output cut ...]\n" % cut if cut else b""
        return (self.head + middle + self.tail).decode("utf-8", errors="replace")


def drain(stream, clip):
    for chunk in iter(lambda: stream.read1(65536), b""):
        clip.add(chunk)


def stop_group(proc):
    """Stops a command and everything it started. They share a process group of
    their own (see run_shell), so nothing is left running behind the shell."""
    for sig, wait in ((signal.SIGTERM, 2), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            continue
        # The shell is gone; anything of its group that ignored the polite signal gets the other.
        if sig == signal.SIGTERM:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        break


def run_shell(job, ask, wanted=lambda: True):
    """wanted(): whether the assistant still waits for this command; asked every
    CHECK_EVERY seconds while it runs."""
    command = job["command"]
    print("$ " + command)
    if ask and not confirm("this command"):
        return {"error": "The user declined this command on their computer."}
    shell = os.environ.get("SHELL", "/bin/sh")
    proc = subprocess.Popen(
        [shell, "-c", command], cwd=str(Path.home()),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True,  # a process group of its own, so all of it can be stopped
    )
    clip = Clip(OUTPUT_CHARS)
    reader = threading.Thread(target=drain, args=(proc.stdout, clip), daemon=True)
    reader.start()
    deadline = time.time() + SHELL_SECONDS
    stopped = None
    try:
        while stopped is None:
            try:
                proc.wait(timeout=CHECK_EVERY)
                break
            except subprocess.TimeoutExpired:
                pass
            if time.time() > deadline:
                stopped = "The command was stopped after %d seconds." % SHELL_SECONDS
            elif not wanted():
                stopped = "The command was stopped: the assistant's reply was stopped."
    finally:
        # Also on Ctrl+C. A command that finished by itself is left alone: what it
        # put in the background on purpose ("server &") may go on.
        if proc.poll() is None:
            stop_group(proc)
    reader.join(timeout=1)
    if stopped:
        print("  " + stopped)
        return {"error": stopped}
    return {"output": clip.text(), "exit_code": proc.returncode}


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


# ---------- The screen: look, click, type ----------
#
# Positions are 0-1000 across and down the screenshot (500,500 is the middle):
# that's how the vision model naturally answers, and it works on any screen
# size or Retina scaling. Each action replies with a fresh screenshot, so the
# assistant sees what happened.

SHOT_WIDTH = 1280  # screenshots are scaled down to this: plenty to read, fewer tokens
SETTLE = 0.8       # seconds to let the screen update before the follow-up screenshot

KEY_NAMES = {  # friendly names -> X keysym names (used by wtype)
    "enter": "Return", "return": "Return", "tab": "Tab", "esc": "Escape", "escape": "Escape",
    "backspace": "BackSpace", "delete": "Delete", "space": "space", "home": "Home", "end": "End",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "pageup": "Page_Up", "pagedown": "Page_Down",
}
MODIFIERS = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift",
             "super": "logo", "cmd": "logo", "command": "logo", "meta": "logo", "win": "logo"}


class ScreenError(Exception):
    """Something the user has to fix on their side (a missing tool, a permission)."""


def need(program, hint):
    if not shutil.which(program):
        raise ScreenError("'%s' isn't installed on the user's computer. %s" % (program, hint))


def run(args, data=None):
    done = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise ScreenError("%s failed: %s" % (args[0], done.stderr.decode(errors="replace").strip()))
    return done.stdout


def split_keys(combo):
    """'ctrl+shift+t' -> (['ctrl', 'shift'], 't')"""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        raise ScreenError("No key given.")
    mods = [MODIFIERS.get(p) for p in parts[:-1]]
    if None in mods:
        raise ScreenError("Unknown modifier in '%s'. Use ctrl, alt, shift or super." % combo)
    return mods, parts[-1]


class Sway:
    """Linux with the sway window manager (Wayland)."""

    def __init__(self):
        need("grim", "Install it with the system's package manager (e.g. pacman -S grim).")

    def output(self):
        outputs = [o for o in json.loads(run(["swaymsg", "-t", "get_outputs"])) if o.get("active")]
        if not outputs:
            raise ScreenError("sway reports no active screen.")
        return next((o for o in outputs if o.get("focused")), outputs[0])

    def screenshot(self):
        out = self.output()
        scale = min(1.0, SHOT_WIDTH / out["rect"]["width"])
        return run(["grim", "-o", out["name"], "-s", "%.3f" % scale, "-t", "jpeg", "-q", "75", "-"])

    def pointer(self, x, y):
        """0-1000 on the screenshot -> sway's layout pixels (outputs sit side by side)."""
        rect = self.output()["rect"]
        px = rect["x"] + x / 1000 * rect["width"]
        py = rect["y"] + y / 1000 * rect["height"]
        run(["swaymsg", "seat - cursor set %d %d" % (px, py)])
        time.sleep(0.1)  # let the window under the pointer notice it arrived

    def press(self, button):
        run(["swaymsg", "seat - cursor press %s" % button])
        run(["swaymsg", "seat - cursor release %s" % button])

    def click(self, x, y, button, double):
        self.pointer(x, y)
        for _ in range(2 if double else 1):
            self.press("button3" if button == "right" else "button1")

    def scroll(self, x, y, direction):
        self.pointer(x, y)
        for _ in range(5):  # buttons 4 and 5 are the scroll wheel
            self.press("button4" if direction == "up" else "button5")

    def type(self, text):
        need("wtype", "Install it with the system's package manager (e.g. pacman -S wtype).")
        run(["wtype", "-"], data=text.encode())  # "-" reads the text from stdin, so any text is safe

    def key(self, combo):
        need("wtype", "Install it with the system's package manager (e.g. pacman -S wtype).")
        mods, key = split_keys(combo)
        args = ["wtype"]
        for mod in mods:
            args += ["-M", mod]
        args += ["-k", KEY_NAMES.get(key, key)]
        for mod in reversed(mods):
            args += ["-m", mod]
        run(args)


class Mac:
    """macOS. The terminal running the bridge needs Screen Recording and
    Accessibility permission (System Settings > Privacy & Security)."""

    CLICLICK_KEYS = {"enter": "return", "return": "return", "tab": "tab", "esc": "esc", "escape": "esc",
                     "backspace": "delete", "delete": "fwd-delete", "space": "space", "home": "home",
                     "end": "end", "up": "arrow-up", "down": "arrow-down", "left": "arrow-left",
                     "right": "arrow-right", "pageup": "page-up", "pagedown": "page-down"}
    CLICLICK_MODS = {"ctrl": "ctrl", "alt": "alt", "shift": "shift", "logo": "cmd"}

    def __init__(self):
        need("cliclick", "Install it with Homebrew: brew install cliclick")

    def screenshot(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "screen.jpg")
            run(["screencapture", "-x", "-t", "jpg", path])
            run(["sips", "-Z", str(SHOT_WIDTH), path])  # scale down, keeping the shape
            with open(path, "rb") as f:
                return f.read()

    def pointer(self, x, y):
        """0-1000 -> screen points (what cliclick uses, whatever the Retina scale)."""
        bounds = run(["osascript", "-e", 'tell application "Finder" to get bounds of window of desktop'])
        width, height = [int(n) for n in bounds.decode().split(",")[2:]]
        return "%d,%d" % (x / 1000 * width, y / 1000 * height)

    def click(self, x, y, button, double):
        action = "rc" if button == "right" else "dc" if double else "c"
        run(["cliclick", "%s:%s" % (action, self.pointer(x, y))])

    def scroll(self, x, y, direction):
        # cliclick has no scroll wheel. The pointer is moved there ("m:", which doesn't
        # click) and Page Up/Down goes to whatever has the focus. Never a click: under
        # the pointer could be "Buy" or "Delete", and scrolling is done without asking.
        point = self.pointer(x, y)
        run(["cliclick", "m:" + point, "kp:" + ("page-up" if direction == "up" else "page-down")])

    def type(self, text):
        run(["cliclick", "t:" + text])

    def key(self, combo):
        mods, key = split_keys(combo)
        mods = [self.CLICLICK_MODS[m] for m in mods]
        press = "kp:" + self.CLICLICK_KEYS[key] if key in self.CLICLICK_KEYS else "t:" + key
        args = ["cliclick"]
        if mods:
            args.append("kd:" + ",".join(mods))
        args.append(press)
        if mods:
            args.append("ku:" + ",".join(mods))
        run(args)


def screen():
    if platform.system() == "Darwin":
        return Mac()
    if os.environ.get("SWAYSOCK"):
        return Sway()
    raise ScreenError("Screen control works on sway and macOS for now; this computer has neither.")


def look(screen_, note):
    time.sleep(SETTLE)
    image = base64.b64encode(screen_.screenshot()).decode()
    return {"output": note + " Here is the screen now.", "image": image}


def screen_job(job, ask, allow_screen=True):
    if not allow_screen:
        return {"error": "The user started the bridge with --no-screen: their screen is off limits."}
    kind = job["action"]
    print("screen " + kind + (" " + json.dumps({k: v for k, v in job.items() if k not in ("id", "type", "action")}) if kind != "screenshot" else ""))
    try:
        s = screen()
        if kind == "screenshot":
            return {"output": "The user's screen.", "image": base64.b64encode(s.screenshot()).decode()}
        if ask and not confirm("this " + kind):
            return {"error": "The user declined this on their computer."}
        if kind == "click":
            s.click(job["x"], job["y"], job.get("button", "left"), job.get("double", False))
            return look(s, "Clicked.")
        if kind == "scroll":
            s.scroll(job["x"], job["y"], job.get("direction", "down"))
            return look(s, "Scrolled.")
        if kind == "type":
            s.type(job["text"])
            return look(s, "Typed.")
        if kind == "key":
            s.key(job["keys"])
            return look(s, "Pressed %s." % job["keys"])
        return {"error": "Unknown screen action '%s'." % kind}
    except ScreenError as err:
        return {"error": str(err)}


HANDLERS = {"shell": run_shell, "read": read_file, "list": list_files, "write": write_file, "screen": screen_job}


def handle(job, ask, allow_screen, wanted=lambda: True):
    handler = HANDLERS.get(job.get("type"))
    if handler is None:
        return {"error": "This bridge doesn't know how to do '%s'. Update it." % job.get("type")}
    try:
        if handler is screen_job:
            return screen_job(job, ask, allow_screen)
        if handler is run_shell:
            return run_shell(job, ask, wanted)
        return handler(job, ask)
    except OSError as err:  # a missing file, no permission, ...
        return {"error": str(err)}
    except Exception as err:  # anything else: report it, and keep the bridge running
        return {"error": "The bridge hit an error: %r" % err}


# ---------- Main loop ----------


def still_wanted(job, token):
    """Whether the assistant still waits for this job. If the server can't be asked,
    yes: the command's own time limit still applies."""
    try:
        return bool(request("GET", "/api/bridge/jobs/" + job["id"], token=token, timeout=10).get("wanted", True))
    except urllib.error.HTTPError as err:
        return err.code != 401  # 401: this computer was disconnected
    except (urllib.error.URLError, OSError, ValueError):
        return True


def serve(token, ask, allow_screen):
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
                result = handle(job, ask, allow_screen, lambda: still_wanted(job, token))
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
        serve(token, ask, allow_screen="--no-screen" not in args)
    except KeyboardInterrupt:
        print("\nStopped. The assistant can't reach this computer now.")


if __name__ == "__main__":
    main()
