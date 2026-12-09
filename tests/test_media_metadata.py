#!/opt/homebrew/bin/python3.12

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts.media_metadata import (
    _metadata_resolution_query,
    _parse_release_label,
    _metadata_query,
    _resolved_alias_entry,
    _task_display_status,
    _validated_result,
    apply_metadata_overrides,
    annotate_hr_missing_resources,
    bilingual_name_verified,
    enrich_and_merge_resources,
    make_hr_metadata_resources,
    metadata_cache_key,
    prune_metadata_cache,
    resolve_media_names,
    sanitize_metadata_cache,
    validate_metadata_overrides,
)


def private_record(
    *,
    identity: str,
    task_hash: str,
    path: str,
    inode: int,
    site: str = "学校站",
    scope: str = "S01",
    moviepilot_indexes: list[dict] | None = None,
    moviepilot_index_source_available: bool = True,
) -> dict:
    file_record = {
        "path": path,
        "dev": 2,
        "inode": inode,
        "size": 1024**3,
        "nlink": 1,
        "allowed": True,
    }
    cleanup_record = {
        **file_record,
        "source": "qb",
        "exists": True,
        "regular": True,
        "relativeSafe": True,
        "required": True,
        "qbExpectedSize": 1024**3,
        "qbProgress": 1.0,
    }
    return {
        "identity": identity,
        "allLinksKnown": True,
        "files": [file_record],
        "cleanupFiles": [cleanup_record],
        "cleanupLinksKnown": True,
        "libraryScanVerified": True,
        "qbFileListsVerified": True,
        "roots": [{"path": path.rsplit("/", 1)[0], "allowed": True}],
        "moviepilotIndexes": moviepilot_indexes or [],
        "moviepilotIndexSourceAvailable": moviepilot_index_source_available,
        "qbTasks": [
            {
                "hash": task_hash,
                "name": f"Fixture {scope}",
                "site": site,
                "scope": scope,
                "state": "forcedUP",
                "progress": 1.0,
                "private": True,
                "hr": False,
                "hrUnknown": False,
                "selfPublish": False,
                "contentPath": path,
                "savePath": path.rsplit("/", 1)[0],
                "category": "fixture",
                "tags": "",
                "fileListVerified": True,
                "exactFiles": [],
            }
        ],
    }


def raw_resource(
    *,
    resource_id: str,
    title: str,
    english: str,
    edition: str,
    media_type: str,
    private: dict,
    library: bool = False,
    year: str = "2005",
) -> dict:
    return {
        "id": resource_id,
        "title": title,
        "englishTitle": english,
        "edition": edition,
        "type": media_type,
        "year": year,
        "size": 1.0,
        "sizeLabel": "1.0 GB",
        "reclaimLabel": "完整删除可释放 1.0 GB",
        "library": library,
        "hr": False,
        "hrPending": False,
        "brush": False,
        "protected": False,
        "qbSummary": "1 个 qB 任务",
        "siteSummary": "学校站",
        "librarySummary": "已入库" if library else "未入库",
        "libraryDetail": "Jellyfin 可播放" if library else "仅在 qB / 下载区",
        "seedTasks": [],
        "impactTitle": "同时影响 1 个 qB / PT 任务",
        "impactDetail": "学校站 S01",
        "_private": private,
    }


class MediaMetadataTests(unittest.TestCase):
    def test_metadata_refresh_drains_candidates_in_bounded_batches(self):
        resources = []
        results = []
        for index in range(3):
            resource = raw_resource(
                resource_id=f"res_batch_{index}",
                title="中文名待识别",
                english=f"Batch Movie {index} 2026 1080p WEB-DL",
                edition="电影 · 未入库",
                media_type="电影",
                library=False,
                private=private_record(
                    identity=f"qb:batch-{index}",
                    task_hash=chr(97 + index) * 40,
                    path=f"/allowed/batch-{index}.mkv",
                    inode=300 + index,
                ),
            )
            resources.append(resource)
            results.append(
                {
                    "key": metadata_cache_key(resource),
                    "query": resource["englishTitle"],
                    "kind": "movie",
                    "status": "recognized",
                    "parsedChinese": "",
                    "parsedEnglish": f"Batch Movie {index}",
                    "parsedYear": "2026",
                    "title": f"批量电影{index}",
                    "englishTitle": f"Batch Movie {index}",
                    "year": "2026",
                    "resultType": "MediaType.MOVIE",
                    "tmdbId": 9000 + index,
                }
            )

        def fake_run(*_args, **_kwargs):
            return SimpleNamespace(
                stdout="__PINAS_MEDIA_NAMES__" + json.dumps(
                    results,
                    ensure_ascii=False,
                )
            )

        with patch(
            "scripts.media_metadata.subprocess.run",
            side_effect=fake_run,
        ) as run:
            cache, available = resolve_media_names(
                host=None,
                resources=resources,
                cache={"version": 1, "entries": {}},
                limit=2,
            )

        self.assertTrue(available)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(len(cache["entries"]), 3)
        self.assertTrue(
            all(
                entry["status"] == "resolved"
                for entry in cache["entries"].values()
            )
        )

    def test_task_display_status_distinguishes_download_from_seeding(self):
        self.assertEqual(
            _task_display_status({"state": "stalledDL", "progress": 0.67}),
            ("下载中", "protected"),
        )
        self.assertEqual(
            _task_display_status({"state": "downloading", "progress": 0.2}),
            ("下载中", "protected"),
        )
        self.assertEqual(
            _task_display_status({"state": "stalledUP", "progress": 1.0}),
            ("做种中", "normal"),
        )

    def test_incomplete_task_exposes_download_label_and_lock_reason(self):
        private = private_record(
            identity="movie:tmdb:123456",
            task_hash="a" * 40,
            path="/allowed/incomplete.mkv",
            inode=123,
        )
        private["qbTasks"][0].update(state="stalledDL", progress=0.67)
        resource = raw_resource(
            resource_id="res_incomplete",
            title="示例电影",
            english="Example Movie",
            edition="电影",
            media_type="电影",
            private=private,
            library=True,
        )
        resource["protected"] = True

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertTrue(merged[0]["protected"])
        self.assertEqual(merged[0]["lockReason"], "关联任务未完成")
        self.assertEqual(
            merged[0]["seedTasks"],
            [
                {
                    "site": "学校站",
                    "scope": "S01",
                    "status": "下载中",
                    "tone": "protected",
                    "count": 1,
                }
            ],
        )

    def test_completed_seeding_task_remains_selectable(self):
        resource = raw_resource(
            resource_id="res_seed",
            title="示例电影",
            english="Example Movie",
            edition="电影",
            media_type="电影",
            private=private_record(
                identity="movie:tmdb:123456",
                task_hash="b" * 40,
                path="/allowed/seed.mkv",
                inode=124,
            ),
            library=True,
        )

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertFalse(merged[0]["protected"])
        self.assertEqual(merged[0]["lockReason"], "")
        self.assertEqual(merged[0]["seedTasks"][0]["status"], "做种中")
        self.assertEqual(merged[0]["seedTasks"][0]["tone"], "normal")

    def test_tv_episode_completeness_flags_incomplete_library(self):
        resource = raw_resource(
            resource_id="res_tv",
            title="示例剧集",
            english="Example Series",
            edition="S01 · 2/6 集",
            media_type="电视剧",
            private=private_record(
                identity="tv:tmdb:224372",
                task_hash="c" * 40,
                path="/allowed/tv/s01/e01.mkv",
                inode=125,
                scope="S01",
            ),
            library=True,
        )
        resource.update(
            {
                "episodeActual": 2,
                "episodeExpected": 6,
                "episodeMissing": 4,
                "episodeIncomplete": True,
                "episodeStatus": "incomplete",
            }
        )

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertTrue(merged[0]["episodeIncomplete"])
        self.assertEqual(merged[0]["episodeStatus"], "incomplete")
        self.assertEqual(merged[0]["episodeActual"], 2)
        self.assertEqual(merged[0]["episodeExpected"], 6)
        self.assertEqual(merged[0]["episodeMissing"], 4)
        self.assertEqual(merged[0]["edition"], "S01 · 2/6 集")

    def test_tv_episode_completeness_marks_complete_when_expected_met(self):
        resource = raw_resource(
            resource_id="res_tv_full",
            title="完整剧集",
            english="Full Series",
            edition="S01 · 6/6 集",
            media_type="电视剧",
            private=private_record(
                identity="tv:tmdb:224372",
                task_hash="d" * 40,
                path="/allowed/tv/s01/e01.mkv",
                inode=126,
                scope="S01",
            ),
            library=True,
        )
        resource.update(
            {
                "episodeActual": 6,
                "episodeExpected": 6,
                "episodeMissing": 0,
                "episodeIncomplete": False,
                "episodeStatus": "complete",
            }
        )

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertFalse(merged[0]["episodeIncomplete"])
        self.assertEqual(merged[0]["episodeStatus"], "complete")
        self.assertIsNone(merged[0]["episodeMissing"])
        self.assertEqual(merged[0]["edition"], "S01 · 6/6 集")

    def test_tv_episode_gap_stays_incomplete_when_count_matches(self):
        resource = raw_resource(
            resource_id="res_tv_gap",
            title="缺中间集剧集",
            english="Gap Series",
            edition="S01 · 2/2 集",
            media_type="电视剧",
            private=private_record(
                identity="tv:tmdb:224372",
                task_hash="g" * 40,
                path="/allowed/tv/s01/e01.mkv",
                inode=128,
                scope="S01",
            ),
            library=True,
        )
        resource.update(
            {
                "episodeActual": 2,
                "episodeExpected": 2,
                "episodeMissing": 1,
                "episodeMissingEpisodes": ["S01E02"],
                "episodeIncomplete": True,
                "episodeStatus": "incomplete",
            }
        )

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertTrue(merged[0]["episodeIncomplete"])
        self.assertEqual(merged[0]["episodeMissing"], 1)
        self.assertEqual(merged[0]["episodeMissingEpisodes"], ["S01E02"])

    def test_tv_episode_counts_union_duplicate_library_rows(self):
        first = raw_resource(
            resource_id="res_tv_part_a",
            title="拆分剧集",
            english="Split Series",
            edition="S01 · 2/4 集",
            media_type="电视剧",
            private=private_record(
                identity="tv:tmdb:224372",
                task_hash="a" * 40,
                path="/allowed/tv/s01/e01.mkv",
                inode=129,
                scope="S01",
            ),
            library=True,
        )
        first.update(
            {
                "episodeActual": 2,
                "episodeExpected": 4,
                "episodePresentEpisodes": ["S01E01", "S01E02"],
                "episodeMissingEpisodes": ["S01E03", "S01E04"],
                "episodeIncomplete": True,
                "episodeStatus": "incomplete",
            }
        )
        second = raw_resource(
            resource_id="res_tv_part_b",
            title="拆分剧集",
            english="Split Series",
            edition="S01 · 2/4 集",
            media_type="电视剧",
            private=private_record(
                identity="tv:tmdb:224372",
                task_hash="b" * 40,
                path="/allowed/tv/s01/e03.mkv",
                inode=130,
                scope="S01",
            ),
            library=True,
        )
        second.update(
            {
                "episodeActual": 2,
                "episodeExpected": 4,
                "episodePresentEpisodes": ["S01E03", "S01E04"],
                "episodeMissingEpisodes": ["S01E01", "S01E02"],
                "episodeIncomplete": True,
                "episodeStatus": "incomplete",
            }
        )

        merged, _ = enrich_and_merge_resources([first, second], {})

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["episodeActual"], 4)
        self.assertFalse(merged[0]["episodeIncomplete"])

    def test_unknown_expected_duplicate_rows_recompute_gaps_from_union(self):
        first = raw_resource(
            resource_id="res_unknown_part_a",
            title="拆分未知剧集",
            english="Split Unknown Series",
            edition="S01 · 9 集",
            media_type="电视剧",
            private=private_record(
                identity="tv:tmdb:999999",
                task_hash="u" * 40,
                path="/allowed/tv/s01/e01.mkv",
                inode=131,
                scope="S01",
            ),
            library=True,
        )
        first.update(
            {
                "episodeActual": 9,
                "episodeExpected": None,
                "episodePresentEpisodes": [f"S01E{i:02d}" for i in range(1, 10)],
                "episodeMissingEpisodes": [],
                "episodeIncomplete": False,
                "episodeStatus": "",
            }
        )
        second = raw_resource(
            resource_id="res_unknown_part_b",
            title="拆分未知剧集",
            english="Split Unknown Series",
            edition="S01 · 8 集",
            media_type="电视剧",
            private=private_record(
                identity="tv:tmdb:999999",
                task_hash="v" * 40,
                path="/allowed/tv/s01/e10.mkv",
                inode=132,
                scope="S01",
            ),
            library=True,
        )
        second.update(
            {
                "episodeActual": 8,
                "episodeExpected": None,
                "episodePresentEpisodes": [f"S01E{i:02d}" for i in range(10, 18)],
                "episodeMissingEpisodes": [f"S01E{i:02d}" for i in range(1, 10)],
                "episodeIncomplete": True,
                "episodeStatus": "incomplete",
            }
        )

        merged, _ = enrich_and_merge_resources([first, second], {})

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["episodeActual"], 17)
        self.assertEqual(merged[0]["episodePresentEpisodes"][0], "S01E01")
        self.assertEqual(merged[0]["episodePresentEpisodes"][-1], "S01E17")
        self.assertEqual(merged[0]["episodeMissingEpisodes"], [])
        self.assertFalse(merged[0]["episodeIncomplete"])

    def test_duplicate_display_rows_share_tv_completeness_without_merging_cleanup_records(self):
        first = raw_resource(
            resource_id="res_cohort_a",
            title="Unsettled Case",
            english="Unsettled Case",
            edition="S01 · 9/17 集",
            media_type="电视剧",
            year="2026",
            private=private_record(
                identity="tv:path:/allowed/悬案",
                task_hash="w" * 40,
                path="/allowed/悬案/e01.mkv",
                inode=133,
                scope="S01",
            ),
            library=True,
        )
        first.update(
            {
                "episodeActual": 9,
                "episodeExpected": 17,
                "episodePresentEpisodes": [f"S01E{i:02d}" for i in range(1, 10)],
                "episodeMissingEpisodes": [f"S01E{i:02d}" for i in range(10, 18)],
                "episodeIncomplete": True,
                "episodeStatus": "incomplete",
            }
        )
        second = raw_resource(
            resource_id="res_cohort_b",
            title="悬案 (2026)",
            english="Unsettled Case (2026)",
            edition="S01 · 8/17 集",
            media_type="电视剧",
            year="2026",
            private=private_record(
                identity="tv:path:/allowed/悬案-2026",
                task_hash="x" * 40,
                path="/allowed/悬案-2026/e10.mkv",
                inode=134,
                scope="S01",
            ),
            library=True,
        )
        second.update(
            {
                "episodeActual": 8,
                "episodeExpected": 17,
                "episodePresentEpisodes": [f"S01E{i:02d}" for i in range(10, 18)],
                "episodeMissingEpisodes": [f"S01E{i:02d}" for i in range(1, 10)],
                "episodeIncomplete": True,
                "episodeStatus": "incomplete",
            }
        )

        merged, _ = enrich_and_merge_resources([first, second], {})

        self.assertEqual(len(merged), 2)
        self.assertTrue(all(item["episodeActual"] == 17 for item in merged))
        self.assertTrue(all(item["episodeExpected"] == 17 for item in merged))
        self.assertTrue(all(not item["episodeIncomplete"] for item in merged))
        self.assertTrue(all(item["episodeMissingEpisodes"] == [] for item in merged))

    def test_public_resource_exposes_cross_resource_shared_hardlink_summary(self):
        first = raw_resource(
            resource_id="res_shared_a",
            title="共享资源甲",
            english="Shared Resource A",
            edition="S01 · 1 集",
            media_type="电视剧",
            year="2026",
            private=private_record(
                identity="tv:path:/allowed/shared-a",
                task_hash="s" * 40,
                path="/allowed/shared-a/e01.mkv",
                inode=900,
                scope="S01",
            ),
            library=True,
        )
        second = raw_resource(
            resource_id="res_shared_b",
            title="共享资源乙",
            english="Shared Resource B",
            edition="S01 · 1 集",
            media_type="电视剧",
            year="2026",
            private=private_record(
                identity="tv:path:/allowed/shared-b",
                task_hash="t" * 40,
                path="/allowed/shared-b/e01.mkv",
                inode=900,
                scope="S01",
            ),
            library=True,
        )

        merged, _ = enrich_and_merge_resources([first, second], {})

        self.assertEqual(len(merged), 2)
        by_title = {item["title"]: item for item in merged}
        first_related = by_title["共享资源甲"]["sharedHardlinkResources"]
        second_related = by_title["共享资源乙"]["sharedHardlinkResources"]
        self.assertEqual(len(first_related), 1)
        self.assertEqual(first_related[0]["id"], by_title["共享资源乙"]["id"])
        self.assertEqual(first_related[0]["title"], "共享资源乙")
        self.assertEqual(
            first_related[0]["edition"],
            by_title["共享资源乙"]["edition"],
        )
        self.assertEqual(len(second_related), 1)
        self.assertEqual(second_related[0]["id"], by_title["共享资源甲"]["id"])
        self.assertNotIn("path", first_related[0])
        self.assertNotIn("inode", first_related[0])

    def test_reclaim_label_requires_cleanup_link_accounting(self):
        private = private_record(
            identity="movie:cleanup-accounting",
            task_hash="u" * 40,
            path="/allowed/cleanup-accounting.mkv",
            inode=1200,
        )
        private["cleanupFiles"][0]["nlink"] = 2
        resource = raw_resource(
            resource_id="res_cleanup_accounting",
            title="清理核算测试",
            english="Cleanup Accounting Fixture",
            edition="电影",
            media_type="电影",
            private=private,
            library=True,
        )

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertEqual(merged[0]["reclaimLabel"], "最多可释放 1.0 GB")
        self.assertEqual(merged[0]["hardlinkSummary"], "硬链接清单待复核")

    def test_missing_qb_only_payload_is_not_described_as_unknown_hardlink(self):
        private = private_record(
            identity="movie:missing-payload",
            task_hash="m" * 40,
            path="/allowed/missing-payload.mkv",
            inode=1201,
        )
        private["files"] = []
        private["cleanupFiles"] = [
            {
                "path": "/allowed/missing-payload.mkv",
                "source": "qb",
                "allowed": True,
                "exists": False,
                "regular": True,
                "relativeSafe": True,
                "required": True,
                "qbExpectedSize": 1024**3,
                "qbProgress": 1.0,
            }
        ]
        private["allLinksKnown"] = False
        private["cleanupLinksKnown"] = False
        resource = raw_resource(
            resource_id="res_missing_payload",
            title="缺失 payload",
            english="Missing Payload",
            edition="电影",
            media_type="电影",
            private=private,
        )

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertEqual(merged[0]["hardlinkSummary"], "没有可复核文件")

    def test_tv_episode_completeness_stays_unknown_without_expected(self):
        resource = raw_resource(
            resource_id="res_tv_unknown",
            title="未知集数剧集",
            english="Unknown Episodes",
            edition="S01 · 2 集",
            media_type="电视剧",
            private=private_record(
                identity="tv:tmdb:224372",
                task_hash="e" * 40,
                path="/allowed/tv/s01/e01.mkv",
                inode=127,
                scope="S01",
            ),
            library=True,
        )
        resource.update(
            {
                "episodeActual": 2,
                "episodeExpected": None,
                "episodeMissing": None,
                "episodeIncomplete": False,
                "episodeStatus": "",
            }
        )

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertFalse(merged[0]["episodeIncomplete"])
        self.assertEqual(merged[0]["episodeStatus"], "")
        self.assertIsNone(merged[0]["episodeExpected"])
        self.assertEqual(merged[0]["edition"], "S01 · 2 集")

    def test_clear_chinese_title_does_not_require_duplicate_english_name(self):
        resource = raw_resource(
            resource_id="res_xmen",
            title="X战警：逆转未来",
            english="X战警：逆转未来",
            edition="电影",
            media_type="电影",
            library=True,
            year="2014",
            private=private_record(
                identity="movie:path:xmen",
                task_hash="x" * 40,
                path="/allowed/xmen.mkv",
                inode=125,
            ),
        )

        merged, stats = enrich_and_merge_resources([resource], {})

        self.assertTrue(merged[0]["metadataVerified"])
        self.assertFalse(merged[0]["protected"])
        self.assertEqual(merged[0]["lockReason"], "")
        self.assertEqual(stats["metadataUnverifiedResources"], 0)

    def test_qb_only_chinese_release_label_stays_unverified_without_english_name(self):
        resource = raw_resource(
            resource_id="res_qb_chinese_release",
            title="中文片名 1080p",
            english="中文片名 1080p",
            edition="下载区资源 · 未入库",
            media_type="电影",
            library=False,
            private=private_record(
                identity="qb:chinese-release",
                task_hash="y" * 40,
                path="/allowed/chinese-release.mkv",
                inode=126,
            ),
        )

        merged, _ = enrich_and_merge_resources([resource], {})

        self.assertFalse(merged[0]["metadataVerified"])
        self.assertFalse(merged[0]["protected"])
        self.assertTrue(merged[0]["metadataReviewRequired"])

    def test_anne_happy_episode_overrides_are_tv_identity(self):
        path = Path(__file__).resolve().parents[1] / "db" / "media-name-overrides.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = [
            entry
            for entry in data["entries"]
            if entry.get("englishTitle") == "Anne Happy"
        ]

        self.assertEqual(3, len(entries))
        self.assertTrue(all(entry["kind"] == "tv" for entry in entries))
        self.assertTrue(all(entry["identity"] == "tv:manual:anne-happy-2016" for entry in entries))

    def test_unsettled_case_override_unlocks_exact_library_alias(self):
        item = raw_resource(
            resource_id="res_unsettled_case",
            title="Unsettled Case",
            english="Unsettled Case",
            edition="S01 · 9 集",
            media_type="电视剧",
            year="",
            private=private_record(
                identity="resource:unsettled-case",
                task_hash="u" * 40,
                path="/allowed/tv/unsettled-case/e01.mkv",
                inode=902,
                scope="S01",
            ),
            library=True,
        )
        overrides = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "db/media-name-overrides.json"
            ).read_text(encoding="utf-8")
        )

        cache, applied = apply_metadata_overrides(
            [item], {"version": 1, "entries": {}}, overrides
        )
        merged, _ = enrich_and_merge_resources([item], cache)

        self.assertEqual(applied, 1)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["title"], "悬案")
        self.assertEqual(merged[0]["englishTitle"], "Unsettled Case")
        self.assertEqual(merged[0]["year"], "2026")
        self.assertTrue(merged[0]["metadataVerified"])
        self.assertFalse(merged[0]["protected"])

    def test_release_parser_extracts_bilingual_title_from_quality_variants(self):
        cases = [
            (
                "[师兄太稳健] Pull Strings 2026 S01 Complete 2160p WEB-DL AAC",
                ("师兄太稳健", "Pull Strings", "2026", "S01"),
            ),
            (
                "[国语].斩神之凡尘神域.Slay.The.Gods.S02.2026.1080p.WEB-DL",
                ("斩神之凡尘神域", "Slay The Gods", "2026", "S02"),
            ),
            (
                "最后生还者S01.The.Last.of.Us.2023.1080p.WEB-DL",
                ("最后生还者", "The Last of Us", "2023", "S01"),
            ),
        ]

        for query, expected in cases:
            with self.subTest(query=query):
                self.assertEqual(_parse_release_label(query), expected)

    def test_release_parser_keeps_chinese_only_title_and_release_year(self):
        self.assertEqual(
            _parse_release_label("隐形人 2020 1080p WEB-DL 中文字幕"),
            ("隐形人", "", "2020", ""),
        )
        self.assertEqual(
            _metadata_resolution_query(
                {
                    "type": "电影",
                    "library": False,
                    "englishTitle": "摩天楼 2012 1080p x265",
                }
            ),
            "摩天楼 2012",
        )

    def test_release_parser_treats_later_year_as_release_year(self):
        self.assertEqual(
            _parse_release_label("Hijack 1971 2024 1080p WEB-DL"),
            ("", "Hijack 1971", "2024", ""),
        )
        self.assertEqual(
            _metadata_resolution_query(
                {
                    "type": "电影",
                    "library": False,
                    "englishTitle": "Hijack 1971 2024 1080p WEB-DL",
                }
            ),
            "Hijack 1971 2024",
        )

    def test_release_parser_keeps_series_year_ranges_intact(self):
        self.assertEqual(
            _parse_release_label(
                "（暗黑）Dark 2017-2020 S01-S03 2160p WEB-DL"
            ),
            ("暗黑", "Dark", "2017", "S01"),
        )

    def test_release_resolution_query_ignores_quality_and_release_group(self):
        variants = [
            "Hacksaw.Ridge.2016.UHD.BluRay.2160p.10bit.HDR-beAst",
            "Hacksaw Ridge 2016 1080p WEB-DL H264-GROUP",
        ]

        normalized = {
            _metadata_resolution_query(
                {
                    "type": "电影",
                    "library": False,
                    "englishTitle": query,
                }
            )
            for query in variants
        }

        self.assertEqual(normalized, {"Hacksaw Ridge 2016"})

    def test_resolved_identity_is_reused_for_new_quality_variant(self):
        entry = {
            "query": "Hacksaw Ridge 2016 UHD BluRay 2160p HDR-beAst",
            "kind": "movie",
            "status": "resolved",
            "checkedAt": "2026-08-22T00:00:00+00:00",
            "title": "血战钢锯岭",
            "englishTitle": "Hacksaw Ridge",
            "year": "2016",
            "identity": "movie:manual:hacksaw-ridge-2016",
            "tmdbId": None,
        }
        alias = _resolved_alias_entry(
            {"a" * 64: entry},
            {
                "type": "电影",
                "library": False,
                "englishTitle": "Hacksaw Ridge 2016 1080p WEB-DL H264-GROUP",
            },
        )

        self.assertIsNotNone(alias)
        self.assertEqual(alias["identity"], entry["identity"])

    def test_current_unresolved_release_names_have_exact_overrides(self):
        cases = [
            (
                "（暗黑）Dark 2017-2020 S01-S03 2160p WEB-DL HEVC DDP5.1（S01E07 1080p）-PiNAS",
                "暗黑",
                "Dark",
                "tv",
            ),
            (
                "饥饿游戏3 嘲笑鸟(上) 4K REMUX原盘 国英双音 内封字幕",
                "饥饿游戏3：嘲笑鸟（上）",
                "The Hunger Games: Mockingjay - Part 1",
                "movie",
            ),
            (
                "坎大哈 2023 1080p 中英特效字幕￡CMCT春天",
                "坎大哈",
                "Kandahar",
                "movie",
            ),
            ("Pandora", "潘多拉", "Pandora", "movie"),
            (
                "Dune (2021) [2160p] [4K] [WEB] [HDR] [5 1] [YTS MX]",
                "沙丘",
                "Dune",
                "movie",
            ),
            (
                "23 000 Leben (2026) 2160p 4K WEB 5 1-WORLD",
                "23000条生命",
                "23 000 Leben",
                "movie",
            ),
            (
                "Frontline Detective - Unforgivable Crime 2022 HDTV 1080i MP1 H 264-TPTV",
                "一线侦探：不可原谅的罪行",
                "Frontline Detective - Unforgivable Crime",
                "movie",
            ),
            (
                "Good Luck to You All",
                "祝你好运",
                "Good Luck to You All",
                "movie",
            ),
            (
                "Kelsey Cook: Happy Hour",
                "凯尔茜·库克：欢乐时光",
                "Kelsey Cook: Happy Hour",
                "movie",
            ),
            (
                "Trapped in a Dating Sim The World of Otome Games Is Tough for Mobs S02 2026 1080p Baha WEB-DL H 264 AAC-FROGWeb",
                "乙女游戏世界对路人角色很不友好",
                "Trapped in a Dating Sim: The World of Otome Games Is Tough for Mobs",
                "tv",
            ),
        ]
        overrides = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "db/media-name-overrides.json"
            ).read_text(encoding="utf-8")
        )
        items = []
        for index, (query, title, english, kind) in enumerate(cases):
            item = raw_resource(
                resource_id=f"res_live_{index}",
                title="中文名待识别" if kind == "movie" else query,
                english=query,
                edition="电影" if kind == "movie" else "S02 · 未入库",
                media_type="电影" if kind == "movie" else "电视剧",
                private=private_record(
                    identity=f"qb:live-{index}",
                    task_hash=f"{index + 1:040d}",
                    path=f"/allowed/live-{index}.mkv",
                    inode=100 + index,
                ),
                library=False,
                year="",
            )
            if query == "Pandora":
                item["title"] = "潘多拉"
                item["library"] = True
                item["_private"]["identity"] = "movie:tmdb:1080713"
            elif query == "Good Luck to You All":
                item["title"] = query
                item["library"] = True
                item["_private"]["identity"] = "movie:tmdb:1432625"
            elif query == "Kelsey Cook: Happy Hour":
                item["title"] = query
                item["library"] = True
                item["_private"]["identity"] = "movie:tmdb:1738070"
            items.append(item)

        cache, applied = apply_metadata_overrides(
            items, {"version": 1, "entries": {}}, overrides
        )
        merged, _ = enrich_and_merge_resources(items, cache)

        self.assertEqual(applied, len(cases))
        self.assertEqual(len(merged), len(cases))
        self.assertEqual(
            {item["title"] for item in merged},
            {title for _, title, _, _ in cases},
        )
        self.assertTrue(all(item["metadataVerified"] for item in merged))

    def test_companion_release_name_has_exact_override(self):
        query = "Companion 2025 Hybrid 2160p UHD BDRemux DV HDR10Plus HEVC-Нечипорук mkv"
        item = raw_resource(
            resource_id="res_companion",
            title="完美伴侣",
            english="Companion",
            edition="电影",
            media_type="电影",
            year="2025",
            private=private_record(
                identity="movie:tmdb:1084199",
                task_hash="c" * 40,
                path="/allowed/companion.mkv",
                inode=1901,
            ),
            library=True,
        )
        overrides = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "db/media-name-overrides.json"
            ).read_text(encoding="utf-8")
        )

        cache, applied = apply_metadata_overrides(
            [{**item, "englishTitle": query}],
            {"version": 1, "entries": {}},
            overrides,
        )
        merged, stats = enrich_and_merge_resources(
            [{**item, "englishTitle": query}], cache
        )

        self.assertEqual(applied, 1)
        self.assertEqual(merged[0]["title"], "完美伴侣")
        self.assertEqual(merged[0]["englishTitle"], "Companion")
        self.assertTrue(merged[0]["metadataVerified"])
        self.assertEqual(stats["metadataUnresolvedQbResources"], 0)

    def test_remaining_live_release_aliases_have_exact_overrides(self):
        cases = [
            (
                "The Strangers Chapter 3 (2026) [1080p] [WEBRip] [5 1] [YTS BZ]",
                "陌生人：第三章",
                "The Strangers: Chapter 3",
                "movie",
            ),
            (
                "[师兄太稳健] Pull Strings 2026 S01 Complete 2160p WEB-DL 60Fps H265 10bit AAC-UBWEB",
                "师兄太稳健",
                "Pull Strings",
                "tv",
            ),
            (
                "Lost: MH 370",
                "失踪：马航370",
                "Lost: MH 370",
                "movie",
            ),
            (
                "猎杀T34 T-34 2019 2160p WEB-DL H 264 AAC 2 0-CSWEB",
                "猎杀T34",
                "T-34",
                "movie",
            ),
        ]
        overrides = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "db/media-name-overrides.json"
            ).read_text(encoding="utf-8")
        )
        items = [
            raw_resource(
                resource_id=f"res_remaining_{index}",
                title="中文名待识别" if kind == "movie" else query,
                english=query,
                edition="电影" if kind == "movie" else "S01 · 未入库",
                media_type="电影" if kind == "movie" else "电视剧",
                private=private_record(
                    identity=f"qb:remaining-{index}",
                    task_hash=f"{index + 11:040d}",
                    path=f"/allowed/remaining-{index}.mkv",
                    inode=200 + index,
                ),
                library=query == "Lost: MH 370",
                year="2014" if query == "Lost: MH 370" else "",
            )
            for index, (query, _title, _english, kind) in enumerate(cases)
        ]
        cache, applied = apply_metadata_overrides(
            items, {"version": 1, "entries": {}}, overrides
        )
        merged, _ = enrich_and_merge_resources(items, cache)

        self.assertEqual(applied, len(cases))
        self.assertEqual(
            {(item["title"], item["englishTitle"]) for item in merged},
            {(title, english) for _, title, english, _ in cases},
        )
        self.assertTrue(all(item["metadataVerified"] for item in merged))

    def test_merge_preserves_moviepilot_index_identity(self):
        index = {
            "id": 188,
            "server": "jellyfin",
            "itemId": "dbb7950e10c17e266c363ac9bd664a5d",
            "itemType": "电视剧",
            "title": "Way of Choices",
            "originalTitle": "择天记",
            "year": "2026",
            "path": "/mnt/sdd/media/TV/择天记 (2026)",
            "seasonInfo": "{\"1\": [1, 2]}",
        }
        resource = raw_resource(
            resource_id="res_choices",
            title="择天记",
            english="Way of Choices",
            edition="S01 · 2 集",
            media_type="电视剧",
            library=True,
            year="2026",
            private=private_record(
                identity="tv:tmdb:123456",
                task_hash="a" * 40,
                path="/mnt/sdd/media/TV/择天记 (2026)/S01E01.mkv",
                inode=188,
                moviepilot_indexes=[index],
            ),
        )

        merged, _ = enrich_and_merge_resources(
            [resource], {"version": 1, "entries": {}}
        )

        self.assertEqual(merged[0]["_private"]["moviepilotIndexes"], [index])
        self.assertTrue(
            merged[0]["_private"]["moviepilotIndexSourceAvailable"]
        )

    def test_manual_override_requires_exact_query_and_preserves_identity(self):
        matching = raw_resource(
            resource_id="res_gifts",
            title="中文名待识别",
            english="THE GIRL WITH ALL THE GIFTS iso",
            edition="电影",
            media_type="电影",
            year="2016",
            private=private_record(
                identity="qb:gifts",
                task_hash="f" * 40,
                path="/allowed/gifts.iso",
                inode=80,
            ),
        )
        different = raw_resource(
            resource_id="res_other",
            title="中文名待识别",
            english="THE GIRL WITH ALL THE GIFTS remux",
            edition="电影",
            media_type="电影",
            year="2016",
            private=private_record(
                identity="qb:other",
                task_hash="e" * 40,
                path="/allowed/other.mkv",
                inode=81,
            ),
        )
        overrides = {
            "version": 1,
            "entries": [
                {
                    "query": "THE GIRL WITH ALL THE GIFTS iso",
                    "kind": "movie",
                    "title": "天赐之女",
                    "englishTitle": "The Girl with All the Gifts",
                    "year": "2016",
                    "identity": (
                        "movie:manual:the-girl-with-all-the-gifts"
                    ),
                    "source": (
                        "https://www.1905.com/mdb/film/2235218/info/"
                    ),
                    "verifiedAt": "2026-07-29T04:30:00+08:00",
                }
            ],
        }

        cache, applied = apply_metadata_overrides(
            [matching, different],
            {"version": 1, "entries": {}},
            overrides,
        )

        self.assertEqual(applied, 1)
        entry = cache["entries"][metadata_cache_key(matching)]
        self.assertEqual(entry["title"], "天赐之女")
        self.assertEqual(
            entry["identity"],
            "movie:manual:the-girl-with-all-the-gifts",
        )
        self.assertNotIn(metadata_cache_key(different), cache["entries"])

    def test_manual_override_rejects_year_conflict(self):
        item = raw_resource(
            resource_id="res_conflict",
            title="中文名待识别",
            english="Normal 2025",
            edition="电影",
            media_type="电影",
            year="2025",
            private=private_record(
                identity="qb:normal",
                task_hash="d" * 40,
                path="/allowed/normal.mkv",
                inode=82,
            ),
        )
        overrides = {
            "version": 1,
            "entries": [
                {
                    "query": "Normal 2025",
                    "kind": "movie",
                    "title": "普通人",
                    "englishTitle": "Normal",
                    "year": "2026",
                    "identity": "movie:manual:normal",
                    "source": "https://example.com/normal",
                    "verifiedAt": "2026-07-29T04:30:00+08:00",
                }
            ],
        }

        cache, applied = apply_metadata_overrides(
            [item],
            {"version": 1, "entries": {}},
            overrides,
        )

        self.assertEqual(applied, 0)
        self.assertEqual(cache["entries"], {})

    def test_invalid_or_duplicate_manual_override_fails_closed(self):
        with self.assertRaises(ValueError):
            validate_metadata_overrides(
                {
                    "version": 1,
                    "entries": [
                        {
                            "query": "Fixture",
                            "kind": "movie",
                            "title": "Fixture",
                            "englishTitle": "Fixture",
                            "year": "2026",
                            "identity": "movie:manual:fixture",
                            "source": "http://example.com",
                            "verifiedAt": "2026-07-29T04:30:00+08:00",
                        }
                    ],
                }
            )

    def test_metadata_cache_prunes_stale_queries(self):
        item = raw_resource(
            resource_id="res_current",
            title="中文名待识别",
            english="Current Movie 2026",
            edition="电影",
            media_type="电影",
            year="2026",
            private=private_record(
                identity="qb:current",
                task_hash="c" * 40,
                path="/allowed/current.mkv",
                inode=83,
            ),
        )
        current_key = metadata_cache_key(item)
        cache = {
            "version": 1,
            "entries": {
                current_key: {
                    "query": item["englishTitle"],
                    "kind": "movie",
                    "status": "unresolved",
                    "checkedAt": "2026-07-29T00:00:00+00:00",
                },
                "a" * 64: {
                    "query": "Stale Movie",
                    "kind": "movie",
                    "status": "unresolved",
                    "checkedAt": "2026-07-29T00:00:00+00:00",
                },
            },
        }

        got = prune_metadata_cache([item], cache)

        self.assertEqual(set(got["entries"]), {current_key})

    def test_recent_unresolved_metadata_is_not_requeried(self):
        item = raw_resource(
            resource_id="res_opaque",
            title="SSIS-984",
            english="SSIS-984",
            edition="电影 · 未入库",
            media_type="电影",
            private=private_record(
                identity="qb:opaque",
                task_hash="d" * 40,
                path="/allowed/opaque.mkv",
                inode=84,
            ),
        )
        key = metadata_cache_key(item)
        checked_at = (
            datetime.now(timezone.utc) - timedelta(hours=10)
        ).isoformat(timespec="seconds")
        cache = {
            "version": 1,
            "entries": {
                key: {
                    "query": _metadata_query(item),
                    "kind": "movie",
                    "status": "unresolved",
                    "checkedAt": checked_at,
                }
            },
        }

        with patch("scripts.media_metadata.subprocess.run") as run:
            got, available = resolve_media_names(
                host=None,
                resources=[item],
                cache=cache,
            )

        self.assertTrue(available)
        run.assert_not_called()
        self.assertEqual(got["entries"][key]["status"], "unresolved")

    def test_missing_hr_is_attached_to_exact_library_identity_and_locked(self):
        resource = raw_resource(
            resource_id="res_fighter",
            title="择天记",
            english="Way of Choices",
            edition="S01 · 26 集",
            media_type="电视剧",
            library=True,
            year="2026",
            private=private_record(
                identity="tv:tmdb:282158",
                task_hash="a" * 40,
                path="/allowed/fighter.mkv",
                inode=60,
            ),
        )
        resource["_private"]["qbTasks"] = []
        merged, _ = enrich_and_merge_resources(
            [resource],
            {"version": 1, "entries": {}},
        )
        records = [
            {
                "id": "307598",
                "title": (
                    "Fighter of the Destiny S01 2026 2160p "
                    "WEB-DL HEVC"
                ),
                "coveredByCandidate": False,
                "qbTaskPresent": True,
            }
        ]
        pseudo = make_hr_metadata_resources(records)[0]
        cache = {
            "version": 1,
            "entries": {
                metadata_cache_key(pseudo): {
                    "query": pseudo["englishTitle"],
                    "kind": "tv",
                    "status": "resolved",
                    "checkedAt": "2026-07-29T00:00:00+00:00",
                    "title": "择天记",
                    "englishTitle": "Fighter of the Destiny",
                    "year": "2026",
                    "identity": "tv:tmdb:282158",
                    "tmdbId": 282158,
                }
            },
        }

        resources, annotated, stats = annotate_hr_missing_resources(
            merged,
            records,
            cache,
        )

        self.assertTrue(resources[0]["protected"])
        self.assertTrue(resources[0]["hrPending"])
        self.assertEqual(resources[0]["lockReason"], "H&R 保护")
        self.assertEqual(
            resources[0]["impactTitle"],
            "学校站 H&R 下载未完成",
        )
        self.assertIn(
            {
                "site": "学校站",
                "scope": "S01 · 2160p",
                "status": "H&R 未完成",
                "tone": "protected",
            },
            resources[0]["seedTasks"],
        )
        self.assertEqual(
            annotated[0]["linkedResourceTitle"],
            "择天记",
        )
        self.assertTrue(annotated[0]["qbTaskPresent"])
        self.assertEqual(stats["hrMissingLinkedRecords"], 1)
        self.assertEqual(stats["hrMissingLinkedResources"], 1)
        self.assertEqual(stats["hrMissingUnassigned"], 0)

    def test_unlinked_hr_candidate_remains_unassigned_for_gap_display(self):
        records = [
            {
                "id": "307598",
                "title": (
                    "Fighter of the Destiny S01 2026 2160p "
                    "WEB-DL HEVC"
                ),
                "coveredByCandidate": True,
            }
        ]

        resources, annotated, stats = annotate_hr_missing_resources(
            [],
            records,
            {"version": 1, "entries": {}},
        )

        self.assertEqual(resources, [])
        self.assertTrue(annotated[0]["coveredByCandidate"])
        self.assertNotIn("linkedResourceTitle", annotated[0])
        self.assertEqual(stats["hrMissingLinkedRecords"], 0)
        self.assertEqual(stats["hrMissingUnassigned"], 1)

    def test_official_video_sizes_uniquely_link_hr_without_title_match(self):
        resource = raw_resource(
            resource_id="res_choices",
            title="完全不同的中文标题",
            english="Completely Different English Title",
            edition="S01 · 1 集",
            media_type="电视剧",
            library=True,
            private=private_record(
                identity="tv:path:choices",
                task_hash="a" * 40,
                path="/allowed/choices/E01.mkv",
                inode=71,
            ),
        )
        resource["_private"]["qbTasks"] = []
        records = [
            {
                "id": "307598",
                "title": "Fighter of the Destiny S01 2026 2160p WEB-DL",
                "coveredByCandidate": False,
                "videoSizes": [1024**3],
            }
        ]

        resources, annotated, stats = annotate_hr_missing_resources(
            [resource],
            records,
            {"version": 1, "entries": {}},
        )

        self.assertTrue(resources[0]["protected"])
        self.assertEqual(
            annotated[0]["linkedResourceTitle"],
            "完全不同的中文标题",
        )
        self.assertEqual(stats["hrMissingUnassigned"], 0)

    def test_official_video_sizes_do_not_link_ambiguous_media(self):
        resources = []
        for suffix, inode in (("first", 81), ("second", 82)):
            resource = raw_resource(
                resource_id=f"res_{suffix}",
                title=f"不同标题 {suffix}",
                english=f"Different Title {suffix}",
                edition="电影",
                media_type="电影",
                library=True,
                private=private_record(
                    identity=f"movie:path:{suffix}",
                    task_hash=(suffix[0] * 40),
                    path=f"/allowed/{suffix}.mkv",
                    inode=inode,
                ),
            )
            resource["_private"]["qbTasks"] = []
            resources.append(resource)
        records = [
            {
                "id": "307598",
                "title": "Fighter of the Destiny S01 2026 2160p WEB-DL",
                "coveredByCandidate": False,
                "videoSizes": [1024**3],
            }
        ]

        _, annotated, stats = annotate_hr_missing_resources(
            resources,
            records,
            {"version": 1, "entries": {}},
        )

        self.assertNotIn("linkedResourceTitle", annotated[0])
        self.assertEqual(stats["hrMissingLinkedRecords"], 0)
        self.assertEqual(stats["hrMissingUnassigned"], 1)

    def test_official_video_sizes_override_a_wrong_title_identity(self):
        wrong = raw_resource(
            resource_id="res_wrong",
            title="择天记",
            english="Fighter of the Destiny",
            edition="S01 · 1 集",
            media_type="电视剧",
            library=True,
            private=private_record(
                identity="tv:tmdb:282158",
                task_hash="a" * 40,
                path="/allowed/wrong/E01.mkv",
                inode=91,
            ),
        )
        actual = raw_resource(
            resource_id="res_actual",
            title="本地未识别标题",
            english="Unrecognized Local Title",
            edition="S01 · 1 集",
            media_type="电视剧",
            library=True,
            private=private_record(
                identity="tv:path:actual",
                task_hash="b" * 40,
                path="/allowed/actual/E01.mkv",
                inode=92,
            ),
        )
        for resource in (wrong, actual):
            resource["_private"]["qbTasks"] = []
        actual["_private"]["files"][0]["size"] = 2 * 1024**3
        records = [
            {
                "id": "307598",
                "title": "Fighter of the Destiny S01 2026 2160p WEB-DL",
                "coveredByCandidate": False,
                "videoSizes": [2 * 1024**3],
            }
        ]
        pseudo = make_hr_metadata_resources(records)[0]
        cache = {
            "version": 1,
            "entries": {
                metadata_cache_key(pseudo): {
                    "query": pseudo["englishTitle"],
                    "kind": "tv",
                    "status": "resolved",
                    "checkedAt": "2026-07-29T00:00:00+00:00",
                    "title": "择天记",
                    "englishTitle": "Fighter of the Destiny",
                    "year": "2026",
                    "identity": "tv:tmdb:282158",
                    "tmdbId": 282158,
                }
            },
        }

        resources, annotated, stats = annotate_hr_missing_resources(
            [wrong, actual],
            records,
            cache,
        )

        self.assertFalse(resources[0]["protected"])
        self.assertTrue(resources[1]["protected"])
        self.assertEqual(
            annotated[0]["linkedResourceTitle"],
            "本地未识别标题",
        )
        self.assertEqual(stats["hrMissingUnassigned"], 0)

    def test_library_can_use_one_matching_qb_release_name(self):
        private = private_record(
            identity="movie:path:fixture",
            task_hash="d" * 40,
            path="/allowed/hollywood.mkv",
            inode=30,
        )
        private["qbTasks"][0]["name"] = (
            "[万圣夜之女].Hollywood.Grit.2025.1080p.WEB-DL"
        )
        item = raw_resource(
            resource_id="res_hollywood",
            title="Hollywood Grit (2025)",
            english="Hollywood Grit (2025)",
            edition="电影",
            media_type="电影",
            library=True,
            year="2025",
            private=private,
        )

        self.assertEqual(
            _metadata_query(item),
            "[万圣夜之女].Hollywood.Grit.2025.1080p.WEB-DL",
        )

    def test_library_rejects_qb_release_name_with_conflicting_year(self):
        private = private_record(
            identity="movie:path:fixture",
            task_hash="e" * 40,
            path="/allowed/normal.mkv",
            inode=31,
        )
        private["qbTasks"][0]["name"] = "Normal.2025.COMPLETE.BLURAY"
        item = raw_resource(
            resource_id="res_normal",
            title="Normal (2026)",
            english="Normal (2026)",
            edition="电影",
            media_type="电影",
            library=True,
            year="2026",
            private=private,
        )

        self.assertEqual(_metadata_query(item), "Normal (2026)")

    def test_parsed_bilingual_result_is_strictly_sanitized(self):
        item = {
            "title": "raw",
            "englishTitle": "[京城奇探] Cases Between Us 2026 S01",
            "type": "电视剧",
            "library": False,
        }
        got = _validated_result(
            item,
            {
                "query": item["englishTitle"],
                "kind": "tv",
                "status": "parsed",
                "parsedChinese": "京城奇探",
                "parsedEnglish": "Cases Between Us",
                "parsedYear": "2026",
            },
            checked_at=datetime.now(timezone.utc).isoformat(),
        )

        self.assertEqual(got["status"], "resolved")
        self.assertEqual(got["title"], "京城奇探")
        self.assertEqual(got["englishTitle"], "Cases Between Us")
        self.assertRegex(got["identity"], r"^tv:name:[a-f0-9]{24}$")

    def test_recognized_result_rejects_year_or_type_mismatch(self):
        item = {
            "title": "中文名待识别",
            "englishTitle": "Zootopia 2 2025 2160p",
            "type": "电影",
            "library": False,
        }
        bad = _validated_result(
            item,
            {
                "query": item["englishTitle"],
                "kind": "movie",
                "status": "recognized",
                "parsedChinese": "",
                "parsedEnglish": "Zootopia 2",
                "parsedYear": "2025",
                "title": "疯狂动物城2",
                "year": "2024",
                "resultType": "MediaType.TV",
                "tmdbId": 1084242,
            },
            checked_at=datetime.now(timezone.utc).isoformat(),
        )

        self.assertEqual(bad["status"], "unresolved")

    def test_authoritative_provider_identity_allows_english_only_title(self):
        item = {
            "title": "The Moon",
            "englishTitle": "The Moon",
            "year": "2024",
            "type": "电影",
            "library": True,
            "_private": {"identity": "movie:tmdb:1366507"},
        }
        got = _validated_result(
            item,
            {
                "query": "The Moon",
                "kind": "movie",
                "status": "recognized",
                "parsedEnglish": "The Moon",
                "parsedYear": "2024",
                "title": "The Moon",
                "englishTitle": "The Moon",
                "year": "2024",
                "resultType": "MediaType.MOVIE",
                "tmdbId": 1366507,
            },
            checked_at=datetime.now(timezone.utc).isoformat(),
        )

        self.assertEqual(got["status"], "resolved")
        self.assertTrue(got["providerVerified"])

    def test_tv_season_year_can_differ_from_series_premiere_year(self):
        item = {
            "title": "中文名待识别",
            "englishTitle": "That Time I Got Reincarnated as a Slime S04 2026",
            "type": "电视剧",
            "library": False,
        }
        got = _validated_result(
            item,
            {
                "query": item["englishTitle"],
                "kind": "tv",
                "status": "recognized",
                "parsedChinese": "",
                "parsedEnglish": "That Time I Got Reincarnated as a Slime",
                "parsedYear": "2026",
                "parsedSeason": 4,
                "title": "关于我转生变成史莱姆这档事",
                "englishTitle": "That Time I Got Reincarnated as a Slime",
                "year": "2018",
                "resultType": "MediaType.TV",
                "tmdbId": 82684,
                "seasonYears": {"4": "2026"},
            },
            checked_at=datetime.now(timezone.utc).isoformat(),
        )

        self.assertEqual(got["status"], "resolved")
        self.assertEqual(got["identity"], "tv:tmdb:82684")

    def test_exact_tmdb_identity_does_not_trust_a_stale_library_year(self):
        item = {
            "title": "Hitori No Shita - The Outcast",
            "englishTitle": "Hitori No Shita - The Outcast",
            "year": "2015",
            "type": "电视剧",
            "library": True,
            "_private": {"identity": "tv:tmdb:67063"},
        }
        got = _validated_result(
            item,
            {
                "query": item["englishTitle"],
                "kind": "tv",
                "status": "recognized",
                "parsedChinese": "",
                "parsedEnglish": "Hitori No Shita - The Outcast",
                "parsedYear": "",
                "title": "一人之下",
                "englishTitle": "Hitori no Shita: The Outcast",
                "year": "2016",
                "resultType": "MediaType.TV",
                "tmdbId": 67063,
            },
            checked_at=datetime.now(timezone.utc).isoformat(),
        )

        self.assertEqual(got["status"], "resolved")
        self.assertEqual(got["identity"], "tv:tmdb:67063")
        self.assertEqual(got["year"], "2016")

    def test_same_qb_only_series_merges_seasons_and_tasks(self):
        resources = []
        entries = {}
        for index, season in enumerate((3, 4, 5), start=1):
            item = raw_resource(
                resource_id=f"res_{index}",
                title="中文名待识别",
                english=(
                    "It's Always Sunny in Philadelphia 2005 "
                    f"S{season:02d} 1080p"
                ),
                edition=f"S{season:02d} · 未入库",
                media_type="电视剧",
                private=private_record(
                    identity=f"qb:{index}",
                    task_hash=str(index) * 40,
                    path=f"/allowed/s{season}.mkv",
                    inode=season,
                    scope=f"S{season:02d}",
                ),
            )
            resources.append(item)
            entries[metadata_cache_key(item)] = {
                "query": item["englishTitle"],
                "kind": "tv",
                "status": "resolved",
                "checkedAt": "2026-07-29T00:00:00+00:00",
                "title": "费城永远阳光灿烂",
                "englishTitle": "It's Always Sunny in Philadelphia",
                "year": "2005",
                "identity": "tv:tmdb:2710",
                "tmdbId": 2710,
            }

        merged, stats = enrich_and_merge_resources(
            resources,
            {"version": 1, "entries": entries},
        )

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["title"], "费城永远阳光灿烂")
        self.assertEqual(
            merged[0]["englishTitle"],
            "It's Always Sunny in Philadelphia",
        )
        self.assertEqual(merged[0]["edition"], "S03–S05 · 未入库")
        self.assertEqual(merged[0]["qbSummary"], "3 个 qB 任务")
        self.assertEqual(len(merged[0]["seedTasks"]), 3)
        self.assertEqual(merged[0]["size"], 3.0)
        self.assertTrue(merged[0]["metadataVerified"])
        self.assertFalse(merged[0]["protected"])
        self.assertEqual(stats["metadataResolvedQbResources"], 3)

    def test_tmdb_identity_merges_library_and_separate_qb_payload(self):
        library = raw_resource(
            resource_id="res_library",
            title="疯狂动物城2",
            english="Zootopia 2",
            edition="电影",
            media_type="电影",
            library=True,
            year="2025",
            private=private_record(
                identity="movie:tmdb:1084242",
                task_hash="a" * 40,
                path="/allowed/library.mkv",
                inode=10,
                site="蟹黄堡",
                scope="整部",
            ),
        )
        qb_only = raw_resource(
            resource_id="res_qb",
            title="中文名待识别",
            english="Zootopia 2 2025 2160p WEB-DL",
            edition="下载区资源 · 未入库",
            media_type="电影",
            year="",
            private=private_record(
                identity="qb:fixture",
                task_hash="b" * 40,
                path="/allowed/download.mkv",
                inode=11,
                site="大青虫",
                scope="整部",
            ),
        )
        key = metadata_cache_key(qb_only)
        cache = {
            "version": 1,
            "entries": {
                key: {
                    "query": qb_only["englishTitle"],
                    "kind": "movie",
                    "status": "resolved",
                    "checkedAt": "2026-07-29T00:00:00+00:00",
                    "title": "疯狂动物城2",
                    "englishTitle": "Zootopia 2",
                    "year": "2025",
                    "identity": "movie:tmdb:1084242",
                    "tmdbId": 1084242,
                }
            },
        }

        merged, _ = enrich_and_merge_resources([library, qb_only], cache)

        self.assertEqual(len(merged), 1)
        self.assertTrue(merged[0]["library"])
        self.assertEqual(merged[0]["qbSummary"], "2 个 qB 任务")
        self.assertEqual(merged[0]["size"], 2.0)
        self.assertEqual(
            merged[0]["_private"]["identity"],
            "movie:tmdb:1084242",
        )

    def test_unresolved_qb_name_can_join_one_exact_tmdb_identity_without_unlocking(self):
        library = raw_resource(
            resource_id="res_library",
            title="Trapped",
            english="Trapped",
            edition="电影",
            media_type="电影",
            library=True,
            year="2016",
            private=private_record(
                identity="movie:tmdb:376257",
                task_hash="a" * 40,
                path="/allowed/library.mkv",
                inode=20,
            ),
        )
        qb_only = raw_resource(
            resource_id="res_qb",
            title="中文名待识别",
            english="Trapped 2016 1080p WEB-DL",
            edition="下载区资源 · 未入库",
            media_type="电影",
            year="",
            private=private_record(
                identity="qb:trapped",
                task_hash="b" * 40,
                path="/allowed/download.mkv",
                inode=21,
            ),
        )
        cache = {
            "version": 1,
            "entries": {
                metadata_cache_key(qb_only): {
                    "query": qb_only["englishTitle"],
                    "kind": "movie",
                    "status": "unresolved",
                    "checkedAt": "2026-07-29T00:00:00+00:00",
                    "parsedEnglish": "Trapped",
                    "parsedYear": "2016",
                }
            },
        }

        merged, _ = enrich_and_merge_resources([library, qb_only], cache)

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["qbSummary"], "2 个 qB 任务")
        self.assertEqual(
            merged[0]["_private"]["identity"],
            "movie:tmdb:376257",
        )
        self.assertFalse(merged[0]["metadataVerified"])
        self.assertFalse(merged[0]["protected"])
        self.assertTrue(merged[0]["metadataReviewRequired"])

    def test_bilingual_library_duplicate_without_year_joins_unique_tmdb_series(self):
        exact = raw_resource(
            resource_id="res_exact",
            title="悬案",
            english="Unsettled Case",
            edition="S01 · 17 集",
            media_type="电视剧",
            library=True,
            year="2026",
            private=private_record(
                identity="tv:tmdb:273114",
                task_hash="a" * 40,
                path="/allowed/exact.mkv",
                inode=40,
            ),
        )
        duplicate = raw_resource(
            resource_id="res_duplicate",
            title="悬案",
            english="Unsettled Case",
            edition="S01 · 9 集",
            media_type="电视剧",
            library=True,
            year="",
            private=private_record(
                identity="tv:path:duplicate",
                task_hash="b" * 40,
                path="/allowed/duplicate.mkv",
                inode=41,
            ),
        )

        merged, _ = enrich_and_merge_resources(
            [exact, duplicate],
            {"version": 1, "entries": {}},
        )

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["title"], "悬案")
        self.assertEqual(merged[0]["qbSummary"], "2 个 qB 任务")
        self.assertEqual(
            merged[0]["_private"]["identity"],
            "tv:tmdb:273114",
        )

    def test_same_chinese_title_with_english_aliases_joins_unique_tmdb_series(self):
        exact = raw_resource(
            resource_id="res_portland_exact",
            title="砵兰街行动",
            english="Operation Portland Street",
            edition="S01 · 未入库",
            media_type="电视剧",
            library=False,
            year="2026",
            private=private_record(
                identity="tv:tmdb:297142",
                task_hash="a" * 40,
                path="/allowed/portland-exact.mkv",
                inode=70,
            ),
        )
        alias = raw_resource(
            resource_id="res_portland_alias",
            title="砵兰街行动",
            english="Portland Street Operation",
            edition="S01 · 未入库",
            media_type="电视剧",
            library=False,
            year="2026",
            private=private_record(
                identity="tv:name:alias",
                task_hash="b" * 40,
                path="/allowed/portland-alias.mkv",
                inode=71,
            ),
        )

        merged, _ = enrich_and_merge_resources(
            [exact, alias],
            {"version": 1, "entries": {}},
        )

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["title"], "砵兰街行动")
        self.assertEqual(merged[0]["qbSummary"], "2 个 qB 任务")
        self.assertEqual(len(merged[0]["seedTasks"]), 1)
        self.assertEqual(merged[0]["seedTasks"][0]["count"], 2)
        self.assertFalse(merged[0]["protected"])
        self.assertEqual(
            merged[0]["_private"]["identity"],
            "tv:tmdb:297142",
        )

    def test_same_series_name_with_conflicting_tmdb_ids_is_one_locked_row(self):
        first = raw_resource(
            resource_id="res_first",
            title="江海潮生",
            english="Zhang Jian The Legendary Entrepreneur",
            edition="S01 · 未入库",
            media_type="电视剧",
            library=True,
            year="2026",
            private=private_record(
                identity="tv:tmdb:329132",
                task_hash="a" * 40,
                path="/allowed/first.mkv",
                inode=50,
            ),
        )
        second = raw_resource(
            resource_id="res_second",
            title="张謇",
            english="Zhang Jian The Legendary Entrepreneur",
            edition="S01 · 未入库",
            media_type="电视剧",
            library=True,
            year="",
            private=private_record(
                identity="tv:tmdb:294467",
                task_hash="b" * 40,
                path="/allowed/second.mkv",
                inode=51,
            ),
        )

        merged, stats = enrich_and_merge_resources(
            [first, second],
            {"version": 1, "entries": {}},
        )

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["title"], "江海潮生（又名：张謇）")
        self.assertEqual(
            merged[0]["impactTitle"],
            "媒体身份冲突，暂不可清理",
        )
        self.assertTrue(merged[0]["protected"])
        self.assertFalse(merged[0]["metadataVerified"])
        self.assertEqual(stats["metadataUnverifiedResources"], 1)

    def test_unresolved_tv_keeps_tv_type_and_season(self):
        item = raw_resource(
            resource_id="res_unresolved",
            title="中文名待识别",
            english="Unknown Show 2026 S02 1080p",
            edition="S02 · 未入库",
            media_type="电视剧",
            private=private_record(
                identity="qb:unknown",
                task_hash="c" * 40,
                path="/allowed/unknown.mkv",
                inode=12,
                scope="S02",
            ),
        )

        merged, stats = enrich_and_merge_resources(
            [item],
            {"version": 1, "entries": {}},
        )

        self.assertEqual(merged[0]["type"], "电视剧")
        self.assertEqual(merged[0]["edition"], "S02 · 未入库")
        self.assertFalse(merged[0]["metadataVerified"])
        self.assertFalse(merged[0]["protected"])
        self.assertTrue(merged[0]["metadataReviewRequired"])
        self.assertEqual(
            merged[0]["impactTitle"],
            "名称待核，可清理",
        )
        self.assertFalse(merged[0]["_private"]["metadataVerified"])

    def test_qb_only_same_cjk_title_with_latin_fragment_is_not_verified(self):
        self.assertFalse(
            bilingual_name_verified(
                {
                    "title": "麻豆传媒 MD 至 MD",
                    "englishTitle": "麻豆传媒 MD 至 MD",
                    "library": False,
                    "metadataResolved": True,
                }
            )
        )
        self.assertTrue(
            bilingual_name_verified(
                {
                    "title": "麻豆传媒 MD 至 MD",
                    "englishTitle": "Madou Media Collection",
                    "library": False,
                    "metadataResolved": True,
                }
            )
        )

    def test_hash_like_unresolved_name_is_redacted_from_public_identity(self):
        resource = raw_resource(
            resource_id="res_hash_name",
            title="未知资源",
            english="b16084f8ca9ed3d6914e2206951aa6a84d2b784e",
            edition="电影",
            media_type="电影",
            private=private_record(
                identity="movie:qb:hash-name",
                task_hash="a" * 40,
                path="/mnt/sdc/downloads/hash-name.mkv",
                inode=99,
            ),
        )
        merged, stats = enrich_and_merge_resources([resource], {})
        self.assertEqual(merged[0]["title"], "未知资源")
        self.assertEqual(merged[0]["englishTitle"], "Unresolved title")
        self.assertFalse(merged[0]["metadataVerified"])
        self.assertFalse(merged[0]["protected"])
        self.assertTrue(merged[0]["metadataReviewRequired"])
        self.assertEqual(stats["metadataUnresolvedQbResources"], 1)

    def test_cache_drops_sensitive_or_invalid_entries(self):
        got = sanitize_metadata_cache(
            {
                "version": 1,
                "entries": {
                    "x": {"query": "bad"},
                    "a" * 64: {
                        "query": "Fixture",
                        "kind": "movie",
                        "status": "resolved",
                        "checkedAt": "",
                        "title": "Fixture",
                        "englishTitle": "Fixture",
                        "identity": "movie:tmdb:1",
                        "tmdbId": 1,
                    },
                },
            }
        )

        self.assertEqual(got, {"version": 1, "entries": {}})


if __name__ == "__main__":
    unittest.main()
