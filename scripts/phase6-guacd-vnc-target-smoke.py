"""Run a minimal RFB target and connect to it through guacd in one network namespace."""

from __future__ import annotations

import socket
import struct
import threading

def instruction(opcode: str, *args: str) -> bytes:
    values = (opcode, *args)
    return (",".join(f"{len(value)}.{value}" for value in values) + ";").encode()


def recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise RuntimeError("RFB peer closed early")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_guac(sock: socket.socket) -> tuple[str, list[str]]:
    data = bytearray()
    while not data.endswith(b";"):
        data.extend(recv_exact(sock, 1))
        if len(data) > 64 * 1024:
            raise RuntimeError("Guacamole instruction too large")
    values = data[:-1].decode().split(",")
    parsed: list[str] = []
    for value in values:
        length, separator, token = value.partition(".")
        if not separator or int(length) != len(token):
            raise RuntimeError("invalid Guacamole framing")
        parsed.append(token)
    return parsed[0], parsed[1:]


def rfb_server(ready: threading.Event, errors: list[BaseException]) -> None:
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 5900))
    listener.listen(1)
    ready.set()
    try:
        conn, _address = listener.accept()
        with conn:
            conn.settimeout(10)
            conn.sendall(b"RFB 003.008\n")
            recv_exact(conn, 12)
            conn.sendall(b"\x01\x01")
            if recv_exact(conn, 1) != b"\x01":
                raise RuntimeError("guacd did not select RFB security type None")
            conn.sendall(struct.pack(">I", 0))
            recv_exact(conn, 1)
            pixel_format = struct.pack(">BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
            name = b"janusgate-test-vnc"
            conn.sendall(struct.pack(">HH", 1, 1) + pixel_format + struct.pack(">I", len(name)) + name)
            while True:
                message_type = recv_exact(conn, 1)[0]
                if message_type == 0:
                    recv_exact(conn, 19)
                elif message_type == 2:
                    count = struct.unpack(">H", recv_exact(conn, 2))[0]
                    recv_exact(conn, 4 * count)
                elif message_type == 3:
                    recv_exact(conn, 9)
                    update = b"\x00\x00" + struct.pack(">HHHH", 0, 0, 1, 1)
                    update += struct.pack(">i", 0) + b"\x00\x00\x00\x00"
                    conn.sendall(update)
                else:
                    break
    except BaseException as exc:  # pragma: no cover - smoke process boundary
        errors.append(exc)
    finally:
        listener.close()


def value_for(name: str) -> str:
    if name in {"hostname", "host"}:
        return "127.0.0.1"
    if name == "port":
        return "5900"
    if name in {"read-only", "swap-red-blue", "cursor", "color-depth"}:
        return "true" if name == "read-only" else ""
    return ""


def main() -> int:
    ready = threading.Event()
    errors: list[BaseException] = []
    thread = threading.Thread(target=rfb_server, args=(ready, errors), daemon=True)
    thread.start()
    if not ready.wait(5):
        raise RuntimeError("RFB target did not start")

    with socket.create_connection(("127.0.0.1", 4822), timeout=10) as guacd:
        guacd.sendall(instruction("select", "vnc"))
        opcode, args = read_guac(guacd)
        if opcode != "args":
            raise RuntimeError(f"expected guacd args, got {opcode}")
        guacd.sendall(instruction("size", "1024", "768", "96"))
        guacd.sendall(instruction("audio"))
        guacd.sendall(instruction("video"))
        guacd.sendall(instruction("image", "image/png"))
        guacd.sendall(instruction("timezone", "UTC"))
        names = [name for name in args if not name.startswith("VERSION_")]
        guacd.sendall(instruction("connect", *(value_for(name) for name in names)))
        while True:
            opcode, ready_args = read_guac(guacd)
            if opcode == "error":
                raise RuntimeError("guacd rejected the fake VNC target")
            if opcode == "ready":
                print(f"guacd VNC target connection ready id={ready_args[-1]}")
                break
    thread.join(timeout=5)
    if errors:
        raise errors[0]
    print("Phase 6 guacd VNC target smoke passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
