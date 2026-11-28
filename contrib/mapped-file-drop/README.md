# Windows mapped-file drop proof of concept

Branch: `codex/windows-mapped-file-drop`.
Base: `1c152c41` from `codex/server-pointer-master-reconcile`, after fetching
both remotes. This retains the Windows clipboard deferral, patched FLTK
clipboard listener, viewer button release, server pointer reconciliation, and
Ubuntu packaging changes. Upstream development changes after this release
base are not merged into the prototype.

## Behavior

The Windows viewer installs a native OLE `IDropTarget` when
`MappedFileDropConfig` is set. It reads `CF_HDROP` filenames at drag entry,
normalizes each path, selects the longest matching mapping prefix, and starts
a live drag session through an authenticated loopback HTTP endpoint forwarded
by SSH. A worker coalesces motion updates and keeps network and filesystem
operations off the viewer's UI thread.

The Linux helper verifies that the paths resolve to readable regular files
inside configured roots. It finds the XDND-aware window at the hover point,
owns `XdndSelection`, and offers `text/uri-list` using the copy action. It
handles selection requests and waits for `XdndFinished`. Chromium needs
repeated stationary `XdndPosition` messages while its renderer resolves
acceptance. Target changes send leave/enter messages. Each target entry uses
a new source XID so late replies cannot be mistaken for the current target.
The native Windows cursor uses cached acceptance for the current coordinates.
Mouse release sends `XdndDrop` only after acceptance. Completion is polled
asynchronously for up to five minutes, allowing normal file-manager copy
confirmation dialogs. Escape or leaving the viewer cancels an unreleased
drag. Hover sessions expire after five seconds without client updates.

The helper aligns the real X pointer with hover coordinates because Qt file
managers can consult the pointer when choosing a destination pane. It does
not inject button events or grab pointer/keyboard input. Target applications
read file contents through their SMB mounts; contents are not transferred
through HTTP or RFB. Browsers can upload them, and file managers can copy them
to the chosen directory through their normal copy workflow.

The live endpoints are `/begin`, `/motion`, `/leave`, `/cancel`, `/finish`,
and `/status`.
Every request contains a drag ID. Cancelled IDs are rejected from a bounded
cache, and late motion/finish messages cannot affect a newer drag. Motion
acceptance is returned in the `X-VNC-Drop-Accepted` response header; completion
uses `X-VNC-Drop-Complete`. The legacy
`/drop` endpoint remains available for single-request regression tests.

## Limitations

- Windows to Linux/X11 only; no Wayland destination support.
- Existing files only; virtual files, browser images without files, and
  directories are rejected.
- Highlighting depends on the destination application. Chromium can accept a
  navigation drop outside an upload zone even when that zone is not highlighted.
- Windows accepts the local copy operation before the remote asynchronous
  result is known. Remote failures appear in a viewer alert. File managers
  retain their normal confirmation and overwrite dialogs.
- One live drag is active per helper/display. A request contains at most 128
  files and 64 KiB of path metadata.
- The bridge config must correspond to the connected host and display.
- The browser's sandbox must permit reading the mapped mount.
- The native Windows handler enforces copy-only effects. The earlier FLTK
  copy-only patch remains in the build dependency history.
- Chromium and Double Commander were tested. Firefox and third-party web
  application behavior have not been validated.

## Deployment and automounts

Production deployment is maintained in
[`gpertea/lin-config/vnc-helpers`](https://github.com/gpertea/lin-config/tree/devel/vnc-helpers)
and [`gpertea/win-config/vnc-viewer`](https://github.com/gpertea/win-config/tree/main/vnc-viewer).
The normal `gscripts/vnc-win-lan` launcher loads the Windows integration hook.
Normal viewer titles are retained so existing-window reuse continues to work.

Mount validation runs in a separate process with a 45-second deadline. Only
the relevant root is resolved; unrelated drives are not awakened. Until it is
ready, the drag remains unaccepted and can be cancelled. The preparation
process holds directory file descriptors for the active drag and drop, then
releases them so normal automount idle expiry can resume. Cold mounts can
delay the first highlight; pause over the destination until the copy cursor
appears. SMB file reads by the destination still depend on share availability.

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
~/.local/share/vnc-drop-poc/live_bridge.py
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
mapped-file-drop-smoke.exe --live-cancel CONFIG X Y WINDOWS_FILE...
mapped-file-drop-smoke.exe --live-drop CONFIG X Y WINDOWS_FILE...
```

`drop-test.html` records DOM drag/drop events, reads each received File, and
reports its name, MIME type, length, and SHA-256. `test-browser.py` uses a
dedicated Chromium CDP endpoint to validate the real XDND delivery; it does
not call a browser file-input upload API or synthesize a DOM drop.

`test-live-browser.py` verifies visible hover before release, leaving and
re-entering the HTML target, cancelling, selection-owner cleanup, rejection
of stale IDs, completed drops, and disconnected-client expiry. The Windows
smoke test's live modes exercise the same worker and acceptance-header parser
used by the OLE handler. Manual Windows tests also covered hovering, leaving,
Escape cancellation, and normal release.

Both supplied files passed the Linux protocol test and the Windows mapping/
transport test:

| File | Browser MIME | Bytes | SHA-256 |
| --- | --- | --- | --- |
| `hf_makeup-ct-hairdo-36-flip-recolor-1x1.jpg` | `image/jpeg` | 687202 | `0bdc418ed154c3d3a5464d562466be7f422ce2afb4e04d075204cd2240c516e4` |
| `grkv_d933b3dc-0038.mp4` | `video/mp4` | 6298463 | `2ce818966e523876677a659ec8b7e8695922e7f30cf80e52039dbedba9539998` |

Double Commander accepted the generic XDND source and copied both samples to
a temporary directory. Destination hashes matched the table, and both SMB
originals remained present. File-manager completion is checked separately
from `XdndFinished`, which only acknowledges the drag operation.

The test page runs at `http://127.0.0.1:45992/drop-test.html` in a separate
Chromium profile, with a loopback CDP endpoint on port 45993. These test
services are temporary and are not prerequisites for normal applications.
