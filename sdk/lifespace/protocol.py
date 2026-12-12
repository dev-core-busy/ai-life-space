"""Wire-Protokoll zwischen Skripten und Controller.

Jede Nachricht ist ein Frame:  1 Byte Typ | 4 Byte Länge (big endian) | Nutzdaten

* Typ ``J``: Nutzdaten sind ein JSON-RPC-2.0-Objekt (UTF-8).
* Typ ``B``: binärer Frame für Audio/Video. Nutzdaten = 4 Byte Länge des
  JSON-Kopfs | JSON-Kopf | Rohdaten.

Dieses Modul ist reine Standardbibliothek und wird von SDK und Controller
gemeinsam genutzt.
"""

from __future__ import annotations

import json
import struct

FRAME_JSON = b"J"
FRAME_BINARY = b"B"
HEADER = struct.Struct(">cI")
U32 = struct.Struct(">I")
MAX_FRAME = 64 * 1024 * 1024

# JSON-RPC-Fehlercodes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
CONTROLLER_ERROR = -32000
RATE_LIMITED = -32001
UPSTREAM_ERROR = -32002
NOT_IDENTIFIED = -32003


class ProtocolError(Exception):
    pass


def encode_json(obj: dict) -> bytes:
    payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > MAX_FRAME:
        raise ProtocolError("Frame zu groß")
    return HEADER.pack(FRAME_JSON, len(payload)) + payload


def encode_binary(header: dict, data: bytes) -> bytes:
    head = json.dumps(header, separators=(",", ":")).encode()
    payload = U32.pack(len(head)) + head + data
    if len(payload) > MAX_FRAME:
        raise ProtocolError("Frame zu groß")
    return HEADER.pack(FRAME_BINARY, len(payload)) + payload


def parse_header(raw: bytes) -> tuple[bytes, int]:
    ftype, length = HEADER.unpack(raw)
    if ftype not in (FRAME_JSON, FRAME_BINARY):
        raise ProtocolError(f"Unbekannter Frame-Typ {ftype!r}")
    if length > MAX_FRAME:
        raise ProtocolError("Frame zu groß")
    return ftype, length


def decode_payload(ftype: bytes, payload: bytes):
    """Liefert ("json", obj) oder ("binary", header, data)."""
    if ftype == FRAME_JSON:
        try:
            return ("json", json.loads(payload))
        except ValueError as exc:
            raise ProtocolError(f"Ungültiges JSON: {exc}") from exc
    (hlen,) = U32.unpack_from(payload)
    header = json.loads(payload[4 : 4 + hlen])
    return ("binary", header, payload[4 + hlen :])


def _recv_exact(sock, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Verbindung geschlossen")
        buf += chunk
    return bytes(buf)


def read_frame_sync(sock):
    ftype, length = parse_header(_recv_exact(sock, HEADER.size))
    return decode_payload(ftype, _recv_exact(sock, length))


async def read_frame_async(reader):
    ftype, length = parse_header(await reader.readexactly(HEADER.size))
    return decode_payload(ftype, await reader.readexactly(length))
