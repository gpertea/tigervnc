#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Test a disposable Xvnc with -rfbport -1 -rfbunixpath PATH -SecurityTypes None.

Run with DISPLAY and XAUTHORITY set to the isolated server and pass PATH
as the only argument. Requires python-xlib and Pillow. Replaces CLIPBOARD.
"""
import io
import os
import signal
import socket
import struct
import sys
import zlib

from PIL import Image
from Xlib import X, display

signal.alarm(45)
x = display.Display()
win = x.screen().root.create_window(0, 0, 2, 2, 0, X.CopyFromParent,
                                    event_mask=X.PropertyChangeMask)
clip, png, prop, incr, utf8, targets = map(x.intern_atom, (
    "CLIPBOARD", "image/png", "TEST_DATA", "INCR", "UTF8_STRING", "TARGETS"))
sock = socket.socket(socket.AF_UNIX)
sock.settimeout(8)
sock.connect(sys.argv[1])
send = sock.sendall
read = sock.makefile("rb").read
pack = struct.pack
caps, request, notify, provide = (1 << i for i in (24, 25, 27, 28))


def message(flags, body=b""):
    send(pack(">B3xiI", 6, -4-len(body), flags) + body)


def receive():
    kind, length = struct.unpack(">B3xi", read(8))
    assert kind == 3 and -128 <= length <= -4
    return struct.unpack(">I", read(4))[0], read(-length-4)


def sync():
    message(1 << 26)  # Peek is ordered after the previous Notify.
    assert receive()[0] & notify


def convert(target):
    win.convert_selection(clip, target, prop, X.CurrentTime)
    x.flush()


def selection():
    while True:
        event = x.next_event()
        if event.type == X.SelectionNotify:
            if event.property == X.NONE:
                return None
            break
    result = win.get_full_property(prop, X.AnyPropertyType)
    win.delete_property(prop)
    x.flush()
    if result.property_type != incr:
        return result.value
    data = bytearray()
    while True:
        event = x.next_event()
        if event.type != X.PropertyNotify or event.state != X.PropertyNewValue:
            continue
        chunk = win.get_full_property(prop, png)
        assert chunk.property_type == png
        win.delete_property(prop)
        x.flush()
        if not chunk.value:
            assert len(data) == result.value[0]
            return bytes(data)
        data.extend(chunk.value)


def start_image():
    message(notify | 8)
    sync()
    convert(targets)
    types = selection()
    assert png in types and utf8 not in types
    convert(png)
    assert receive() == (request | 8, b"")


def deliver(fmt, data, length=None):
    z = zlib.compressobj(1)
    payload = pack(">I", len(data) if length is None else length) + data
    message(provide | fmt, z.compress(payload) + z.flush(zlib.Z_SYNC_FLUSH))


def screenshot(w, h):
    start_image()
    image = Image.frombytes("RGB", (w, h), os.urandom(w*h*3)).convert("RGBA")
    pixels = image.tobytes("raw", "BGRA", 0, -1)
    header = bytearray(124)
    struct.pack_into("<IIIHHII", header, 0, 124, w, h, 1, 32, 3, len(pixels))
    struct.pack_into("<IIII", header, 40, 0xff0000, 0xff00, 0xff, 0xff000000)
    deliver(8, header + pixels)
    blob = selection()
    assert Image.open(io.BytesIO(blob)).convert("RGBA").tobytes() == image.tobytes()
    convert(png)
    assert selection() == blob
    print(w, h, len(blob), "PNG and cached paste OK")
    return header + pixels


assert read(12) == b"RFB 003.008\n"
send(b"RFB 003.008\n")
assert 1 in read(read(1)[0])
send(b"\x01")
assert read(4) == bytes(4)
send(b"\x01")
read(20)
read(struct.unpack(">I", read(4))[0])
send(pack(">BxHI", 2, 1, 0xc0a1e5ce))
flags, sizes = receive()
assert flags & caps and flags & 8 and sizes == bytes(8)
message(caps | request | notify | provide | 1, bytes(4))
small = screenshot(37, 23)
screenshot(3840, 2160)

# Replace an INCR transfer before acknowledging its first chunk.
convert(png)
while x.next_event().type != X.SelectionNotify:
    pass
assert win.get_full_property(prop, X.AnyPropertyType).property_type == incr
message(notify | 1)
sync()
win.delete_property(prop)
x.flush()
while True:
    event = x.next_event()
    if event.type == X.PropertyNotify and event.state == X.PropertyNewValue:
        assert not win.get_full_property(prop, png).value
        win.delete_property(prop)
        break
print("Interrupted INCR terminated")

for bad, length in ((small[:4] + bytes(4) + small[8:], len(small)),
                    (small, 0xffffffff), (small[:-1], len(small)),
                    (small + b"x", len(small))):
    start_image()
    deliver(8, bad, length)
    assert selection() is None
print("Invalid dimensions and oversized declaration rejected")
start_image()
message(notify | 1)
sync()
assert selection() is None
deliver(8, small)
convert(utf8)
assert receive() == (request | 1, b"")
deliver(1, b"new text\0")
assert selection() == b"new text"
print("Replacement, late Provide and UTF-8 OK")
send(pack(">B3xI", 6, 6) + b"legacy")
sync()
convert(utf8)
assert selection() == b"legacy"
print("Legacy text OK")
start_image()
win.set_selection_owner(clip, X.CurrentTime)
x.sync()
assert selection() is None
deliver(8, small)
sync()
assert x.get_selection_owner(clip) == win
print("Local X11 ownership retained after late Provide")
