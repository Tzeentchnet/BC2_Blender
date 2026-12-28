# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import hashlib
import io
import os
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from .errors import CorruptDataError


_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_LOCK_TIMEOUT = 5.0


def read_exact(stream: BinaryIO, size: int, label: str = "data") -> bytes:
    if size < 0:
        raise CorruptDataError(f"Negative {label} size: {size}")
    data = stream.read(size)
    if len(data) != size:
        raise CorruptDataError(
            f"Truncated {label}: expected {size:,} bytes, received {len(data):,}"
        )
    return data


def copy_exact(source: BinaryIO, target: BinaryIO, size: int, chunk_size: int = 4 << 20):
    remaining = size
    while remaining:
        chunk = source.read(min(chunk_size, remaining))
        if not chunk:
            raise CorruptDataError(
                f"Truncated source while copying {size:,} bytes ({remaining:,} missing)"
            )
        target.write(chunk)
        remaining -= len(chunk)


def safe_cache_name(value: str, suffix: str = "") -> str:
    stem = _UNSAFE_NAME.sub("_", value).strip("._")[:96] or "asset"
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:12]
    return f"{stem}-{digest}{suffix}"


def is_cached(path: Path, size: int) -> bool:
    """Whether the cache holds this file completely and it can be opened.

    Windows shows a file that another Blender is moving into place shortly
    before that file can be opened, so wait for it.
    """
    deadline = time.monotonic() + _LOCK_TIMEOUT
    while True:
        try:
            with open(path, "rb") as stream:
                return os.fstat(stream.fileno()).st_size == size
        except FileNotFoundError:
            return False
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.005)


def move_into_cache(temporary: Path, destination: Path):
    """Give a finished file its place in the cache.

    A cache name stands for one content, so a complete file that another
    Blender put there first stays untouched. On Windows, replacing it would
    keep that Blender from opening it for a moment.
    """
    size = temporary.stat().st_size
    if not is_cached(destination, size):
        try:
            # Unlike a replace, this fails on Windows if the file appeared
            # just now.
            os.rename(temporary, destination)
            return
        except (FileExistsError, PermissionError):
            if not is_cached(destination, size):
                os.replace(temporary, destination)
                return
    temporary.unlink()


@contextmanager
def cache_output(
    destination: str | os.PathLike[str], *, cached: bool = True
) -> Iterator[BinaryIO]:
    """Write a file that only appears once it is complete.

    Several Blender windows can write the same cache file at once, so each
    writes to a temporary file of its own. A file outside the cache, whose name
    says nothing about its content, is always replaced or an error is raised.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(
        f"{destination.name}.{os.getpid()}-{threading.get_ident()}.partial"
    )
    try:
        with open(temporary, "wb") as target:
            yield target
        if cached:
            move_into_cache(temporary, destination)
        else:
            os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def source_fingerprint(path: str | os.PathLike[str]) -> str:
    resolved = Path(path).resolve()
    stat = resolved.stat()
    raw = f"{resolved}|{stat.st_size}|{stat.st_mtime_ns}".encode(
        "utf-8", "surrogatepass"
    )
    return hashlib.sha256(raw).hexdigest()


class RangeReader(io.RawIOBase):
    """Seekable, bounded view over a byte range in a file."""

    def __init__(self, path: str | os.PathLike[str], start: int, length: int):
        super().__init__()
        if start < 0 or length < 0:
            raise ValueError("Range start and length must be non-negative")
        self._file = open(path, "rb")
        self._start = start
        self._length = length
        self._position = 0

    @property
    def length(self) -> int:
        return self._length

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        self._checkClosed()
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self._checkClosed()
        if whence == io.SEEK_SET:
            position = offset
        elif whence == io.SEEK_CUR:
            position = self._position + offset
        elif whence == io.SEEK_END:
            position = self._length + offset
        else:
            raise ValueError(f"Unsupported seek mode: {whence}")
        if position < 0:
            raise ValueError("Cannot seek before the bounded range")
        self._position = min(position, self._length)
        return self._position

    def read(self, size: int = -1) -> bytes:
        self._checkClosed()
        remaining = self._length - self._position
        if size is None or size < 0:
            size = remaining
        else:
            size = min(size, remaining)
        if size <= 0:
            return b""
        self._file.seek(self._start + self._position)
        data = self._file.read(size)
        self._position += len(data)
        return data

    def readinto(self, buffer) -> int:
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)

    def close(self):
        if not self.closed:
            self._file.close()
        super().close()
