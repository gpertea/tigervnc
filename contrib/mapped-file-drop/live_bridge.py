"""Stateful XDND sessions. All Xlib access runs on the HTTP server thread."""

import hmac
from collections import OrderedDict
import json
import select
import time
import os
from pathlib import Path
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

from Xlib import X, Xatom, display, error
from Xlib.protocol import event

from bridge import checked_files


class Drag:
    def __init__(self, paths, display_name):
        self.dpy = display.Display(display_name)
        self.root = self.dpy.screen().root
        self.target = self.recipient = self.source = None
        self.accepted = self.pending = self.dropped = self.supplied = False
        self.finished = None
        self.point = self.sent_point = None
        self.last_position = 0
        self.touched = time.monotonic()
        self.files = len(paths)
        self.payload = ('\r\n'.join(path.as_uri() for path in paths) + '\r\n').encode()
        self.atoms = {name: self.dpy.intern_atom(name) for name in (
            'XdndAware', 'XdndProxy', 'XdndSelection', 'XdndEnter',
            'XdndPosition', 'XdndStatus', 'XdndDrop', 'XdndFinished',
            'XdndLeave', 'XdndActionCopy', 'text/uri-list', 'TARGETS',
            '_VNC_DROP_TIME')}
        try:
            self.source = self.root.create_window(-10, -10, 1, 1, 0,
                X.CopyFromParent, X.InputOutput, X.CopyFromParent,
                event_mask=X.PropertyChangeMask)
            self.source.change_property(self.atoms['XdndAware'], Xatom.ATOM, 32, [5])
            self.source.change_property(self.atoms['_VNC_DROP_TIME'], Xatom.INTEGER, 8, b't')
            self.dpy.flush()
            deadline = time.monotonic() + 2
            self.timestamp = X.CurrentTime
            while time.monotonic() < deadline:
                if self.dpy.pending_events():
                    ev = self.dpy.next_event()
                    if ev.type == X.PropertyNotify:
                        self.timestamp = ev.time
                        break
                else:
                    select.select([self.dpy.fileno()], [], [], .02)
            if self.timestamp == X.CurrentTime:
                raise ValueError('Could not obtain X server timestamp')
            self.source.set_selection_owner(self.atoms['XdndSelection'], self.timestamp)
            self.dpy.sync()
            owner = self.dpy.get_selection_owner(self.atoms['XdndSelection'])
            if not owner or owner.id != self.source.id:
                raise ValueError('Could not acquire XDND selection')
        except Exception:
            self.close()
            raise

    def send(self, kind, values):
        self.recipient.send_event(event.ClientMessage(window=self.target,
            client_type=self.atoms[kind], data=(32, values)), event_mask=0)
        self.dpy.flush()

    def leave(self):
        if self.target is not None:
            self.send('XdndLeave', [self.source.id, 0, 0, 0, 0])
        self.target = self.recipient = None
        self.accepted = self.pending = False
        self.point = self.sent_point = None

    def motion(self, x, y):
        if self.dropped:
            raise ValueError('Drag was already dropped')
        geometry = self.root.get_geometry()
        if not (0 <= x < geometry.width and 0 <= y < geometry.height):
            self.leave()
            return False
        # Qt/file managers may consult QCursor::pos() when resolving a pane.
        # Align the real pointer without synthesizing a button or taking a grab.
        self.root.warp_pointer(x, y)
        self.dpy.flush()
        current = self.root
        target = None
        for _ in range(64):
            if current.id != self.root.id:
                prop = current.get_full_property(self.atoms['XdndAware'], Xatom.ATOM)
                if prop is not None and len(prop.value):
                    target = current
                    version = min(5, int(prop.value[0]))
            child = current.translate_coords(self.root, x, y).child
            if not child:
                break
            current = child
        if target is None or version < 3:
            self.leave()
            return False
        if self.target is None or target.id != self.target.id:
            self.leave()
            # A fresh source XID makes late Status/Finished messages from a
            # previous target unambiguously stale, even when returning to it.
            previous = self.source
            self.source = self.root.create_window(-10, -10, 1, 1, 0,
                X.CopyFromParent, X.InputOutput, X.CopyFromParent,
                event_mask=X.PropertyChangeMask)
            self.source.change_property(self.atoms['XdndAware'], Xatom.ATOM, 32, [5])
            self.source.set_selection_owner(self.atoms['XdndSelection'], self.timestamp)
            self.dpy.sync()
            previous.destroy()
            owner = self.dpy.get_selection_owner(self.atoms['XdndSelection'])
            if not owner or owner.id != self.source.id:
                raise ValueError('XDND selection was taken by another drag')
            self.target = self.recipient = target
            self.version = version
            proxy = target.get_full_property(self.atoms['XdndProxy'], Xatom.WINDOW)
            if proxy is not None and len(proxy.value):
                candidate = self.dpy.create_resource_object('window', int(proxy.value[0]))
                check = candidate.get_full_property(self.atoms['XdndProxy'], Xatom.WINDOW)
                if check is not None and len(check.value) and check.value[0] == candidate.id:
                    self.recipient = candidate
            self.send('XdndEnter', [self.source.id, version << 24,
                                   self.atoms['text/uri-list'], 0, 0])
        if self.point != (x, y):
            self.point = (x, y)
            self.accepted = False
        self.position()
        self.pump(.07)
        return self.accepted and not self.pending and self.point == self.sent_point

    def position(self):
        # A target sees at most one outstanding position; newer ones coalesce.
        if self.target is None or self.pending or self.dropped:
            return
        if self.point == self.sent_point and (self.accepted or
                time.monotonic() - self.last_position < .1):
            return
        x, y = self.point
        self.sent_point = self.point
        self.pending = True
        self.last_position = time.monotonic()
        self.send('XdndPosition', [self.source.id, 0, (x << 16) | y,
                                  self.timestamp, self.atoms['XdndActionCopy']])

    def pump(self, seconds=0):
        deadline = time.monotonic() + seconds
        while True:
            if not self.dpy.pending_events():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                select.select([self.dpy.fileno()], [], [], min(.02, remaining))
                continue
            ev = self.dpy.next_event()
            if ev.type == X.SelectionClear and ev.window.id == self.source.id:
                raise ValueError('XDND selection was taken by another drag')
            if ev.type == X.SelectionRequest:
                prop = ev.property or ev.target
                if ev.selection == self.atoms['XdndSelection'] and ev.target == self.atoms['TARGETS']:
                    ev.requestor.change_property(prop, Xatom.ATOM, 32,
                        [self.atoms['TARGETS'], self.atoms['text/uri-list']])
                elif ev.selection == self.atoms['XdndSelection'] and ev.target == self.atoms['text/uri-list']:
                    ev.requestor.change_property(prop, self.atoms['text/uri-list'], 8, self.payload)
                    self.supplied = True
                else:
                    prop = X.NONE
                ev.requestor.send_event(event.SelectionNotify(time=ev.time,
                    requestor=ev.requestor, selection=ev.selection,
                    target=ev.target, property=prop), event_mask=0)
                self.dpy.flush()
            elif ev.type == X.ClientMessage and self.target is not None:
                if ev.window.id != self.source.id:
                    continue
                values = ev.data[1]
                if values[0] != self.target.id:
                    continue
                if ev.client_type == self.atoms['XdndStatus'] and self.pending:
                    self.pending = False
                    self.accepted = bool(values[1] & 1 and
                        values[4] == self.atoms['XdndActionCopy'] and self.point == self.sent_point)
                elif ev.client_type == self.atoms['XdndFinished'] and self.dropped:
                    self.finished = bool(self.supplied and
                        (self.version < 5 or (values[1] & 1 and
                         values[2] == self.atoms['XdndActionCopy'])))
        self.position()

    def start_drop(self, x, y):
        self.motion(x, y)
        deadline = time.monotonic() + 2
        while not self.accepted or self.pending or self.sent_point != self.point:
            if self.target is None or time.monotonic() >= deadline:
                raise ValueError('Application rejected this file drop')
            self.pump(.03)
        self.dropped = True
        self.touched = time.monotonic()
        self.send('XdndDrop', [self.source.id, 0, self.timestamp, 0, 0])

    def result(self):
        if not self.finished:
            raise ValueError('Application did not finish the drop successfully')
        return {'target': hex(self.target.id), 'files': self.files,
                'selection_bytes': len(self.payload), 'complete': True}

    def drop(self, x, y):
        self.start_drop(x, y)
        deadline = time.monotonic() + 8
        while self.finished is None and time.monotonic() < deadline:
            self.pump(.03)
        return self.result()

    def close(self):
        try:
            if self.source:
                if self.finished is not True:
                    self.leave()
                self.source.destroy()
                self.dpy.flush()
        finally:
            self.dpy.close()


class BridgeServer(HTTPServer):
    def __init__(self, address, handler, display_name):
        super().__init__(address, handler)
        self.display_name = display_name
        self.drag = self.drag_id = None
        self.retired = OrderedDict()
        self.preparation = None
        self.prepare_error = None
        self.prepared_at = self.last_update = 0
        self.preparing_processes = []

    def begin(self, drag_id, paths, roots):
        self.preparing_processes = [p for p in self.preparing_processes if p.poll() is None]
        if len(self.preparing_processes) >= 2:
            raise ValueError('Mount preparation is busy; retry when the mount responds')
        process = subprocess.Popen([sys.executable, str(Path(__file__).with_name('prepare_files.py'))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        process.stdin.write((json.dumps({'paths': paths, 'roots': roots}) + '\n').encode())
        process.stdin.flush()
        os.set_blocking(process.stdout.fileno(), False)
        self.preparation = process
        self.preparing_processes.append(process)
        self.prepare_buffer = b''
        self.prepare_error = None
        self.drag_id = drag_id
        self.prepared_at = self.last_update = time.monotonic()

    def prepare(self):
        if not self.preparation or self.drag or self.prepare_error:
            return
        try:
            process = self.preparation
            chunk = os.read(process.stdout.fileno(), 65536)
            self.prepare_buffer += chunk
            if len(self.prepare_buffer) > 1048576:
                raise ValueError('Oversized mount preparation response')
            if b'\n' in self.prepare_buffer:
                value = json.loads(self.prepare_buffer.split(b'\n', 1)[0])
                if 'error' in value:
                    raise ValueError(value['error'])
                self.drag = Drag([Path(path) for path in value['paths']], self.display_name)
            elif process.poll() is not None:
                raise ValueError('Mount preparation exited without a result')
            elif time.monotonic() - self.prepared_at > 45:
                raise ValueError('Mount preparation timed out after 45 seconds')
        except BlockingIOError:
            if time.monotonic() - self.prepared_at > 45:
                self.prepare_error = 'Mount preparation timed out after 45 seconds'
        except (ValueError, OSError, error.XError) as exc:
            self.prepare_error = str(exc)

    def retire(self, drag_id):
        self.retired[drag_id] = None
        if len(self.retired) > 1024:
            self.retired.popitem(last=False)

    def cancel(self):
        drag, drag_id = self.drag, self.drag_id
        self.drag = self.drag_id = None
        if self.preparation:
            self.preparation.stdin.close()
            self.preparation.stdout.close()
            if self.preparation.poll() is None:
                self.preparation.terminate()
            self.preparation = None
        self.prepare_error = None
        if drag_id:
            self.retire(drag_id)
        if drag:
            drag.close()

    def service_actions(self):
        self.preparing_processes = [p for p in self.preparing_processes if p.poll() is None]
        self.prepare()
        if self.drag_id and self.drag is None and time.monotonic() - self.last_update > 5:
            self.cancel()
        if self.drag:
            try:
                self.drag.pump()
                if time.monotonic() - self.drag.touched > (300 if self.drag.dropped else 5):
                    self.cancel()
            except (ValueError, OSError, error.XError):
                self.cancel()


def serve(config, display_name, port):
    token = config['token']
    if len(token) < 32:
        raise ValueError('Use a random token of at least 32 characters')

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/health' or not hmac.compare_digest(
                    self.headers.get('X-VNC-Drop-Token', ''), token):
                self.send_error(403)
                return
            response = json.dumps({'display': display_name, 'port': self.server.server_port,
                                   'pid': os.getpid()}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get('X-VNC-Drop-Token', ''), token):
                self.send_error(403)
                return
            result = {}
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 65536:
                    raise ValueError('Invalid request length')
                self.connection.settimeout(2)
                lines = self.rfile.read(length).decode('utf-8').splitlines()
                if self.path == '/drop':
                    if self.server.drag_id:
                        raise ValueError('Another drag is active')
                    x, y = (int(v) for v in lines[0].split('\t'))
                    drag = Drag(checked_files(lines[1:], config['allowed_roots']), display_name)
                    try:
                        result = drag.drop(x, y)
                    finally:
                        drag.close()
                else:
                    drag_id = lines[0]
                    if not 16 <= len(drag_id) <= 80 or not all(c in '0123456789abcdef-' for c in drag_id):
                        raise ValueError('Invalid drag ID')
                    if self.path == '/begin':
                        if self.server.drag_id or drag_id in self.server.retired:
                            raise ValueError('Another drag is active or ID was retired')
                        if not lines[1:] or len(lines[1:]) > 128:
                            raise ValueError('Expected 1 to 128 files')
                        self.server.begin(drag_id, lines[1:], config['allowed_roots'])
                        result = {'accepted': False}
                    elif self.path == '/cancel':
                        if self.server.drag_id == drag_id:
                            self.server.cancel()
                        else:
                            self.server.retire(drag_id)
                        result = {'cancelled': True}
                    else:
                        if self.server.drag_id != drag_id:
                            raise ValueError('Unknown or expired drag')
                        self.server.last_update = time.monotonic()
                        self.server.prepare()
                        if self.server.prepare_error:
                            message = self.server.prepare_error
                            self.server.cancel()
                            raise ValueError(message)
                        if not self.server.drag:
                            if self.path != '/motion':
                                raise ValueError('Mount preparation is still pending')
                            self.reply({'accepted': False, 'target': None, 'preparing': True})
                            return
                        drag = self.server.drag
                        if not drag.dropped:
                            drag.touched = time.monotonic()
                        if self.path == '/leave':
                            drag.leave()
                            result = {'accepted': False}
                        elif self.path == '/status':
                            if not drag.dropped:
                                raise ValueError('Drag has not been dropped')
                            drag.pump()
                            if drag.finished is None:
                                result = {'complete': False}
                            else:
                                try:
                                    result = drag.result()
                                finally:
                                    self.server.cancel()
                        elif self.path in ('/motion', '/finish'):
                            x, y = (int(v) for v in lines[1].split('\t'))
                            if self.path == '/motion':
                                result = {'accepted': drag.motion(x, y),
                                          'target': hex(drag.target.id) if drag.target else None}
                            else:
                                try:
                                    drag.start_drop(x, y)
                                    result = {'complete': False}
                                except Exception:
                                    self.server.cancel()
                                    raise
                        else:
                            raise ValueError('Unknown drag operation')
                self.reply(result)
                if self.path in ('/drop', '/finish', '/cancel'):
                    print(json.dumps({'event': self.path[1:], **result}), flush=True)
                return
            except (ValueError, IndexError, UnicodeError, OSError, error.XError) as exc:
                response = str(exc).encode()
                self.send_response(400)
                print(json.dumps({'event': 'error', 'error': str(exc)}), flush=True)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            if self.path == '/motion' and 'accepted' in result:
                self.send_header('X-VNC-Drop-Accepted', '1' if result['accepted'] else '0')
            if 'complete' in result:
                self.send_header('X-VNC-Drop-Complete', '1' if result['complete'] else '0')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            try:
                self.wfile.write(response)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def reply(self, result):
            response = json.dumps(result).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            if 'accepted' in result:
                self.send_header('X-VNC-Drop-Accepted', '1' if result['accepted'] else '0')
            if 'complete' in result:
                self.send_header('X-VNC-Drop-Complete', '1' if result['complete'] else '0')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            try:
                self.wfile.write(response)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, fmt, *args):
            if self.path != '/motion':
                super().log_message(fmt, *args)

    server = BridgeServer(('127.0.0.1', port), Handler, display_name)
    print(json.dumps({'event': 'ready', 'display': display_name,
                      'port': server.server_port}), flush=True)
    if config.get('state_file'):
        state = Path(config['state_file'])
        state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = state.with_suffix('.tmp')
        temporary.write_text(json.dumps({'port': server.server_port, 'pid': os.getpid(),
                                         'display': display_name}))
        temporary.chmod(0o600)
        temporary.replace(state)
    server.serve_forever(poll_interval=.02)
