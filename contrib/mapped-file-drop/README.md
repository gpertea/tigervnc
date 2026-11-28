# Windows mapped-file drop proof of concept

Branch: `codex/windows-mapped-file-drop`.
Base: `1c152c41` from `codex/server-pointer-master-reconcile`, after fetching
both remotes. This retains the Windows clipboard deferral, patched FLTK
clipboard listener, viewer button release, server pointer reconciliation, and
Ubuntu packaging changes. Upstream development changes after this release
base are not merged into the prototype.

## Behavior

The Windows viewer accepts file drops when `MappedFileDropConfig` is set.
FLTK supplies the Windows filenames at release. The viewer normalizes each
path, selects the longest matching mapping prefix, and sends Linux paths and
framebuffer coordinates to a loopback HTTP endpoint through SSH forwarding.
An asynchronous worker keeps the viewer event loop responsive.

The Linux helper verifies that the paths resolve to readable regular files
inside configured roots. It finds the XDND-aware window at the drop point,
owns `XdndSelection`, and offers `text/uri-list` using the copy action. It
handles selection requests and waits for `XdndFinished`. Chromium needs
repeated stationary `XdndPosition` messages while its renderer resolves
acceptance. The request times out after eight seconds.

The helper does not inject button events or grab pointer/keyboard input.
The browser reads file contents through its SMB mount. File contents are not
transferred through HTTP or RFB. The target application can subsequently
upload those contents as with any ordinary file drop.

## Limitations

- Windows to Linux/X11 only; no Wayland destination support.
- Existing files only; virtual files, browser images without files, and
  directories are rejected.
- Remote drag negotiation begins after the Windows mouse release. Live remote
  hover feedback and navigation between remote targets during hover are not
  implemented.
- Windows accepts the local copy operation before the remote asynchronous
  result is known. Remote failures appear in a viewer alert.
- One request is active per viewer process. A request contains at most 128
  files and 64 KiB of path metadata.
- The bridge config must correspond to the connected host and display.
- The browser's sandbox must permit reading the mapped mount.
- The supplied build uses FLTK patch `0002-win32-copy-only-file-drop.patch`.
  It prevents Windows drag sources from receiving move effects.
- Chromium was tested. Firefox and third-party application behavior have not
  been validated.

## Configuration

The client config is UTF-8. Mapping lines contain three tab-separated fields.
Windows prefix matching is case-insensitive and respects path boundaries.
Destinations are absolute Linux paths. Backslashes in this file are literal.

```text
port=45991
token=RANDOM_PRIVATE_TOKEN
map<TAB>S:\<TAB>/mnt/gryzen_s
map<TAB>D:\<TAB>/mnt/gryzen_d
```

Replace `<TAB>` with an actual tab. Use a random URL-safe token of at least
32 characters. Keep both runtime configs private and outside the repository.
The helper config uses the same token:

```json
{
  "token": "RANDOM_PRIVATE_TOKEN",
  "allowed_roots": ["/mnt/gryzen_s", "/mnt/gryzen_d"]
}
```

The helper binds only `127.0.0.1`. It requires the token header on every
request, refuses redirects on the client, and resolves symlinks before root
validation. The token is not an RFB extension and is not sent to the VNC
server. Other local X11 clients share the usual X11 trust boundary.

## Build

Use MSYS2 UCRT64 and FLTK 1.3.11. Apply both dependency patches to the FLTK
source before building its static libraries:

```sh
git -C ../fltk-1.3.11-source apply \
  "$PWD/contrib/patches/fltk-1.3/0001-win32-use-modern-clipboard-listener.patch"
git -C ../fltk-1.3.11-source apply \
  "$PWD/contrib/patches/fltk-1.3/0002-win32-copy-only-file-drop.patch"
cmake --build ../fltk-1.3.11-source/build-modern --target fltk fltk_images
cmake -S . -B build-windows-1.16.2 -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_STATIC=ON -DBUILD_VIEWER=ON \
  -DFLTK_DIR="$(cygpath -m ../fltk-1.3.11-source/build-modern)" \
  -DCMAKE_EXE_LINKER_FLAGS="-L$(cygpath -m ../fltk-1.3.11-source/build-modern/lib)"
cmake --build build-windows-1.16.2 --target vncviewer mapped-file-drop-smoke
```

Configure the FLTK build as described in
[`../patches/fltk-1.3/README.md`](../patches/fltk-1.3/README.md) if it does not
already exist. Do not reapply a patch that is already present.

## gvlin deployment

Verified on 2026-11-28: Ubuntu 24.04, X11 display `:1`, the existing patched
TigerVNC server, and the following CIFS mounts:

| Windows prefix | Linux mount |
| --- | --- |
| `D:\` | `/mnt/gryzen_d` |
| `E:\` | `/mnt/gryzen_e` |
| `F:\` | `/mnt/gryzen_f` |
| `S:\` | `/mnt/gryzen_s` |
| `T:\` | `/mnt/gryzen_t` |

Files installed on Linux:

```text
~/.local/share/vnc-drop-poc/bridge.py
~/.config/tigervnc/mapped-drop-gvlin.json
~/.config/systemd/user/vnc-drop-poc.service
```

The runtime dependency is Ubuntu's `python3-xlib`. Start or inspect the helper:

```sh
systemctl --user start vnc-drop-poc
journalctl --user -u vnc-drop-poc -n 30 --no-pager
```

The service is installed but not enabled at login. The launch script starts it
on demand. The Windows deployment is separate from the normal viewer:

```text
C:\util\vnc\mapped-drop-poc\tigervncviewer.exe
C:\util\vnc\mapped-drop-poc\gvlin.conf
```

`launch-gvlin.sh` starts/reuses an MSYS2 SSH control connection and launches
the experimental viewer. Its title includes `[mapped drop PoC]`. The regular
viewer executable remains unchanged. No VNC session restart was required.

## Validation

`test-helper.py` checks readable files, URI escaping, out-of-root paths,
symlink escape, directories, missing files, count limits, invalid tokens, and
malformed HTTP requests. Run it with system Python and `python3-xlib`.

`windows-smoke.cxx` builds as `mapped-file-drop-smoke.exe`. It exercises the
actual Windows C++ mapping and WinHTTP transport against a running helper:

```text
mapped-file-drop-smoke.exe CONFIG X Y WINDOWS_FILE...
```

`drop-test.html` records DOM drag/drop events, reads each received File, and
reports its name, MIME type, length, and SHA-256. `test-browser.py` uses a
dedicated Chromium CDP endpoint to validate the real XDND delivery; it does
not call a browser file-input upload API or synthesize a DOM drop.

Both supplied files passed the Linux protocol test and the Windows mapping/
transport test:

| File | Browser MIME | Bytes | SHA-256 |
| --- | --- | --- | --- |
| `hf_makeup-ct-hairdo-36-flip-recolor-1x1.jpg` | `image/jpeg` | 687202 | `0bdc418ed154c3d3a5464d562466be7f422ce2afb4e04d075204cd2240c516e4` |
| `grkv_d933b3dc-0038.mp4` | `video/mp4` | 6298463 | `2ce818966e523876677a659ec8b7e8695922e7f30cf80e52039dbedba9539998` |

Manual Windows file drops through the prototype viewer also produced DOM
drop events and readable MP4 File objects with computed hashes. These manual
tests covered additional videos. The later copy-only dependency patch was
rebuilt after those manual tests.

The test page runs at `http://127.0.0.1:45992/drop-test.html` in a separate
Chromium profile, with a loopback CDP endpoint on port 45993. These test
services are temporary and are not prerequisites for normal applications.
