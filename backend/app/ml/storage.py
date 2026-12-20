"""Safe file handling for uploaded datasets.

* filenames are reduced to a safe basename
* archives are extracted member-by-member (no extractall): absolute paths, '..',
  symlinks and device files are refused; total size and member count are capped
"""

from __future__ import annotations

import bz2
import gzip
import lzma
import re
import shutil
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar", ".zip")
SINGLE_COMPRESSION = {".gz": gzip.open, ".bz2": bz2.open, ".xz": lzma.open}
JUNK_PARTS = {"__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini"}
CHUNK = 1024 * 1024


class StorageError(Exception):
    pass


def safe_filename(name: str | None) -> str:
    base = PurePosixPath((name or "upload").replace("\\", "/")).name
    base = re.sub(r"[^A-Za-z0-9._\- ]+", "_", base).strip(" .")
    return (base or "upload")[:180]


def full_suffix(name: str) -> str:
    """Lower-case suffix including double extensions such as .tar.gz or .csv.gz."""
    lower = name.lower()
    for s in ARCHIVE_SUFFIXES:
        if lower.endswith(s):
            return s
    p = PurePosixPath(lower)
    if p.suffix in SINGLE_COMPRESSION and len(p.suffixes) >= 2:
        return "".join(p.suffixes[-2:])
    return p.suffix


def is_archive(suffix: str) -> bool:
    return suffix in ARCHIVE_SUFFIXES


def _check_member_name(name: str) -> PurePosixPath | None:
    p = PurePosixPath(name.replace("\\", "/"))
    if p.is_absolute() or any(part == ".." for part in p.parts) or re.match(r"^[A-Za-z]:", name):
        raise StorageError(f"archive member has an unsafe path: {name!r}")
    if any(part in JUNK_PARTS or part.startswith("._") for part in p.parts):
        return None
    return p


def _copy_limited(src, dst_path: Path, budget: list[int]) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with open(dst_path, "wb") as out:
        while True:
            chunk = src.read(CHUNK)
            if not chunk:
                break
            budget[0] -= len(chunk)
            if budget[0] < 0:
                raise StorageError("archive expands beyond the configured size limit")
            out.write(chunk)


def extract_archive(path: Path, dest: Path, max_bytes: int, max_members: int) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    budget = [max_bytes]
    files: list[Path] = []
    suffix = full_suffix(path.name)
    try:
        if suffix == ".zip":
            with zipfile.ZipFile(path) as zf:
                infos = [i for i in zf.infolist() if not i.is_dir()]
                if len(infos) > max_members:
                    raise StorageError(f"archive has {len(infos)} files (limit {max_members})")
                if sum(i.file_size for i in infos) > max_bytes:
                    raise StorageError("archive expands beyond the configured size limit")
                for info in infos:
                    rel = _check_member_name(info.filename)
                    if rel is None:
                        continue
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        continue  # symlink
                    target = dest.joinpath(*rel.parts)
                    with zf.open(info) as src:
                        _copy_limited(src, target, budget)
                    files.append(target)
        else:
            with tarfile.open(path, "r:*") as tf:
                members = [m for m in tf.getmembers() if m.isfile()]
                if len(members) > max_members:
                    raise StorageError(f"archive has {len(members)} files (limit {max_members})")
                for m in members:
                    rel = _check_member_name(m.name)
                    if rel is None:
                        continue
                    src = tf.extractfile(m)
                    if src is None:
                        continue
                    target = dest.joinpath(*rel.parts)
                    with src:
                        _copy_limited(src, target, budget)
                    files.append(target)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError) as exc:
        raise StorageError(f"could not read archive: {exc}") from exc
    resolved_dest = dest.resolve()
    for f in files:
        if resolved_dest not in f.resolve().parents:
            raise StorageError("archive member escaped the extraction directory")
    return files


def decompress_single(path: Path, dest_dir: Path, max_bytes: int) -> Path:
    lower = path.name.lower()
    ext = PurePosixPath(lower).suffix
    opener = SINGLE_COMPRESSION.get(ext)
    if opener is None:
        return path
    out = dest_dir / path.name[: -len(ext)]
    budget = [max_bytes]
    try:
        with opener(path, "rb") as src:
            _copy_limited(src, out, budget)
    except (OSError, EOFError, lzma.LZMAError) as exc:
        raise StorageError(f"could not decompress {path.name}: {exc}") from exc
    return out


def remove_tree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
