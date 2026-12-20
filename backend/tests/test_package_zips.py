"""Tests for tools/package_zips.py (loaded by file path, tools/ is not a package)."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path, PurePosixPath

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "package_zips.py"
_spec = importlib.util.spec_from_file_location("package_zips", SCRIPT)
pz = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pz)


# Property 1: Excluded items never packaged
# **Validates: Requirements 4.3**
EXCLUDED = [
    ".git/config",
    "backend/.venv/Scripts/python.exe",
    "venv/lib/x.py",
    "frontend/node_modules/react/index.js",
    "data/raw.csv",
    "backend/data/app.db",
    "logs/run.txt",
    "backend/app/__pycache__/main.cpython-313.pyc",
    "backend/.pytest_cache/v/cache",
    "firmware/.pio/build/firmware.bin",
    "frontend/coverage/index.html",
    "backend/.hypothesis/examples/x",
    ".kiro/specs/x.md",
    "backend/app.egg-info/PKG-INFO",
    "frontend/dist/index.html",
    "frontend/build/main.js",
    ".env",
    "backend/.env",
    "firmware/include/secrets.h",
    "backend/test.db",
    "backend/test.db-wal",
    "backend/test.db-shm",
    "backend/server.log",
    "backend/SERVER.LOG",
    "simulator/x.pyc",
    "simulator/x.pyo",
    "frontend/tsconfig.tsbuildinfo",
]

NOT_EXCLUDED = [
    ".env.example",
    "backend/app/database/models.py",
    "backend/app/database/repositories.py",
    "backend/tests/dataset.csv",
    "frontend/src/dist.ts",
    "frontend/src/build/helpers.ts",
    "docs/dist/readme.md",
    "firmware/include/secrets.example.h",
    "backend/app/logging_setup.py",
    "backend/app/main.py",
    "README.md",
    "config/demo.yaml",
]


@pytest.mark.parametrize("rel", EXCLUDED)
def test_is_excluded_true(rel):
    assert pz.is_excluded(PurePosixPath(rel))


@pytest.mark.parametrize("rel", NOT_EXCLUDED)
def test_is_excluded_false(rel):
    assert not pz.is_excluded(PurePosixPath(rel))


# Property 2: Zip partition
# **Validates: Requirements 4.1, 4.2**
def _touch(root: Path, rel: str, text: str = "x") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def fixture_repo(tmp_path):
    repo = tmp_path / "repo"
    kept = [
        "backend/app/main.py", "backend/requirements.txt", "simulator/sim.py", "firmware/src/main.cpp",
        "firmware/include/secrets.example.h", "config/demo.yaml", "deployment/compose.yaml",
        "postman/collection.json", "tests/test_x.py", "tools/check_site.py", "docs/api.md",
        "README.md", ".env.example", "start.cmd", "start.sh", ".gitignore", ".gitattributes",
        "frontend/package.json", "frontend/index.html", "frontend/src/main.tsx", "frontend/src/dist.ts",
    ]
    excluded = [
        ".git/HEAD", ".env", "backend/.venv/pyvenv.cfg", "backend/app/__pycache__/main.pyc",
        "backend/data/app.db", "logs/server.log", "firmware/include/secrets.h", "firmware/.pio/x.bin",
        "frontend/node_modules/react/index.js", "frontend/dist/index.html", "frontend/build/x.js",
        "frontend/.env", "frontend/tsconfig.tsbuildinfo",
    ]
    for rel in kept + excluded:
        _touch(repo, rel)
    return repo, kept, excluded


def test_build_partitions_zips(fixture_repo, tmp_path):
    repo, kept, excluded = fixture_repo
    out = tmp_path / "out"
    entries, problems = pz.build(repo, out)
    assert problems == []

    with zipfile.ZipFile(out / "backend.zip") as zf:
        backend = set(zf.namelist())
    with zipfile.ZipFile(out / "frontend.zip") as zf:
        frontend = set(zf.namelist())

    assert backend and frontend
    assert not any(n.startswith("frontend/") for n in backend)
    assert all(n.startswith("frontend/") for n in frontend)
    assert backend | frontend == set(kept)
    assert not (backend | frontend) & set(excluded)
    assert ".env.example" in backend
    assert "frontend/src/dist.ts" in frontend


def test_build_reports_missing_required(fixture_repo, tmp_path):
    repo, _, _ = fixture_repo
    (repo / "README.md").unlink()
    _, problems = pz.build(repo, tmp_path / "out")
    assert any("README.md" in p for p in problems)
