"""Dataset profiling and column-role inference (shared with training)."""

from __future__ import annotations

import math
import warnings
from collections import Counter
from datetime import date, datetime

import numpy as np
import pandas as pd
from pandas.api import types as pdt

from app.ml.images import ImageSource
from app.ml.loaders import LABEL_COLUMN_HINTS

ROLES = ("numeric", "categorical", "text", "datetime", "id", "constant", "empty")


def to_jsonable(v):
    if v is None:
        return None
    if isinstance(v, (np.generic,)):
        v = v.item()
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace")
    if isinstance(v, (int, bool, str)):
        return v
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return str(v)


def infer_role(s: pd.Series) -> str:
    non_null = s.dropna()
    n = len(non_null)
    if n == 0:
        return "empty"
    if pdt.is_bool_dtype(s):
        return "categorical"
    nunique = int(non_null.nunique())
    if nunique == 1:
        return "constant"
    if pdt.is_datetime64_any_dtype(s):
        return "datetime"
    if pdt.is_numeric_dtype(s):
        name = str(s.name).lower()
        if pdt.is_integer_dtype(s) and nunique == n and n > 50 and (
            name == "id" or name.endswith("_id") or name.startswith("id_") or non_null.is_monotonic_increasing
        ):
            return "id"
        return "numeric"
    # strings / objects / categories
    as_str = non_null.astype(str)
    sample = as_str.sample(min(200, n), random_state=0) if n > 200 else as_str
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parsed = pd.to_datetime(sample, errors="coerce", format="mixed")
    if parsed.notna().mean() >= 0.9 and sample.str.len().mean() >= 6 and not sample.str.fullmatch(r"-?\d+(\.\d+)?").all():
        return "datetime"
    numeric = pd.to_numeric(sample, errors="coerce")
    if numeric.notna().mean() >= 0.98:
        return "numeric"
    avg_len = float(sample.str.len().mean())
    spaced = float(sample.str.contains(" ").mean())
    if avg_len > 30 and spaced > 0.5:
        return "text"
    if nunique <= max(50, int(0.05 * n)):
        return "categorical"
    if spaced > 0.5:
        return "text"
    if nunique / n > 0.9:
        return "id"
    return "categorical"


def suggest_target(df: pd.DataFrame, roles: dict[str, str]) -> str | None:
    lower = {str(c).lower(): c for c in df.columns}
    for hint in LABEL_COLUMN_HINTS:
        if hint in lower and roles.get(lower[hint]) not in ("empty", "constant", "id"):
            return lower[hint]
    for c in df.columns:
        lc = str(c).lower()
        if any(h in lc for h in ("label", "class", "target", "phenotype", "diagnosis", "outcome")):
            if roles.get(c) not in ("empty", "constant", "id", "text"):
                return c
    last = df.columns[-1]
    if roles.get(last) == "categorical" and 2 <= df[last].nunique() <= 50:
        return last
    return None


def profile_frame(df: pd.DataFrame, preview_rows: int = 20) -> dict:
    roles = {c: infer_role(df[c]) for c in df.columns}
    columns = []
    for c in df.columns:
        s = df[c]
        non_null = s.dropna()
        info = {
            "name": str(c), "dtype": str(s.dtype), "role": roles[c],
            "missing": int(s.isna().sum()), "missing_pct": float(s.isna().mean()) if len(s) else 0.0,
            "unique": int(non_null.nunique()),
            "sample_values": [to_jsonable(v) for v in non_null.head(5).tolist()],
        }
        if roles[c] == "numeric":
            num = pd.to_numeric(non_null, errors="coerce").dropna()
            if len(num):
                info.update({"min": to_jsonable(num.min()), "max": to_jsonable(num.max()),
                             "mean": to_jsonable(num.mean()), "std": to_jsonable(num.std())})
        if roles[c] in ("categorical", "text", "id") or info["unique"] <= 50:
            info["top_values"] = [{"value": to_jsonable(k), "count": int(v)}
                                  for k, v in non_null.astype(str).value_counts().head(10).items()]
        columns.append(info)
    preview = [{str(k): to_jsonable(v) for k, v in row.items()} for row in df.head(preview_rows).to_dict("records")]
    target = suggest_target(df, roles)
    return {
        "kind": "tabular", "rows": int(len(df)), "columns": columns, "column_count": int(df.shape[1]),
        "suggested_target": str(target) if target is not None else None, "preview": preview,
        "duplicate_rows": int(df.duplicated().sum()) if len(df) <= 500_000 else None,
    }


def profile_images(src: ImageSource, sample: int = 25) -> dict:
    counts = Counter(src.labels) if src.labels else {}
    dims: Counter = Counter()
    errors: list[str] = []
    for i in range(min(sample, len(src))):
        try:
            img = src.load(i)
            dims[f"{img.shape[1]}x{img.shape[0]}"] += 1
        except Exception as exc:
            errors.append(str(exc))
    fmt = Counter(p.suffix.lower() for p in src.paths) if src.paths else {"array": len(src)}
    return {
        "kind": "image", "rows": len(src), "images": len(src), "labeled": bool(src.labels),
        "label_source": src.label_source, "classes": {str(k): int(v) for k, v in sorted(counts.items())},
        "label_columns": sorted(src.label_table.keys()), "sample_dimensions": dict(dims),
        "formats": dict(fmt), "sample_errors": errors[:10],
        "suggested_target": "label" if src.labels else None,
        "preview": [{"name": n, "label": (src.labels[i] if src.labels else None)}
                    for i, n in enumerate(src.names[:20])],
    }
