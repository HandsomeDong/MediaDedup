from __future__ import annotations

from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Mapping


def to_dict(value: Any) -> dict[str, Any]:
    """Convert rows/dataclasses to a JSON-safe dictionary at the UI boundary."""
    if is_dataclass(value):
        data = asdict(value)
    elif isinstance(value, Mapping) or hasattr(value, "keys"):
        data = {key: value[key] for key in value.keys()}
    else:
        raise TypeError(f"无法转换为 DTO：{type(value)!r}")
    return {key: _json_value(item) for key, item in data.items()}


def _json_value(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, tuple):
        return list(value)
    return value
