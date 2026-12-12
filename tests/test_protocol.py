import socket

import pytest
from lifespace import protocol


def test_json_roundtrip():
    a, b = socket.socketpair()
    msg = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"ä": "ö"}}
    a.sendall(protocol.encode_json(msg))
    assert protocol.read_frame_sync(b) == ("json", msg)


def test_binary_roundtrip():
    a, b = socket.socketpair()
    data = bytes(range(256)) * 10
    a.sendall(protocol.encode_binary({"stream": "cam", "seq": 3}, data))
    kind, header, payload = protocol.read_frame_sync(b)
    assert kind == "binary" and header == {"stream": "cam", "seq": 3} and payload == data


def test_unknown_frame_type():
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_header(protocol.HEADER.pack(b"X", 3))


def test_frame_too_large():
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_header(protocol.HEADER.pack(b"J", protocol.MAX_FRAME + 1))
