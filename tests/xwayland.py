#!/usr/bin/env python3
"""Headless live Xwayland lifecycle gate: python3 tests/xwayland.py SERVER."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time


# `compat` also runs against Sway 1.12, to show that what it expects is Sway's.
SWAY = sys.argv[1].endswith("/sway")


def await_value(probe, timeout=10):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = probe()
        if value is not None:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out: {probe}")


def stop_process(pid):
    os.kill(pid, signal.SIGSTOP)
    await_value(lambda: Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].startswith(" T ") or None)


def parent_pid(pid):
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])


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
        self.send(18, 0, struct.pack("<IIIBxxxI", window, self.atom(name) if isinstance(name, str) else name, kind, size, len(value)) + data)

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

    def event(self, matches):
        while True:
            for i, event in enumerate(self.events):
                if matches(event):
                    return self.events.pop(i)
            self.pull()

    def selection_event(self, opcode):
        return self.event(lambda event: event[0] & 0x7f == opcode)

    def property_event(self, window, atom, state):
        return self.event(lambda event: event[0] & 0x7f == 28 and event[16] == state
                          and struct.unpack_from("<II", event, 4) == (window, atom))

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


def take_selection(x, w, board, target):
    prop = x.atom("BW_SELECTION_TEST")
    x.send(24, 0, struct.pack("<5I", w, board, target, prop, 0))
    event = x.selection_event(31)
    returned = struct.unpack_from("<I", event, 20)[0]
    if not returned:
        return None
    assert returned == prop
    x.property_event(w, prop, 0)
    prop_request = struct.pack("<5I", w, prop, 0, 0, 262144)
    reply = x.ask(20, 1, prop_request)
    if struct.unpack_from("<I", reply, 8)[0] != x.atom("INCR"):
        size = struct.unpack_from("<I", reply, 16)[0] * reply[1] // 8
        return reply[32:32 + size]
    data = bytearray()
    while True:
        x.property_event(w, prop, 0)
        reply = x.ask(20, 1, prop_request)
        count = struct.unpack_from("<I", reply, 16)[0]
        assert reply[1] == 8
        if not count:
            return bytes(data)
        data += reply[32:32 + count]


def send_selection(x, board, target, data, incr, targets_only=False, extra_targets=(), expected_claim=None):
    while True:
        request = x.selection_event(30)
        ts, owner, to, selection, want, prop = struct.unpack_from("<6I", request, 4)
        assert selection == board
        if expected_claim is not None:
            assert (owner, ts) == expected_claim, "conversion used a stale selection owner event"
        if want == x.atom("TARGETS"):
            x.set(to, prop, x.ATOM, [target, *extra_targets])
        else:
            assert want == target
            if incr:
                x.send(2, 0, struct.pack("<III", to, 1 << 11, 1 << 22))
                x.set(to, prop, "INCR", [len(data)])
            else:
                x.set(to, prop, target, data)
        event = struct.pack("<BBH7I", 31, 0, 0, ts, to, selection, want, prop, 0, 0)
        x.send(25, 0, struct.pack("<II", to, 0) + event)
        if want == x.atom("TARGETS") and targets_only:
            return
        if want == target:
            if incr:
                for offset in range(0, (len(data) + 4095) // 4096 * 4096 + 1, 4096):
                    x.property_event(to, prop, 1)
                    x.set(to, prop, target, data[offset:offset + 4096])
            return


@contextmanager
def receive_together(path, mimes):
    """One data-control client sends all receive requests before a round trip."""
    def message(obj, op, body):
        return struct.pack("<II", obj, (8 + len(body)) << 16 | op) + body

    def string(value):
        data = value.encode() + b"\0"
        return struct.pack("<I", len(data)) + data + bytes(-len(data) % 4)

    with ExitStack() as cleanup:
        sock = cleanup.enter_context(socket.socket(socket.AF_UNIX))
        sock.settimeout(5)
        sock.connect(str(path))
        stream = cleanup.enter_context(sock.makefile("rb"))

        def event():
            obj, header = struct.unpack("<II", stream.read(8))
            assert obj != 1 or header & 0xffff != 0, "Wayland protocol error"
            return obj, header & 0xffff, stream.read((header >> 16) - 8)

        sock.sendall(message(1, 1, struct.pack("<I", 2)) + message(1, 0, struct.pack("<I", 3)))
        globals_ = {}
        while (packet := event())[0] != 3:
            obj, op, body = packet
            if (obj, op) == (2, 0):
                name, length = struct.unpack_from("<II", body)
                globals_[body[8:8 + length - 1].decode()] = name
        for iface, obj in [("wl_seat", 4), ("ext_data_control_manager_v1", 5)]:
            sock.sendall(message(2, 0, struct.pack("<I", globals_[iface]) + string(iface) + struct.pack("<II", 1, obj)))
        sock.sendall(message(5, 1, struct.pack("<II", 6, 4)))
        while True:
            obj, op, body = event()
            if (obj, op) == (6, 1) and (offer := struct.unpack("<I", body)[0]):
                break

        pipes = [os.pipe() for _ in mimes]
        readers = [cleanup.enter_context(os.fdopen(rd, "rb")) for rd, _ in pipes]
        try:
            requests = b"".join(message(offer, 0, string(mime)) for mime in mimes)
            requests += message(1, 0, struct.pack("<I", 7))
            fds = struct.pack(f"<{len(pipes)}i", *(wr for _, wr in pipes))
            assert sock.sendmsg([requests], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, fds)]) == len(requests)
        finally:
            for _, wr in pipes:
                os.close(wr)
        while event()[0] != 7:
            pass
        yield readers


def selections(ipc, path, children):
    env = dict(os.environ, XDG_RUNTIME_DIR=str(ipc.parent), WAYLAND_DISPLAY="wayland-1")
    env.pop("WAYLAND_SOCKET", None)
    x = X11(path)
    try:
        w = x.window(b"selection client")
        await_value(lambda: x11_nodes(ipc).get(w))
        x.send(2, 0, struct.pack("<III", w, 1 << 11, 1 << 22))
        with ExitStack() as clients:
            boards = []
            binary_payload = bytes(range(256)) * 129
            for board, flags in [("CLIPBOARD", []), ("PRIMARY", ["--primary"])]:
                incr = board == "CLIPBOARD"
                mime = "application/x-bloodward-selection" if incr else "text/plain;charset=utf-8"
                board_id, target = map(x.atom, (board, mime if incr else "UTF8_STRING"))
                boards.append((board_id, target))
                data = binary_payload if incr else b"primary selection"
                x.send(22, 0, struct.pack("<3I", w, board_id, 0))
                other_mime = "application/x-bloodward-other"
                extra_targets = (x.atom(other_mime),) if incr else ()
                send_selection(x, board_id, target, data, incr, targets_only=True, extra_targets=extra_targets)
                await_value(lambda: mime in subprocess.run(["wl-paste", "--list-types", *flags], env=env, timeout=2,
                                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout.splitlines() or None)
                # Into a file: a pipe may hold as little as 4 KiB, and nobody reads it until all is sent.
                with tempfile.TemporaryFile() as pasted, subprocess.Popen(
                        ["wl-paste", "--no-newline", "--type", mime, *flags], env=env, stdout=pasted) as paste:
                    send_selection(x, board_id, target, data, incr)
                    assert paste.wait(timeout=5) == 0
                    pasted.seek(0)
                    assert pasted.read() == data
                if incr:
                    with receive_together(ipc.parent / "wayland-1", [mime, other_mime]) as readers:
                        for atom, payload, reader in zip((target, *extra_targets), (b"first", b"second"), readers):
                            send_selection(x, board_id, atom, payload, False)
                            assert select.select([reader], [], [], 5)[0] and reader.read() == payload
                owner = clients.enter_context(subprocess.Popen(
                    ["wl-copy", "--foreground", "--type", mime, *flags], env=env, stdin=subprocess.PIPE))
                clients.callback(lambda proc=owner: proc.terminate() if proc.poll() is None else None)
                owner.stdin.write(data)
                owner.stdin.close()
                await_value(lambda: (value if (value := struct.unpack_from("<I", x.ask(23, 0, struct.pack("<I", board_id)), 8)[0]) not in (0, w) else None))
                targets = take_selection(x, w, board_id, x.atom("TARGETS"))
                assert target in [atom for atom, in struct.iter_unpack("<I", targets)]
                assert take_selection(x, w, board_id, target) == data
            # Leave an outgoing INCR transfer open at the initial handshake. Locking must
            # terminate it before the requestor deletes the property to ask for a chunk.
            clipboard, mime_target = boards[0]
            prop = x.atom("BW_LOCK_PENDING")
            x.send(24, 0, struct.pack("<5I", w, clipboard, mime_target, prop, 0))
            assert struct.unpack_from("<I", x.selection_event(31), 20)[0] == prop
            assert x.get(w, "BW_LOCK_PENDING") == [len(binary_payload)]
            rd, wr = os.pipe()
            locker = clients.enter_context(subprocess.Popen(["swaylock", "-C", "/dev/null", "-c", "000000", "--ready-fd", str(wr)],
                                                            env=env, pass_fds=(wr,)))
            clients.callback(lambda: locker.terminate() if locker.poll() is None else None)
            os.close(wr)
            with os.fdopen(rd, "rb") as ready:
                assert select.select([ready], [], [], 8)[0] and ready.read(1) == b"\n"
            pending = x.ask(20, 1, struct.pack("<5I", w, prop, 0, 0, 1024))
            assert pending[1] == 8 and struct.unpack_from("<I", pending, 16)[0] == 0
            for (board_id, target), flags in zip(boards, ([], ["--primary"])):
                assert take_selection(x, w, board_id, x.atom("TARGETS")) is None
                assert take_selection(x, w, board_id, target) is None
                x.send(22, 0, struct.pack("<3I", w, board_id, 0))
                assert struct.unpack_from("<I", x.ask(23, 0, struct.pack("<I", board_id)), 8)[0] == w
                blocked = subprocess.run(["wl-paste", "--list-types", *flags], env=env, timeout=2, capture_output=True)
                assert blocked.returncode != 0 and not blocked.stdout
            x.box(w)  # fence the X event stream
            assert not any(event[0] & 0x7f == 30 for event in x.events)

            def clipboard_owner():
                return struct.unpack_from("<I", x.ask(23, 0, struct.pack("<I", clipboard)), 8)[0]

            x.send(22, 0, struct.pack("<3I", 0, clipboard, 0))
            assert clipboard_owner() == 0
            ipc_request(ipc, 7)  # let the locked compositor consume the release
            locker.send_signal(signal.SIGUSR1)
            assert locker.wait(timeout=5) == 0
            await_value(lambda: clipboard_owner() not in (0, w) or None, timeout=3)
            assert take_selection(x, w, clipboard, mime_target) == binary_payload
            primary, primary_target = boards[1]
            send_selection(x, primary, primary_target, b"", False, targets_only=True)

            # Deliver two XFixes owner changes in one pump. Losing the Wayland
            # source on the first must not hide the second notification.
            other = x.window(b"new clipboard owner")
            xfixes = b"XFIXES"
            ext = x.ask(98, 0, struct.pack("<HH", len(xfixes), 0) + xfixes)
            assert ext[8]
            major, notify = ext[9:11]
            x.ask(major, 0, struct.pack("<II", 6, 0))
            x.send(major, 2, struct.pack("<III", w, clipboard, 1))
            await_value(lambda: x11_nodes(ipc).get(other))
            compositor = parent_pid(children()[0])
            stop_process(compositor)
            try:
                claims = []
                for owner in (w, other):
                    x.send(22, 0, struct.pack("<3I", owner, clipboard, 0))
                    event = x.event(lambda e: e[0] == notify and struct.unpack_from("<I", e, 8)[0] == owner)
                    claims.append(struct.unpack_from("<I", event, 16)[0])
                    if owner == w:
                        time.sleep(0.025)  # give the two events distinct X timestamps
                assert claims[0] != claims[1]
            finally:
                os.kill(compositor, signal.SIGCONT)
            send_selection(x, clipboard, mime_target, b"", False, targets_only=True,
                           expected_claim=(other, claims[1]))
    finally:
        x.conn.close()


def stalled(ipc, path, children):
    """An Xwayland that stops reading holds nobody up. It catches up, or is replaced after 10 seconds."""
    x = X11(path)
    child, = children()
    server = parent_pid(child)

    # Queue the first MapRequest, then let the WM handle it while Xwayland
    # cannot reply. A lazy libxcb extension lookup would block IPC here.
    stop_process(server)
    try:
        window = x.window(b"still", b"s\0Still\0")
        x.box(window)  # Xwayland has enqueued the MapRequest
        stop_process(child)
    finally:
        os.kill(server, signal.SIGCONT)
    try:
        for _ in range(10):
            assert b'"human_readable"' in ipc_request(ipc, 7)
            time.sleep(0.02)
    finally:
        os.kill(child, signal.SIGCONT)
    await_value(lambda: x11_nodes(ipc).get(window))
    run_command(ipc, "floating enable; resize set 300 200")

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
    assert node(b)["pid"] == os.getpid(), "local X11 PID should fall back to XRes"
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

    # A utility floats, uses its own decoration, and constrains requested sizes.
    hints = [16 | 32 | 64 | 256, 0, 0, 0, 0, 120, 90, 340, 240, 10, 5, 0, 0, 0, 0, 120, 90, 0]
    helper = one.window(b"utility", size=(850, 70),
                        _NET_WM_WINDOW_TYPE=(X11.ATOM, [one.atom("_NET_WM_WINDOW_TYPE_UTILITY")]),
                        _MOTIF_WM_HINTS=("_MOTIF_WM_HINTS", [2, 0, 0, 0, 0]),
                        WM_NORMAL_HINTS=("WM_SIZE_HINTS", hints))
    assert node(helper)["type"] == "floating_con"
    until(lambda: node(helper)["border"] == "csd" and content(helper)[2:] == (340, 90) and one.box(helper) == content(helper))
    assert node(helper)["window_rect"]["x"] == node(helper)["window_rect"]["y"] == 0
    one.configure(helper, width=259, height=450)
    until(lambda: content(helper)[2:] == (250, 240) and one.box(helper) == content(helper))
    one.set(helper, "_MOTIF_WM_HINTS", "_MOTIF_WM_HINTS", [2, 0, 3, 0, 0])
    until(lambda: node(helper)["border"] == "normal")
    one.set(helper, "_MOTIF_WM_HINTS", "_MOTIF_WM_HINTS", [2, 0, 0, 0, 0])
    until(lambda: node(helper)["border"] == "csd")
    one.send(19, 0, struct.pack("<II", helper, one.atom("_MOTIF_WM_HINTS")))
    until(lambda: node(helper)["border"] == "normal")
    one.send(4, 0, struct.pack("<I", helper))
    until(lambda: helper not in nodes())
    for kind, layout in [("SPLASH", "floating_con"), ("TOOLTIP", "con")]:
        popup = one.window(kind.encode(), _NET_WM_WINDOW_TYPE=(X11.ATOM, [one.atom(f"_NET_WM_WINDOW_TYPE_{kind}")]))
        assert (node(popup)["type"], node(popup)["border"]) == (layout, "normal")
        one.send(4, 0, struct.pack("<I", popup))
        until(lambda: popup not in nodes())

    def dpi():
        p = one.ask(20, 0, struct.pack("<5I", one.root, one.atom("RESOURCE_MANAGER"), X11.STRING, 0, 64))
        return p[32:32 + struct.unpack_from("<I", p, 16)[0]]
    assert dpi() == b"Xft.dpi:\t96\n"
    output = json.loads(ipc_request(ipc, 3))[0]["name"]
    before, after = b"Xcursor.theme: Adwaita\n", b"XTerm*faceName: monospace\nXft.dpi.extra: keep\n"
    one.set(one.root, "RESOURCE_MANAGER", X11.STRING, before + b"Xft.dpi: 110\n" + after)
    one.focus()  # fence the client write before changing the output scale
    command(f"output {output} scale 1.5")
    until(lambda: dpi() == before + b"Xft.dpi:\t144\n" + after)
    command(f"output {output} scale 1")
    until(lambda: dpi() == before + b"Xft.dpi:\t96\n" + after)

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


def compat(ipc, path, children):
    """What i3's rules and commands do to X11 windows. It holds for Sway 1.12 as well, but where it says `SWAY`."""
    x = X11(path)
    # A client may look for an atom that only the window manager makes.
    kind_names = ["NORMAL", "DIALOG", "UTILITY", "TOOLBAR", "SPLASH", "MENU", "DROPDOWN_MENU", "POPUP_MENU", "TOOLTIP", "NOTIFICATION", "DOCK", "DESKTOP", "COMBO", "DND"]
    for name in [f"_NET_WM_WINDOW_TYPE_{kind}" for kind in kind_names] + ["_NET_WM_STRUT_PARTIAL", "_NET_WM_ICON", "_NET_STARTUP_ID", "_NET_WM_STATE_HIDDEN", "WM_CHANGE_STATE", "WM_SIZE_HINTS"]:
        assert struct.unpack_from("<I", x.ask(16, 1, struct.pack("<HH", len(name), 0) + name.encode()), 8)[0], name
    assert x.atom("_NET_WM_MOVERESIZE") in x.get(x.root, "_NET_SUPPORTED")

    def command(text, ok=True):
        run_command(ipc, text, ok)

    def until(probe):
        await_value(lambda: True if probe() else None, timeout=5)

    def node(window):
        return await_value(lambda: x11_nodes(ipc).get(window))

    def opened(*args, **properties):
        """A window that is in the tree. wlroots loses about 1 map in 25, and then another window has to do."""
        while True:
            window, until = x.window(*args, **properties), time.monotonic() + (1 if SWAY else 10)
            while time.monotonic() < until:
                if window in x11_nodes(ipc):
                    return window
                time.sleep(0.02)
            assert SWAY, "the window never came"
            x.send(4, 0, struct.pack("<I", window))

    def content(window):
        n = node(window)
        rect, inner = n["rect"], n["window_rect"]
        return rect["x"] + inner["x"], rect["y"] + inner["y"], inner["width"], inner["height"]

    def workspaces():
        return json.loads(ipc_request(ipc, 1))

    def place(window):
        """The workspace that has the window, or `__i3_scratch`."""
        def find(n, at=None):
            at = n["name"] if n["type"] == "workspace" else at
            return at if n["window"] == window else next(filter(None, (find(c, at) for c in n["nodes"] + n["floating_nodes"])), None)
        return find(json.loads(ipc_request(ipc, 4)))

    def here():
        return next(w["name"] for w in workspaces() if w["focused"])

    def close(*windows):
        for window in windows:
            x.send(4, 0, struct.pack("<I", window))
        until(lambda: not set(windows) & set(x11_nodes(ipc)))

    def kinds(*names):
        return X11.ATOM, [x.atom(f"_NET_WM_WINDOW_TYPE_{name}") for name in names]

    def sizes(flags, low=(0, 0), high=(0, 0)):
        return "WM_SIZE_HINTS", [flags, 0, 0, 0, 0, *low, *high] + [0] * 9

    # Rules by every X11 criterion, before the map and after a change.
    for rule in ['for_window [class="^Rule$" instance="^one$"] mark --add by-class', "for_window [class=Rule instance=one] floating enable", "for_window [class=Rule instance=one] border none",
                 'for_window [window_role="^editor$"] mark --add by-role', "for_window [window_type=utility] mark --add by-type",
                 'for_window [title="^late$"] mark --add by-title', 'assign [class="^Away$"] workspace number 5', 'assign [window_role="^far$"] 6']:
        command(rule)
    ruled = opened(b"ruled", b"one\0Rule\0", WM_WINDOW_ROLE=(X11.STRING, b"editor"))
    other = opened(b"other", b"two\0Rule\0", _NET_WM_WINDOW_TYPE=kinds("UTILITY"))
    if SWAY:  # for the same reason
        x.set(ruled, "WM_WINDOW_ROLE", X11.STRING, b"editor")
        until(lambda: len(node(ruled)["marks"]) == 2)
    assert (node(ruled)["type"], node(ruled)["border"], sorted(node(ruled)["marks"])) == ("floating_con", "none", ["by-class", "by-role"])
    assert (node(other)["type"], node(other)["marks"]) == ("floating_con", ["by-type"])
    x.set(other, "WM_NAME", X11.STRING, b"late")
    until(lambda: node(other)["marks"] == ["by-type", "by-title"])
    x.set(other, "WM_CLASS", X11.STRING, b"one\0Rule\0")
    until(lambda: node(other)["marks"] == ["by-type", "by-title", "by-class"])
    away, far = opened(b"away", b"a\0Away\0"), opened(b"far", WM_WINDOW_ROLE=(X11.STRING, b"far"))
    # wlroots does not read a role that was there before the map. ref: wlroots/xwayland/xwm.c:xwayland_surface_associate
    assert (place(away), "6" if SWAY else place(far), here()) == ("5", "6", "1") and not node(away)["visible"] and not node(away)["focused"]
    close(ruled, other, away, far)

    # What floats by itself, and what IPC calls it.
    both, low = (1 << 4 | 1 << 5), 1 << 4
    for properties, floats, kind in [
            ({}, False, None), ({"WM_NORMAL_HINTS": sizes(both, (200, 100), (200, 100))}, True, None), ({"WM_NORMAL_HINTS": sizes(both, (200, 100), (900, 100))}, True, None),
            ({"WM_NORMAL_HINTS": sizes(both, (200, 100), (900, 800))}, False, None), ({"WM_NORMAL_HINTS": sizes(low, (200, 100))}, False, None),
            ({"_NET_WM_STATE": (X11.ATOM, [x.atom("_NET_WM_STATE_MODAL")])}, True, None), ({"WM_TRANSIENT_FOR": (X11.WINDOW, [x.root])}, False, None),
            ({"_NET_WM_WINDOW_TYPE": kinds("DOCK", "DIALOG")}, True, "unknown"), *[({"_NET_WM_WINDOW_TYPE": kinds(k)}, f, k.lower() if known else "unknown") for k, f, known in [
                ("NORMAL", False, True), ("DIALOG", True, True), ("UTILITY", True, True), ("TOOLBAR", True, True), ("SPLASH", True, True), ("MENU", False, True), ("DROPDOWN_MENU", False, True),
                ("POPUP_MENU", False, True), ("TOOLTIP", False, True), ("NOTIFICATION", False, True), ("DOCK", False, False), ("DESKTOP", False, False), ("COMBO", False, False), ("DND", False, False)]]]:
        if SWAY and "_NET_WM_STATE" in properties:  # wlroots may write over what the client asked for before it reads that
            continue
        window = opened(b"kind", size=(200, 100), **properties)
        n = node(window)
        assert (n["type"] == "floating_con", n["window_properties"].get("window_type")) == (floats, kind), (properties, n)
        assert n["window_properties"].get("transient_for") is None
        if floats:
            until(lambda: x.box(window) == content(window))
            assert x.box(window)[2:] == (200, 100)
        close(window)

    # Who asks for the focus gets what `focus_on_window_activation` says, and `urgent` ends with the focus.
    a, b = opened(b"a", b"a\0A\0"), opened(b"b", b"b\0B\0")
    for policy, shown, focus, urgent in [("none", True, False, False), ("urgent", True, False, True), ("focus", True, True, False), ("smart", True, True, False),
                                         ("none", False, False, False), ("urgent", False, False, True), ("focus", False, True, False), ("smart", False, False, True)]:
        command(f"focus_on_window_activation {policy}; [id={b}] focus")
        if not shown:
            command(f"[id={a}] move to workspace 2; [id={b}] focus")
        until(lambda: x.focus() == b)
        x.message(a, "_NET_ACTIVE_WINDOW", 1)
        x.box(a)
        if focus or urgent:
            until(lambda: node(a)["focused"] == focus and node(a)["urgent"] == urgent)
        else:
            time.sleep(0.2)
        assert (node(a)["focused"], node(a)["urgent"]) == (focus, urgent), (policy, shown)
        command(f"[id={a}] focus")
        until(lambda: x.focus() == a)
        if node(a)["urgent"]:  # until `force_display_urgency_hint` is over
            until(lambda: not node(a)["urgent"])
        if not shown:
            command(f"[id={a}] move to workspace 1; workspace 1")
    command(f"[id={b}] focus")
    x.set(a, "WM_HINTS", "WM_HINTS", [1 << 8] + [0] * 8)
    until(lambda: node(a)["urgent"])
    x.set(a, "WM_HINTS", "WM_HINTS", [0] * 9)
    until(lambda: not node(a)["urgent"])
    x.set(a, "WM_HINTS", "WM_HINTS", [1 << 8] + [0] * 8)
    until(lambda: node(a)["urgent"])
    command("[urgent=latest] focus")
    until(lambda: x.focus() == a and not node(a)["urgent"])
    close(a, b)

    # Where commands put a window is where X11 has it, with the topmost one that shows on top.
    a, b = opened(b"a", b"a\0A\0"), opened(b"b", b"b\0B\0")
    def laid_out(*windows):
        until(lambda: all(x.box(w) == content(w) for w in windows))
    for layout in ["tabbed", "stacking"]:
        command(f"[id={a}] focus; layout {layout}")
        until(lambda: x.box(a) == x.box(b))
        laid_out(a, b)
        for window, hidden in [(b, a), (a, b)]:
            command(f"[id={window}] focus")
            until(lambda: x.focus() == window and x.stacking().index(window) > x.stacking().index(hidden))
            assert node(window)["visible"] and not node(hidden)["visible"]
    command(f"[id={a}] focus; layout splith; resize set width 30 ppt")
    until(lambda: abs(x.box(a)[2] - (x.box(a)[2] + x.box(b)[2]) * 0.3) < 8)
    laid_out(a, b)
    command("layout toggle split; resize grow height 50 px")
    laid_out(a, b)
    full = x.atom("_NET_WM_STATE_FULLSCREEN")
    for how in ["fullscreen", "fullscreen toggle global"]:
        command(f"[id={a}] {how}")
        until(lambda: full in x.get(a, "_NET_WM_STATE"))
        until(lambda: x.box(a)[:2] == (0, 0) and x.stacking().index(a) > x.stacking().index(b))
        laid_out(a)
        command(f"[id={a}] {how}")
        until(lambda: full not in x.get(a, "_NET_WM_STATE"))
    command(f"[id={a}] floating enable; [id={a}] resize set 400 px 250 px; [id={a}] move absolute position 120 90")
    until(lambda: abs(x.box(a)[2] - 400) < 8 and x.stacking().index(a) > x.stacking().index(b))
    laid_out(a)
    # Without a button down there is nothing to drag with.
    before = x.box(a)
    for direction in range(12):
        x.message(a, "_NET_WM_MOVERESIZE", 130, 100, direction, 1, 1)
    if not SWAY:  # Sway starts one all the same
        ipc_request(ipc, 7)
        assert x.box(a) == before == content(a)
    command(f"[id={a}] move scratchpad")
    # The focus goes to the group that `b` is in. Nobody has the keyboard then, but Sway tells `b` that it has.
    until(lambda: x.focus() == (b if SWAY else 1) and place(a) == "__i3_scratch")
    command("scratchpad show")
    until(lambda: x.focus() == a and place(a) == "1" and node(a)["visible"])
    laid_out(a)
    command(f"[id={a}] move to workspace 3")
    until(lambda: x.focus() not in (0, a) and place(a) == "3")
    command("workspace 3")
    until(lambda: x.focus() == a and x.get(x.root, "_NET_ACTIVE_WINDOW") == [a] and not node(b)["visible"])
    close(a, b)
    assert not x.errors, x.errors
    x.conn.close()


def run(mode, blocked, fake=None, expected=None, clean_exit=False, reload=False, ignore_sigchld=False, scenario=None):
    with tempfile.TemporaryDirectory(prefix="bw-xwl-") as temp:
        root = Path(temp)
        config = root / "config"
        config.write_text(f"xwayland {mode}\nexec printenv DISPLAY > display\nexec sh ./check-sigpipe\n")
        (root / "check-sigpipe").write_text("awk '/^SigIgn:/ { print $2 }' /proc/$$/status > sigign\n"
                                            "mv sigign sigpipe-ready\n")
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
                sigign = await_value(lambda: int((root / "sigpipe-ready").read_text(), 16)
                                     if (root / "sigpipe-ready").exists() else None)
                assert not sigign & (1 << (signal.SIGPIPE - 1)), "exec inherited ignored SIGPIPE"
                if mode == "disable":
                    assert not (root / "display").read_text()
                    assert not children() and "DISPLAY=:" not in logs()
                    return
                display = await_value(lambda: (root / "display").read_text().strip() or None)
                number = int(display[1:])
                assert number != blocked
                path = Path(f"/tmp/.X11-unix/X{number}")
                lock = Path(f"/tmp/.X{number}-lock")
                assert path.is_socket() and lock.read_text() == f"{server.pid:10d}" + ("\0" if SWAY else "\n")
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
                           "hung-signal", "hung-timeout", "stale", "clean", "reload", "windows", "compat", "selections", "stalled"]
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
        elif case == "compat":
            run("enable", blocked, scenario=compat)
        elif case == "selections":
            run("enable", blocked, scenario=selections)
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
