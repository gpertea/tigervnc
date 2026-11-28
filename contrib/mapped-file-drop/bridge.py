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


if __name__ == '__main__':
    from live_bridge import serve
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--display', default=os.environ.get('DISPLAY', ':1'))
    parser.add_argument('--port', type=int, default=45991)
    args = parser.parse_args()
    serve(json.loads(Path(args.config).read_text()), args.display, args.port)
