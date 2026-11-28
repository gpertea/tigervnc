#!/usr/bin/env python3
"""Authenticated, loopback-only mapped-file drop bridge for X11 sessions."""

import argparse
import hmac
import json
import os
from pathlib import Path
import select
import stat
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from Xlib import X, Xatom, display, error
from Xlib.protocol import event


def checked_files(paths, roots):
    if not paths or len(paths) > 128:
        raise ValueError('Expected 1 to 128 files')
    allowed = [Path(root).resolve(strict=True) for root in roots]
    files = []
    for path in paths:
        item = Path(path).resolve(strict=True)
        if not any(item.is_relative_to(root) for root in allowed):
            raise ValueError('File is outside allowed roots')
        if not stat.S_ISREG(item.stat().st_mode) or not os.access(item, os.R_OK):
            raise ValueError('File is not a readable regular file')
        files.append(item)
    return files


def xdnd_drop(paths, x, y, display_name, timeout=8):
    """Perform XDND without synthesizing button presses or grabbing input."""
    dpy = display.Display(display_name)
    source = None
    target = None
    completed = False
    try:
        root = dpy.screen().root
        geometry = root.get_geometry()
        if not (0 <= x < geometry.width and 0 <= y < geometry.height):
            raise ValueError('Drop coordinates are outside the display')
        atoms = {name: dpy.intern_atom(name) for name in (
            'XdndAware', 'XdndProxy', 'XdndSelection', 'XdndEnter',
            'XdndPosition', 'XdndStatus', 'XdndDrop', 'XdndFinished',
            'XdndLeave', 'XdndActionCopy', 'text/uri-list', 'TARGETS',
            '_VNC_DROP_TIME')}
        # Walk actual X windows at the requested framebuffer point. Keep the
        # deepest XDND-aware ancestor, including Chromium's top-level window.
        current = root
        for _ in range(64):
            if current.id != root.id:
                prop = current.get_full_property(atoms['XdndAware'], Xatom.ATOM)
                if prop is not None and len(prop.value):
                    target = current
                    version = min(5, int(prop.value[0]))
            translated = current.translate_coords(root, x, y)
            if not translated.child:
                break
            current = translated.child
        if target is None:
            raise ValueError('No XDND-aware application at the drop point')
        if version < 3:
            raise ValueError('XDND target version is too old')
        recipient = target
        proxy = target.get_full_property(atoms['XdndProxy'], Xatom.WINDOW)
        if proxy is not None and len(proxy.value):
            candidate = dpy.create_resource_object('window', int(proxy.value[0]))
            check = candidate.get_full_property(atoms['XdndProxy'], Xatom.WINDOW)
            if check is not None and len(check.value) and check.value[0] == candidate.id:
                recipient = candidate

        source = root.create_window(-10, -10, 1, 1, 0, X.CopyFromParent,
                                    X.InputOutput, X.CopyFromParent,
                                    event_mask=X.PropertyChangeMask)
        source.change_property(atoms['XdndAware'], Xatom.ATOM, 32, [5])
        source.change_property(atoms['_VNC_DROP_TIME'], Xatom.INTEGER, 8, b't')
        dpy.flush()
        deadline = time.monotonic() + timeout
        timestamp = X.CurrentTime
        while time.monotonic() < deadline:
            if dpy.pending_events():
                ev = dpy.next_event()
                if ev.type == X.PropertyNotify:
                    timestamp = ev.time
                    break
            else:
                select.select([dpy.fileno()], [], [], .05)
        source.set_selection_owner(atoms['XdndSelection'], timestamp)
        dpy.sync()
        owner = dpy.get_selection_owner(atoms['XdndSelection'])
        if not owner or owner.id != source.id:
            raise ValueError('Could not acquire XDND selection')
        payload = ('\r\n'.join(path.as_uri() for path in paths) + '\r\n').encode('utf-8')

        def send(kind, values):
            recipient.send_event(event.ClientMessage(
                window=target, client_type=atoms[kind], data=(32, values)),
                event_mask=0)
            dpy.flush()

        send('XdndEnter', [source.id, version << 24, atoms['text/uri-list'], 0, 0])
        send('XdndPosition', [source.id, 0, (x << 16) | y, timestamp,
                              atoms['XdndActionCopy']])
        dropped = False
        supplied = False
        retry_at = None
        while time.monotonic() < deadline:
            if retry_at is not None and time.monotonic() >= retry_at:
                send('XdndPosition', [source.id, 0, (x << 16) | y, timestamp,
                                      atoms['XdndActionCopy']])
                retry_at = None
            if not dpy.pending_events():
                select.select([dpy.fileno()], [], [], .05)
                continue
            ev = dpy.next_event()
            if ev.type == X.SelectionRequest:
                prop = ev.property or ev.target
                supported = ev.selection == atoms['XdndSelection']
                if supported and ev.target == atoms['TARGETS']:
                    ev.requestor.change_property(prop, Xatom.ATOM, 32,
                        [atoms['TARGETS'], atoms['text/uri-list']])
                elif supported and ev.target == atoms['text/uri-list']:
                    ev.requestor.change_property(prop, atoms['text/uri-list'], 8,
                                                  payload)
                    supplied = True
                else:
                    prop = X.NONE
                ev.requestor.send_event(event.SelectionNotify(
                    time=ev.time, requestor=ev.requestor, selection=ev.selection,
                    target=ev.target, property=prop), event_mask=0)
                dpy.flush()
            elif ev.type == X.ClientMessage:
                values = ev.data[1]
                if ev.client_type == atoms['XdndStatus'] and values[0] == target.id:
                    if not values[1] & 1:
                        # Browser renderers resolve drag acceptance asynchronously.
                        # Continue stationary hover until acceptance or timeout.
                        retry_at = time.monotonic() + .1
                        continue
                    if values[4] != atoms['XdndActionCopy']:
                        raise ValueError('Application did not accept a copy action')
                    if not dropped:
                        send('XdndDrop', [source.id, 0, timestamp, 0, 0])
                        dropped = True
                elif ev.client_type == atoms['XdndFinished'] and values[0] == target.id:
                    if not dropped or not supplied or (version >= 5 and not values[1] & 1):
                        raise ValueError('Application did not finish the drop successfully')
                    completed = True
                    return {'target': hex(target.id), 'files': len(paths),
                            'selection_bytes': len(payload)}
        raise ValueError('XDND target timed out')
    finally:
        if source:
            if target and not completed:
                try:
                    recipient.send_event(event.ClientMessage(window=target,
                        client_type=atoms['XdndLeave'],
                        data=(32, [source.id, 0, 0, 0, 0])), event_mask=0)
                except error.XError:
                    pass
            source.destroy()
            dpy.flush()
        dpy.close()


def serve(config, display_name, port):
    token = config['token']
    if len(token) < 32:
        raise ValueError('Use a random token of at least 32 characters')

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != '/drop' or not hmac.compare_digest(
                    self.headers.get('X-VNC-Drop-Token', ''), token):
                self.send_error(403)
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 65536:
                    raise ValueError('Invalid request length')
                self.connection.settimeout(3)
                lines = self.rfile.read(length).decode('utf-8').splitlines()
                x, y = (int(value) for value in lines[0].split('\t'))
                files = checked_files(lines[1:], config['allowed_roots'])
                result = xdnd_drop(files, x, y, display_name)
                response = json.dumps(result).encode()
                self.send_response(200)
                print(json.dumps({'event': 'drop', **result}), flush=True)
            except (ValueError, IndexError, UnicodeError, OSError, error.XError) as exc:
                response = str(exc).encode('utf-8')
                self.send_response(400)
                print(json.dumps({'event': 'error', 'error': str(exc)}), flush=True)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    server = HTTPServer(('127.0.0.1', port), Handler)
    server.timeout = 1
    print(json.dumps({'event': 'ready', 'display': display_name,
                      'port': server.server_port}), flush=True)
    server.serve_forever()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--display', default=os.environ.get('DISPLAY', ':1'))
    parser.add_argument('--port', type=int, default=45991)
    args = parser.parse_args()
    serve(json.loads(Path(args.config).read_text()), args.display, args.port)
