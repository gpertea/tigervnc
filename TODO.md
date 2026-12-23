# TigerVNC TODO

## Deferred

- [ ] **Paste Windows screenshots into Linux X11 applications over RFB.**
  Capture with Win+Shift+S, focus the intended viewer, then paste with Ctrl+V.
  Initial scope is Windows to Linux only.

Use the existing [RFB Extended Clipboard extension](https://github.com/rfbproto/rfbproto/blob/master/rfbproto.rst#extended-clipboard-pseudo-encoding).
It defines DIB v5 (bit 3) without a bitmap file header. At `d2fb00f6`,
[clipboardTypes.h](common/rfb/clipboardTypes.h) defines `clipboardDIB`, but
the viewer and server negotiate only UTF-8 text. Keep image traffic on the
VNC connection, independent of the mapped-file drop helper and its SSH tunnel.

### Implementation

1. In [Viewport.cxx](vncviewer/Viewport.cxx), detect clipboard images on
   change and focus return. Respect `SendClipboard` and `ViewOnly`. Read or
   convert the image to DIB v5 on request. Discard stale requests if the
   clipboard has changed.
2. In [CConnection.cxx](common/rfb/CConnection.cxx) and
   [SConnection.cxx](common/rfb/SConnection.cxx), have the server advertise
   DIB receive support. Use Notify, Request and Provide with the existing
   zlib framing. Preserve text exchange with peers that lack DIB support.
3. Review [SMsgReader.cxx](common/rfb/SMsgReader.cxx). The default 256 KiB
   `MaxCutText` limit applies to both the message and expanded format data.
   Bound compressed and decoded image sizes separately. Validate dimensions,
   row stride and buffer lengths before allocation. Preserve text limits.
4. In [vncSelection.c](unix/xserver/hw/vnc/vncSelection.c), offer `image/png`
   on X11 `CLIPBOARD`. Convert DIB to PNG and support incremental transfers
   (`INCR`) for large selections. Honor changes in selection ownership.

### Verification

Test a patched viewer and Xtigervnc on an isolated display. Check immediate
paste, a 4K screenshot, rapid clipboard replacement, focus changes across
viewers, malformed and oversized input, and text fallback with older peers.
