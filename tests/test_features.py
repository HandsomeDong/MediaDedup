from __future__ import annotations

import io
import shutil
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from mediadedup.features.hashing import hamming
from mediadedup.features.image import extract_image_features
from mediadedup.features.local_image import prepare_local_features
from mediadedup.features.signatures import full_hash, quick_signature


def test_identical_different_names_have_equal_signatures(source_image: Path, tmp_path: Path) -> None:
    copy = tmp_path / "不同文件名.png"; shutil.copyfile(source_image, copy)
    assert quick_signature(source_image) == quick_signature(copy)
    assert full_hash(source_image) == full_hash(copy)


def test_recompression_resize_and_format_conversion(source_image: Path, tmp_path: Path) -> None:
    original = extract_image_features(source_image)
    with Image.open(source_image) as image:
        jpeg = tmp_path / "recompressed.jpg"; image.save(jpeg, quality=72)
        resized = tmp_path / "small.jpg"; image.resize((320, 210)).save(resized, quality=88)
        converted = tmp_path / "converted.webp"; image.save(converted, "WEBP", quality=82)
    for variant in (jpeg, resized, converted):
        feature = extract_image_features(variant)
        assert hamming(original.phash, feature.phash) <= 10


def test_border_and_light_crop_remain_candidates(source_image: Path, tmp_path: Path) -> None:
    original = extract_image_features(source_image)
    with Image.open(source_image) as image:
        border = tmp_path / "border.png"; ImageOps.expand(image, border=28, fill="white").save(border)
        crop = tmp_path / "crop.png"; image.crop((20, 15, image.width - 18, image.height - 12)).save(crop)
    assert hamming(original.phash, extract_image_features(border).phash) <= 22
    assert hamming(original.phash, extract_image_features(crop).phash) <= 22


def test_same_subject_different_composition_not_high_confidence(source_image: Path, tmp_path: Path) -> None:
    with Image.open(source_image) as image:
        different = tmp_path / "different.png"
        canvas = Image.new("RGB", image.size, "#eeeeee")
        canvas.paste(image.crop((130, 80, 390, 340)).resize((160, 160)), (430, 30))
        canvas.save(different)
    distance = hamming(extract_image_features(source_image).phash, extract_image_features(different).phash)
    assert distance > 10


def test_chinese_and_space_path(source_image: Path, tmp_path: Path) -> None:
    directory = tmp_path / "中文 目录"; directory.mkdir()
    target = directory / "图 像.png"; shutil.copyfile(source_image, target)
    assert extract_image_features(target).width == 640


def test_exif_orientation_does_not_require_metadata_reserialization(tmp_path: Path) -> None:
    path = tmp_path / "带方向.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (80, 40), "#52739a").save(path, exif=exif)

    feature = extract_image_features(path)

    assert (feature.width, feature.height) == (40, 80)
    assert feature.is_corrupt is False


def test_truncated_jpeg_uses_recoverable_decoder_and_is_marked_corrupt(tmp_path: Path) -> None:
    encoded = io.BytesIO()
    Image.new("RGB", (96, 64), "#52739a").save(encoded, "JPEG", quality=90)
    path = tmp_path / "尾部截断.jpg"
    path.write_bytes(encoded.getvalue()[:-10])

    feature = extract_image_features(path)

    assert (feature.width, feature.height) == (96, 64)
    assert feature.is_corrupt is True


def test_truncated_jpeg_retries_with_in_memory_eoi_for_strict_opencv(
        tmp_path: Path, monkeypatch) -> None:
    encoded = io.BytesIO()
    Image.new("RGB", (96, 64), "#52739a").save(encoded, "JPEG", quality=90)
    path = tmp_path / "missing-eoi.jpg"
    path.write_bytes(encoded.getvalue()[:-10])
    original_imdecode = cv2.imdecode
    decoded_tails: list[bytes] = []

    def strict_imdecode(buffer: np.ndarray, flags: int):
        raw = buffer.tobytes()
        decoded_tails.append(raw[-2:])
        if not raw.endswith(b"\xff\xd9"):
            return None
        return original_imdecode(buffer, flags)

    monkeypatch.setattr("mediadedup.features.image.cv2.imdecode", strict_imdecode)

    feature = extract_image_features(path)

    assert decoded_tails == [path.read_bytes()[-2:], b"\xff\xd9"]
    assert (feature.width, feature.height) == (96, 64)
    assert feature.is_corrupt is True


def test_local_verification_preparation_recovers_truncated_jpeg(tmp_path: Path, config) -> None:
    encoded = io.BytesIO()
    Image.new("RGB", (96, 64), "#52739a").save(encoded, "JPEG", quality=90)
    path = tmp_path / "truncated-local.jpg"
    path.write_bytes(encoded.getvalue()[:-10])

    prepared = prepare_local_features(path, config.matching)

    assert prepared.gray.shape == (64, 96)


def test_corrupt_image_raises(tmp_path: Path) -> None:
    path = tmp_path / "损坏.jpg"; path.write_bytes(b"not an image")
    import pytest
    with pytest.raises(Exception): extract_image_features(path)
