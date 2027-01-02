#!/usr/bin/env python3
"""Headless live Xwayland lifecycle gate: python3 tests/xwayland.py SERVER."""
from contextlib import contextmanager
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


def run(mode, blocked, fake=None, expected=None, clean_exit=False, reload=False, ignore_sigchld=False):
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
                           "hung-signal", "hung-timeout", "stale", "clean", "reload"]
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
