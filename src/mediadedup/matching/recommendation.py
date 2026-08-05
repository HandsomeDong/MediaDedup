from __future__ import annotations

import math
import sqlite3


def recommend_keep(con: sqlite3.Connection, left_id: int, right_id: int, media_type: str) -> tuple[int | None, str | None]:
    rows = list(con.execute("""SELECT m.*,q.sharpness,q.compression_score,q.black_border_ratio,q.watermark_score,
        q.has_audio,q.reencode_score,q.is_corrupt FROM media_item m LEFT JOIN media_quality q ON q.media_id=m.id
        WHERE m.id IN (?,?)""", (left_id, right_id)))
    if len(rows) != 2:
        return None, None
    scored: list[tuple[float, sqlite3.Row, list[str]]] = []
    max_duration = max(int(row["duration_ms"] or 0) for row in rows) or 1
    for row in rows:
        pixels = max(1, int(row["width"] or 0) * int(row["height"] or 0))
        reasons: list[str] = []
        score = math.log2(pixels) * 0.8
        if media_type == "video":
            score += math.log2(max(1, int(row["bitrate"] or 0))) * 0.18
            score += min(float(row["fps"] or 0), 60) / 60
            score += int(row["duration_ms"] or 0) / max_duration * 2.0
            score += 0.8 if row["has_audio"] else 0
            score -= float(row["reencode_score"] or 0) * 0.8
            reasons.extend([f"分辨率 {row['width']}×{row['height']}", f"码率 {int(row['bitrate'] or 0) // 1000} kbps",
                            f"时长完整度 {int(row['duration_ms'] or 0) / max_duration:.0%}", "包含音频" if row["has_audio"] else "无音频"])
        else:
            score += math.log1p(float(row["sharpness"] or 0)) * 0.7
            score += float(row["compression_score"] or 0)
            reasons.extend([f"分辨率 {row['width']}×{row['height']}", f"清晰度 {float(row['sharpness'] or 0):.0f}"])
        score -= float(row["black_border_ratio"] or 0) * 4
        score -= float(row["watermark_score"] or 0) * 3
        score -= 100 if row["is_corrupt"] else 0
        scored.append((score, row, reasons))
    scored.sort(key=lambda item: item[0], reverse=True)
    if abs(scored[0][0] - scored[1][0]) < 0.15:
        return None, "两者质量指标接近，建议人工选择"
    best = scored[0]
    return int(best[1]["id"]), "；".join(best[2]) + "；综合质量更高"
