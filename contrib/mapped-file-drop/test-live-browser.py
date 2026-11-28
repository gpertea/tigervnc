#!/usr/bin/env python3
"""Real XDND hover/leave/cancel/drop assertions against a Chromium page."""

import argparse
import hashlib
import json
from pathlib import Path
import time
import urllib.error
import urllib.request
import uuid
from Xlib import display
from playwright.sync_api import sync_playwright

parser = argparse.ArgumentParser()
parser.add_argument('--config', required=True)
parser.add_argument('files', nargs='+')
args = parser.parse_args()
token = json.loads(Path(args.config).read_text())['token']


def call(operation, text):
    request = urllib.request.Request('http://127.0.0.1:45991/' + operation,
        data=text.encode(), headers={'X-VNC-Drop-Token': token})
    return json.loads(urllib.request.urlopen(request, timeout=15).read())


with sync_playwright() as pw:
    browser = pw.chromium.connect_over_cdp('http://127.0.0.1:45993')
    page = next(page for c in browser.contexts for page in c.pages
                if page.url.endswith('/drop-test.html'))
    page.bring_to_front()
    page.locator('#drop').scroll_into_view_if_needed()
    point = page.locator('#drop').evaluate('''el => {
        const r = el.getBoundingClientRect();
        return [Math.round(screenX+(outerWidth-innerWidth)/2+r.x+r.width/2),
                Math.round(screenY+outerHeight-innerHeight+r.y+r.height/2)];
    }''')
    outside = page.locator('h1').evaluate('''el => {
        const r = el.getBoundingClientRect();
        return [Math.round(screenX+(outerWidth-innerWidth)/2+r.x+10),
                Math.round(screenY+outerHeight-innerHeight+r.y+5)];
    }''')
    print(json.dumps({'drop_point': point}))

    def motion(drag_id, coordinates, accepted):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            result = call('motion', drag_id + '\n' + '\t'.join(map(str, coordinates)))
            if accepted is None or result['accepted'] == accepted:
                return
            time.sleep(.08)
        raise AssertionError(f'Expected accepted={accepted}, got {result}')

    for filename in args.files:
        page.evaluate('window.dropResults=[];window.dragEvents=[]')
        drag_id = uuid.uuid4().hex
        call('begin', drag_id + '\n' + filename)
        motion(drag_id, point, True)
        page.wait_for_function('document.querySelector("#drop").classList.contains("over")')
        assert page.evaluate('window.dropResults.length') == 0
        page.screenshot(path=str(Path(__file__).with_name('live-hover.png')))
        # Chromium may accept a file as a navigation drop outside the page's
        # upload zone. The zone must still receive dragleave and clear itself.
        motion(drag_id, outside, None)
        page.wait_for_function('!document.querySelector("#drop").classList.contains("over")')
        assert page.evaluate('window.dropResults.length') == 0
        motion(drag_id, point, True)
        page.wait_for_function('document.querySelector("#drop").classList.contains("over")')
        call('leave', drag_id)
        page.wait_for_function('!document.querySelector("#drop").classList.contains("over")')
        motion(drag_id, point, True)
        call('cancel', drag_id)
        page.wait_for_function('!document.querySelector("#drop").classList.contains("over")')
        assert page.evaluate('window.dropResults.length') == 0
        dpy = display.Display(':1')
        try:
            assert not dpy.get_selection_owner(dpy.intern_atom('XdndSelection'))
        finally:
            dpy.close()
        for operation, body in [('motion', drag_id+'\n'+ '\t'.join(map(str, point))),
                                ('begin', drag_id+'\n'+filename)]:
            try:
                call(operation, body)
                raise AssertionError('Retired session was accepted')
            except urllib.error.HTTPError as exc:
                assert exc.code == 400
        drag_id = uuid.uuid4().hex
        call('begin', drag_id + '\n' + filename)
        motion(drag_id, point, True)
        result = call('finish', drag_id + '\n' + '\t'.join(map(str, point)))
        deadline = time.monotonic() + 5
        while not result['complete'] and time.monotonic() < deadline:
            time.sleep(.05)
            result = call('status', drag_id)
        assert result['complete']
        page.wait_for_function('window.dropResults.length == 1')
        actual = page.evaluate('window.dropResults[0]')
        assert actual['name'] == Path(filename).name
        assert actual['size'] == Path(filename).stat().st_size
        assert actual['sha256'] == hashlib.sha256(Path(filename).read_bytes()).hexdigest()
        print(json.dumps({'result': 'PASS hover, leave, cancel, retired ID, drop', **actual}))

    drag_id = uuid.uuid4().hex
    call('begin', drag_id + '\n' + args.files[0])
    motion(drag_id, point, True)
    page.wait_for_function('document.querySelector("#drop").classList.contains("over")')
    page.wait_for_function('!document.querySelector("#drop").classList.contains("over")', timeout=7000)
    try:
        call('motion', drag_id + '\n' + '\t'.join(map(str, point)))
        raise AssertionError('Expired session was accepted')
    except urllib.error.HTTPError as exc:
        assert exc.code == 400
    print('PASS disconnected-client expiry clears hover and rejects stale motion')
