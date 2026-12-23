"""Windows long paths for Python build I/O, ordinary paths for the Docker CLI."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


def build_path(path):
    path = Path(path)
    if os.name != "nt":
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith(("\\\\?\\", "\\\\.\\")):
        return Path(absolute)
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


@contextmanager
def build_directory(prefix):
    parent = Path(tempfile.gettempdir()).resolve()
    # TemporaryDirectory also needs the prefix when removing deep file trees.
    with tempfile.TemporaryDirectory(prefix=prefix, dir=build_path(parent)) as temp:
        yield parent / Path(temp).name
