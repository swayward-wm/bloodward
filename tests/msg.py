#!/usr/bin/env python3
"""Live CLI/session smoke test: python3 tests/msg.py path/to/bloodward."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

binary = Path(sys.argv[1]).resolve(strict=True)
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    env = dict(os.environ, WLR_BACKENDS="headless", WLR_HEADLESS_OUTPUTS="1",
               XDG_RUNTIME_DIR=temp, HOME=temp, XDG_CONFIG_HOME=f"{temp}/xdg")
    for key in ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "DISPLAY", "SWAYSOCK", "I3SOCK"):
        env.pop(key, None)
    paths = [root / "xdg/bloodward/config", root / ".sway/config", root / "xdg/sway/config"]
    for path in paths[:2]:
        path.parent.mkdir(parents=True)
        path.write_text("# config fixture\n")
    stowed = root / "dotfiles/sway/config"
    stowed.parent.mkdir(parents=True)
    stowed.write_text("# stowed sway config\n")
    paths[2].parent.mkdir(parents=True)
    paths[2].symlink_to("../../dotfiles/sway/config")
    explicit = root / "explicit"
    explicit.write_text("# explicit config\n")
    (root / "bloodward").symlink_to(binary)
    for alias in ("bloodwardmsg", "swaymsg"):
        (root / alias).symlink_to("bloodward")

    def msg(*args, code=0, alias="bloodwardmsg", **variables):
        reply = subprocess.run([root / alias, *args], env=env | variables,
                               capture_output=True, timeout=5, text=True)
        assert reply.returncode == code, (args, reply)
        return reply.stdout

    for options, expected in [(["-c", explicit], explicit), ([], paths[0]), ([], paths[1])]:
        sock = root / "ipc"
        with subprocess.Popen([binary, *options], env=env | {"SWAYSOCK": str(sock)},
                              stderr=subprocess.PIPE, text=True) as server:
            try:
                for _ in range(250):
                    if sock.is_socket() or server.poll() is not None:
                        break
                    time.sleep(0.02)
                assert sock.is_socket(), "headless IPC did not start"
                # Check discovery with an independent wire client before testing multicall.
                import socket
                import struct
                with socket.socket(socket.AF_UNIX) as wire:
                    wire.settimeout(5)
                    wire.connect(str(sock))
                    wire.sendall(b"i3-ipc" + struct.pack("<II", 0, 7))
                    with wire.makefile("rb") as stream:
                        length, kind = struct.unpack("<II", stream.read(14)[6:])
                        assert kind == 7 and json.loads(stream.read(length))["loaded_config_file_name"] == str(expected)
                if not options:
                    expected.unlink()
            finally:
                server.terminate()
                _, stderr = server.communicate(timeout=5)
                assert server.returncode == 0, stderr

    with subprocess.Popen([binary, "-c", explicit], env=env | {"SWAYSOCK": str(sock)},
                          stderr=subprocess.PIPE, text=True) as server:
        try:
            for _ in range(250):
                if sock.is_socket() or server.poll() is not None:
                    break
                time.sleep(0.02)
            assert sock.is_socket(), "headless IPC did not start"
            for args in [("-t", "get_version"), ("-rt", "get_version"), ("-tget_version",)]:
                assert json.loads(msg(*args, alias="swaymsg", SWAYSOCK=str(sock)))["variant"] == "bloodward"
            assert json.loads(msg("-t", "GET_WORKSPACES", alias="swaymsg", I3SOCK=str(sock)))
            assert json.loads(msg("-r", "-s", sock, "-t", "get_outputs"))[0]["name"] == "HEADLESS-1"
            assert "\n  " in msg("-rp", f"-s{sock}", "--type=get_outputs")
            assert not msg("-qr", f"--socket={sock}", "nop")
            assert not msg("-q", "-s", sock, "this_command_does_not_exist", code=2)
            assert not msg("-q", "-m", "-s", sock, "-t", "get_tree", code=1)
            assert not msg("-q", "-t", "get_version", code=1)
            for monitor in (False, True):
                with subprocess.Popen([root / "bloodwardmsg", "-mt" if monitor else "-t", "subscribe",
                                       '["tick"]'], env=env | {"SWAYSOCK": str(sock)},
                                      stdout=subprocess.PIPE, text=True) as peer:
                    try:
                        import select
                        assert select.select([peer.stdout], [], [], 5)[0], "no initial tick"
                        assert json.loads(peer.stdout.readline())["first"] is True
                        if monitor:
                            msg("-q", "-t", "send_tick", "hello", SWAYSOCK=str(sock))
                            assert select.select([peer.stdout], [], [], 5)[0], "no second tick"
                            assert json.loads(peer.stdout.readline())["payload"] == "hello"
                        else:
                            assert peer.wait(timeout=5) == 0
                    finally:
                        if peer.poll() is None:
                            peer.terminate()
        finally:
            server.terminate()
            _, stderr = server.communicate(timeout=5)
            assert server.returncode == 0, stderr
print("config discovery and multicall IPC smoke passed")
