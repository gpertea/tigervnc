#!/usr/bin/env python3
"""Entry point and path validation for the mapped-file drag bridge."""

import argparse
import json
import os
from pathlib import Path
import stat


def checked_files(paths, roots):
    if not paths or len(paths) > 128:
        raise ValueError('Expected 1 to 128 files')
    # Select lexically before resolving: unrelated roots may be cold automounts.
    allowed = [Path(os.path.abspath(root)) for root in roots]
    files = []
    for path in paths:
        lexical = Path(os.path.abspath(path))
        candidates = [root for root in allowed if lexical.is_relative_to(root)]
        if not candidates:
            raise ValueError('File is outside allowed roots')
        root = max(candidates, key=lambda value: len(value.parts)).resolve(strict=True)
        item = lexical.resolve(strict=True)
        if not item.is_relative_to(root):
            raise ValueError('File is outside allowed roots')
        if not stat.S_ISREG(item.stat().st_mode) or not os.access(item, os.R_OK):
            raise ValueError('File is not a readable regular file')
        files.append(item)
    return files


if __name__ == '__main__':
    from live_bridge import serve
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--display', default=os.environ.get('DISPLAY', ':1'))
    parser.add_argument('--port', type=int, default=45991)
    parser.add_argument('--state-file')
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    config['state_file'] = args.state_file
    serve(config, args.display, args.port)
