from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import cv2

from mediadedup.config import MatchingConfig
from mediadedup.features.hashing import blob_u64, hamming, hash_segments, u64_blob
from mediadedup.features.image import ImageFeatures, histogram_similarity
from mediadedup.features.local_image import (LocalVerification, PreparedLocalImage,
                                              prepare_local_features,
                                              verify_prepared_local_features)
from mediadedup.models import MatchResult
from mediadedup.matching.probe import PROBE_ID, candidate_file
from mediadedup.matching.recommendation import recommend_keep
from mediadedup.platform import normalize_path


@dataclass(slots=True)
class ImageScore:
    score: float
    phash_distance: int
    dhash_distance: int
    ahash_distance: int
    histogram_score: float
    aspect_delta: float


@dataclass(slots=True)
class ImageCandidate:
    media_id: int
    row: sqlite3.Row
    score: ImageScore
    bucket_hits: int
    exact: bool
    path: Path


def score_image(left: ImageFeatures, row: sqlite3.Row) -> ImageScore:
    pd = hamming(left.phash, blob_u64(row["phash"]))
    dd = hamming(left.dhash, blob_u64(row["dhash"]))
    ad = hamming(left.ahash, blob_u64(row["ahash"]))
    hist = histogram_similarity(left.color_histogram, row["color_histogram"])
    aspect_delta = abs(left.aspect_ratio - float(row["aspect_ratio"])) / max(left.aspect_ratio, float(row["aspect_ratio"]), 0.01)
    perceptual = 1.0 - (0.55 * pd + 0.30 * dd + 0.15 * ad) / 64.0
    score = max(0.0, min(1.0, perceptual * 0.78 + hist * 0.17 + max(0.0, 1 - aspect_delta * 3) * 0.05))
    return ImageScore(score, pd, dd, ad, hist, aspect_delta)


class ImageMatcher:
    def __init__(self, config: MatchingConfig) -> None:
        self.config = config

    def save_feature(self, con: sqlite3.Connection, media_id: int, feature: ImageFeatures) -> None:
        con.execute(
            """INSERT INTO image_feature(media_id,phash,dhash,ahash,aspect_ratio,color_histogram,border_flags,feature_version)
            VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET phash=excluded.phash,dhash=excluded.dhash,
            ahash=excluded.ahash,aspect_ratio=excluded.aspect_ratio,color_histogram=excluded.color_histogram,
            border_flags=excluded.border_flags,feature_version=excluded.feature_version,created_at=CURRENT_TIMESTAMP""",
            (media_id, u64_blob(feature.phash), u64_blob(feature.dhash), u64_blob(feature.ahash),
             feature.aspect_ratio, feature.color_histogram, feature.border_flags, feature.feature_version),
        )
        con.execute("DELETE FROM image_hash_bucket WHERE media_id=?", (media_id,))
        rows = [(media_id, kind, segment, value) for kind, hash_value in (("p", feature.phash), ("d", feature.dhash))
                for segment, value in hash_segments(hash_value)]
        con.executemany("INSERT INTO image_hash_bucket(media_id,hash_kind,segment_no,segment_value) VALUES (?,?,?,?)", rows)

    def candidate_hits(self, con: sqlite3.Connection, media_id: int, feature: ImageFeatures,
                       target_project_id: int | None = None,
                       limit: int | None = None) -> list[tuple[int, int]]:
        result_limit = max(1, limit or self.config.image_candidate_limit)
        hits: Counter[int] = Counter()
        for kind, value in (("p", feature.phash), ("d", feature.dhash)):
            for segment, segment_value in hash_segments(value):
                neighbors = _segment_neighbors(segment_value, self.config.image_bucket_segment_radius)
                placeholders = ",".join("?" for _ in neighbors)
                join = ("JOIN scan_project_media pm ON pm.media_id=b.media_id AND pm.project_id=? AND pm.is_available=1"
                        if target_project_id is not None else "")
                params = ((target_project_id,) if target_project_id is not None else ()) + (
                    kind, segment, *neighbors, media_id, result_limit * 2)
                rows = con.execute(f"""SELECT b.media_id FROM image_hash_bucket b {join}
                    WHERE b.hash_kind=? AND b.segment_no=? AND b.segment_value IN ({placeholders}) AND b.media_id<>?
                    LIMIT ?""", params)
                hits.update(int(row[0]) for row in rows)
        return hits.most_common(result_limit)

    def candidate_ids(self, con: sqlite3.Connection, media_id: int, feature: ImageFeatures,
                      target_project_id: int | None = None) -> list[int]:
        return [candidate for candidate, _hits in self.candidate_hits(con, media_id, feature,
                                                                      target_project_id)]

    def find_matches(self, con: sqlite3.Connection, media_id: int, feature: ImageFeatures,
                     quick_signature: bytes | None = None, full_hash: bytes | None = None,
                     current_path: Path | None = None,
                     target_project_id: int | None = None) -> list[MatchResult]:
        recall_limit = self.config.image_candidate_limit * 4
        hit_rows = self.candidate_hits(con, media_id, feature, target_project_id, recall_limit)
        hit_counts = dict(hit_rows)
        quick_ids: list[int] = []
        if quick_signature:
            if target_project_id is None:
                rows = con.execute("SELECT id FROM media_item WHERE quick_signature=? AND id<>?", (quick_signature, media_id))
            else:
                rows = con.execute("""SELECT m.id FROM media_item m JOIN scan_project_media pm ON pm.media_id=m.id
                    WHERE pm.project_id=? AND pm.is_available=1 AND m.quick_signature=? AND m.id<>?""",
                    (target_project_id, quick_signature, media_id))
            # Unbounded identical-file pairs could overwhelm a browser when
            # thousands of copies are selected. The scanner keeps its original
            # recall policy, while a temporary probe uses the candidate budget.
            quick_ids = [int(row[0]) for row in (
                rows.fetchmany(self.config.image_candidate_limit) if media_id == PROBE_ID else rows)]

        # Exact-signature candidates take priority. Pull additional bucket candidates
        # so same-directory exclusions do not consume the balanced candidate budget.
        ids = list(dict.fromkeys(quick_ids + [candidate for candidate, _hits in hit_rows]))
        candidates: list[ImageCandidate] = []
        quick_id_set = set(quick_ids)
        bucket_candidate_count = 0
        for candidate_id in ids:
            if media_id == PROBE_ID and len(candidates) >= self.config.image_candidate_limit:
                break
            row = con.execute(
                """SELECT f.*,m.quick_signature,m.full_hash,m.width,m.height,m.path FROM image_feature f
                   JOIN media_item m ON m.id=f.media_id WHERE f.media_id=?""", (candidate_id,)).fetchone()
            if not row:
                continue
            path, digest = (candidate_file(con, row, target_project_id, quick_signature)
                            if media_id == PROBE_ID else (Path(row["path"]), row["full_hash"]))
            if (not self.config.compare_same_directory_files and current_path is not None
                    and normalize_path(current_path.parent) == normalize_path(path.parent)):
                continue
            if candidate_id not in quick_id_set:
                if bucket_candidate_count >= self.config.image_candidate_limit:
                    break
                bucket_candidate_count += 1
            exact = full_hash is not None and full_hash == digest
            candidates.append(ImageCandidate(candidate_id, row, score_image(feature, row),
                                              hit_counts.get(candidate_id, 0), exact, path))

        eligible = [candidate for candidate in candidates if not candidate.exact
                    and candidate.score.score >= self.config.image_visually_similar_score]
        eligible.sort(key=lambda candidate: (candidate.score.score + min(candidate.bucket_hits, 8) * 0.012,
                                               candidate.bucket_hits), reverse=True)
        local_ids = {candidate.media_id for candidate in eligible[:self.config.image_local_candidate_limit]}
        prepared_current: PreparedLocalImage | None = None
        results: list[MatchResult] = []
        for candidate in candidates:
            candidate_id, row, score, exact = (candidate.media_id, candidate.row,
                                                candidate.score, candidate.exact)
            local: LocalVerification | None = None
            if (not exact and self.config.local_feature_enabled and current_path is not None
                    and candidate_id in local_ids):
                try:
                    if prepared_current is None:
                        prepared_current = prepare_local_features(current_path, self.config)
                    prepared_candidate = prepare_local_features(candidate.path, self.config)
                    local = verify_prepared_local_features(prepared_current, prepared_candidate, self.config)
                except (OSError, ValueError, cv2.error):
                    local = None
            if exact:
                level, duplicate_type, value = "exact", "byte_identical", 1.0
                evidence = "完整 SHA-256 相同"
            elif local and local.verified:
                value = max(score.score, min(0.98, 0.38 + local.inlier_ratio * 0.18
                                             + local.overlap_ratio * 0.14
                                             + local.content_similarity * 0.30))
                if local.transform_type == "rotation":
                    duplicate_type = "rotated_version"
                elif local.transform_type == "crop_or_border":
                    duplicate_type = "border_added" if (feature.border_flags or row["border_flags"]) else "cropped_version"
                elif local.transform_type == "watermark_or_local_edit":
                    duplicate_type = "watermark_or_local_edit"
                else:
                    duplicate_type = "local_transform"
                level = ("same_source" if local.overlap_ratio >= 0.88 and local.inlier_ratio >= 0.55
                         and local.content_similarity >= 0.72 else "possible_edit")
                evidence = (f"ORB+RANSAC 有效点 {local.inlier_count}/{local.ratio_matches}，"
                            f"内点率 {local.inlier_ratio:.0%}，有效重叠 {local.overlap_ratio:.0%}，"
                            f"内点凸包 {min(local.left_inlier_hull_ratio, local.right_inlier_hull_ratio):.0%}，"
                            f"网格覆盖 {min(local.left_grid_cells, local.right_grid_cells)}/16，"
                            f"主体结构 {local.content_similarity:.0%}，局部差异 {local.watermark_score:.0%}")
                if media_id != PROBE_ID and duplicate_type == "watermark_or_local_edit":
                    con.execute("""UPDATE media_quality SET watermark_score=MAX(watermark_score,?),updated_at=CURRENT_TIMESTAMP
                                   WHERE media_id=?""", (local.watermark_score, media_id))
            elif (local and local.transform_type in {"shared_corner_overlay", "localized_match_only"}
                  and score.score < self.config.image_same_source_score):
                # A localized logo, watermark, face, or object is insufficient when
                # whole-image hashes do not independently support the relationship.
                continue
            elif score.score >= self.config.image_same_source_score and score.phash_distance <= self.config.phash_same_source_distance and score.aspect_delta < 0.08:
                level, duplicate_type, value = "same_source", "recompressed_or_resized", score.score
                evidence = f"感知哈希距离 p={score.phash_distance}, d={score.dhash_distance}；颜色相似度 {score.histogram_score:.2f}"
            elif score.score >= self.config.image_possible_edit_score:
                level, duplicate_type, value = "possible_edit", "crop_border_or_watermark", score.score
                evidence = f"候选分桶命中；感知哈希距离 p={score.phash_distance}；宽高比差异 {score.aspect_delta:.1%}"
            elif score.score >= self.config.image_visually_similar_score:
                level, duplicate_type, value = "visually_similar", "visual_similarity_only", score.score
                evidence = f"仅画面相似，低置信度；综合分数 {score.score:.2f}"
            else:
                continue
            recommended, reason = (recommend_keep(con, media_id, candidate_id, "image")
                                   if media_id != PROBE_ID else (None, None))
            results.append(MatchResult(media_id, candidate_id, level, value, duplicate_type, evidence,
                                       local_inlier_count=local.inlier_count if local else None,
                                       local_inlier_ratio=local.inlier_ratio if local else None,
                                       overlap_ratio=local.overlap_ratio if local else None,
                                       recommendation_media_id=recommended, recommendation_reason=reason))
        return results


def _segment_neighbors(value: int, radius: int) -> list[int]:
    values = [value]
    if radius >= 1:
        values.extend(value ^ (1 << bit) for bit in range(16))
    if radius >= 2:
        values.extend(value ^ (1 << first) ^ (1 << second)
                      for first in range(16) for second in range(first + 1, 16))
    return values
