"""Dataset format registry.

Supported (single file or inside an archive):
  delimited text  .csv .tsv .tab .txt .dat .psv  (+ .gz/.bz2/.xz compressed)
  spreadsheets    .xlsx .xlsm .xls .ods
  JSON            .json .jsonl .ndjson
  columnar        .parquet .pq .feather .arrow .ipc
  scientific      .h5 .hdf5 .hdf .he5 .npy .npz .mat (v5-v7.3)
  statistics      .sav .zsav .por (SPSS) .dta (Stata) .sas7bdat .xpt (SAS)
  markup          .xml
  cytometry       .fcs
  images          .png .jpg .jpeg .bmp .tif .tiff .gif .webp  (zip/tar of images,
                  class-per-folder or with a labels table; or image arrays in npz/h5/mat)
  archives        .zip .tar .tar.gz .tgz .tar.bz2 .tar.xz

Refused for security: pickle-based formats (.pkl .pickle .joblib .pt .pth .ckpt),
because loading them can execute arbitrary code.
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from app.ml.images import IMAGE_SUFFIXES, ImageSource
from app.ml.storage import (
    SINGLE_COMPRESSION,
    StorageError,
    decompress_single,
    extract_archive,
    full_suffix,
    is_archive,
)

DELIMITED = {".csv", ".tsv", ".tab", ".txt", ".dat", ".psv"}
SPREADSHEET = {".xlsx", ".xlsm", ".xls", ".ods"}
JSON_FORMATS = {".json", ".jsonl", ".ndjson"}
COLUMNAR = {".parquet", ".pq", ".feather", ".arrow", ".ipc"}
HDF5 = {".h5", ".hdf5", ".hdf", ".he5"}
NUMPY = {".npy", ".npz"}
STATS = {".sav", ".zsav", ".por", ".dta", ".sas7bdat", ".xpt"}
OTHER = {".mat", ".xml", ".fcs"}
TABULAR_SUFFIXES = DELIMITED | SPREADSHEET | JSON_FORMATS | COLUMNAR | HDF5 | NUMPY | STATS | OTHER
REFUSED = {
    ".pkl": "pickle", ".pickle": "pickle", ".joblib": "joblib/pickle", ".pt": "PyTorch pickle",
    ".pth": "PyTorch pickle", ".ckpt": "checkpoint pickle", ".dill": "dill pickle",
}
ARCHIVES = {".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz"}

X_NAMES = ("x", "data", "features", "images", "imgs", "inputs", "x_train", "train_x", "xtrain",
           "train_images", "trainx")
Y_NAMES = ("y", "labels", "label", "target", "targets", "classes", "class", "y_train", "train_y",
           "ytrain", "train_labels", "trainy")
X_TEST_NAMES = ("x_test", "test_x", "xtest", "test_images", "testx")
Y_TEST_NAMES = ("y_test", "test_y", "ytest", "test_labels", "testy")
LABEL_COLUMN_HINTS = ("label", "labels", "class", "classes", "target", "category", "phenotype", "stage",
                      "diagnosis", "y", "type", "species", "condition", "group", "outcome")
FILENAME_COLUMN_HINTS = ("filename", "file", "file_name", "image", "image_name", "image_id", "path",
                         "filepath", "img", "name", "id")
SPLIT_NAMES = {"train", "test", "val", "valid", "validation", "training", "testing", "dev", "images",
               "imgs", "data", "dataset"}


class DatasetFormatError(Exception):
    pass


@dataclass
class LoadedDataset:
    kind: str                                 # "tabular" | "image"
    frame: pd.DataFrame | None = None
    images: ImageSource | None = None
    notes: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)


def supported_formats() -> dict:
    return {
        "tabular": sorted(TABULAR_SUFFIXES),
        "images": sorted(IMAGE_SUFFIXES),
        "archives": sorted(ARCHIVES),
        "compressed_single_file": [f"<format>{c}" for c in sorted(SINGLE_COMPRESSION)],
        "refused": REFUSED,
    }


def check_upload_suffix(filename: str) -> str:
    suffix = full_suffix(filename)
    base = Path(filename.lower()).suffix
    if base in REFUSED or suffix in REFUSED:
        raise DatasetFormatError(
            f"'{suffix}' files are {REFUSED.get(base) or REFUSED.get(suffix)} files and are refused because "
            "loading them can execute arbitrary code. Export the data to CSV, Parquet, NPZ or HDF5 instead.")
    inner = suffix
    if suffix not in ARCHIVES and base in SINGLE_COMPRESSION:
        inner = Path(filename.lower()[: -len(base)]).suffix
    if suffix in ARCHIVES or inner in TABULAR_SUFFIXES or inner in IMAGE_SUFFIXES:
        if inner in IMAGE_SUFFIXES and suffix not in ARCHIVES:
            raise DatasetFormatError("a single image is not a dataset: upload a .zip/.tar of images "
                                     "(one folder per class, or with a labels CSV)")
        return suffix
    raise DatasetFormatError(
        f"unsupported file type '{suffix or '(none)'}'. Supported: "
        + ", ".join(sorted(TABULAR_SUFFIXES | ARCHIVES)) + " and zipped image folders.")


# ---- entry point --------------------------------------------------------------------------
def load_dataset(path: Path, work_dir: Path, max_bytes: int, max_members: int) -> LoadedDataset:
    suffix = full_suffix(path.name)
    if is_archive(suffix):
        files = extract_archive(path, work_dir / "extracted", max_bytes, max_members)
        return _from_file_collection(files, work_dir / "extracted")
    base = Path(path.name.lower()).suffix
    if base in SINGLE_COMPRESSION:
        path = decompress_single(path, work_dir, max_bytes)
    return LoadedDataset(kind="tabular", frame=read_table(path), source_files=[path.name])


class _ImageArrayResult(Exception):
    """Raised internally when an array container holds an image stack."""

    def __init__(self, source: ImageSource, notes: list[str]):
        self.source = source
        self.notes = notes


def load_dataset_safe(path: Path, work_dir: Path, max_bytes: int, max_members: int) -> LoadedDataset:
    try:
        return load_dataset(path, work_dir, max_bytes, max_members)
    except _ImageArrayResult as img:
        return LoadedDataset(kind="image", images=img.source, notes=img.notes, source_files=[path.name])
    except (StorageError, DatasetFormatError):
        raise
    except Exception as exc:
        raise DatasetFormatError(f"could not read {path.name}: {type(exc).__name__}: {exc}") from exc


# ---- archives / folders --------------------------------------------------------------------
def _from_file_collection(files: list[Path], root: Path) -> LoadedDataset:
    images = [f for f in files if f.suffix.lower() in IMAGE_SUFFIXES]
    tables = [f for f in files if full_suffix(f.name) in TABULAR_SUFFIXES
              or (Path(f.name.lower()).suffix in SINGLE_COMPRESSION)]
    refused = [f.name for f in files if f.suffix.lower() in REFUSED]
    notes: list[str] = []
    if refused:
        notes.append(f"ignored {len(refused)} pickle-based file(s) for security: {', '.join(refused[:5])}")
    if images:
        return _image_collection(images, tables, root, notes)
    if not tables:
        raise DatasetFormatError("archive contains no supported data files")
    frames: list[tuple[Path, pd.DataFrame]] = []
    for t in tables:
        try:
            p = t
            if Path(t.name.lower()).suffix in SINGLE_COMPRESSION:
                p = decompress_single(t, t.parent, 1 << 34)
            frames.append((t, read_table(p)))
        except _ImageArrayResult as img:
            return LoadedDataset(kind="image", images=img.source, notes=notes + img.notes,
                                 source_files=[t.name])
        except Exception as exc:
            notes.append(f"skipped {t.name}: {exc}")
    if not frames:
        raise DatasetFormatError("no table in the archive could be read; " + "; ".join(notes))
    if len(frames) == 1:
        path, df = frames[0]
        return LoadedDataset(kind="tabular", frame=df, notes=notes, source_files=[_rel(path, root)])
    signature = Counter(tuple(df.columns) for _, df in frames)
    common, _ = signature.most_common(1)[0]
    chosen = [(p, df) for p, df in frames if tuple(df.columns) == common]
    skipped = [p.name for p, df in frames if tuple(df.columns) != common]
    combined = pd.concat([df.assign(__source_file=_rel(p, root)) for p, df in chosen], ignore_index=True)
    notes.append(f"combined {len(chosen)} tables with identical columns (column __source_file records origin)")
    if skipped:
        notes.append(f"ignored tables with different columns: {', '.join(skipped[:10])}")
    return LoadedDataset(kind="tabular", frame=combined, notes=notes,
                         source_files=[_rel(p, root) for p, _ in chosen])


def _rel(p: Path, root: Path) -> str:
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.name


def _image_collection(images: list[Path], tables: list[Path], root: Path, notes: list[str]) -> LoadedDataset:
    images = sorted(images)
    names = [_rel(p, root) for p in images]
    source = ImageSource(names=names, paths=images)
    # 1) labels table that references the image file names
    by_base: dict[str, int] = {}
    for i, p in enumerate(images):
        by_base.setdefault(p.name.lower(), i)
        by_base.setdefault(p.stem.lower(), i)
    for t in tables:
        try:
            df = read_table(t)
        except Exception:
            continue
        match_col, best = None, 0.0
        for col in df.columns:
            vals = df[col].dropna().astype(str).map(lambda s: Path(s.replace("\\", "/")).name.lower())
            if vals.empty:
                continue
            hits = vals.map(lambda s: s in by_base or Path(s).stem in by_base).mean()
            if hits > best:
                match_col, best = col, float(hits)
        if match_col is None or best < 0.5:
            continue
        label_cols = [c for c in df.columns if c != match_col]
        if not label_cols:
            continue
        table: dict[str, list[str | None]] = {c: [None] * len(images) for c in label_cols}
        for _, row in df.iterrows():
            key = Path(str(row[match_col]).replace("\\", "/")).name.lower()
            idx = by_base.get(key, by_base.get(Path(key).stem))
            if idx is None:
                continue
            for c in label_cols:
                v = row[c]
                table[c][idx] = None if pd.isna(v) else str(v)
        default = _pick_label_column(label_cols)
        keep = [i for i in range(len(images)) if table[default][i] is not None]
        if len(keep) < len(images):
            notes.append(f"{len(images) - len(keep)} image(s) had no entry in {t.name} and were excluded")
        source = ImageSource(names=[names[i] for i in keep], paths=[images[i] for i in keep],
                             labels=[table[default][i] for i in keep], label_source=f"table:{t.name}:{default}",
                             label_table={c: [table[c][i] or "" for i in keep] for c in label_cols})
        notes.append(f"labels read from {t.name} (filename column '{match_col}', label column '{default}')")
        return LoadedDataset(kind="image", images=source, notes=notes, source_files=[t.name])
    # 2) folder names
    level = _label_folder_level(images, root)
    if level is not None:
        labels = [p.relative_to(root).parts[-1 - level] for p in images]
        source.labels = labels
        source.label_source = f"folder (level {level})"
        notes.append(f"labels taken from folder names ({len(set(labels))} classes)")
    else:
        notes.append("no labels found (no class folders or labels table): only unsupervised clustering is available")
    return LoadedDataset(kind="image", images=source, notes=notes)


def _pick_label_column(cols: list[str]) -> str:
    lower = {c.lower(): c for c in cols}
    for hint in LABEL_COLUMN_HINTS:
        if hint in lower:
            return lower[hint]
    return cols[0]


def _label_folder_level(images: list[Path], root: Path) -> int | None:
    n = len(images)
    for level in (1, 2, 3):
        values = []
        for p in images:
            parts = p.relative_to(root).parts
            if len(parts) <= level:
                values = []
                break
            values.append(parts[-1 - level])
        if not values:
            return None
        distinct = set(values)
        if {v.lower() for v in distinct} <= SPLIT_NAMES:
            continue
        if 2 <= len(distinct) <= max(2, n // 2):
            return level
    return None


# ---- single-file readers ---------------------------------------------------------------------
def read_table(path: Path) -> pd.DataFrame:
    s = full_suffix(path.name)
    if s in DELIMITED:
        return _read_delimited(path, s)
    if s in SPREADSHEET:
        sheets = pd.read_excel(path, sheet_name=None)
        for name, df in sheets.items():
            if not df.empty:
                return df
        raise DatasetFormatError("all sheets are empty")
    if s == ".json":
        return _read_json(path)
    if s in (".jsonl", ".ndjson"):
        return pd.read_json(path, lines=True)
    if s in (".parquet", ".pq"):
        return pd.read_parquet(path)
    if s == ".feather":
        return pd.read_feather(path)
    if s in (".arrow", ".ipc"):
        import pyarrow as pa
        import pyarrow.ipc as ipc

        with pa.memory_map(str(path), "r") as src:
            try:
                return ipc.open_file(src).read_all().to_pandas()
            except pa.ArrowInvalid:
                src.seek(0)
                return ipc.open_stream(src).read_all().to_pandas()
    if s in HDF5:
        return _arrays_to_frame(_read_hdf5(path), path.name)
    if s == ".npy":
        return _arrays_to_frame({path.stem: np.load(path, allow_pickle=False)}, path.name)
    if s == ".npz":
        with np.load(path, allow_pickle=False) as z:
            return _arrays_to_frame({k: z[k] for k in z.files}, path.name)
    if s == ".mat":
        return _arrays_to_frame(_read_mat(path), path.name)
    if s in (".sav", ".zsav"):
        import pyreadstat

        return pyreadstat.read_sav(str(path))[0]
    if s == ".por":
        import pyreadstat

        return pyreadstat.read_por(str(path))[0]
    if s == ".dta":
        return pd.read_stata(path)
    if s == ".sas7bdat":
        import pyreadstat

        return pyreadstat.read_sas7bdat(str(path))[0]
    if s == ".xpt":
        import pyreadstat

        return pyreadstat.read_xport(str(path))[0]
    if s == ".xml":
        return pd.read_xml(path)
    if s == ".fcs":
        return _read_fcs(path)
    raise DatasetFormatError(f"unsupported format '{s}'")


def _read_delimited(path: Path, suffix: str) -> pd.DataFrame:
    raw = path.read_bytes()[:65536]
    encoding = "utf-8-sig"
    try:
        sample = raw.decode(encoding)
    except UnicodeDecodeError:
        encoding = "latin-1"
        sample = raw.decode(encoding)
    if suffix in (".tsv", ".tab"):
        sep = "\t"
    elif suffix == ".psv":
        sep = "|"
    else:
        try:
            sep = csv.Sniffer().sniff(sample, delimiters=",;\t| ").delimiter
        except csv.Error:
            sep = ","
    if sep == " ":
        return pd.read_csv(path, sep=r"\s+", encoding=encoding, engine="python")
    return pd.read_csv(path, sep=sep, encoding=encoding, low_memory=False)


def _read_json(path: Path) -> pd.DataFrame:
    text = path.read_text(encoding="utf-8-sig")
    data = json.loads(text)
    if isinstance(data, list):
        return pd.json_normalize(data) if data and isinstance(data[0], dict) else pd.DataFrame({"value": data})
    if isinstance(data, dict):
        for key in ("data", "records", "rows", "items", "samples", "results"):
            if isinstance(data.get(key), list):
                return pd.json_normalize(data[key])
        lists = {k: v for k, v in data.items() if isinstance(v, list)}
        if lists and len({len(v) for v in lists.values()}) == 1:
            return pd.DataFrame(lists)
        try:
            return pd.read_json(io.StringIO(text))
        except ValueError:
            return pd.json_normalize(data)
    raise DatasetFormatError("JSON must contain a list of records or a table-like object")


def _read_hdf5(path: Path) -> dict[str, np.ndarray]:
    import h5py

    arrays: dict[str, np.ndarray] = {}
    with h5py.File(path, "r") as f:
        def visit(name, obj):
            if isinstance(obj, h5py.Dataset) and obj.dtype.kind in "biufSUO" and obj.size > 0:
                if obj.nbytes > 4 * 1024**3:
                    raise DatasetFormatError(f"HDF5 dataset '{name}' is larger than 4 GB")
                arr = obj[()]
                if arr.dtype.kind == "O":
                    arr = np.array([a.decode() if isinstance(a, bytes) else str(a) for a in np.ravel(arr)])
                elif arr.dtype.kind == "S":
                    arr = arr.astype(str)
                arrays[name] = arr
        f.visititems(visit)
    if not arrays:
        raise DatasetFormatError("HDF5 file contains no numeric or string datasets")
    return arrays


def _read_mat(path: Path) -> dict[str, np.ndarray]:
    from scipy.io import loadmat

    try:
        raw = loadmat(path, squeeze_me=False)
    except NotImplementedError:   # MATLAB v7.3 = HDF5
        arrays = _read_hdf5(path)
        return {k: np.transpose(v) if v.ndim >= 2 else v for k, v in arrays.items()}
    out: dict[str, np.ndarray] = {}
    for k, v in raw.items():
        if k.startswith("__") or not isinstance(v, np.ndarray):
            continue
        if v.dtype.kind == "O":
            try:
                v = np.array([str(np.squeeze(x)) for x in np.ravel(v)])
            except Exception:
                continue
        elif v.dtype.kind in "U":
            v = np.char.strip(v)
        out[k] = v
    if not out:
        raise DatasetFormatError("MAT file contains no usable arrays")
    return out


def _read_fcs(path: Path) -> pd.DataFrame:
    import flowio

    fd = flowio.FlowData(str(path))
    n_ch = fd.channel_count
    events = np.reshape(np.asarray(fd.events, dtype=float), (-1, n_ch))
    names = []
    for i in range(1, n_ch + 1):
        ch = fd.channels.get(str(i), {}) if isinstance(fd.channels, dict) else {}
        names.append(ch.get("pns") or ch.get("pnn") or f"ch{i}")
    seen: Counter = Counter()
    unique = []
    for n in names:
        seen[n] += 1
        unique.append(n if seen[n] == 1 else f"{n}_{seen[n]}")
    return pd.DataFrame(events, columns=unique)


# ---- array containers --------------------------------------------------------------------------
def _find(arrays: dict[str, np.ndarray], names: tuple[str, ...]) -> str | None:
    lookup = {k.split("/")[-1].lower(): k for k in arrays}
    for n in names:
        if n in lookup:
            return lookup[n]
    return None


def _labels_1d(y: np.ndarray) -> np.ndarray:
    y = np.asarray(y)
    if y.ndim == 2 and 1 in y.shape:
        y = y.ravel()
    elif y.ndim == 2 and y.dtype.kind in "biuf" and set(np.unique(y)).issubset({0, 1}):
        y = np.argmax(y, axis=1)   # one-hot
    return np.ravel(y)


def _arrays_to_frame(arrays: dict[str, np.ndarray], filename: str) -> pd.DataFrame:
    xk, yk = _find(arrays, X_NAMES), _find(arrays, Y_NAMES)
    xtk, ytk = _find(arrays, X_TEST_NAMES), _find(arrays, Y_TEST_NAMES)
    notes: list[str] = []
    if xk is None:
        candidates = [k for k, v in arrays.items() if v.ndim >= 2 and v.dtype.kind in "biuf"]
        if len(candidates) == 1:
            xk = candidates[0]
    if xk is not None:
        X = np.asarray(arrays[xk])
        y = _labels_1d(arrays[yk]) if yk is not None else None
        if xtk is not None and arrays[xtk].shape[1:] == X.shape[1:]:
            X = np.concatenate([X, arrays[xtk]])
            if y is not None and ytk is not None:
                y = np.concatenate([y, _labels_1d(arrays[ytk])])
            notes.append(f"combined '{xk}' and '{xtk}' (a fresh train/test split is made during training)")
        if y is not None and len(y) != len(X):
            notes.append(f"label array '{yk}' length {len(y)} != {len(X)} samples; labels ignored")
            y = None
        if X.ndim in (3, 4):
            labels = [str(v) for v in y] if y is not None else None
            src = ImageSource(names=[f"{xk}[{i}]" for i in range(len(X))], array=X, labels=labels,
                              label_source=f"array:{yk}" if labels else None)
            notes.append(f"'{xk}' is an image stack {X.shape}; image features will be extracted")
            raise _ImageArrayResult(src, notes)
        if X.ndim == 1:
            X = X[:, None]
        if X.ndim != 2:
            raise DatasetFormatError(f"array '{xk}' has unsupported shape {X.shape}")
        if X.dtype.names:
            df = pd.DataFrame(X)
        else:
            df = pd.DataFrame(X, columns=[f"f{i}" for i in range(X.shape[1])])
        if y is not None:
            df["target"] = y
        return df
    # several 1-D arrays of equal length -> columns
    one_d = {k.split("/")[-1]: np.ravel(v) for k, v in arrays.items() if np.squeeze(v).ndim <= 1}
    lengths = Counter(len(v) for v in one_d.values())
    if lengths:
        length, _ = lengths.most_common(1)[0]
        cols = {k: v for k, v in one_d.items() if len(v) == length}
        if len(cols) >= 2 and length > 1:
            return pd.DataFrame(cols)
    if len(arrays) == 1:
        (k, v), = arrays.items()
        if v.dtype.names:
            return pd.DataFrame(v)
    raise DatasetFormatError(
        f"could not interpret arrays in {filename}: {', '.join(f'{k}{arrays[k].shape}' for k in list(arrays)[:8])}. "
        "Name the feature array 'X' and the label array 'y'.")
