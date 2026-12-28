# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bc2_frostbite_importer.core import cache
from bc2_frostbite_importer.core.io import cache_output, safe_cache_name
from bc2_frostbite_importer.core.repository import (
    AssetRepository,
    source_identity,
)


SOURCE = "0123456789abcdef0123"
OTHER_SOURCE = "fedcba9876543210fedc"


def make_file(path: Path, size: int = 1, *, age: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(size))
    if age:
        moment = time.time() - age
        os.utime(path, (moment, moment))
    return path


def make_link(link: Path, target: Path):
    """Link a directory, without the rights Windows asks for a symlink."""
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


class CacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "cache"
        self.files = {}
        for size, (kind, name) in enumerate(
            (
                (cache.TEMPORARY, "bc2-cab-abcd/part.fbrb"),
                (cache.TEMPORARY, "AUTORUN.DAT.partial"),
                (
                    cache.TEMPORARY,
                    "payloads/" + safe_cache_name("a", ".payload.12.partial"),
                ),
                (cache.TEMPORARY, "sources/bc2-zip-abcd.tmp"),
                (cache.PAYLOADS, "payloads/" + safe_cache_name("a", ".payload")),
                (cache.CABINETS, "cabinets/Data1.CAB"),
                (cache.CABINETS, "AUTORUN.DAT"),
                (cache.ARCHIVES, "archives/" + safe_cache_name("a", ".fbrb")),
                (cache.SOURCES, "sources/" + safe_cache_name("a", ".iso")),
                (cache.ASSETS, "textures/" + safe_cache_name("a", ".dds")),
                (cache.ASSETS, "assets/" + safe_cache_name("a", ".meshdata")),
                (cache.ASSETS, "assets/" + safe_cache_name("a")),
                (cache.CATALOGS, "catalog.sqlite3"),
            ),
            1,
        ):
            self.files[make_file(self.root / SOURCE / name, size)] = (kind, size)

    def _listed(self, **options):
        return {
            (
                item.path / "part.fbrb" if item.is_directory else item.path
            ): (item.kind, item.size)
            for item in cache.cache_items(self.root, **options)
        }

    def _remove(self, *kinds, **options):
        return cache.remove_cache_items(
            item
            for item in cache.cache_items(self.root, **options)
            if item.kind in kinds
        )

    def test_every_file_of_the_add_on_is_listed_with_its_size(self):
        self.assertEqual(self._listed(), self.files)

    def test_the_catalog_of_the_selected_source_is_not_listed(self):
        other = make_file(self.root / OTHER_SOURCE / "catalog.sqlite3")
        listed = self._listed(current=self.root / SOURCE)
        self.assertIn(other, listed)
        self.assertNotIn(self.root / SOURCE / "catalog.sqlite3", listed)
        self.assertEqual(len(listed), len(self.files))

    def test_files_of_the_user_are_never_listed(self):
        for name in (
            "holiday.payload",
            "payloads/a.payload",
            "Photos/catalog.sqlite3",
            f"{SOURCE}/notes.txt",
            f"{SOURCE}/textures/painted.dds",
            f"{SOURCE}/assets/readme.txt",
            f"{SOURCE}/archives/mine.fbrb",
            f"{SOURCE}/mine/a.payload",
            f"{SOURCE}/payloads/keep/a.payload",
            f"{SOURCE.upper()}0/payloads/a.payload",
        ):
            make_file(self.root / name)
        make_file(self.root.parent / "cache2" / SOURCE / "AUTORUN.DAT")
        self.assertEqual(self._listed(), self.files)

    def test_links_are_neither_followed_nor_removed(self):
        outside = self.base / "outside"
        kept = [
            make_file(outside / "payloads" / "a.payload"),
            make_file(outside / "movie.partial"),
        ]
        make_link(self.root / OTHER_SOURCE, outside)
        make_link(self.root / SOURCE / "bc2-cab-link", outside)
        make_link(
            self.root / SOURCE / "bc2-cab-abcd" / "link", outside / "payloads"
        )
        self.assertEqual(self._listed(), self.files)
        self.assertEqual(self._remove(cache.TEMPORARY).kept, ())
        self.assertFalse((self.root / SOURCE / "bc2-cab-abcd").exists())
        self.assertTrue(all(path.exists() for path in kept))

    def test_only_the_given_files_are_removed(self):
        result = self._remove(cache.TEMPORARY, cache.PAYLOADS)
        self.assertEqual(result, cache.CacheRemoval(1 + 2 + 3 + 4 + 5, ()))
        self.assertEqual(
            self._listed(),
            {
                path: (kind, size)
                for path, (kind, size) in self.files.items()
                if kind not in {cache.TEMPORARY, cache.PAYLOADS}
            },
        )

    def test_a_removed_catalog_takes_its_journal_along(self):
        catalog = self.root / SOURCE / "catalog.sqlite3"
        for suffix in ("-wal", "-shm"):
            make_file(catalog.with_name(catalog.name + suffix))
        self.assertEqual(self._remove(cache.CATALOGS).kept, ())
        self.assertEqual(list(catalog.parent.glob("catalog*")), [])

    def test_a_file_in_use_is_kept_and_reported(self):
        used = self.root / SOURCE / "cabinets" / "Data1.CAB"
        unlink = Path.unlink

        def unlink_unused(path, *args, **options):
            if path == used:
                raise PermissionError("in use")
            unlink(path, *args, **options)

        with mock.patch.object(Path, "unlink", unlink_unused):
            result = self._remove(cache.CABINETS)
        self.assertEqual(result, cache.CacheRemoval(7, (used,)))
        self.assertFalse((self.root / SOURCE / "AUTORUN.DAT").exists())

    def test_a_missing_cache_directory_is_empty(self):
        self.assertEqual(cache.cache_items(self.base / "missing"), ())

    def test_opening_a_source_removes_old_temporary_files_only(self):
        image = make_file(self.base / "game" / "Dist/win32/a.fbrb").parents[2]
        root, fingerprint = source_identity(image)
        self.assertEqual(root, str(image.resolve()))
        folder = cache.source_cache_directory(self.root, fingerprint)
        day = cache.LEFTOVER_AGE_SECONDS
        old = [
            make_file(folder / "payloads" / "a.payload.9.partial", age=2 * day),
            make_file(folder / "bc2-cab-old" / "a.fbrb"),
        ]
        moment = time.time() - 2 * day
        os.utime(folder / "bc2-cab-old", (moment, moment))
        recent = [
            make_file(folder / "payloads" / "b.payload.9.partial"),
            make_file(folder / "bc2-cab-new" / "a.fbrb", age=2 * day),
            make_file(
                folder / "payloads" / safe_cache_name("a", ".payload"),
                age=2 * day,
            ),
        ]
        AssetRepository(str(image), self.root).close()
        self.assertEqual([path for path in old if path.exists()], [])
        self.assertEqual([path for path in recent if not path.exists()], [])
        self.assertFalse((folder / "bc2-cab-old").exists())


class CacheOutputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "textures" / "a.dds"

    def _files(self):
        return {path.name: path.read_bytes() for path in self.path.parent.iterdir()}

    def test_two_writers_do_not_share_a_temporary_file(self):
        both_open = threading.Barrier(2)
        errors = []

        def write():
            try:
                with cache_output(self.path) as target:
                    both_open.wait(30)
                    target.write(b"texture")
            except BaseException as exc:
                errors.append(exc)

        writers = [threading.Thread(target=write) for _ in range(2)]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join()
        self.assertEqual(errors, [])
        self.assertEqual(self._files(), {"a.dds": b"texture"})

    def test_a_complete_file_is_never_touched_again(self):
        # Another Blender may open the file right after it appeared, so not
        # even a replace with the same content is allowed.
        path = make_file(self.path, 4)
        before = path.stat()
        with cache_output(path) as target:
            target.write(b"same")
        self.assertEqual(self._files(), {"a.dds": bytes(4)})
        self.assertEqual(
            (path.stat().st_ino, path.stat().st_mtime_ns),
            (before.st_ino, before.st_mtime_ns),
        )

    def test_a_file_that_appears_while_moving_is_kept(self):
        def rename(source, destination):
            make_file(Path(destination), 4)
            raise FileExistsError(destination)

        with (
            mock.patch(
                "bc2_frostbite_importer.core.io.os.rename", side_effect=rename
            ),
            mock.patch(
                "bc2_frostbite_importer.core.io.os.replace",
                side_effect=AssertionError("replaced"),
            ),
            cache_output(self.path) as target,
        ):
            target.write(b"same")
        self.assertEqual(self._files(), {"a.dds": bytes(4)})

    def test_a_damaged_file_is_replaced(self):
        make_file(self.path, 3)
        with cache_output(self.path) as target:
            target.write(b"good")
        self.assertEqual(self._files(), {"a.dds": b"good"})

    def test_a_file_that_another_blender_reads_is_kept(self):
        make_file(self.path, 4)
        refused = mock.patch.multiple(
            "bc2_frostbite_importer.core.io.os",
            rename=mock.Mock(side_effect=FileExistsError("exists")),
            replace=mock.Mock(side_effect=PermissionError("in use")),
        )
        with refused:
            with cache_output(self.path) as target:
                target.write(b"same")
            for data, options in (
                (b"other size", {}),
                (b"same", {"cached": False}),
            ):
                with (
                    self.subTest(data=data),
                    self.assertRaises(PermissionError),
                    cache_output(self.path, **options) as target,
                ):
                    target.write(data)
        self.assertEqual(self._files(), {"a.dds": bytes(4)})

    @unittest.skipUnless(os.name == "nt", "Windows locks files that are read")
    def test_windows_refuses_to_replace_an_open_file(self):
        make_file(self.path, 4)
        with open(self.path, "rb"), cache_output(self.path) as target:
            target.write(b"same")
        self.assertEqual(self._files(), {"a.dds": bytes(4)})

    def test_an_interrupted_write_leaves_nothing_behind(self):
        with (
            self.assertRaisesRegex(ValueError, "damaged"),
            cache_output(self.path) as target,
        ):
            target.write(b"half")
            raise ValueError("damaged")
        self.assertEqual(self._files(), {})


if __name__ == "__main__":
    unittest.main()
