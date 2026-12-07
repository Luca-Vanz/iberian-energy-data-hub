import tempfile
import unittest
from pathlib import Path

from src.collectors.esios_balancing_prices import (
    archive_superseded_partial_files,
)


class EsiosPartialSnapshotTests(unittest.TestCase):

    def test_archives_only_older_overlapping_snapshots(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            older = root / "682_20261201_20261205.json"
            current = root / "682_20261201_20261207.json"
            other_month = root / "682_20261101_20261130.json"
            newer = root / "682_20261201_20261208.json"

            for path in (older, current, other_month, newer):
                path.write_text("{}", encoding="utf-8")

            moved = archive_superseded_partial_files(
                output_dir=root,
                indicator_id=682,
                start_compact="20261201",
                end_compact="20261207",
                keep_path=current,
            )

            self.assertEqual(len(moved), 1)
            self.assertFalse(older.exists())
            self.assertEqual(moved[0].read_text(encoding="utf-8"), "{}")
            self.assertTrue(current.exists())
            self.assertTrue(other_month.exists())
            self.assertTrue(newer.exists())

    def test_preserves_an_existing_archived_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            older = root / "682_20261201_20261205.json"
            current = root / "682_20261201_20261207.json"
            archive = root / "superseded_partial"
            archive.mkdir()
            existing = archive / older.name

            older.write_text("new older snapshot", encoding="utf-8")
            current.write_text("current", encoding="utf-8")
            existing.write_text("first older snapshot", encoding="utf-8")

            moved = archive_superseded_partial_files(
                output_dir=root,
                indicator_id=682,
                start_compact="20261201",
                end_compact="20261207",
                keep_path=current,
            )

            self.assertEqual(moved[0].name, "682_20261201_20261205.1.json")
            self.assertEqual(
                existing.read_text(encoding="utf-8"),
                "first older snapshot",
            )
            self.assertEqual(
                moved[0].read_text(encoding="utf-8"),
                "new older snapshot",
            )


if __name__ == "__main__":
    unittest.main()
