from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageOps

from mediadedup.features.hashing import hamming
from mediadedup.features.image import extract_image_features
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


def test_corrupt_image_raises(tmp_path: Path) -> None:
    path = tmp_path / "损坏.jpg"; path.write_bytes(b"not an image")
    import pytest
    with pytest.raises(Exception): extract_image_features(path)

