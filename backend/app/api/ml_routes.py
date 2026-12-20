"""Dataset upload / training / model routes (the 'AI Training' page)."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_operator, require_reader
from app.container import Container
from app.ml.loaders import supported_formats
from app.ml.training import TrainingConfig
from app.services.ml_service import MLError

ml = APIRouter(prefix="/api/v1/ml", tags=["ml"])


def _err(exc: MLError) -> HTTPException:
    return HTTPException(exc.status_code, exc.message)


@ml.get("/formats")
def formats():
    return supported_formats()


@ml.get("/datasets")
def list_datasets(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    return c.ml.list_datasets()


@ml.post("/datasets", status_code=201)
async def upload_dataset(file: UploadFile = File(...), name: str | None = Form(None),
                         description: str = Form(""), actor: str = Depends(require_operator),
                         c: Container = Depends(get_container)):
    try:
        return await run_in_threadpool(c.ml.upload, file.file, file.filename, name, description, actor)
    except MLError as exc:
        raise _err(exc)
    finally:
        await file.close()


@ml.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str, c: Container = Depends(get_container), _: str = Depends(require_reader)):
    try:
        return c.ml.get_dataset(dataset_id)
    except MLError as exc:
        raise _err(exc)


@ml.delete("/datasets/{dataset_id}")
def delete_dataset(dataset_id: str, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    try:
        c.ml.delete_dataset(dataset_id, actor)
    except MLError as exc:
        raise _err(exc)
    return {"deleted": dataset_id}


@ml.post("/train", status_code=202)
def start_training(cfg: TrainingConfig, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    try:
        return c.ml.start_training(cfg, actor)
    except MLError as exc:
        raise _err(exc)


@ml.get("/jobs")
def jobs(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    return c.ml.list_jobs()


@ml.get("/jobs/{job_id}")
def job(job_id: str, c: Container = Depends(get_container), _: str = Depends(require_reader)):
    try:
        return c.ml.get_job(job_id)
    except MLError as exc:
        raise _err(exc)


@ml.get("/models")
def models(c: Container = Depends(get_container), _: str = Depends(require_reader)):
    return c.ml.list_models()


@ml.get("/models/{model_id}")
def model(model_id: str, c: Container = Depends(get_container), _: str = Depends(require_reader)):
    try:
        return c.ml.get_model(model_id)
    except MLError as exc:
        raise _err(exc)


@ml.get("/models/{model_id}/artifacts/{name}")
def artifact(model_id: str, name: str, c: Container = Depends(get_container), _: str = Depends(require_reader)):
    try:
        path = c.ml.artifact_path(model_id, name)
    except MLError as exc:
        raise _err(exc)
    return FileResponse(path, headers={"Cache-Control": "no-store"})


class Validation(BaseModel):
    validated: bool
    notes: str = Field("", max_length=4000)


@ml.post("/models/{model_id}/validation")
def validation(model_id: str, body: Validation, actor: str = Depends(require_operator),
               c: Container = Depends(get_container)):
    try:
        return c.ml.set_validation(model_id, body.validated, body.notes, actor)
    except MLError as exc:
        raise _err(exc)


@ml.delete("/models/{model_id}")
def delete_model(model_id: str, actor: str = Depends(require_operator), c: Container = Depends(get_container)):
    try:
        c.ml.delete_model(model_id, actor)
    except MLError as exc:
        raise _err(exc)
    return {"deleted": model_id}


class Records(BaseModel):
    records: list[dict] = Field(min_length=1, max_length=10000)


@ml.post("/models/{model_id}/predict")
def predict(model_id: str, body: Records = Body(...), c: Container = Depends(get_container),
            _: str = Depends(require_reader)):
    try:
        return c.ml.predict_records(model_id, body.records)
    except MLError as exc:
        raise _err(exc)


@ml.post("/models/{model_id}/predict-file")
async def predict_file(model_id: str, file: UploadFile = File(...), c: Container = Depends(get_container),
                       _: str = Depends(require_reader)):
    try:
        return await run_in_threadpool(c.ml.predict_file, model_id, file.file, file.filename)
    except MLError as exc:
        raise _err(exc)
    finally:
        await file.close()
