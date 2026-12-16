#!/usr/bin/env python3
"""Send a small HMP command to a local QEMU monitor and report its result."""

import socket
import sys
import time
import json
from pathlib import Path


def main():
    if len(sys.argv) not in (3,):
        raise SystemExit(
            f"Usage: {sys.argv[0]} MONITOR_SOCKET OUTPUT.ppm | --quit"
        )

    monitor_path = sys.argv[1]
    command = (
        "quit"
        if sys.argv[2] == "--quit"
        else f"screendump {json.dumps(str(Path(sys.argv[2])))}"
    )
    deadline = time.monotonic() + 15
    last_error = None
    while time.monotonic() < deadline:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as monitor:
                monitor.settimeout(3)
                monitor.connect(monitor_path)
                try:
                    monitor.recv(4096)  # HMP greeting/prompt
                except socket.timeout:
                    pass
                monitor.sendall(command.encode("utf-8") + b"\n")
                if command == "quit":
                    return 0
                response = bytearray()
                until = time.monotonic() + 5
                while time.monotonic() < until:
                    try:
                        block = monitor.recv(4096)
                    except socket.timeout:
                        break
                    if not block:
                        break
                    response.extend(block)
                    if b"(qemu)" in response:
                        break
                rendered = response.decode("utf-8", errors="replace")
                if command.startswith("screendump "):
                    output = Path(sys.argv[2])
                    if not output.is_file() or output.stat().st_size == 0:
                        raise RuntimeError(
                            "QEMU did not create a screenshot. Monitor replied: "
                            + rendered.strip()
                        )
                return 0
        except (OSError, RuntimeError) as error:
            last_error = error
            time.sleep(0.2)
    raise SystemExit(f"Could not issue QEMU monitor command: {last_error}")


if __name__ == "__main__":
    main()
