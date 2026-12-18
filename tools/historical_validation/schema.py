"""Parquet metadata inspection and strict schema/timezone validation."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from tools.historical_validation import IST_OFFSET_SECONDS, REQUIRED_COLUMNS, TIMESTAMP_COLUMNS

VALID_IST_TZ_NAMES = frozenset({"+05:30", "Asia/Kolkata", "Asia/Calcutta", "IST"})


def is_ist_tz_string(tz_name: Optional[str]) -> bool:
    """Return True strictly when `tz_name` denotes IST (+05:30). Naive (None) is rejected."""
    if not tz_name or not isinstance(tz_name, str):
        return False
    cleaned = tz_name.strip()
    if cleaned in VALID_IST_TZ_NAMES:
        return True
    try:
        zi = ZoneInfo(cleaned)
        sample = datetime(2026, 11, 1, 12, 0, tzinfo=zi)
        off = sample.utcoffset()
        return off is not None and int(off.total_seconds()) == IST_OFFSET_SECONDS
    except Exception:
        return False


def inspect_parquet_metadata(path: Path) -> Dict[str, Any]:
    """Read Parquet footer metadata without loading row payloads."""
    pf = pq.ParquetFile(path)
    meta = pf.metadata
    schema = pf.schema_arrow
    columns = []
    for field in schema:
        columns.append({
            "name": field.name,
            "type": str(field.type),
            "nullable": bool(field.nullable),
            "tz": field.type.tz if pa.types.is_timestamp(field.type) else None,
        })
    return {
        "path": str(path),
        "num_rows": int(meta.num_rows),
        "num_row_groups": int(meta.num_row_groups),
        "num_columns": int(meta.num_columns),
        "serialized_size_bytes": int(meta.serialized_size),
        "file_size_bytes": int(path.stat().st_size),
        "columns": columns,
    }


def _is_string_like(arrow_type: pa.DataType) -> bool:
    """Return True for Arrow string types, including dictionary-encoded strings (preserving leading zeros)."""
    if pa.types.is_string(arrow_type) or pa.types.is_large_string(arrow_type):
        return True
    if hasattr(pa.types, "is_string_view") and pa.types.is_string_view(arrow_type):
        return True
    if pa.types.is_dictionary(arrow_type):
        return _is_string_like(arrow_type.value_type)
    return False


def validate_arrow_schema(schema: pa.Schema) -> Tuple[bool, List[str]]:
    """Validate required columns, string `train_number`, and strict IST timestamp types."""
    errors: List[str] = []
    names = set(schema.names)
    missing = [c for c in REQUIRED_COLUMNS if c not in names]
    if missing:
        errors.append(f"Missing required columns: {', '.join(missing)}")

    if "train_number" in names:
        t_type = schema.field("train_number").type
        if not _is_string_like(t_type):
            errors.append(
                f"train_number must be a string type to preserve leading zeros, got {t_type}"
            )

    if "station_code" in names:
        s_type = schema.field("station_code").type
        if not _is_string_like(s_type):
            errors.append(f"station_code must be a string type, got {s_type}")

    for col in TIMESTAMP_COLUMNS:
        if col not in names:
            continue
        f_type = schema.field(col).type
        if not pa.types.is_timestamp(f_type):
            errors.append(f"{col} must be a timestamp type, got {f_type}")
            continue
        if f_type.tz is None:
            errors.append(f"{col} is a naive timestamp (tz=None); explicit IST (+05:30) is required")
        elif not is_ist_tz_string(f_type.tz):
            errors.append(f"{col} has timezone {f_type.tz!r}; expected IST (+05:30)")

    return len(errors) == 0, errors
