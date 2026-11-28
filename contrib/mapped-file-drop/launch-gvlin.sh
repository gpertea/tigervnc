#!/usr/bin/env bash
# Runtime token/config files are private and must remain outside the checkout.
set -euo pipefail

viewer_dir=/c/util/vnc/mapped-drop-poc
ssh_socket=/tmp/tigervnc-drop-gvlin.sock

ssh gvlin 'systemctl --user start vnc-drop-poc.service'
if ! ssh -S "$ssh_socket" -O check gvlin 2>/dev/null; then
  ssh -fNT -M -S "$ssh_socket" -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=15 -o ServerAliveCountMax=2 \
    -L 127.0.0.1:45991:127.0.0.1:45991 gvlin
fi
exec "$viewer_dir/tigervncviewer.exe" \
  -passwd 'C:\util\vnc\vnc-gxlin-passwd' -NoJpeg -Shared -RemoteResize=0 \
  "-MappedFileDropConfig=$(cygpath -w "$viewer_dir/gvlin.conf")" gvlin:1
