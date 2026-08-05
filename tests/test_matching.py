from __future__ import annotations

from pathlib import Path

from mediadedup.config import MatchingConfig
from mediadedup.features.hashing import u64_blob
from mediadedup.features.image import extract_image_features
from mediadedup.features.local_image import LocalVerification
from mediadedup.matching.image_matcher import ImageMatcher
from mediadedup.matching.video_matcher import ordered_sequence_match


def test_ordered_video_sequence_matches_trim_and_inner_clip() -> None:
    hashes = [index * 0x0101010101010101 for index in range(20)]
    times = [index * 1000 for index in range(20)]
    trimmed = ordered_sequence_match(times, hashes, times[2:18], hashes[2:18], max_distance=0)
    clip = ordered_sequence_match(times, hashes, times[7:12], hashes[7:12], max_distance=0)
    assert trimmed.matched == 16 and trimmed.score > 0.85
    assert clip.matched == 5 and clip.score > 0.80
    assert clip.left_range == (7000, 11000)


def test_sequence_requires_time_order() -> None:
    hashes = list(range(12)); times = list(range(12))
    reversed_match = ordered_sequence_match(times, hashes, times, list(reversed(hashes)), max_distance=0)
    assert reversed_match.matched == 1


def test_candidate_lookup_is_bounded_with_100k_records(database, source_image: Path) -> None:
    feature = extract_image_features(source_image); matcher = ImageMatcher(MatchingConfig(image_candidate_limit=75))
    with database.connect() as con:
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("BEGIN")
        rows = []
        for media_id in range(1, 100_001):
            # Only a small bucket population collides; lookup uses the covering index.
            rows.append((media_id, "p", 0, media_id % 65536))
        con.executemany("INSERT INTO image_hash_bucket(media_id,hash_kind,segment_no,segment_value) VALUES (?,?,?,?)", rows)
        con.commit()
        plan = list(con.execute("EXPLAIN QUERY PLAN SELECT media_id FROM image_hash_bucket WHERE hash_kind='p' AND segment_no=0 AND segment_value=1"))
        ids = matcher.candidate_ids(con, 100_001, feature)
    assert len(ids) <= 75
    assert any("idx_image_bucket_lookup" in row[3] for row in plan)


def test_balanced_matcher_reuses_current_orb_and_caps_local_candidates(
        database, source_image: Path, monkeypatch) -> None:
    feature = extract_image_features(source_image)
    config = MatchingConfig(image_candidate_limit=25, image_local_candidate_limit=5,
                            compare_same_directory_files=True)
    matcher = ImageMatcher(config)
    with database.transaction() as con:
        for media_id in [100, *range(1, 26)]:
            path = source_image if media_id == 100 else source_image.parent / f"candidate-{media_id}.png"
            con.execute("""INSERT INTO media_item(id,path,normalized_path,media_type,extension,file_size,
                modified_time_ns,created_time_ns,scan_status) VALUES (?,?,?,?,?,?,?,?,?)""",
                (media_id, str(path), str(path).lower(), "image", ".png", 1, 1, 1, "featured"))
            con.execute("""INSERT INTO image_feature(media_id,phash,dhash,ahash,aspect_ratio,color_histogram,
                border_flags,feature_version) VALUES (?,?,?,?,?,?,?,?)""",
                (media_id, u64_blob(feature.phash), u64_blob(feature.dhash), u64_blob(feature.ahash),
                 feature.aspect_ratio, feature.color_histogram, feature.border_flags, feature.feature_version))

    monkeypatch.setattr(ImageMatcher, "candidate_hits",
                        lambda self, con, media_id, feature, target_project_id=None, limit=None:
                        [(candidate_id, 4) for candidate_id in range(1, 26)])
    prepared: list[Path] = []
    monkeypatch.setattr("mediadedup.matching.image_matcher.prepare_local_features",
                        lambda path, _config: prepared.append(Path(path)) or object())
    empty = LocalVerification(False, 0, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
                              "insufficient_features")
    monkeypatch.setattr("mediadedup.matching.image_matcher.verify_prepared_local_features",
                        lambda _left, _right, _config: empty)
    with database.connect() as con:
        results = matcher.find_matches(con, 100, feature, current_path=source_image)
    assert len(results) == 25
    assert prepared.count(source_image) == 1
    assert len(prepared) == 1 + config.image_local_candidate_limit
