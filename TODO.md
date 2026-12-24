# TigerVNC TODO

## Windows screenshot paste into Linux X11

- [x] Implement one-way bitmap transfer over the VNC connection.
- [x] Verify PNG pixels and incremental transfers on an isolated Xvnc display.
- [x] Verify Win+Shift+S, focus return and Ctrl+V in a GTK paste window
  with the standard Windows viewer.
- [ ] Repeat with two viewers and an older peer.

### Implementation

The Windows [viewer](vncviewer/Viewport.cxx) defers inspection until focused,
honors `SendClipboard` and `ViewOnly`, and checks the clipboard sequence
before and after conversion. When a peer supports images, a bitmap takes
precedence over text. Text-only peers retain the existing text path.

[Extended Clipboard](https://github.com/rfbproto/rfbproto/blob/master/rfbproto.rst#extended-clipboard-pseudo-encoding)
uses DIB v5 (bit 3) without a bitmap file header. The
[server](common/rfb/SConnection.cxx) advertises receive support with zero
unsolicited bytes. The [client](common/rfb/CConnection.cxx) sends Notify,
then answers Request with a single zlib-framed Provide. No file-drop service
or SSH integration is required.

The [decoder](common/rfb/SMsgReader.cxx) accepts packed, bottom-up 32-bit
BGRA screenshots with explicit masks. The viewer sets alpha to opaque.
The expanded DIB limit is 32 MiB including the 124-byte header. The wire
limit is 32 MiB minus 64 bytes. Each dimension is limited to 16384 pixels.
A 3840 × 2160 screenshot fits. The default text limit remains 256 KiB.

[Xvnc](unix/xserver/hw/vnc/vncSelection.c) advertises `image/png` on
`CLIPBOARD` and uses `INCR` above 64 KiB. Replacing the selection cancels
pending requests and ends active transfers on the next acknowledgement.

### Regression test

Run [clipboard-dib.py](contrib/tests/clipboard-dib.py) with Python 3,
python-xlib and Pillow against a disposable Xvnc display. Set `DISPLAY`
and `XAUTHORITY` for that display. Start the test server with
`-nolisten tcp -rfbport -1 -rfbunixpath PATH -SecurityTypes None` using
a socket in a private directory. Pass the socket path as the script argument.
The script replaces the display clipboard.
