"""Publish an entire JSON checkpoint or leave the previous generation intact."""
import json
import os
from pathlib import Path
import tempfile


def save(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w') as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream, indent=1)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
