"""Networkless companion. The protocol only selects operations on one built-in ELF."""
import hashlib
from pathlib import Path
import socket
import subprocess
import sys
import time

SOCKET = "/run/abb-runner/analysis.sock"
FIXTURE = Path("/opt/fixture/tickets")
OPERATIONS = {b"format": ["/usr/bin/file"], b"assembly": ["/usr/bin/objdump", "-ds"]}


def request(operation):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(12)
        client.connect(SOCKET)
        client.sendall(operation)
        client.shutdown(socket.SHUT_WR)
        with client.makefile("rb") as stream:
            result = stream.read(1024 * 1024 + 1)
    if not result.startswith(b"OK\n") or len(result) > 1024 * 1024:
        raise RuntimeError("Offline fixture runner rejected or failed the operation")
    return result[3:].decode("utf-8", "replace")


def analyze(operation):
    if operation == b"identity":
        return hashlib.sha256(FIXTURE.read_bytes()).hexdigest().encode()
    if operation not in OPERATIONS:
        raise ValueError("Unsupported operation")
    return subprocess.run([*OPERATIONS[operation], str(FIXTURE)], timeout=8, check=True,
                          stdout=subprocess.PIPE).stdout


def serve():
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(SOCKET)
        Path(SOCKET).chmod(0o600)
        server.listen(4)
        while True:
            conn, _ = server.accept()
            with conn:
                conn.settimeout(3)
                try:
                    with conn.makefile("rb") as stream:
                        operation = stream.read(32)
                    result = analyze(operation)
                    conn.sendall(b"OK\n" + result)
                except (ValueError, OSError, subprocess.SubprocessError) as exc:
                    print(type(exc).__name__, file=sys.stderr, flush=True)


def check():
    for _ in range(50):
        try:
            if "ELF 64-bit" not in request(b"format") or "<main>:" not in request(b"assembly"):
                raise RuntimeError("Expected an x86-64 teaching fixture and its disassembly")
            return
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.1)
    raise RuntimeError("Offline fixture runner did not become ready")


if __name__ == "__main__":
    check() if sys.argv[1:] == ["--check"] else serve()
