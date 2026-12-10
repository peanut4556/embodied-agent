"""Bounded reads of regular CI artifacts; no special-file or symlink following."""

import os
import stat
from pathlib import Path


def read_artifact(path, *, limit=4 * 1024 * 1024):
    if type(limit) is not int or limit < 0:
        raise ValueError("artifact limit must be a nonnegative integer")
    path = Path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("regular artifact file required")
    if before.st_size > limit:
        raise ValueError("artifact too large")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("opened artifact is not a regular file")
        if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError("artifact replaced while opening")
        if opened.st_size > limit:
            raise ValueError("artifact too large")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("artifact too large")
        return raw
    finally:
        os.close(fd)
