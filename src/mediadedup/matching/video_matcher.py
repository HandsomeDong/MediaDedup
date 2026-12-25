from __future__ import annotations

import sqlite3
import math
from dataclasses import dataclass
from pathlib import Path

from mediadedup.config import MatchingConfig
from mediadedup.features.hashing import hamming, hash_segments
from mediadedup.features.video import VideoFeatures, unpack_crop_hashes, unpack_timestamps, unpack_u64s
from mediadedup.models import MatchResult
from mediadedup.matching.probe import PROBE_ID, candidate_file
from mediadedup.matching.recommendation import recommend_keep
from mediadedup.platform import normalize_path


@dataclass(slots=True)
class SequenceMatch:
    score: float
    matched: int
    left_range: tuple[int, int] | None
    right_range: tuple[int, int] | None
    coverage_ratio: float = 0.0
    time_scale_ratio: float = 1.0
    average_similarity: float = 0.0
    evaluated_cells: int = 0


def ordered_sequence_match(left_times: list[int], left_hashes: list[int], right_times: list[int],
                           right_hashes: list[int], max_distance: int = 12,
                           max_cells: int = 20_000,
                           left_variants: list[tuple[int, int]] | None = None,
                           right_variants: list[tuple[int, int]] | None = None) -> SequenceMatch:
    """Bounded monotonic weighted alignment with speed/offset estimation."""
    if not left_hashes or not right_hashes:
        return SequenceMatch(0.0, 0, None, None)
    original_left_count, original_right_count = len(left_hashes), len(right_hashes)
    cells = len(left_hashes) * len(right_hashes)
    if cells > max_cells:
        stride = max(2, math.ceil(math.sqrt(cells / max_cells)))
        left_times, left_hashes = left_times[::stride], left_hashes[::stride]
        right_times, right_hashes = right_times[::stride], right_hashes[::stride]
        if left_variants: left_variants = left_variants[::stride]
        if right_variants: right_variants = right_variants[::stride]
    rows, cols = len(left_hashes), len(right_hashes)
    dp = [[0.0] * (cols + 1) for _ in range(rows + 1)]
    choice = [[0] * (cols + 1) for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        for j in range(1, cols + 1):
            distance = _frame_distance(left_hashes, right_hashes, i - 1, j - 1, left_variants, right_variants)
            diagonal = dp[i - 1][j - 1] + (1.0 - distance / 64.0) if distance <= max_distance else -1.0
            if diagonal >= dp[i - 1][j] and diagonal >= dp[i][j - 1]:
                dp[i][j] = diagonal; choice[i][j] = 1
            elif dp[i - 1][j] >= dp[i][j - 1]:
                dp[i][j] = dp[i - 1][j]; choice[i][j] = 2
            else:
                dp[i][j] = dp[i][j - 1]; choice[i][j] = 3
    pairs: list[tuple[int, int]] = []
    i, j = rows, cols
    while i and j:
        if choice[i][j] == 1:
            pairs.append((i - 1, j - 1)); i -= 1; j -= 1
        elif choice[i][j] == 2:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    if not pairs:
        return SequenceMatch(0.0, 0, None, None, evaluated_cells=rows * cols)
    # Reject isolated matches that do not agree with a single offset/speed model.
    if len(pairs) >= 3:
        left_start, right_start = left_times[pairs[0][0]], right_times[pairs[0][1]]
        left_span = left_times[pairs[-1][0]] - left_start
        right_span = right_times[pairs[-1][1]] - right_start
        scale = right_span / left_span if left_span > 0 else 1.0
        tolerance = max(750, int((left_times[-1] - left_times[0]) / max(1, rows - 1) * 1.5))
        filtered = [(li, ri) for li, ri in pairs
                    if abs((right_times[ri] - right_start) - scale * (left_times[li] - left_start)) <= tolerance]
        if len(filtered) >= 2:
            pairs = filtered
    matched = len(pairs)
    distances = [_frame_distance(left_hashes, right_hashes, li, ri, left_variants, right_variants) for li, ri in pairs]
    average_similarity = sum(1.0 - distance / 64.0 for distance in distances) / matched
    coverage_short = matched / min(rows, cols)
    score = min(1.0, coverage_short * 0.72 + average_similarity * 0.28)
    left_span = left_times[pairs[-1][0]] - left_times[pairs[0][0]]
    right_span = right_times[pairs[-1][1]] - right_times[pairs[0][1]]
    time_scale = right_span / left_span if left_span > 0 else 1.0
    return SequenceMatch(score, matched,
                         (left_times[pairs[0][0]], left_times[pairs[-1][0]]),
                         (right_times[pairs[0][1]], right_times[pairs[-1][1]]),
                         coverage_short, time_scale, average_similarity, rows * cols)


def _frame_distance(left: list[int], right: list[int], left_index: int, right_index: int,
                    left_variants: list[tuple[int, int]] | None,
                    right_variants: list[tuple[int, int]] | None) -> int:
    left_values = (left[left_index],) + (left_variants[left_index] if left_variants and left_index < len(left_variants) else ())
    right_values = (right[right_index],) + (right_variants[right_index] if right_variants and right_index < len(right_variants) else ())
    return min(hamming(a, b) for a in left_values for b in right_values)


class VideoMatcher:
    def __init__(self, config: MatchingConfig) -> None:
        self.config = config

    def save_feature(self, con: sqlite3.Connection, media_id: int, feature: VideoFeatures) -> None:
        representatives = feature.pack_hashes(feature.representative_hashes)
        con.execute(
            """INSERT INTO video_feature(media_id,timestamps_blob,phashes_blob,dhashes_blob,colors_blob,
            representative_hashes,has_audio,rotation,feature_version,crop_hashes_blob) VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(media_id) DO UPDATE SET timestamps_blob=excluded.timestamps_blob,phashes_blob=excluded.phashes_blob,
            dhashes_blob=excluded.dhashes_blob,colors_blob=excluded.colors_blob,representative_hashes=excluded.representative_hashes,
            has_audio=excluded.has_audio,rotation=excluded.rotation,feature_version=excluded.feature_version,
            crop_hashes_blob=excluded.crop_hashes_blob,created_at=CURRENT_TIMESTAMP""",
            (media_id, feature.pack_timestamps(), feature.pack_hashes(feature.phashes), feature.pack_hashes(feature.dhashes),
             feature.colors, representatives, int(feature.has_audio), feature.rotation, feature.feature_version,
             feature.pack_crop_hashes()),
        )
        con.execute("DELETE FROM video_hash_bucket WHERE media_id=?", (media_id,))
        buckets = {(segment, value) for hash_value in feature.representative_hashes + feature.representative_variants()
                   for segment, value in hash_segments(hash_value)}
        con.executemany("INSERT INTO video_hash_bucket(media_id,segment_no,segment_value) VALUES (?,?,?)",
                        [(media_id, segment, value) for segment, value in buckets])

    def candidate_ids(self, con: sqlite3.Connection, media_id: int, feature: VideoFeatures, duration_ms: int,
                      target_project_id: int | None = None) -> list[int]:
        terms: list[str] = []
        params: list[int] = []
        for value in feature.representative_hashes + feature.representative_variants():
            for segment, segment_value in hash_segments(value):
                terms.append("(b.segment_no=? AND b.segment_value=?)")
                params.extend((segment, segment_value))
        scope_join = ("JOIN scan_project_media pm ON pm.media_id=b.media_id AND pm.project_id=? AND pm.is_available=1"
                      if target_project_id is not None else "")
        if target_project_id is not None:
            params.insert(0, target_project_id)
        params.extend((media_id, max(duration_ms * 8, duration_ms + 10_000), max(1, duration_ms // 8), self.config.video_candidate_limit))
        query = f"""SELECT b.media_id,COUNT(*) hits FROM video_hash_bucket b JOIN media_item m ON m.id=b.media_id {scope_join}
        WHERE ({' OR '.join(terms)}) AND b.media_id<>? AND m.duration_ms BETWEEN ? AND ?
        GROUP BY b.media_id ORDER BY hits DESC LIMIT ?"""
        # Correct BETWEEN ordering: lower then upper.
        params[-3], params[-2] = params[-2], params[-3]
        return [int(row[0]) for row in con.execute(query, params)]

    def find_matches(self, con: sqlite3.Connection, media_id: int, feature: VideoFeatures,
                     duration_ms: int, quick_signature: bytes | None = None,
                     full_hash: bytes | None = None,
                     target_project_id: int | None = None,
                     current_path: Path | None = None) -> list[MatchResult]:
        ids = self.candidate_ids(con, media_id, feature, duration_ms, target_project_id)
        if quick_signature:
            if target_project_id is None:
                rows = con.execute("SELECT id FROM media_item WHERE quick_signature=? AND id<>?", (quick_signature, media_id))
            else:
                rows = con.execute("""SELECT m.id FROM media_item m JOIN scan_project_media pm ON pm.media_id=m.id
                    WHERE pm.project_id=? AND pm.is_available=1 AND m.quick_signature=? AND m.id<>?""",
                    (target_project_id, quick_signature, media_id))
            if media_id == PROBE_ID:
                # In uploads, prioritize byte matches within the existing budget.
                ids = [int(row[0]) for row in rows.fetchmany(self.config.video_candidate_limit)] + ids
            else:
                ids.extend(int(row[0]) for row in rows)
        results: list[MatchResult] = []
        for candidate_id in list(dict.fromkeys(ids))[:self.config.video_candidate_limit]:
            row = con.execute("""SELECT f.*,m.duration_ms,m.quick_signature,m.full_hash,m.width,m.height,m.bitrate,m.fps,m.path FROM video_feature f
                                 JOIN media_item m ON m.id=f.media_id WHERE media_id=?""", (candidate_id,)).fetchone()
            if not row:
                continue
            path, digest = (candidate_file(con, row, target_project_id, quick_signature)
                            if media_id == PROBE_ID else (Path(row["path"]), row["full_hash"]))
            if (not self.config.compare_same_directory_files and current_path is not None
                    and normalize_path(current_path.parent) == normalize_path(path.parent)):
                continue
            if full_hash is not None and digest == full_hash:
                recommended, reason = (recommend_keep(con, media_id, candidate_id, "video")
                                       if media_id != PROBE_ID else (None, None))
                results.append(MatchResult(media_id, candidate_id, "exact", 1.0, "byte_identical", "完整 SHA-256 相同",
                                           coverage_ratio=1.0, time_scale_ratio=1.0, average_frame_similarity=1.0,
                                           recommendation_media_id=recommended, recommendation_reason=reason))
                continue
            alignment = ordered_sequence_match(feature.timestamps_ms, feature.phashes,
                                               unpack_timestamps(row["timestamps_blob"]), unpack_u64s(row["phashes_blob"]),
                                               self.config.video_frame_distance, self.config.video_alignment_max_cells,
                                               feature.crop_hashes, unpack_crop_hashes(row["crop_hashes_blob"]))
            if alignment.score < self.config.video_min_sequence_ratio:
                continue
            candidate_duration = int(row["duration_ms"] or 0)
            ratio = min(duration_ms, candidate_duration) / max(duration_ms, candidate_duration, 1)
            speed_changed = not (0.98 <= alignment.time_scale_ratio <= 1.02)
            left_start, left_end = alignment.left_range or (0, 0)
            right_start, right_end = alignment.right_range or (0, 0)
            edge_tolerance = 1500
            intro_or_outro_changed = (left_start > edge_tolerance or right_start > edge_tolerance
                                      or duration_ms - left_end > edge_tolerance
                                      or candidate_duration - right_end > edge_tolerance)
            if speed_changed and self.config.video_speed_min <= alignment.time_scale_ratio <= self.config.video_speed_max:
                duplicate_type = "slight_speed_change"
                level = "same_source" if alignment.coverage_ratio > 0.75 else "possible_edit"
            elif ratio > 0.90 and intro_or_outro_changed:
                duplicate_type = "intro_or_outro_added_removed"
                level = "same_source"
            elif ratio > 0.90:
                duplicate_type = "reencoded_or_resized"
                level = "same_source"
            elif ratio > 0.72:
                duplicate_type = "trimmed_intro_or_outro"
                level = "same_source" if alignment.score > 0.78 else "possible_edit"
            else:
                duplicate_type = "clip_inside_longer_video"
                level = "possible_edit"
            evidence = (f"单调序列匹配 {alignment.matched} 帧；覆盖率 {alignment.coverage_ratio:.0%}；"
                        f"时间缩放 {alignment.time_scale_ratio:.3f}；平均帧相似度 {alignment.average_similarity:.0%}；"
                        f"计算单元 {alignment.evaluated_cells}")
            recommended, reason = (recommend_keep(con, media_id, candidate_id, "video")
                                   if media_id != PROBE_ID else (None, None))
            results.append(MatchResult(media_id, candidate_id, level, alignment.score, duplicate_type, evidence,
                                       alignment.left_range, alignment.right_range,
                                       coverage_ratio=alignment.coverage_ratio,
                                       time_scale_ratio=alignment.time_scale_ratio,
                                       average_frame_similarity=alignment.average_similarity,
                                       recommendation_media_id=recommended, recommendation_reason=reason))
        return results
