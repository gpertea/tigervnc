#!/usr/bin/env python3
"""Validation and HTTP boundary checks; no desktop input is synthesized."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

spec = importlib.util.spec_from_file_location('bridge', Path(__file__).with_name('bridge.py'))
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class Boundaries(unittest.TestCase):
    def test_path_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'allowed'
            root.mkdir()
            good = root / 'space # percent% unicode-\u00e9.jpg'
            good.write_bytes(b'test')
            outside = Path(temporary) / 'outside.jpg'
            outside.write_bytes(b'outside')
            link = root / 'escape.jpg'
            link.symlink_to(outside)
            self.assertEqual(bridge.checked_files([str(good)], [root]), [good])
            self.assertIn('%23', good.as_uri())
            self.assertIn('%C3%A9', good.as_uri())
            for files in ([], [outside], [link], [root], [good] * 129):
                with self.assertRaises(ValueError):
                    bridge.checked_files(files, [root])
            with self.assertRaises(FileNotFoundError):
                bridge.checked_files([root / 'missing'], [root])

    def test_http_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / 'config.json'
            config.write_text(json.dumps({'token': 't' * 40, 'allowed_roots': [temporary]}))
            proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name('bridge.py')),
                '--config', str(config), '--port', '0'], stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True)
            try:
                ready = json.loads(proc.stdout.readline())
                base = f"http://127.0.0.1:{ready['port']}"
                for token, data, status in [('wrong', b'1\t2\n/etc/passwd\n', 403),
                        ('t' * 40, b'invalid', 400), ('t' * 40, b'\xff', 400),
                        ('t' * 40, b'1\t2\n/etc/passwd\n', 400)]:
                    request = urllib.request.Request(base + '/drop', data=data,
                        headers={'X-VNC-Drop-Token': token})
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(request, timeout=3)
                    self.assertEqual(caught.exception.code, status)
                drag_id = 'deadbeef' * 4
                request = urllib.request.Request(base + '/cancel', data=drag_id.encode(),
                    headers={'X-VNC-Drop-Token': 't' * 40})
                self.assertTrue(json.loads(urllib.request.urlopen(request).read())['cancelled'])
                request = urllib.request.Request(base + '/begin',
                    data=(drag_id + '\n' + temporary).encode(),
                    headers={'X-VNC-Drop-Token': 't' * 40})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request)
                self.assertEqual(caught.exception.code, 400)
            finally:
                proc.terminate()
                proc.wait(timeout=3)
                proc.stdout.close()


if __name__ == '__main__':
    unittest.main()
