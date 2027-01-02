#!/usr/bin/env python3
"""Headless live Xwayland lifecycle gate: python3 tests/xwayland.py SERVER."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time


def await_value(probe, timeout=10):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = probe()
        if value is not None:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out: {probe}")


def ipc_request(path, kind, data=b""):
    with socket.socket(socket.AF_UNIX) as ipc:
        ipc.settimeout(2)
        ipc.connect(str(path))
        ipc.sendall(struct.pack("<6sII", b"i3-ipc", len(data), kind) + data)
        response = ipc.makefile("rb")
        with response:
            magic, length, reply = struct.unpack("<6sII", response.read(14))
            assert magic == b"i3-ipc" and reply == kind
            return response.read(length)


@contextmanager
def check_setup(address):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(5)
        conn.connect(address)
        conn.sendall(struct.pack("<BBHHHHH", ord("l"), 0, 11, 0, 0, 0, 0))
        assert conn.recv(1) == b"\x01", "X11 setup failed"
        yield conn


class X11:
    """Just enough of the X11 protocol to be an ordinary client."""
    ATOM, STRING, WINDOW, CARDINAL = 4, 31, 33, 6

    def __init__(self, path):
        self.conn = socket.socket(socket.AF_UNIX)
        self.conn.settimeout(5)
        self.conn.connect(path)
        self.conn.sendall(struct.pack("<BBHHHHH", ord("l"), 0, 11, 0, 0, 0, 0))
        head = self.read(8)
        assert head[0] == 1, "X11 setup failed"
        setup = self.read(struct.unpack_from("<H", head, 6)[0] * 4)
        self.base = struct.unpack_from("<I", setup, 4)[0]
        vendor, formats = struct.unpack_from("<H", setup, 16)[0], setup[21]
        self.root = struct.unpack_from("<I", setup, 32 + (vendor + 3) // 4 * 4 + 8 * formats)[0]
        self.sequence, self.atoms, self.events, self.replies, self.errors, self.ids = 0, {}, [], {}, [], 0

    def read(self, count):
        data = b""
        while len(data) < count:
            more = self.conn.recv(count - len(data))
            if not more:
                raise EOFError
            data += more
        return data

    def send(self, opcode, detail=0, body=b""):
        body += bytes(-len(body) % 4)
        self.conn.sendall(struct.pack("<BBH", opcode, detail, 1 + len(body) // 4) + body)
        self.sequence += 1
        return self.sequence & 0xffff

    def pull(self):
        packet = self.read(32)
        if packet[0] == 1:
            packet += self.read(struct.unpack_from("<I", packet, 4)[0] * 4)
            self.replies[struct.unpack_from("<H", packet, 2)[0]] = packet
        else:
            (self.events if packet[0] else self.errors).append(packet)

    def ask(self, *request):
        sequence = self.send(*request)
        while sequence not in self.replies:
            self.pull()
        return self.replies.pop(sequence)

    def atom(self, name):
        if name not in self.atoms:
            self.atoms[name] = struct.unpack_from("<I", self.ask(
                16, 0, struct.pack("<HH", len(name), 0) + name.encode()), 8)[0]
        return self.atoms[name]

    def set(self, window, name, kind, value):
        size = 8 if isinstance(value, bytes) else 32
        data = value if size == 8 else struct.pack(f"<{len(value)}I", *value)
        kind = self.atom(kind) if isinstance(kind, str) else kind
        self.send(18, 0, struct.pack("<IIIBxxxI", window, self.atom(name), kind, size, len(value)) + data)

    def get(self, window, name):
        reply = self.ask(20, 0, struct.pack("<IIIII", window, self.atom(name), 0, 0, 1024))
        count = struct.unpack_from("<I", reply, 16)[0] if reply[1] == 32 else 0
        return list(struct.unpack_from(f"<{count}I", reply, 32))

    def window(self, title, cls=None, size=(300, 200), at=(0, 0), menu=False, **properties):
        self.ids += 1
        window = self.base + self.ids
        # Background pixel, override-redirect, and StructureNotify | FocusChange events.
        self.send(1, 0, struct.pack("<IIhhHHHHIIIII", window, self.root, *at, *size, 0, 1, 0,
                                    1 << 1 | 1 << 9 | 1 << 11, 0x336699, menu, 1 << 17 | 1 << 21))
        self.set(window, "WM_NAME", self.STRING, title)
        if cls:
            self.set(window, "WM_CLASS", self.STRING, cls)
        for name, (kind, value) in properties.items():
            self.set(window, name, kind, value)
        self.send(8, 0, struct.pack("<I", window))
        return window

    def message(self, window, name, *data):
        event = struct.pack("<BBHII5I", 33, 32, 0, window, self.atom(name), *data, *[0] * (5 - len(data)))
        self.send(25, 0, struct.pack("<II", self.root, 1 << 20 | 1 << 19) + event)

    def configure(self, window, **want):
        bits = {"x": 1, "y": 2, "width": 4, "height": 8}
        mask = sum(bits[k] for k in want)
        self.send(12, 0, struct.pack("<IHxx", window, mask) + b"".join(struct.pack("<I", want[k]) for k in bits if k in want))

    def box(self, window):
        """Where a window is. Rootless windows are children of the root, so that is in the layout."""
        return struct.unpack_from("<hhHH", self.ask(14, 0, struct.pack("<I", window)), 12)

    def focus(self):
        return struct.unpack_from("<I", self.ask(43), 8)[0]

    def stacking(self):
        reply = self.ask(15, 0, struct.pack("<I", self.root))
        return list(struct.unpack_from(f"<{struct.unpack_from('<H', reply, 16)[0]}I", reply, 32))

    def protocol_messages(self, window):
        self.box(window)  # a round trip, so every earlier event is here
        kind = self.atom("WM_PROTOCOLS")
        return [struct.unpack_from("<I", e, 12)[0] for e in self.events
                if e[0] & 0x7f == 33 and struct.unpack_from("<II", e, 4) == (window, kind)]


def run_command(ipc, text, ok=True):
    result = json.loads(ipc_request(ipc, 0, text.encode()))
    assert all(r["success"] for r in result) == ok, (text, result)


def x11_nodes(ipc):
    todo, found = [json.loads(ipc_request(ipc, 4))], {}
    while todo:
        node = todo.pop()
        todo += node["nodes"] + node["floating_nodes"]
        if node["window"]:
            found[node["window"]] = node
    return found


def stalled(ipc, path, children):
    """An Xwayland that stops reading holds nobody up. It catches up, or is replaced after 10 seconds."""
    x = X11(path)
    window = x.window(b"still", b"s\0Still\0")
    await_value(lambda: x11_nodes(ipc).get(window))
    run_command(ipc, "floating enable; resize set 300 200")
    child, = children()
    server = int(Path(f"/proc/{child}/stat").read_text().rsplit(")", 1)[1].split()[1])

    def ticks():
        return sum(map(int, Path(f"/proc/{server}/stat").read_text().rsplit(")", 1)[1].split()[11:13]))

    def flood(offset):
        # Every move is a request and an event for the window. ipc_request gives up after 2 seconds.
        for i in range(1000):
            run_command(ipc, f"move absolute position {offset + i % 500} {i % 300}")

    def settled():
        n = x11_nodes(ipc)[window]
        at = tuple(n["rect"][k] + n["window_rect"][k] for k in "xy")
        return True if x.box(window)[:2] == at else None

    os.kill(child, signal.SIGSTOP)
    flood(100)
    os.kill(child, signal.SIGCONT)
    await_value(settled, timeout=5)
    assert children() == [child]

    os.kill(child, signal.SIGSTOP)
    started = time.monotonic()
    flood(200)
    before = ticks()
    time.sleep(3)
    assert ticks() - before < 20, "the event loop spins while Xwayland hangs"
    assert children() == [child]
    await_value(lambda: True if not x11_nodes(ipc) and children() != [child] else None, timeout=15)
    assert 9 < time.monotonic() - started < 15
    again = X11(path)
    last = again.window(b"again", b"a\0Again\0")
    await_value(lambda: x11_nodes(ipc).get(last))
    again.conn.close()


def manage_windows(ipc, path, children):
    """Two X11 clients under the layout: what IPC shows, and what the clients are told."""
    def command(text, ok=True):
        run_command(ipc, text, ok)

    def nodes():
        return x11_nodes(ipc)

    def node(window):
        return await_value(lambda: nodes().get(window))

    def content(window):
        n = node(window)
        rect, inner = n["rect"], n["window_rect"]
        return rect["x"] + inner["x"], rect["y"] + inner["y"], inner["width"], inner["height"]

    def until(probe):
        await_value(lambda: True if probe() else None, timeout=5)

    def laid_out(x, window):
        until(lambda: x.box(window) == content(window))

    one, two = X11(path), X11(path)
    a = one.window(b"plain", b"first\0One\0", WM_WINDOW_ROLE=(X11.STRING, b"editor"), _NET_WM_PID=(X11.CARDINAL, [os.getpid()]),
                   _NET_WM_NAME=("UTF8_STRING", "caf\u00e9".encode()), _NET_WM_WINDOW_TYPE=(X11.ATOM, [one.atom("_NET_WM_WINDOW_TYPE_NORMAL")]),
                   WM_PROTOCOLS=(X11.ATOM, [one.atom("WM_DELETE_WINDOW"), one.atom("WM_TAKE_FOCUS")]))
    n = node(a)
    assert n["shell"] == "xwayland" and n["app_id"] is None and n["name"] == "caf\u00e9" and n["pid"] == os.getpid()
    assert n["window_properties"] == {"class": "One", "instance": "first", "title": "caf\u00e9", "transient_for": None,
                                      "window_role": "editor", "window_type": "normal"}
    assert (n["geometry"]["width"], n["geometry"]["height"]) == (300, 200)
    laid_out(one, a)
    assert one.box(a)[2] > 1000
    until(lambda: one.focus() == a)
    assert one.get(one.root, "_NET_ACTIVE_WINDOW") == [a] and one.get(a, "WM_STATE")[0] == 1
    assert one.atom("WM_TAKE_FOCUS") in one.protocol_messages(a)
    check, = one.get(one.root, "_NET_SUPPORTING_WM_CHECK")
    assert one.get(check, "_NET_SUPPORTING_WM_CHECK") == [check]
    assert one.atom("_NET_WM_STATE_FULLSCREEN") in one.get(one.root, "_NET_SUPPORTED")

    # A second client halves the first. This one cannot be asked to close.
    b = two.window(b"other", b"second\0Two\0")
    node(b)
    laid_out(two, b)
    laid_out(one, a)
    assert one.box(a)[2] == two.box(b)[2] and one.box(a)[0] < two.box(b)[0]
    until(lambda: one.focus() == b)
    until(lambda: one.get(one.root, "_NET_CLIENT_LIST") == [a, b])
    # Only the places change, and X11 hears of that as well.
    started = time.monotonic()
    command("move left")
    until(lambda: two.box(b)[0] < one.box(a)[0])
    assert time.monotonic() - started < 0.15, "a move waited for the transaction timeout"
    laid_out(one, a)
    command("split v; layout splitv")
    laid_out(one, a)
    laid_out(two, b)
    for criteria in ['class="^One$"', "instance=first", "window_role=editor", "window_type=normal", f"id={a}", "shell=xwayland title=caf"]:
        command("[id=%d] focus" % b)
        until(lambda: one.focus() == b)
        command(f"[{criteria}] focus")
        until(lambda: one.focus() == a)
    command("[window_role=none] focus", ok=False)

    # A tiled window does not get the size it asks for, but it does get an answer.
    before = one.box(a)
    one.events.clear()
    one.configure(a, x=5, y=6, width=70, height=80)
    def told():
        one.box(a)
        return [struct.unpack_from("<hhHH", e, 16) for e in one.events if e[0] & 0x7f == 22]
    until(told)
    assert set(told()) == {before} and one.box(a) == before
    # Nor may a client take the focus from another.
    two.send(42, 0, struct.pack("<II", b, 0))
    until(lambda: one.focus() == a)
    two.message(b, "_NET_ACTIVE_WINDOW", 1)
    until(lambda: node(b)["focused"] or node(b)["urgent"])
    command(f"[id={a}] focus")

    one.set(a, "_NET_WM_NAME", "UTF8_STRING", b"renamed")
    one.set(a, "WM_CLASS", X11.STRING, b"first\0Uno\0")
    until(lambda: node(a)["name"] == "renamed" and node(a)["window_properties"]["class"] == "Uno")
    fullscreen = one.atom("_NET_WM_STATE_FULLSCREEN")
    one.message(a, "_NET_WM_STATE", 1, fullscreen)
    until(lambda: node(a)["fullscreen_mode"] == 1 and fullscreen in one.get(a, "_NET_WM_STATE"))
    laid_out(one, a)
    assert one.box(a)[:2] == (0, 0) and one.stacking().index(a) > one.stacking().index(b)
    one.message(a, "_NET_WM_STATE", 2, fullscreen)
    until(lambda: node(a)["fullscreen_mode"] == 0 and fullscreen not in one.get(a, "_NET_WM_STATE"))
    attention = two.atom("_NET_WM_STATE_DEMANDS_ATTENTION")
    two.message(b, "_NET_WM_STATE", 1, attention)
    until(lambda: node(b)["urgent"] and attention in two.get(b, "_NET_WM_STATE"))
    two.message(b, "_NET_WM_STATE", 2, attention)
    until(lambda: not node(b)["urgent"] and attention not in two.get(b, "_NET_WM_STATE"))

    # Dialogs float at the size they ask for. Two that claim each other are not followed in circles.
    dialog = one.window(b"dialog", b"d\0Dialog\0", size=(240, 160), WM_TRANSIENT_FOR=(X11.WINDOW, [a]))
    assert node(dialog)["type"] == "floating_con" and node(dialog)["window_properties"]["transient_for"] == a
    laid_out(one, dialog)
    assert one.box(dialog)[2:] == (240, 160)
    until(lambda: one.stacking().index(dialog) > max(one.stacking().index(w) for w in (a, b)))
    one.configure(dialog, width=320, height=180)
    until(lambda: content(dialog)[2:] == (320, 180) and one.box(dialog) == content(dialog))
    one.set(a, "WM_TRANSIENT_FOR", X11.WINDOW, [dialog])
    one.set(a, "WM_NAME", X11.STRING, b"circle")
    assert nodes()[a]["window_properties"]["transient_for"] is None

    # A menu is where it says, above all others, and nowhere in the tree.
    menu = two.window(b"menu", size=(90, 60), at=(40, 50), menu=True)
    until(lambda: two.stacking()[-1] == menu)
    command(f"[id={b}] focus")
    until(lambda: one.focus() == b)
    assert menu not in nodes() and two.box(menu) == (40, 50, 90, 60) and two.stacking()[-1] == menu
    assert menu not in two.get(two.root, "_NET_CLIENT_LIST")
    # It may take the keyboard. When it closes, X11 has to give that back to the window.
    for close in (10, 4):
        two.send(42, 0, struct.pack("<II", menu, 0))
        until(lambda: two.focus() == menu)
        time.sleep(0.1)
        assert two.focus() == menu
        two.send(close, 0, struct.pack("<I", menu))
        until(lambda: one.focus() == b)
        if close == 10:
            two.send(8, 0, struct.pack("<I", menu))
            two.box(menu)
            time.sleep(0.2)  # its surface shows, and only then it may have the focus
    # One that goes below all windows comes back on top, as that is where it shows.
    menu = two.window(b"menu", size=(90, 60), at=(40, 50), menu=True)
    until(lambda: two.stacking()[-1] == menu)
    time.sleep(0.2)
    two.send(12, 0, struct.pack("<IHxxI", menu, 64, 1))
    until(lambda: two.stacking().index(menu) > max(two.stacking().index(w) for w in (a, b)))
    two.send(4, 0, struct.pack("<I", menu))

    # Unmapped and mapped again it is a new window.
    one.send(10, 0, struct.pack("<I", dialog))
    until(lambda: dialog not in nodes())
    assert one.get(dialog, "WM_STATE")[0] == 0
    one.send(8, 0, struct.pack("<I", dialog))
    node(dialog)

    command(f"[id={a}] kill")
    until(lambda: one.atom("WM_DELETE_WINDOW") in one.protocol_messages(a))
    assert a in nodes()
    one.send(4, 0, struct.pack("<I", a))
    until(lambda: a not in nodes())
    assert not one.errors, one.errors
    command(f"[id={b}] kill")
    def ended():
        try:
            two.box(b)
        except (EOFError, ConnectionError):
            return True
    until(ended)
    until(lambda: set(nodes()) == {dialog})
    one.conn.close()
    two.conn.close()
    until(lambda: not nodes())

    # Xwayland dies with a window on screen. The next client gets a new one.
    doomed = X11(path)
    node(doomed.window(b"doomed"))
    child, = children()
    os.kill(child, signal.SIGKILL)
    until(lambda: not nodes())
    until(lambda: children() != [child])
    again = X11(path)
    last = again.window(b"again", b"a\0Again\0")
    assert node(last)["window_properties"]["class"] == "Again"
    laid_out(again, last)
    again.conn.close()
    until(lambda: not nodes())


def run(mode, blocked, fake=None, expected=None, clean_exit=False, reload=False, ignore_sigchld=False, scenario=None):
    with tempfile.TemporaryDirectory(prefix="bw-xwl-") as temp:
        root = Path(temp)
        config = root / "config"
        config.write_text(f"xwayland {mode}\nexec printenv DISPLAY > display\n")
        env = dict(os.environ, XDG_RUNTIME_DIR=temp, SWAYSOCK=f"{temp}/ipc",
                   WLR_BACKENDS="headless", WLR_HEADLESS_OUTPUTS="1", DISPLAY=":999")
        if fake:
            script = root / "Xwayland"
            body = ('printf "%s\\n" "${1#:}" >&7; echo $$ > hung; exec sleep 60'
                    if fake.startswith("hung") else "exit 0" if fake == "exit-zero" else "exit 1")
            script.write_text(f"#!/bin/sh\n{body}\n")
            script.chmod(0o700)
            env["PATH"] = f"{root}:{env['PATH']}"
        with (root / "log").open("wb") as log, (root / "sentinel").open("wb") as inherited:
            server = subprocess.Popen([str(Path(sys.argv[1]).resolve()), "-c", config],
                                      cwd=root, env=env, stdout=log, stderr=log,
                                      pass_fds=(inherited.fileno(),),
                                      preexec_fn=(lambda: signal.signal(signal.SIGCHLD, signal.SIG_IGN))
                                      if ignore_sigchld else None)
            def logs():
                return (root / "log").read_text(errors="replace")

            def children():
                result = []
                for pid in Path(f"/proc/{server.pid}/task/{server.pid}/children").read_text().split():
                    try:
                        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0", 1)[0]
                        if cmd.rsplit(b"/", 1)[-1] == b"Xwayland":
                            result.append(int(pid))
                    except FileNotFoundError:
                        continue
                return result

            def ready(count):
                return True if logs().count("Xwayland ready on") >= count else None

            try:
                await_value(lambda: True if (root / "ipc").is_socket() and (root / "display").exists() else None)
                if mode == "disable":
                    assert not (root / "display").read_text()
                    assert not children() and "DISPLAY=:" not in logs()
                    return
                display = await_value(lambda: (root / "display").read_text().strip() or None)
                number = int(display[1:])
                assert number != blocked
                path = Path(f"/tmp/.X11-unix/X{number}")
                lock = Path(f"/tmp/.X{number}-lock")
                assert path.is_socket() and lock.read_text() == f"{server.pid:10d}\n"
                if expected is not None:
                    assert number == expected, f"did not reclaim stale display :{expected} (got :{number})"
                if fake and fake.startswith("hung"):
                    pid = int(await_value(lambda: (root / "hung").read_text().strip() if (root / "hung").exists() else None))
                    try:
                        if fake == "hung-signal":
                            # Let the compositor consume displayfd before sending TERM.
                            time.sleep(0.25)
                            server.terminate()
                            assert server.wait(timeout=2) == 0
                        else:
                            # IPC must remain responsive during the actual startup deadline.
                            assert b'"human_readable"' in ipc_request(root / "ipc", 7)
                            until = time.monotonic() + 12
                            while Path(f"/proc/{pid}").exists() and time.monotonic() < until:
                                time.sleep(0.02)
                            assert not Path(f"/proc/{pid}").exists(), "hung WM handshake exceeded startup deadline"
                    finally:
                        # Unstick the pre-fix server, so its ordinary cleanup can run.
                        if Path(f"/proc/{pid}").exists():
                            os.kill(pid, signal.SIGKILL)
                    return
                if fake in ("crash", "exit-zero"):
                    await_value(lambda: True if "restart limit reached" in logs() else None)
                    assert logs().count("failed to become ready") == 4
                    assert not lock.exists() and not path.exists()
                    return
                if mode == "force":
                    await_value(lambda: ready(1))
                else:
                    assert not children() and not ready(1), "enable must start lazily"
                if reload:
                    config.write_text("")
                    assert b'"success":true' in ipc_request(root / "ipc", 0, b"reload").replace(b" ", b"")
                    # A subsequent request runs after the queued reload.
                    ipc_request(root / "ipc", 7)
                    assert "xwayland can only be enabled/disabled at launch" not in logs()
                if scenario:
                    scenario(root / "ipc", str(path), children)
                    server.terminate()
                    assert server.wait(timeout=10) == 0
                    assert re.search(r"(Address|Leak)Sanitizer", logs()) is None
                    return
                if clean_exit:
                    with check_setup(str(path)):
                        await_value(lambda: ready(1))
                        child, = children()
                    argv = Path(f"/proc/{child}/cmdline").read_bytes().split(b"\0")
                    assert argv[argv.index(b"-terminate") + 1] == b"10"
                    def exited_normally():
                        return True if "Xwayland exited normally" in logs() else None

                    # The last client disconnected. Let -terminate 10 fire without a signal.
                    await_value(exited_normally, timeout=20)
                    assert not Path(f"/proc/{child}").exists()
                    # A clean exit leaves the same display reserved and lazy.
                    assert not children() and lock.exists() and path.is_socket()
                    with check_setup(str(path)):
                        await_value(lambda: ready(2))
                        relaunched, = children()
                        assert relaunched != child
                    return
                # An abstract connection triggers lazy startup; the pathname must work too.
                with check_setup("\0" + str(path)):
                    await_value(lambda: ready(1))  # compositor's xcb_connect_to_fd, not just this client
                    with check_setup(str(path)):
                        child, = children()
                        for fd in Path(f"/proc/{child}/fd").iterdir():
                            if fd.is_symlink():
                                assert os.readlink(fd) != str(root / "sentinel")
                        os.kill(child, signal.SIGKILL)
                        await_value(lambda: True if not Path(f"/proc/{child}").exists() else None)
                if mode == "force":
                    await_value(lambda: ready(2))
                with check_setup(str(path)):
                    await_value(lambda: ready(2))
                    child, = children()
                    server.terminate()
                    assert server.wait(timeout=10) == 0
                assert not lock.exists() and not path.exists()
                assert not Path(f"/proc/{child}").exists()
                assert re.search(r"(Address|Leak)Sanitizer", logs()) is None
            except BaseException:
                print(logs(), file=sys.stderr)
                raise
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        assert server.wait(timeout=10) == 0
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
                        raise


if not shutil.which("Xwayland"):
    sys.exit("Xwayland must be on PATH (run inside nix develop)")
for blocked in range(33):
    busy = Path(f"/tmp/.X{blocked}-lock")
    try:
        with busy.open("x") as f:
            f.write(f"{os.getpid():10d}\n")
    except FileExistsError:
        continue
    break
else:
    sys.exit("no free display for the test")
try:
    cases = sys.argv[2:] or ["disable", "enable", "force", "crash", "exit-zero", "ignored-sigchld",
                           "hung-signal", "hung-timeout", "stale", "clean", "reload", "windows", "stalled"]
    for case in cases:
        if case == "stale":
            # Reuse the exact slot we acquired above; never overwrite a foreign lock or socket.
            with subprocess.Popen(["true"]) as dead:
                dead.wait()
                busy.write_text(f"{dead.pid:10d}\n")
            stale = Path(f"/tmp/.X11-unix/X{blocked}")
            with socket.socket(socket.AF_UNIX) as abandoned:
                abandoned.bind(str(stale))
            try:
                run("enable", -1, expected=blocked)
            finally:
                stale.unlink(missing_ok=True)
        elif case in ("crash", "exit-zero", "hung-signal", "hung-timeout"):
            run("force", blocked, fake=case)
        elif case == "ignored-sigchld":
            run("force", blocked, fake="crash", ignore_sigchld=True)
        elif case == "clean":
            run("enable", blocked, clean_exit=True)
        elif case == "windows":
            run("enable", blocked, scenario=manage_windows)
        elif case == "stalled":
            run("enable", blocked, scenario=stalled)
        elif case == "reload":
            run("force", blocked, reload=True)
        else:
            run(case, blocked)
        if case == "stale":
            # Re-establish the busy fixture for subsequent cases.
            with busy.open("x") as f:
                f.write(f"{os.getpid():10d}\n")
        else:
            assert int(busy.read_text()) == os.getpid()
        print(f"Xwayland {case}: passed", flush=True)
finally:
    busy.unlink(missing_ok=True)
