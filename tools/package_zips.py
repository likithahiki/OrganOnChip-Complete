"""Package the Repo into two zips: backend.zip (everything except frontend/) and frontend.zip.

  backend\\.venv\\Scripts\\python tools\\package_zips.py [--out-dir DIR]

Default output directory is the folder that contains the Repo, plus "dist"
(for example c:\\Users\\ASUS\\Aditya 2\\dist). Entries inside each zip keep their
repo-relative POSIX paths (backend/app/main.py, frontend/src/...), without an extra
top folder. Generated, secret and local-only items are left out (see is_excluded).
Prints every entry of both zips, then any problems. Exit code 0 when both zips are
complete and clean, 1 otherwise. Existing zips are overwritten. Standard library only.
"""
from __future__ import annotations

import argparse
import os
import sys
import zipfile
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[1]
DIST = REPO.parent / "dist"

EXCLUDED_DIRS = {
    ".git", ".venv", "venv", "node_modules", "data", "logs", "__pycache__",
    ".pytest_cache", ".pio", "coverage", ".hypothesis", ".kiro",
}
EXCLUDED_DIR_SUFFIXES = (".egg-info",)
FRONTEND_BUILD_DIRS = {("frontend", "dist"), ("frontend", "build")}
EXCLUDED_FILES = {".env", "secrets.h"}  # .env.example is kept
EXCLUDED_SUFFIXES = (".db", ".db-wal", ".db-shm", ".log", ".pyc", ".pyo", ".tsbuildinfo")

BACKEND_REQUIRED = [
    "backend", "simulator", "firmware", "config", "deployment", "postman",
    "tests", "tools", "docs", "README.md", ".env.example", "start.cmd",
    "start.sh", ".gitignore", ".gitattributes",
]
FRONTEND_REQUIRED = ["frontend/package.json", "frontend/src", "frontend/index.html"]


def is_excluded(rel: PurePosixPath) -> bool:
    """True if the repo-relative path is an Excluded_Item or lies inside one."""
    parts = PurePosixPath(rel).parts
    if not parts:
        return False
    for part in parts:
        if part in EXCLUDED_DIRS or part.endswith(EXCLUDED_DIR_SUFFIXES):
            return True
    if tuple(parts[:2]) in FRONTEND_BUILD_DIRS:
        return True
    name = parts[-1]
    if name in EXCLUDED_FILES:
        return True
    return name.lower().endswith(EXCLUDED_SUFFIXES)


def _rel(path: Path, repo: Path) -> PurePosixPath:
    return PurePosixPath(path.relative_to(repo).as_posix())


def collect(roots: list[Path], repo: Path = REPO, skip: frozenset[Path] = frozenset()) -> list[Path]:
    """All non-excluded files under roots (files or directories), sorted, pruning excluded dirs."""
    files: list[Path] = []
    for root in roots:
        if root.is_file():
            if not is_excluded(_rel(root, repo)) and root.resolve() not in skip:
                files.append(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            here = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if not is_excluded(_rel(here / d, repo)))
            for name in sorted(filenames):
                path = here / name
                if path.resolve() in skip or is_excluded(_rel(path, repo)):
                    continue
                files.append(path)
    return sorted(files, key=lambda p: _rel(p, repo).as_posix())


def write_zip(dest: Path, files: list[Path], repo: Path = REPO) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            zf.write(path, arcname=_rel(path, repo).as_posix())


def verify(dest: Path, required: list[str], prefix_rule: str) -> list[str]:
    """Problems with a built zip: missing required items, excluded entries, wrong side of the split.

    prefix_rule is "frontend" (every entry must start with frontend/) or "backend"
    (no entry may start with frontend/).
    """
    problems: list[str] = []
    with zipfile.ZipFile(dest) as zf:
        names = zf.namelist()
    for item in required:
        if not any(n == item or n.startswith(item + "/") for n in names):
            problems.append(f"{dest.name}: required item missing: {item}")
    for n in names:
        if is_excluded(PurePosixPath(n)):
            problems.append(f"{dest.name}: excluded item present: {n}")
        in_frontend = n.startswith("frontend/")
        if prefix_rule == "frontend" and not in_frontend:
            problems.append(f"{dest.name}: entry outside frontend/: {n}")
        if prefix_rule == "backend" and in_frontend:
            problems.append(f"{dest.name}: frontend entry in backend zip: {n}")
    return problems


def build(repo: Path, out_dir: Path) -> tuple[dict[str, list[str]], list[str]]:
    """Build both zips. Returns (entries per zip name, problems)."""
    backend_zip = out_dir / "backend.zip"
    frontend_zip = out_dir / "frontend.zip"
    skip = frozenset({backend_zip.resolve(), frontend_zip.resolve()})

    backend_roots = sorted(p for p in repo.iterdir() if p.name not in {"frontend", ".git"})
    frontend_root = repo / "frontend"

    problems: list[str] = []
    write_zip(backend_zip, collect(backend_roots, repo, skip), repo)
    problems += verify(backend_zip, BACKEND_REQUIRED, "backend")
    if frontend_root.is_dir():
        write_zip(frontend_zip, collect([frontend_root], repo, skip), repo)
    else:
        write_zip(frontend_zip, [], repo)
    problems += verify(frontend_zip, FRONTEND_REQUIRED, "frontend")

    entries: dict[str, list[str]] = {}
    for dest in (backend_zip, frontend_zip):
        with zipfile.ZipFile(dest) as zf:
            entries[str(dest)] = zf.namelist()
    return entries, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build backend.zip and frontend.zip from the Repo.")
    parser.add_argument("--out-dir", type=Path, default=DIST, help=f"output directory (default: {DIST})")
    parser.add_argument("--repo", type=Path, default=REPO, help=f"repository root (default: {REPO})")
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    entries, problems = build(repo, args.out_dir.resolve())
    for dest, names in entries.items():
        size = Path(dest).stat().st_size
        print(f"== {dest} ({len(names)} entries, {size} bytes)")
        for n in names:
            print(f"  {n}")
    if problems:
        print(f"PROBLEMS ({len(problems)}):")
        for p in problems:
            print(f"  {p}")
        return 1
    print("OK: both zips complete, no excluded items")
    return 0


if __name__ == "__main__":
    sys.exit(main())
