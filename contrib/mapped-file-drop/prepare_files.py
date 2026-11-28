"""Prepare the requested mounts and hold directory FDs until EOF."""
import json
import os
import sys
from bridge import checked_files

if __name__ == '__main__':
    descriptors = []
    try:
        request = json.loads(sys.stdin.readline())
        paths = checked_files(request['paths'], request['roots'])
        for parent in {path.parent for path in paths}:
            descriptors.append(os.open(parent, os.O_PATH | os.O_DIRECTORY))
        print(json.dumps({'paths': [str(path) for path in paths]}), flush=True)
        sys.stdin.read()
    except (ValueError, OSError) as exc:
        print(json.dumps({'error': str(exc)}), flush=True)
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
