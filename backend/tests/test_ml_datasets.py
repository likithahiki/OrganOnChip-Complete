"""Dataset upload & training: many formats, images, archives, security refusals.

All datasets here are synthetic and generated inside the test.
"""

from __future__ import annotations

import gzip
import io
import json
import time
import zipfile

import numpy as np
import pandas as pd
import pytest
from PIL import Image

RNG = np.random.default_rng(7)


def _iris_like(n_per=40) -> pd.DataFrame:
    rows = []
    for k, name in enumerate(["Ring", "Trophozoite", "Schizont"]):
        for _ in range(n_per):
            rows.append({"area": RNG.normal(10 + 6 * k, 1.5), "intensity": RNG.normal(0.3 + 0.2 * k, 0.05),
                         "stain": RNG.choice(["low", "mid", "high"], p=[0.6, 0.3, 0.1] if k == 0 else [0.2, 0.3, 0.5]),
                         "phenotype": name})
    return pd.DataFrame(rows).sample(frac=1, random_state=1).reset_index(drop=True)


def _wait(client, url, key="status", done=("ready", "completed"), failed=("failed",), timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        body = client.get(url).json()
        if body[key] in done:
            return body
        if body[key] in failed:
            raise AssertionError(f"{url} failed: {body.get('error')}")
        time.sleep(0.2)
    raise AssertionError(f"timeout waiting for {url}")


def _upload(client, name: str, data: bytes):
    r = client.post("/api/v1/ml/datasets", files={"file": (name, data)}, data={"name": name})
    assert r.status_code == 201, r.text
    return _wait(client, f"/api/v1/ml/datasets/{r.json()['id']}")


def _train(client, ds_id: str, **cfg):
    r = client.post("/api/v1/ml/train", json={"dataset_id": ds_id, **cfg})
    assert r.status_code == 202, r.text
    job = _wait(client, f"/api/v1/ml/jobs/{r.json()['id']}")
    return client.get(f"/api/v1/ml/models/{job['model_id']}").json()


def _bytes(writer) -> bytes:
    buf = io.BytesIO()
    writer(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------
TABULAR_CASES = {
    "cells.csv": lambda df: df.to_csv(index=False).encode(),
    "cells_semicolon.csv": lambda df: df.to_csv(index=False, sep=";").encode(),
    "cells.tsv": lambda df: df.to_csv(index=False, sep="\t").encode(),
    "cells.csv.gz": lambda df: gzip.compress(df.to_csv(index=False).encode()),
    "cells.xlsx": lambda df: _bytes(lambda b: df.to_excel(b, index=False)),
    "cells.parquet": lambda df: _bytes(lambda b: df.to_parquet(b)),
    "cells.feather": lambda df: _bytes(lambda b: df.to_feather(b)),
    "cells.json": lambda df: df.to_json(orient="records").encode(),
    "cells.jsonl": lambda df: df.to_json(orient="records", lines=True).encode(),
    "cells.dta": lambda df: _bytes(lambda b: df.to_stata(b, write_index=False)),
}


@pytest.mark.parametrize("filename", list(TABULAR_CASES))
def test_tabular_formats_profile(client, filename):
    ds = _upload(client, filename, TABULAR_CASES[filename](_iris_like(15)))
    assert ds["kind"] == "tabular" and ds["profile"]["rows"] == 45
    assert ds["profile"]["suggested_target"] == "phenotype"


def test_tabular_classification_with_reference_style_outputs(client):
    ds = _upload(client, "cells.csv", TABULAR_CASES["cells.csv"](_iris_like()))
    model = _train(client, ds["id"], target_column="phenotype", class_order=["Ring", "Trophozoite", "Schizont"],
                   plot_title="Organ-on-a-Chip Cellular Phenotyping")
    assert model["task"] == "classification"
    assert model["metrics"]["accuracy"] > 0.8
    cm = model["output"]["confusion_matrix"]
    assert cm["labels"] == ["Ring", "Trophozoite", "Schizont"]
    assert sum(map(sum, cm["matrix"])) == model["output"]["n_test"]
    for name in ("confusion_matrix.png", "embedding.png"):
        r = client.get(f"/api/v1/ml/models/{model['id']}/artifacts/{name}")
        assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    pred = client.post(f"/api/v1/ml/models/{model['id']}/predict",
                       json={"records": [{"area": 22, "intensity": 0.7, "stain": "high"}]}).json()
    assert pred["predictions"][0]["prediction"] == "Schizont"
    assert model["can_control_actuators"] is False and model["validated"] is False


def test_regression_and_clustering(client):
    x = RNG.uniform(0, 10, 200)
    df = pd.DataFrame({"x": x, "noise": RNG.normal(size=200), "y": 3 * x + RNG.normal(0, 0.5, 200)})
    ds = _upload(client, "reg.parquet", _bytes(lambda b: df.to_parquet(b)))
    model = _train(client, ds["id"], target_column="y", embedding="pca")
    assert model["task"] == "regression" and model["metrics"]["r2"] > 0.9
    blobs = pd.DataFrame(np.vstack([RNG.normal(c, 0.3, (60, 2)) for c in (0, 5, 10)]), columns=["a", "b"])
    ds2 = _upload(client, "blobs.csv", blobs.to_csv(index=False).encode())
    m2 = _train(client, ds2["id"], embedding="pca")
    assert m2["task"] == "clustering" and m2["metrics"]["k"] == 3


def test_numpy_and_hdf5_arrays(client):
    X = np.vstack([RNG.normal(c, 1, (50, 4)) for c in (0, 4)])
    y = np.repeat([0, 1], 50)
    ds = _upload(client, "arr.npz", _bytes(lambda b: np.savez(b, X=X, y=y)))
    assert ds["profile"]["suggested_target"] == "target"
    m = _train(client, ds["id"], target_column="target", embedding="none")
    assert m["task"] == "classification" and m["metrics"]["accuracy"] > 0.9

    import h5py

    def write(b):
        with h5py.File(b, "w") as f:
            f["X"], f["y"] = X, y
    ds2 = _upload(client, "arr.h5", _bytes(write))
    assert ds2["kind"] == "tabular" and ds2["profile"]["rows"] == 100


def _cell_image(kind: int, size=40) -> Image.Image:
    img = np.full((size, size, 3), 235, dtype=np.uint8)
    yy, xx = np.mgrid[0:size, 0:size]
    cy, cx = size / 2 + RNG.normal(0, 1), size / 2 + RNG.normal(0, 1)
    r = 9 + RNG.normal(0, 0.5)
    img[(yy - cy) ** 2 + (xx - cx) ** 2 < r * r] = (220, 150, 160)
    for _ in range(kind * 3):   # more parasite dots for later stages
        py, px = RNG.integers(int(cy - 5), int(cy + 5), 2)
        img[(yy - py) ** 2 + (xx - px) ** 2 < 3] = (90, 30, 120)
    return Image.fromarray(img)


def _image_zip(with_folders=True) -> bytes:
    buf = io.BytesIO()
    rows = []
    with zipfile.ZipFile(buf, "w") as z:
        for k, cls in enumerate(["Uninfected", "Ring", "Schizont"]):
            for i in range(18):
                b = io.BytesIO()
                _cell_image(k).save(b, format="PNG")
                name = f"dataset/train/{cls}/img_{cls}_{i}.png" if with_folders else f"imgs/{cls[:2]}_{i}.png"
                z.writestr(name, b.getvalue())
                rows.append({"filename": name.split("/")[-1], "stage": cls})
        if not with_folders:
            z.writestr("labels.csv", pd.DataFrame(rows).to_csv(index=False))
        z.writestr("__MACOSX/._junk", b"junk")
    return buf.getvalue()


def test_image_folders_zip_classification(client):
    ds = _upload(client, "cells_images.zip", _image_zip(True))
    assert ds["kind"] == "image" and ds["profile"]["classes"] == {"Ring": 18, "Schizont": 18, "Uninfected": 18}
    m = _train(client, ds["id"], target_column="label", class_order=["Ring", "Schizont", "Uninfected"],
               embedding="pca")
    assert m["task"] == "classification" and m["metrics"]["accuracy"] > 0.8
    png = io.BytesIO()
    _cell_image(2).save(png, format="PNG")
    r = client.post(f"/api/v1/ml/models/{m['id']}/predict-file", files={"file": ("one.png", png.getvalue())})
    assert r.status_code == 200, r.text
    assert r.json()["predictions"][0]["prediction"] in {"Ring", "Schizont", "Uninfected"}


def test_image_zip_with_labels_csv(client):
    ds = _upload(client, "cells_labels.zip", _image_zip(False))
    assert ds["kind"] == "image" and ds["profile"]["labeled"] is True
    assert "stage" in ds["profile"]["label_source"]


def test_image_stack_in_npz(client):
    imgs = np.stack([np.asarray(_cell_image(k % 2)) for k in range(30)])
    ds = _upload(client, "stack.npz", _bytes(lambda b: np.savez(b, images=imgs, labels=np.arange(30) % 2)))
    assert ds["kind"] == "image" and ds["profile"]["images"] == 30


def test_pickle_and_unknown_refused(client):
    r = client.post("/api/v1/ml/datasets", files={"file": ("evil.pkl", b"\x80\x04.")})
    assert r.status_code == 415 and "arbitrary code" in r.json()["detail"]
    assert client.post("/api/v1/ml/datasets", files={"file": ("x.exe", b"MZ")}).status_code == 415
    assert client.post("/api/v1/ml/datasets", files={"file": ("one.png", b"x")}).status_code == 415


def test_zip_slip_refused(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../../escape.csv", "a,b\n1,2\n")
    r = client.post("/api/v1/ml/datasets", files={"file": ("bad.zip", buf.getvalue())})
    ds = client.get(f"/api/v1/ml/datasets/{r.json()['id']}").json()
    for _ in range(50):
        if ds["status"] != "processing":
            break
        time.sleep(0.1)
        ds = client.get(f"/api/v1/ml/datasets/{r.json()['id']}").json()
    assert ds["status"] == "failed" and "unsafe path" in ds["error"]


def test_corrupt_file_reports_error(client):
    r = client.post("/api/v1/ml/datasets", files={"file": ("broken.parquet", b"not parquet")})
    assert r.status_code == 201
    ds_id = r.json()["id"]
    for _ in range(50):
        ds = client.get(f"/api/v1/ml/datasets/{ds_id}").json()
        if ds["status"] != "processing":
            break
        time.sleep(0.1)
    assert ds["status"] == "failed" and ds["error"]
    assert client.delete(f"/api/v1/ml/datasets/{ds_id}").status_code == 200


def test_model_validation_requires_notes(client):
    ds = _upload(client, "cells.csv", TABULAR_CASES["cells.csv"](_iris_like(15)))
    m = _train(client, ds["id"], target_column="phenotype", embedding="none")
    assert client.post(f"/api/v1/ml/models/{m['id']}/validation", json={"validated": True}).status_code == 422
    ok = client.post(f"/api/v1/ml/models/{m['id']}/validation",
                     json={"validated": True, "notes": "Reviewed on independent plate B, see lab notebook p.12"})
    assert ok.json()["validated"] is True and ok.json()["can_control_actuators"] is False
