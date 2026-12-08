#!/opt/homebrew/bin/python3.12

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from snapshot_integrity import (
    downgrade_unclear_verified_resources,
    snapshot_age_seconds,
    snapshot_is_fresh,
    validate_snapshot_pair,
)


def pair():
    stats = {
        "resources": 1,
        "hrActiveTitles": 1,
        "hrMatchedQbTasks": 1,
        "hrMissingQbTasks": 0,
        "metadataUnverifiedResources": 0,
    }
    public = {
        "schemaVersion": 2,
        "snapshotId": "snap_" + "a" * 24,
        "generatedAt": "2026-07-29T00:00:00+08:00",
        "stats": stats,
        "resources": [
            {
                "id": "res_a",
                "title": "示例",
                "englishTitle": "Example",
                "metadataVerified": True,
                "protected": False,
                "seedTasks": [],
            }
        ],
    }
    private = {
        "schemaVersion": 2,
        "snapshotId": public["snapshotId"],
        "generatedAt": public["generatedAt"],
        "stats": deepcopy(stats),
        "resources": {
            "res_a": {
                "id": "res_a",
                "metadataVerified": True,
            }
        },
    }
    return public, private


class SnapshotIntegrityTests(unittest.TestCase):
    def test_snapshot_age_and_freshness_fail_closed(self):
        now = datetime(2026, 8, 30, 12, 0, tzinfo=timezone.utc)
        snapshot = {"generatedAt": "2026-08-30T11:30:00+00:00"}
        self.assertEqual(snapshot_age_seconds(snapshot, now=now), 1800)
        self.assertTrue(snapshot_is_fresh(snapshot, 1800, now=now))
        self.assertFalse(snapshot_is_fresh(snapshot, 1799, now=now))
        self.assertIsNone(
            snapshot_age_seconds(
                {"generatedAt": "2026-08-30T12:01:00+00:00"},
                now=now,
            )
        )
        self.assertFalse(
            snapshot_is_fresh(
                {"generatedAt": "not-a-timestamp"},
                3600,
                now=now,
            )
        )

    def test_valid_pair_passes(self):
        validate_snapshot_pair(*pair())

    def test_empty_but_well_formed_inventory_passes(self):
        public, private = pair()
        public["resources"] = []
        private["resources"] = {}
        for stats in (public["stats"], private["stats"]):
            stats["resources"] = 0
            stats["hrActiveTitles"] = 0
            stats["hrMatchedQbTasks"] = 0

        validate_snapshot_pair(public, private)

    def test_public_private_ids_and_statistics_must_match(self):
        public, private = pair()
        private["resources"]["res_other"] = {
            "id": "res_other",
            "metadataVerified": True,
        }
        with self.assertRaises(ValueError):
            validate_snapshot_pair(public, private)

        public, private = pair()
        public["stats"]["resources"] = 2
        private["stats"]["resources"] = 2
        with self.assertRaises(ValueError):
            validate_snapshot_pair(public, private)

    def test_unverified_name_needs_review_flag_but_not_a_hard_lock(self):
        public, private = pair()
        public["resources"][0]["metadataVerified"] = False
        public["resources"][0]["metadataReviewRequired"] = True
        public["resources"][0]["protected"] = False
        private["resources"]["res_a"]["metadataVerified"] = False
        public["stats"]["metadataUnverifiedResources"] = 1
        private["stats"]["metadataUnverifiedResources"] = 1

        validate_snapshot_pair(public, private)

        public, private = pair()
        public["resources"][0]["metadataVerified"] = False
        public["resources"][0]["protected"] = False
        private["resources"]["res_a"]["metadataVerified"] = False
        public["stats"]["metadataUnverifiedResources"] = 1
        private["stats"]["metadataUnverifiedResources"] = 1
        with self.assertRaises(ValueError):
            validate_snapshot_pair(public, private)

    def test_unclear_verified_row_is_downgraded_instead_of_blocking_refresh(self):
        public, private = pair()
        item = public["resources"][0]
        item.update(
            {
                "title": "麻豆传媒 MD 至 MD",
                "englishTitle": "麻豆传媒 MD 至 MD",
                "library": False,
                "impactTitle": "同时影响 1 个 qB / PT 任务",
            }
        )
        item["_private"] = {"metadataVerified": True}

        changed = downgrade_unclear_verified_resources(public["resources"])

        self.assertEqual(changed, 1)
        self.assertFalse(item["metadataVerified"])
        self.assertTrue(item["metadataReviewRequired"])
        self.assertFalse(item["protected"])
        self.assertEqual(item["impactTitle"], "名称待核，可清理")
        self.assertFalse(item["_private"]["metadataVerified"])
        self.assertTrue(item["_private"]["metadataReviewRequired"])
        item.pop("_private")
        private["resources"]["res_a"]["metadataVerified"] = False
        public["stats"]["metadataUnverifiedResources"] = 1
        private["stats"]["metadataUnverifiedResources"] = 1
        validate_snapshot_pair(public, private)

    def test_library_chinese_name_without_duplicate_english_name_is_valid(self):
        public, private = pair()
        public["resources"][0].update(
            {
                "title": "X战警：逆转未来",
                "englishTitle": "X战警：逆转未来",
                "library": True,
            }
        )
        validate_snapshot_pair(public, private)

        public, private = pair()
        public["resources"][0].update(
            {
                "title": "中文片名 1080p",
                "englishTitle": "中文片名 1080p",
                "library": False,
            }
        )
        with self.assertRaises(ValueError):
            validate_snapshot_pair(public, private)

    def test_provider_verified_english_only_name_is_valid(self):
        public, private = pair()
        public["resources"][0].update(
            {
                "title": "The Moon",
                "englishTitle": "The Moon",
                "library": True,
                "metadataProviderVerified": True,
            }
        )
        private["resources"]["res_a"]["metadataProviderVerified"] = True

        validate_snapshot_pair(public, private)

    def test_public_snapshot_rejects_paths_hashes_and_private_keys(self):
        for leak in (
            {"path": "/mnt/sdc/private.mkv"},
            {"hash": "a" * 40},
            {"_private": {"secret": True}},
        ):
            with self.subTest(leak=leak):
                public, private = pair()
                public["leak"] = leak
                with self.assertRaises(ValueError):
                    validate_snapshot_pair(public, private)

        public, private = pair()
        public["resources"][0]["mediaPath"] = ""
        with self.assertRaises(ValueError):
            validate_snapshot_pair(public, private)

    def test_hr_totals_must_close(self):
        public, private = pair()
        public["stats"]["hrMissingQbTasks"] = 1
        private["stats"]["hrMissingQbTasks"] = 1

        with self.assertRaises(ValueError):
            validate_snapshot_pair(public, private)


if __name__ == "__main__":
    unittest.main()
