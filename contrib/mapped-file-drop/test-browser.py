#!/usr/bin/env python3
"""Exercise the real X11 drop path against the local Chromium test page."""

import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

from playwright.sync_api import sync_playwright


parser = argparse.ArgumentParser()
parser.add_argument('--config', required=True)
parser.add_argument('--port', type=int, default=45991)
parser.add_argument('--cdp', default='http://127.0.0.1:45993')
parser.add_argument('--external', action='store_true',
                    help='Inspect results of a Windows drop instead of sending one')
parser.add_argument('files', nargs='+')
args = parser.parse_args()
config = json.loads(Path(args.config).read_text())
expected = [{'name': Path(file).name, 'size': Path(file).stat().st_size,
             'sha256': hashlib.sha256(Path(file).read_bytes()).hexdigest()}
            for file in args.files]
with sync_playwright() as pw:
    browser = pw.chromium.connect_over_cdp(args.cdp)
    page = next(page for context in browser.contexts for page in context.pages
                if page.url.endswith('/drop-test.html'))
    if not args.external:
        page.bring_to_front()
        page.locator('#drop').scroll_into_view_if_needed()
        page.evaluate('window.dropResults = []; window.dragEvents = []')
        point = page.locator('#drop').evaluate('''el => {
          const r = el.getBoundingClientRect();
          return {x: Math.round(screenX + (outerWidth-innerWidth)/2 + r.x + r.width/2),
                  y: Math.round(screenY + outerHeight-innerHeight + r.y + r.height/2)};
        }''')
        print(json.dumps({'drop_point': point}))
        payload = (f"{point['x']}\t{point['y']}\n" + '\n'.join(args.files) + '\n').encode()
        request = urllib.request.Request(f'http://127.0.0.1:{args.port}/drop',
            data=payload, headers={'X-VNC-Drop-Token': config['token']})
        try:
            print(urllib.request.urlopen(request, timeout=15).read().decode())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(exc.read().decode()) from exc
    page.wait_for_function('(n) => window.dropResults.length >= n', arg=len(expected))
    actual = page.evaluate('window.dropResults')
    events = page.evaluate('window.dragEvents')
    assert len(actual) == len(expected), actual
    for wanted, received in zip(expected, actual):
        assert all(received[key] == value for key, value in wanted.items()), received
    assert 'drop' in events, events
    print(json.dumps({'result': 'PASS', 'files': actual, 'events': events}, indent=2))
    page.screenshot(path=str(Path(__file__).with_name('drop-test-result.png')))
