"""Exercise the real Tvheadend HTSP timeshift pipeline on the loopback fixture."""

from contextlib import closing
import socket
import struct
import time


def _encode(fields):
    payload = bytearray()
    for label, value in fields.items():
        name = label.encode()
        if isinstance(value, str):
            code, data = 3, value.encode()
        else:
            code, data = 2, value.to_bytes(8, "little", signed=True)
        payload += struct.pack(">BBI", code, len(name), len(data)) + name + data
    return struct.pack(">I", len(payload)) + payload


def _decode(data, *, depth=0):
    if depth > 10:
        raise ValueError("HTSP nesting exceeds fixture limit")
    values = {}
    items = []
    position = 0
    while position < len(data):
        if len(data) - position < 6:
            raise ValueError("Incomplete HTSP field header")
        code, name_size, size = struct.unpack_from(">BBI", data, position)
        offset = position + 6
        position = offset + name_size + size
        if position > len(data):
            raise ValueError("Incomplete HTSP field data")
        name = data[offset:offset + name_size].decode()
        field = data[offset + name_size:position]
        if code in (1, 5):
            value = _decode(field, depth=depth + 1)
            if code == 5 and value == {}:
                value = []
        elif code == 2:
            if size > 8:
                raise ValueError("HTSP integer exceeds 64 bits")
            value = int.from_bytes(field, "little", signed=size == 8)
        elif code == 3:
            value = field.decode()
        elif code in (4, 6):
            value = field
        elif code == 7:
            value = bool(size and field[0])
        else:
            continue
        if name:
            values[name] = value
        else:
            items.append(value)
    return items or values


def exercise_timeshift(htsp_port, channel_name):
    """Require pause, a live gap, earlier buffered video, and resumed packets."""
    with socket.create_connection(("127.0.0.1", htsp_port), timeout=4) as connection:
        with closing(connection.makefile("rb")) as source:
            _exercise(source, connection, channel_name)


def _exercise(source, connection, channel_name):
    last_pts = None
    sequence = 0
    video_index = None

    def receive():
        header = source.read(4)
        if len(header) != 4:
            raise ValueError("HTSP connection closed")
        size = struct.unpack(">I", header)[0]
        if size > 2 * 1024 * 1024:
            raise ValueError("HTSP fixture message exceeds two MiB")
        payload = source.read(size)
        if len(payload) != size:
            raise ValueError("Incomplete HTSP message")
        return _decode(payload)

    def wait_for(predicate, seconds=10):
        nonlocal last_pts
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            connection.settimeout(max(0.05, deadline - time.monotonic()))
            message = receive()
            if (message.get("method") == "muxpkt" and message.get("pts") is not None
                    and message.get("stream") == video_index):
                last_pts = message["pts"]
            if predicate(message):
                return message
        raise ValueError("HTSP fixture response deadline exceeded")

    def call(method, **fields):
        nonlocal sequence
        sequence += 1
        connection.sendall(_encode(dict(method=method, seq=sequence, **fields)))
        reply = wait_for(lambda row: row.get("seq") == sequence)
        if reply.get("error") or reply.get("noaccess"):
            raise ValueError(f"HTSP {method} failed: {reply}")
        return reply

    def method_is(name):
        return lambda row: row.get("method") == name

    call("hello", htspversion=30, clientname="JoshBox RAM timeshift fixture")
    subscription = dict(subscriptionId=1)
    result = call("subscribe", channelName=channel_name, profile="htsp",
                  timeshiftPeriod=60, **subscription)
    if result.get("timeshiftPeriod") != 60:
        raise ValueError("Tvheadend did not accept the bounded timeshift session")
    streams = wait_for(method_is("subscriptionStart"), seconds=18)["streams"]
    video_index = next(stream["index"] for stream in streams if stream["type"] == "MPEG2VIDEO")
    wait_for(lambda row: last_pts is not None)
    first = last_pts
    wait_for(lambda row: last_pts >= first + 3_000_000)
    call("subscriptionSpeed", speed=0, **subscription)
    wait_for(lambda row: row.get("method") == "subscriptionSpeed" and row.get("speed") == 0)
    pause = last_pts

    # While paused the source keeps supplying data. Require a real buffer
    # update without video advancing by more than already-queued packets.
    buffered = wait_for(lambda row: row.get("method") == "timeshiftStatus"
                        and row.get("shift", 0) >= 1_000_000, seconds=6)
    if last_pts > pause + 500_000 or buffered.get("end", 0) <= pause:
        raise ValueError("HTSP did not retain an advancing live buffer while paused")
    call("subscriptionSkip", time=-2_000_000, **subscription)
    rewind = wait_for(method_is("subscriptionSkip"))
    if rewind.get("time", pause) >= pause:
        raise ValueError("HTSP did not seek to an earlier buffered timestamp")
    call("subscriptionSpeed", speed=100, **subscription)
    wait_for(lambda row: row.get("method") == "subscriptionSpeed" and row.get("speed") == 100)
    wait_for(lambda row: row.get("method") == "muxpkt" and row.get("stream") == video_index
             and row.get("pts", pause) < pause)
    call("unsubscribe", **subscription)
    print("HTSP: RAM-only pause, retained live buffer, rewind and resumed video packets passed", flush=True)
