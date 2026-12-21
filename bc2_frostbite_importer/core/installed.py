# SPDX-License-Identifier: GPL-3.0-or-later

"""Read-only access to the archives of an installed PC copy."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .errors import UnsupportedSourceError


# An installed game keeps its base archives below Dist/win32 and patch
# archives below Package. The Package layout follows bc2-exporter.
BASE_PREFIX = "Dist/win32/"
PACKAGE_PREFIX = "Package/"
MANIFEST_PATH = "Dist/win32/package.mft"
_MANIFEST_LINE = re.compile(
    r"^(BundleSource|BundleTarget)[ \t]+(game|package):(\S+)[ \t]*\r?$",
    re.MULTILINE,
)
_MANIFEST_PREFIXES = {"game": BASE_PREFIX, "package": PACKAGE_PREFIX}


@dataclass(frozen=True)
class InstalledFile:
    virtual_path: str
    path: Path
    size: int
    mtime_ns: int


def _child_directory(directory: Path, name: str) -> Path | None:
    """Find a child directory by name on case-sensitive file systems too."""
    try:
        with os.scandir(directory) as entries:
            matches = [
                Path(entry.path)
                for entry in entries
                if entry.name.casefold() == name.casefold() and entry.is_dir()
            ]
    except OSError:
        return None
    if len(matches) > 1:
        raise UnsupportedSourceError(
            f"The game folder has several folders named {name!r}: {directory}"
        )
    return matches[0] if matches else None


def _base_directory(root: Path) -> Path | None:
    dist = _child_directory(root, "Dist")
    return _child_directory(dist, "win32") if dist is not None else None


def find_installed_root(path: str | os.PathLike[str]) -> Path:
    """Return the game folder for it, its Dist folder, or Dist/win32."""
    selected = Path(path).resolve()
    candidates = [selected]
    names = [part.casefold() for part in selected.parts]
    if names[-1:] == ["dist"]:
        candidates.append(selected.parent)
    elif names[-2:] == ["dist", "win32"]:
        candidates.append(selected.parent.parent)
    for candidate in candidates:
        if _base_directory(candidate) is not None:
            return candidate
    raise UnsupportedSourceError(
        "The selected folder is not an installed Bad Company 2 PC game: "
        f"Dist/win32 was not found in {selected}"
    )


def installed_files(root: Path) -> tuple[InstalledFile, ...]:
    """List the archives and bundle manifest of an installed game."""
    found: dict[str, InstalledFile] = {}
    for prefix, directory in (
        (BASE_PREFIX, _base_directory(root)),
        (PACKAGE_PREFIX, _child_directory(root, "Package")),
    ):
        if directory is None:
            continue

        def fail(error: OSError):
            raise error

        for current, _, names in os.walk(directory, onerror=fail):
            for name in names:
                path = Path(current) / name
                virtual = prefix + path.relative_to(directory).as_posix()
                key = virtual.casefold()
                if not (
                    key.endswith(".fbrb") or key == MANIFEST_PATH.casefold()
                ):
                    continue
                if key in found:
                    raise UnsupportedSourceError(
                        "The game folder has two files that differ only in "
                        f"letter case: {found[key].path} and {path}"
                    )
                stat = path.stat()
                found[key] = InstalledFile(
                    virtual, path, stat.st_size, stat.st_mtime_ns
                )
    return tuple(found[key] for key in sorted(found))


def folder_fingerprint(path: str | os.PathLike[str]) -> str:
    """Identify an installed game by the name, size, and time of its files."""
    root = find_installed_root(path)
    digest = hashlib.sha256(str(root).encode("utf-8", "surrogatepass"))
    for item in installed_files(root):
        digest.update(
            f"\n{item.virtual_path}|{item.size}|{item.mtime_ns}".encode(
                "utf-8", "surrogatepass"
            )
        )
    return digest.hexdigest()


def parse_bundle_manifest(text: str) -> dict[str, tuple[str, ...]]:
    """Map each game bundle to its archives in the manifest's load order."""
    bundles: dict[str, list[str]] = {}
    targets: list[str] | None = None
    for keyword, namespace, name in _MANIFEST_LINE.findall(text):
        if keyword == "BundleSource":
            targets = (
                bundles.setdefault(name.casefold(), [])
                if namespace == "game"
                else None
            )
        elif targets is not None:
            targets.append(_MANIFEST_PREFIXES[namespace] + name)
    return {name: tuple(paths) for name, paths in bundles.items()}
