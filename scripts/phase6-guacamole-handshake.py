"""Minimal Guacamole protocol handshake probe for a local guacd container."""

from __future__ import annotations

import socket
import sys


def encode_instruction(opcode: str, *args: str) -> bytes:
    values = (opcode, *args)
    return (",".join(f"{len(value)}.{value}" for value in values) + ";").encode()


def read_instruction(sock: socket.socket) -> tuple[str, list[str]]:
    data = bytearray()
    while not data.endswith(b";"):
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("guacd closed the handshake before args")
        data.extend(chunk)
        if len(data) > 64 * 1024:
            raise RuntimeError("guacd handshake instruction is too large")
    values = data[:-1].decode("utf-8").split(",")
    parsed: list[str] = []
    for value in values:
        length_text, separator, token = value.partition(".")
        if not separator or int(length_text) != len(token):
            raise RuntimeError("invalid Guacamole instruction framing")
        parsed.append(token)
    if not parsed:
        raise RuntimeError("empty Guacamole instruction")
    return parsed[0], parsed[1:]


def probe(protocol: str) -> None:
    with socket.create_connection(("127.0.0.1", 4822), timeout=5) as sock:
        sock.sendall(encode_instruction("select", protocol))
        opcode, args = read_instruction(sock)
        if opcode != "args":
            raise RuntimeError(f"{protocol}: expected args, received {opcode}")
        if not args or not any(value.startswith("VERSION_") for value in args):
            raise RuntimeError(f"{protocol}: guacd args missing protocol version")
        print(f"guacd handshake protocol={protocol} args={len(args)}")


def main() -> int:
    try:
        probe("rdp")
        probe("vnc")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"guacd handshake failed: {exc}", file=sys.stderr)
        return 1
    print("Phase 6 guacd protocol handshake passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
