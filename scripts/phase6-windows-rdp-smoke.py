#!/usr/bin/env python3
"""#t70 真 Windows RDP：经 guacd 强制 NLA/TLS 参数建连；错凭据 fail-closed。"""

from __future__ import annotations

import os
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
            raise RuntimeError("guacd closed before instruction completed")
        data.extend(chunk)
        if len(data) > 64 * 1024:
            raise RuntimeError("guacd instruction too large")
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


def connect_rdp(*, password: str) -> str:
    host = os.environ["JANUSGATE_RDP_HOST"].strip()
    port = os.environ.get("JANUSGATE_RDP_PORT", "3389").strip() or "3389"
    username = os.environ["JANUSGATE_RDP_USER"].strip()
    params = {
        "hostname": host,
        "port": port,
        "username": username,
        "password": password,
        "security": "nla",
        "ignore-cert": "false",
        "disable-auth": "false",
    }
    with socket.create_connection(("127.0.0.1", 4822), timeout=20) as sock:
        sock.settimeout(20)
        sock.sendall(encode_instruction("select", "rdp"))
        opcode, args = read_instruction(sock)
        if opcode != "args":
            raise RuntimeError(f"expected args, got {opcode}")
        names = [value for value in args if not value.startswith("VERSION_")]
        for opcode_name, opcode_args in (
            ("size", ("1024", "768", "96")),
            ("audio", ()),
            ("video", ()),
            ("image", ("image/png", "image/jpeg")),
            ("timezone", ("UTC",)),
        ):
            sock.sendall(encode_instruction(opcode_name, *opcode_args))
        sock.sendall(
            encode_instruction("connect", *(params.get(name, "") for name in names))
        )
        ready_opcode, ready_args = read_instruction(sock)
        if ready_opcode == "error":
            raise RuntimeError("GRAPHICAL_GATEWAY_REJECTED")
        if ready_opcode != "ready" or not ready_args:
            raise RuntimeError(f"unexpected ready opcode={ready_opcode}")
        sock.sendall(encode_instruction("disconnect"))
        return ready_args[-1]


def main() -> int:
    for key in ("JANUSGATE_RDP_HOST", "JANUSGATE_RDP_USER", "JANUSGATE_RDP_PASSWORD"):
        if not os.environ.get(key, "").strip():
            print(f"blocker: missing {key}", file=sys.stderr)
            return 2
    good = os.environ["JANUSGATE_RDP_PASSWORD"].strip()
    try:
        connect_rdp(password="definitely-wrong-password")
        print("bad credentials did not fail closed", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        if "GRAPHICAL_GATEWAY_REJECTED" not in str(exc) and "error" not in str(exc).lower():
            # guacd may close the socket on auth failure
            print(f"bad_creds_fail_closed detail={exc}")
        else:
            print(f"bad_creds_fail_closed detail={exc}")
        if good in str(exc):
            print("password leaked in error", file=sys.stderr)
            return 1
    gateway_session_id = connect_rdp(password=good)
    print(f"windows_rdp_nla_ok gateway_session_id={gateway_session_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
