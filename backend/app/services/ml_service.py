"""Dataset upload, profiling, background training jobs, model registry and inference.

Trained models are advisory analysis tools. They are never wired to actuators;
the decision engine only uses the transparent baseline rules.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import BinaryIO

import joblib
import numpy as np
import pandas as pd

from app.database.base import Database
from app.database.models import Dataset, MLModel, TrainingJob, utcnow
from app.database.repositories import MLRepository
from app.ml.images import IMAGE_SUFFIXES, ImageSource, feature_matrix, FEATURE_NAMES
from app.ml.loaders import (
    DatasetFormatError,
    LoadedDataset,
    _from_file_collection,
    check_upload_suffix,
    load_dataset_safe,
)
from app.ml.profiling import profile_frame, profile_images, to_jsonable
from app.ml.storage import CHUNK, StorageError, full_suffix, is_archive, safe_filename
from app.ml.training import TrainingConfig, TrainingError, train
from app.services.events import EventRecorder

log = logging.getLogger("ooc.ml")
ARTIFACT_NAMES = {"confusion_matrix.png", "confusion_matrix_normalized.png", "embedding.png",
                  "feature_importance.png", "pred_vs_actual.png", "metadata.json", "embedding.json"}


class MLError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def dataset_to_dict(d: Dataset) -> dict:
    return {"id": d.id, "name": d.name, "description": d.description, "original_filename": d.original_filename,
            "file_format": d.file_format, "kind": d.kind, "size_bytes": d.size_bytes, "sha256": d.sha256,
            "status": d.status, "error": d.error, "profile": d.profile_json, "created_by": d.created_by,
            "created_at": d.created_at.isoformat() if d.created_at else None}


def job_to_dict(j: TrainingJob) -> dict:
    return {"id": j.id, "dataset_id": j.dataset_id, "status": j.status, "progress": j.progress,
            "message": j.message, "log": j.log, "config": j.config_json, "model_id": j.model_id, "error": j.error,
            "created_by": j.created_by, "created_at": j.created_at.isoformat() if j.created_at else None,
            "started_at": j.started_at.isoformat() if j.started_at else None,
            "finished_at": j.finished_at.isoformat() if j.finished_at else None}


def model_to_dict(m: MLModel) -> dict:
    return {"id": m.id, "name": m.name, "version": m.version, "task": m.task, "algorithm": m.algorithm,
            "dataset_id": m.dataset_id, "dataset_sha256": m.dataset_sha256, "dataset_kind": m.dataset_kind,
            "input_features": m.input_features, "output": m.output_json, "metrics": m.metrics_json,
            "training_config": m.training_config, "created_by": m.created_by,
            "created_at": m.created_at.isoformat() if m.created_at else None, "enabled": m.enabled,
            "validated": m.validated, "validated_by": m.validated_by,
            "validated_at": m.validated_at.isoformat() if m.validated_at else None,
            "validation_notes": m.validation_notes,
            "artifacts": [a for a in (m.output_json or {}).get("artifacts", [])],
            "can_control_actuators": False}


class MLService:
    def __init__(self, db: Database, events: EventRecorder, data_dir: Path, max_upload_mb: int,
                 max_extracted_mb: int, max_members: int):
        self.db = db
        self.events = events
        self.root = data_dir / "ml"
        self.datasets_dir = self.root / "datasets"
        self.models_dir = self.root / "models"
        self.max_upload = max_upload_mb * 1024 * 1024
        self.max_extracted = max_extracted_mb * 1024 * 1024
        self.max_members = max_members
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ml-train")
        self._profile_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ml-profile")
        self._load_lock = threading.Lock()
        self.datasets_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    def start(self) -> None:
        with self.db.session() as s:
            n = MLRepository(s).mark_interrupted_jobs()
            for d in MLRepository(s).datasets():
                if d.status == "processing":
                    d.status = "failed"
                    d.error = "interrupted by backend restart; delete and upload again"
        if n:
            self.events.system("ml", "jobs_interrupted", f"{n} training job(s) interrupted by restart",
                               severity="warning")

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._profile_pool.shutdown(wait=False, cancel_futures=True)

    # ---- datasets ----------------------------------------------------------------------------
    def upload(self, stream: BinaryIO, filename: str | None, name: str | None, description: str,
               actor: str, synchronous: bool = False) -> dict:
        fname = safe_filename(filename)
        try:
            suffix = check_upload_suffix(fname)
        except DatasetFormatError as exc:
            raise MLError(415, str(exc)) from exc
        ds = Dataset(name=(name or Path(fname).stem)[:200], description=description or "", original_filename=fname,
                     file_format=suffix, size_bytes=0, sha256="", storage_dir="", status="uploading",
                     created_by=actor, created_at=utcnow())
        with self.db.session() as s:
            s.add(ds)
            s.flush()
            did = ds.id
        ddir = self.datasets_dir / did
        (ddir / "original").mkdir(parents=True, exist_ok=True)
        target = ddir / "original" / fname
        h = hashlib.sha256()
        size = 0
        try:
            with open(target, "wb") as out:
                while True:
                    chunk = stream.read(CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > self.max_upload:
                        raise MLError(413, f"file exceeds the upload limit of {self.max_upload // (1024 * 1024)} MB")
                    h.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise MLError(400, "uploaded file is empty")
        except MLError:
            shutil.rmtree(ddir, ignore_errors=True)
            with self.db.session() as s:
                row = s.get(Dataset, did)
                if row is not None:
                    s.delete(row)
            raise
        with self.db.session() as s:
            row = s.get(Dataset, did)
            row.size_bytes, row.sha256, row.storage_dir, row.status = size, h.hexdigest(), str(ddir), "processing"
        self.events.audit(actor, "dataset_upload", f"dataset:{did}", {"filename": fname, "bytes": size})
        if synchronous:
            self._profile(did)
        else:
            self._profile_pool.submit(self._profile, did)
        return self.get_dataset(did)

    def _profile(self, did: str) -> None:
        try:
            loaded = self.load(did)
            profile = profile_images(loaded.images) if loaded.kind == "image" else profile_frame(loaded.frame)
            profile["notes"] = loaded.notes
            profile["source_files"] = loaded.source_files[:50]
            profile = json.loads(json.dumps(profile, default=to_jsonable))
            with self.db.session() as s:
                row = s.get(Dataset, did)
                if row is None:
                    return
                row.kind, row.profile_json, row.status, row.error = loaded.kind, profile, "ready", None
            self.events.system("ml", "dataset_ready",
                               f"Dataset {did[:8]} profiled: {loaded.kind}, {profile.get('rows')} samples")
        except Exception as exc:
            msg = exc.message if isinstance(exc, MLError) else str(exc)
            log.warning("dataset profiling failed", exc_info=True)
            with self.db.session() as s:
                row = s.get(Dataset, did)
                if row is not None:
                    row.status, row.error = "failed", msg[:2000]
            self.events.system("ml", "dataset_failed", f"Dataset {did[:8]} could not be read: {msg}",
                               severity="warning")

    def load(self, did: str) -> LoadedDataset:
        with self.db.session() as s:
            row = MLRepository(s).dataset(did)
            if row is None:
                raise MLError(404, "dataset not found")
            ddir, fname = Path(row.storage_dir), row.original_filename
        original = ddir / "original" / fname
        work = ddir / "work"
        with self._load_lock:
            extracted, marker = work / "extracted", work / ".extracted"
            if is_archive(full_suffix(fname)) and marker.exists():
                files = [p for p in extracted.rglob("*") if p.is_file()]
                try:
                    return _from_file_collection(files, extracted)
                except Exception as exc:
                    raise MLError(422, str(exc)) from exc
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True, exist_ok=True)
            try:
                loaded = load_dataset_safe(original, work, self.max_extracted, self.max_members)
            except (StorageError, DatasetFormatError) as exc:
                raise MLError(422, str(exc)) from exc
            if is_archive(full_suffix(fname)):
                marker.write_text("ok")
            return loaded

    def list_datasets(self) -> list[dict]:
        with self.db.session() as s:
            return [dataset_to_dict(d) for d in MLRepository(s).datasets()]

    def get_dataset(self, did: str) -> dict:
        with self.db.session() as s:
            d = MLRepository(s).dataset(did)
            if d is None:
                raise MLError(404, "dataset not found")
            return dataset_to_dict(d)

    def delete_dataset(self, did: str, actor: str) -> None:
        with self.db.session() as s:
            repo = MLRepository(s)
            d = repo.dataset(did)
            if d is None:
                raise MLError(404, "dataset not found")
            if any(j.dataset_id == did and j.status in ("queued", "running") for j in repo.jobs(500)):
                raise MLError(409, "a training job is using this dataset")
            for j in repo.jobs(10000):
                if j.dataset_id == did:
                    s.delete(j)
            ddir = d.storage_dir
            s.delete(d)
        if ddir:
            shutil.rmtree(ddir, ignore_errors=True)
        self.events.audit(actor, "dataset_delete", f"dataset:{did}")

    # ---- training ------------------------------------------------------------------------------
    def start_training(self, cfg: TrainingConfig, actor: str) -> dict:
        ds = self.get_dataset(cfg.dataset_id)
        if ds["status"] != "ready":
            raise MLError(409, f"dataset is '{ds['status']}', not ready")
        job = TrainingJob(dataset_id=cfg.dataset_id, status="queued", progress=0.0, message="queued",
                          config_json=cfg.model_dump(), created_by=actor, created_at=utcnow())
        with self.db.session() as s:
            s.add(job)
            s.flush()
            jid = job.id
        self.events.audit(actor, "training_start", f"job:{jid}", cfg.model_dump())
        self._pool.submit(self._run_job, jid)
        return self.get_job(jid)

    def _update_job(self, jid: str, **fields) -> None:
        with self.db.session() as s:
            j = s.get(TrainingJob, jid)
            if j is None:
                return
            line = fields.pop("log_line", None)
            for k, v in fields.items():
                setattr(j, k, v)
            if line:
                j.log = ((j.log or "") + f"[{utcnow().strftime('%H:%M:%S')}] {line}\n")[-20000:]

    def _run_job(self, jid: str) -> None:
        with self.db.session() as s:
            j = s.get(TrainingJob, jid)
            if j is None:
                return
            cfg = TrainingConfig.model_validate(j.config_json)
            actor = j.created_by
        self._update_job(jid, status="running", started_at=utcnow(), message="loading dataset",
                         log_line="loading dataset")
        last = {"p": -1.0}

        def progress(p: float, msg: str) -> None:
            if p - last["p"] >= 0.02 or p >= 0.99:
                last["p"] = p
                self._update_job(jid, progress=round(min(p, 0.99), 3), message=msg, log_line=msg)

        try:
            ds = self.get_dataset(cfg.dataset_id)
            loaded = self.load(cfg.dataset_id)
            with self.db.session() as s:
                name = cfg.model_name or f"{ds['name']} model"
                version = MLRepository(s).next_model_version(name)
            model = MLModel(name=name, version=version, task="pending", algorithm="pending",
                            dataset_id=cfg.dataset_id, dataset_sha256=ds["sha256"], dataset_kind=loaded.kind,
                            input_features=[], output_json={}, metrics_json={}, training_config=cfg.model_dump(),
                            artifact_dir="", created_by=actor, created_at=utcnow())
            out_dir = self.models_dir / f"{jid}"
            result = train(cfg, loaded, out_dir, cfg.plot_title or ds["name"], progress)
            result = json.loads(json.dumps(result, default=to_jsonable))
            model.task, model.algorithm = result["task"], result["algorithm"]
            model.input_features = result["feature_columns"]
            model.metrics_json = result["metrics"]
            model.output_json = result
            model.artifact_dir = str(out_dir)
            with self.db.session() as s:
                s.add(model)
                s.flush()
                mid = model.id
            self._update_job(jid, status="completed", progress=1.0, model_id=mid, finished_at=utcnow(),
                             message="completed", log_line=f"model {name} v{version} saved")
            self.events.system("ml", "training_completed",
                               f"Trained {result['task']} model '{name}' v{version} ({result['algorithm']}): "
                               + ", ".join(f"{k}={v:.3f}" for k, v in list(result["metrics"].items())[:4]
                                           if isinstance(v, (int, float))))
        except Exception as exc:
            msg = exc.message if isinstance(exc, MLError) else str(exc)
            if not isinstance(exc, (TrainingError, MLError)):
                log.error("training failed", exc_info=True)
                msg = f"{type(exc).__name__}: {msg}"
            self._update_job(jid, status="failed", error=msg[:4000], finished_at=utcnow(), message="failed",
                             log_line=f"FAILED: {msg}\n{traceback.format_exc(limit=3) if not isinstance(exc, TrainingError) else ''}")
            self.events.system("ml", "training_failed", f"Training job {jid[:8]} failed: {msg}", severity="warning")

    def list_jobs(self) -> list[dict]:
        with self.db.session() as s:
            return [job_to_dict(j) for j in MLRepository(s).jobs()]

    def get_job(self, jid: str) -> dict:
        with self.db.session() as s:
            j = MLRepository(s).job(jid)
            if j is None:
                raise MLError(404, "job not found")
            return job_to_dict(j)

    # ---- models --------------------------------------------------------------------------------
    def list_models(self) -> list[dict]:
        with self.db.session() as s:
            return [model_to_dict(m) for m in MLRepository(s).models()]

    def get_model(self, mid: str) -> dict:
        with self.db.session() as s:
            m = MLRepository(s).model(mid)
            if m is None:
                raise MLError(404, "model not found")
            return model_to_dict(m)

    def artifact_path(self, mid: str, name: str) -> Path:
        if name not in ARTIFACT_NAMES:
            raise MLError(404, "unknown artifact")
        with self.db.session() as s:
            m = MLRepository(s).model(mid)
            if m is None:
                raise MLError(404, "model not found")
            p = Path(m.artifact_dir) / name
        if not p.is_file():
            raise MLError(404, "artifact not available for this model")
        return p

    def set_validation(self, mid: str, validated: bool, notes: str, actor: str) -> dict:
        with self.db.session() as s:
            m = MLRepository(s).model(mid)
            if m is None:
                raise MLError(404, "model not found")
            if validated and len((notes or "").strip()) < 10:
                raise MLError(422, "record a validation plan/evidence (at least 10 characters) to mark validated")
            m.validated = validated
            m.validated_by = actor if validated else None
            m.validated_at = utcnow() if validated else None
            m.validation_notes = notes
            self.events.audit(actor, "model_validation", f"model:{mid}", {"validated": validated, "notes": notes},
                              session=s)
        return self.get_model(mid)

    def delete_model(self, mid: str, actor: str) -> None:
        with self.db.session() as s:
            m = MLRepository(s).model(mid)
            if m is None:
                raise MLError(404, "model not found")
            adir = m.artifact_dir
            s.delete(m)
        if adir:
            shutil.rmtree(adir, ignore_errors=True)
        self.events.audit(actor, "model_delete", f"model:{mid}")

    def _artifact(self, mid: str) -> tuple[dict, dict]:
        meta = self.get_model(mid)
        with self.db.session() as s:
            adir = MLRepository(s).model(mid).artifact_dir
        path = Path(adir) / "model.joblib"
        if not path.is_file():
            raise MLError(410, "model file is missing")
        # Only files written by this service are loaded (never user uploads).
        return meta, joblib.load(path)

    def _predict_frame(self, art: dict, X: pd.DataFrame) -> list[dict]:
        pipe = art["pipeline"]
        task = art["task"]
        out: list[dict] = []
        preds = pipe.predict(X)
        proba = None
        if task == "classification" and hasattr(pipe, "predict_proba"):
            try:
                proba = pipe.predict_proba(X)
                classes = [str(c) for c in pipe.named_steps["model"].classes_]
            except Exception:
                proba = None
        for i, p in enumerate(preds):
            row: dict = {}
            if task == "clustering":
                row["prediction"] = art["classes"][int(p)] if art.get("classes") else int(p)
            elif task == "classification":
                row["prediction"] = str(p)
                if proba is not None:
                    probs = {c: float(proba[i, k]) for k, c in enumerate(classes)}
                    row["probabilities"] = dict(sorted(probs.items(), key=lambda kv: -kv[1])[:5])
                    row["confidence"] = max(probs.values())
            else:
                row["prediction"] = float(p)
            out.append(row)
        return out

    def predict_records(self, mid: str, records: list[dict]) -> dict:
        meta, art = self._artifact(mid)
        if art["kind"] == "image":
            raise MLError(422, "this is an image model; upload images with /predict-file")
        if not records:
            raise MLError(422, "no records supplied")
        X = pd.DataFrame(records)
        missing = [c for c in art["feature_columns"] if c not in X.columns]
        for c in missing:
            X[c] = np.nan
        X = X[art["feature_columns"]]
        rows = self._predict_frame(art, X)
        return {"model_id": mid, "model": f"{meta['name']} v{meta['version']}", "validated": meta["validated"],
                "missing_columns_filled_as_empty": missing, "predictions": rows,
                "disclaimer": "Advisory output of a model trained on an uploaded dataset. Not used for control."}

    def predict_file(self, mid: str, stream: BinaryIO, filename: str | None) -> dict:
        meta, art = self._artifact(mid)
        fname = safe_filename(filename)
        tmp = self.root / "tmp" / f"{mid}-{utcnow().strftime('%Y%m%d%H%M%S%f')}"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            path = tmp / fname
            size = 0
            with open(path, "wb") as out:
                while chunk := stream.read(CHUNK):
                    size += len(chunk)
                    if size > self.max_upload:
                        raise MLError(413, "file too large")
                    out.write(chunk)
            if art["kind"] == "image":
                if path.suffix.lower() in IMAGE_SUFFIXES:
                    src = ImageSource(names=[fname], paths=[path])
                else:
                    try:
                        check_upload_suffix(fname)
                        loaded = load_dataset_safe(path, tmp / "work", self.max_extracted, self.max_members)
                    except (StorageError, DatasetFormatError) as exc:
                        raise MLError(422, str(exc)) from exc
                    if loaded.kind != "image":
                        raise MLError(422, "file contains no images")
                    src = loaded.images
                feats, kept, errors = feature_matrix(src, art.get("image_size", 64))
                if not kept:
                    raise MLError(422, "no image could be read: " + "; ".join(errors[:3]))
                X = pd.DataFrame(feats, columns=FEATURE_NAMES)
                rows = self._predict_frame(art, X)
                for r, i in zip(rows, kept):
                    r["item"] = src.names[i]
                    if src.labels:
                        r["provided_label"] = src.labels[i]
            else:
                try:
                    check_upload_suffix(fname)
                    loaded = load_dataset_safe(path, tmp / "work", self.max_extracted, self.max_members)
                except (StorageError, DatasetFormatError) as exc:
                    raise MLError(422, str(exc)) from exc
                if loaded.kind != "tabular":
                    raise MLError(422, "this is a tabular model; upload a table")
                df = loaded.frame
                df.columns = [str(c) for c in df.columns]
                for c in art["feature_columns"]:
                    if c not in df.columns:
                        df[c] = np.nan
                rows = self._predict_frame(art, df[art["feature_columns"]].head(10000))
                tgt = art.get("target")
                for i, r in enumerate(rows):
                    r["item"] = i
                    if tgt and tgt in df.columns:
                        r["provided_label"] = to_jsonable(df[tgt].iloc[i])
                errors = []
            return {"model_id": mid, "model": f"{meta['name']} v{meta['version']}", "validated": meta["validated"],
                    "predictions": rows[:10000], "errors": errors[:20],
                    "disclaimer": "Advisory output of a model trained on an uploaded dataset. Not used for control."}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
