"""Generic training pipeline for uploaded datasets.

classification / regression (target column given) or clustering (no labels).
Images are converted to morphology feature vectors first (app.ml.images).
Reported metrics are computed on a held-out test split that the saved model
never saw. The saved model is the one evaluated (it is not silently refit).
"""

from __future__ import annotations

import json
import os
import re
import time
import warnings
from pathlib import Path
from typing import Literal

import joblib
import numpy as np
import pandas as pd
from pandas.api import types as pdt
from pydantic import BaseModel, ConfigDict, Field
from scipy import sparse
from sklearn.cluster import KMeans
from sklearn.compose import ColumnTransformer
from sklearn.decomposition import PCA, TruncatedSVD
from sklearn.ensemble import (
    ExtraTreesClassifier,
    ExtraTreesRegressor,
    HistGradientBoostingClassifier,
    HistGradientBoostingRegressor,
    RandomForestClassifier,
    RandomForestRegressor,
)
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LinearRegression, LogisticRegression, Ridge
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    calinski_harabasz_score,
    classification_report,
    cohen_kappa_score,
    confusion_matrix,
    davies_bouldin_score,
    f1_score,
    mean_absolute_error,
    mean_squared_error,
    median_absolute_error,
    r2_score,
    roc_auc_score,
    silhouette_score,
)
from sklearn.model_selection import KFold, StratifiedKFold, cross_val_score, train_test_split
from sklearn.neighbors import KNeighborsClassifier, KNeighborsRegressor
from sklearn.neural_network import MLPClassifier, MLPRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler
from sklearn.svm import SVC, SVR

from app.ml import plots
from app.ml.images import FEATURE_NAMES, feature_matrix
from app.ml.loaders import LoadedDataset
from app.ml.profiling import infer_role, to_jsonable

Task = Literal["auto", "classification", "regression", "clustering"]
Algorithm = Literal["auto", "random_forest", "extra_trees", "gradient_boosting", "logistic_regression",
                    "linear_regression", "ridge", "svm", "knn", "mlp", "kmeans"]
N_JOBS = max(1, (os.cpu_count() or 2) - 1)


class TrainingError(Exception):
    pass


class TrainingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: str = Field(min_length=1, max_length=32)
    model_name: str | None = Field(None, max_length=120)
    target_column: str | None = Field(None, max_length=200)
    task: Task = "auto"
    algorithm: Algorithm = "auto"
    feature_columns: list[str] | None = None
    exclude_columns: list[str] = Field(default_factory=list)
    test_size: float = Field(0.2, ge=0.05, le=0.5)
    random_seed: int = Field(42, ge=0, le=2**31 - 1)
    class_order: list[str] | None = None
    embedding: Literal["auto", "umap", "tsne", "pca", "none"] = "auto"
    max_embedding_points: int = Field(3000, ge=50, le=20000)
    plot_title: str | None = Field(None, max_length=160)
    balance_classes: bool = True
    image_size: int = Field(64, ge=16, le=256)
    n_clusters: int | None = Field(None, ge=2, le=50)
    cv_folds: int = Field(0, ge=0, le=10)
    max_rows: int = Field(200_000, ge=100, le=5_000_000)


# ---- picklable preprocessing helpers (module level so joblib can store them) ----------------
def _to_numeric(X):
    df = pd.DataFrame(X)
    return df.apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)


def _to_category_str(X):
    df = pd.DataFrame(X)
    return df.astype(object).where(df.notna(), "__missing__").astype(str).to_numpy(dtype=object)


def _fill_text(X):
    s = pd.Series(np.asarray(X, dtype=object).ravel()) if not isinstance(X, pd.Series) else X
    return s.astype(object).where(s.notna(), "").astype(str).tolist()


DT_PARTS = ("epoch_days", "year", "month", "day", "dayofweek", "hour")


def _datetime_features(X):
    df = pd.DataFrame(X)
    cols = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for c in df.columns:
            d = pd.to_datetime(df[c], errors="coerce", utc=True, format="mixed")
            epoch = (d - pd.Timestamp("1970-01-01", tz="UTC")).dt.total_seconds() / 86400.0
            cols += [epoch, d.dt.year, d.dt.month, d.dt.day, d.dt.dayofweek, d.dt.hour]
    return np.column_stack([np.asarray(c, dtype=float) for c in cols]) if cols else np.zeros((len(df), 0))


def _dt_names(_transformer, input_features):
    return np.array([f"{c}_{p}" for c in input_features for p in DT_PARTS], dtype=object)


# ---- helpers ------------------------------------------------------------------------------
def _natural_order(values) -> list[str]:
    vals = sorted({str(v) for v in values})
    try:
        return sorted(vals, key=lambda v: float(v))
    except ValueError:
        return sorted(vals, key=lambda v: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", v)])


def _class_order(classes: list[str], requested: list[str] | None, notes: list[str]) -> list[str]:
    natural = _natural_order(classes)
    if not requested:
        return natural
    req = [str(c).strip() for c in requested if str(c).strip()]
    unknown = [c for c in req if c not in classes]
    if unknown:
        notes.append(f"class_order entries not in data were ignored: {', '.join(unknown[:10])}")
    order = [c for c in req if c in classes]
    order += [c for c in natural if c not in order]
    return order


def _auto_task(y: pd.Series) -> str:
    y = y.dropna()
    if pdt.is_bool_dtype(y) or not pdt.is_numeric_dtype(y):
        return "classification"
    nunique = y.nunique()
    is_int = np.allclose(y.to_numpy(dtype=float), np.round(y.to_numpy(dtype=float)))
    if is_int and nunique <= 20 and nunique / max(1, len(y)) < 0.05:
        return "classification"
    return "regression"


def _estimator(task: str, algorithm: str, n_samples: int, has_text: bool, balance: bool, seed: int):
    cw = "balanced" if balance else None
    if task == "classification":
        if algorithm == "auto":
            algorithm = "logistic_regression" if has_text else ("random_forest" if n_samples <= 100_000
                                                                else "gradient_boosting")
        table = {
            "random_forest": lambda: RandomForestClassifier(n_estimators=300, n_jobs=N_JOBS, random_state=seed,
                                                            class_weight="balanced_subsample" if balance else None),
            "extra_trees": lambda: ExtraTreesClassifier(n_estimators=400, n_jobs=N_JOBS, random_state=seed,
                                                        class_weight="balanced" if balance else None),
            "gradient_boosting": lambda: HistGradientBoostingClassifier(random_state=seed, class_weight=cw),
            "logistic_regression": lambda: LogisticRegression(max_iter=3000, class_weight=cw),
            "svm": lambda: SVC(probability=True, class_weight=cw, random_state=seed),
            "knn": lambda: KNeighborsClassifier(n_neighbors=min(15, max(1, n_samples // 10))),
            "mlp": lambda: MLPClassifier(hidden_layer_sizes=(128, 64), max_iter=400, early_stopping=True,
                                         random_state=seed),
        }
    elif task == "regression":
        if algorithm == "auto":
            algorithm = "ridge" if has_text else ("random_forest" if n_samples <= 100_000 else "gradient_boosting")
        table = {
            "random_forest": lambda: RandomForestRegressor(n_estimators=300, n_jobs=N_JOBS, random_state=seed),
            "extra_trees": lambda: ExtraTreesRegressor(n_estimators=400, n_jobs=N_JOBS, random_state=seed),
            "gradient_boosting": lambda: HistGradientBoostingRegressor(random_state=seed),
            "linear_regression": lambda: LinearRegression(),
            "ridge": lambda: Ridge(),
            "svm": lambda: SVR(),
            "knn": lambda: KNeighborsRegressor(n_neighbors=min(15, max(1, n_samples // 10))),
            "mlp": lambda: MLPRegressor(hidden_layer_sizes=(128, 64), max_iter=400, early_stopping=True,
                                        random_state=seed),
        }
    else:
        raise TrainingError(f"no supervised estimator for task {task}")
    if algorithm not in table:
        raise TrainingError(f"algorithm '{algorithm}' is not available for {task}")
    if algorithm == "gradient_boosting" and has_text:
        raise TrainingError("gradient_boosting does not support free-text features; "
                            "choose random_forest, logistic_regression or ridge")
    return algorithm, table[algorithm]()


def _build_preprocessor(X: pd.DataFrame, roles: dict[str, str]) -> tuple[ColumnTransformer, bool]:
    numeric = [c for c in X.columns if roles[c] == "numeric"]
    categorical = [c for c in X.columns if roles[c] == "categorical"]
    dates = [c for c in X.columns if roles[c] == "datetime"]
    texts = [c for c in X.columns if roles[c] == "text"]
    has_text = bool(texts)
    transformers = []
    if numeric:
        transformers.append(("num", Pipeline([
            ("coerce", FunctionTransformer(_to_numeric, feature_names_out="one-to-one")),
            ("impute", SimpleImputer(strategy="median")),
            ("scale", StandardScaler()),
        ]), numeric))
    if categorical:
        transformers.append(("cat", Pipeline([
            ("str", FunctionTransformer(_to_category_str, feature_names_out="one-to-one")),
            ("onehot", OneHotEncoder(handle_unknown="infrequent_if_exist", max_categories=30,
                                     sparse_output=has_text)),
        ]), categorical))
    if dates:
        transformers.append(("dt", Pipeline([
            ("expand", FunctionTransformer(_datetime_features, feature_names_out=_dt_names)),
            ("impute", SimpleImputer(strategy="median")),
            ("scale", StandardScaler()),
        ]), dates))
    for c in texts:
        transformers.append((f"txt_{re.sub(r'[^A-Za-z0-9]+', '_', str(c))[:30]}", Pipeline([
            ("fill", FunctionTransformer(_fill_text)),
            ("tfidf", TfidfVectorizer(max_features=2000, ngram_range=(1, 2), min_df=1)),
        ]), c))
    if not transformers:
        raise TrainingError("no usable feature columns remain after removing empty, constant and ID columns")
    return ColumnTransformer(transformers, sparse_threshold=0.3 if has_text else 0.0,
                             verbose_feature_names_out=True), has_text


def _dense(M, seed: int, max_dims: int = 50) -> np.ndarray:
    if sparse.issparse(M):
        k = max(2, min(max_dims, M.shape[1] - 1))
        return TruncatedSVD(n_components=k, random_state=seed).fit_transform(M)
    M = np.asarray(M, dtype=float)
    if M.shape[1] > max_dims and M.shape[0] > max_dims:
        return PCA(n_components=max_dims, random_state=seed).fit_transform(M)
    return M


def _embed(M: np.ndarray, method: str, seed: int, notes: list[str]) -> tuple[np.ndarray, str]:
    n = M.shape[0]
    if n < 5 or M.shape[1] < 2:
        if M.shape[1] >= 2:
            return M[:, :2], "Feature"
        return np.column_stack([M[:, 0], np.zeros(n)]), "Feature"
    if method in ("auto", "umap"):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                import umap

                reducer = umap.UMAP(n_components=2, n_neighbors=max(2, min(15, n - 1)), min_dist=0.1,
                                    random_state=seed)
                return reducer.fit_transform(M), "UMAP"
        except Exception as exc:
            notes.append(f"UMAP unavailable ({type(exc).__name__}: {exc}); used t-SNE instead")
            method = "tsne"
    if method == "tsne" and n >= 10:
        from sklearn.manifold import TSNE

        perplexity = float(max(2.0, min(30.0, (n - 1) / 3.0)))
        return TSNE(n_components=2, perplexity=perplexity, init="pca", random_state=seed).fit_transform(M), "t-SNE"
    return PCA(n_components=2, random_state=seed).fit_transform(M), "PCA"


def _clean_name(n: str) -> str:
    return n.split("__", 1)[1] if "__" in n else n


def _importances(pipe: Pipeline, X_test, y_test, task: str, seed: int, notes: list[str]) -> list[dict]:
    model = pipe.named_steps["model"]
    pre = pipe.named_steps["prep"]
    try:
        names = [_clean_name(str(n)) for n in pre.get_feature_names_out()]
    except Exception:
        names = None
    values = None
    if hasattr(model, "feature_importances_"):
        values = np.asarray(model.feature_importances_, dtype=float)
    elif hasattr(model, "coef_"):
        coef = np.asarray(model.coef_, dtype=float)
        values = np.abs(coef).mean(axis=0) if coef.ndim == 2 else np.abs(coef)
    if values is not None and names is not None and len(names) == len(values):
        order = np.argsort(values)[::-1][:20]
        return [{"feature": names[i], "importance": float(values[i])} for i in order]
    if X_test.shape[1] > 60:
        notes.append("feature importance skipped (model has no built-in importance and there are > 60 columns)")
        return []
    sample = X_test.iloc[:1000]
    ys = y_test[:1000]
    scoring = "f1_macro" if task == "classification" else "r2"
    r = permutation_importance(pipe, sample, ys, n_repeats=3, random_state=seed, scoring=scoring, n_jobs=1)
    order = np.argsort(r.importances_mean)[::-1][:20]
    notes.append("feature importance computed by permutation on the test split")
    return [{"feature": str(X_test.columns[i]), "importance": float(r.importances_mean[i])} for i in order]


# ---- main entry -------------------------------------------------------------------------------
def train(cfg: TrainingConfig, loaded: LoadedDataset, out_dir: Path, dataset_name: str, progress) -> dict:
    t_start = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    notes: list[str] = list(loaded.notes)
    seed = cfg.random_seed
    title = cfg.plot_title or dataset_name
    image_mode = loaded.kind == "image"

    # 1) feature table and labels --------------------------------------------------------------
    if image_mode:
        src = loaded.images
        assert src is not None
        progress(0.02, f"extracting morphology features from {len(src)} images")
        feats, kept, errors = feature_matrix(src, cfg.image_size,
                                             lambda i, n: progress(0.02 + 0.45 * i / n, f"image features {i}/{n}"))
        if errors:
            notes.append(f"{len(errors)} image(s) could not be read and were skipped (e.g. {errors[0]})")
        if len(kept) == 0:
            raise TrainingError("no images could be read")
        X = pd.DataFrame(feats, columns=FEATURE_NAMES)
        labels = src.labels_for(cfg.target_column)
        target_name = cfg.target_column if (cfg.target_column and cfg.target_column in src.label_table) else "label"
        y_all = pd.Series([labels[i] for i in kept], name=target_name) if labels else None
        roles = {c: "numeric" for c in X.columns}
        dropped: dict[str, str] = {}
        feature_columns = list(FEATURE_NAMES)
    else:
        df = loaded.frame
        assert df is not None
        if len(df) > cfg.max_rows:
            df = df.sample(cfg.max_rows, random_state=seed)
            notes.append(f"dataset sampled to {cfg.max_rows} rows (max_rows)")
        df = df.copy()
        df.columns = [str(c) for c in df.columns]
        target_name = cfg.target_column
        if target_name is not None and target_name not in df.columns:
            raise TrainingError(f"target column '{target_name}' not found")
        y_all = df[target_name] if target_name else None
        candidates = cfg.feature_columns or [c for c in df.columns if c != target_name]
        missing = [c for c in candidates if c not in df.columns]
        if missing:
            raise TrainingError(f"feature columns not found: {', '.join(missing[:10])}")
        candidates = [c for c in candidates if c != target_name and c not in set(cfg.exclude_columns)]
        roles_all = {c: infer_role(df[c]) for c in candidates}
        dropped = {c: r for c, r in roles_all.items() if r in ("empty", "constant", "id")}
        if dropped:
            notes.append("dropped columns: " + ", ".join(f"{c} ({r})" for c, r in list(dropped.items())[:15]))
        feature_columns = [c for c in candidates if c not in dropped]
        if not feature_columns:
            raise TrainingError("no usable feature columns")
        X = df[feature_columns]
        roles = {c: roles_all[c] for c in feature_columns}

    # 2) task ---------------------------------------------------------------------------------------
    task = cfg.task
    if y_all is None:
        if task in ("classification", "regression"):
            raise TrainingError(f"{task} needs a target/label column; none was selected or found")
        task = "clustering"
    elif task == "auto":
        task = _auto_task(y_all)
    if task == "clustering" and cfg.algorithm not in ("auto", "kmeans"):
        raise TrainingError("clustering supports algorithm 'kmeans' (or 'auto')")
    progress(0.5 if image_mode else 0.1, f"task: {task}")

    result: dict = {"task": task, "kind": loaded.kind, "target": target_name, "feature_columns": feature_columns,
                    "column_roles": roles, "dropped_columns": dropped, "notes": notes, "artifacts": []}

    if task == "clustering":
        return _train_clustering(cfg, X, roles, out_dir, title, image_mode, result, progress, t_start)

    # 3) clean labels ----------------------------------------------------------------------------
    mask = y_all.notna().to_numpy()
    if (~mask).any():
        notes.append(f"{int((~mask).sum())} row(s) without a target value were removed")
    X = X.loc[mask].reset_index(drop=True)
    y_series = y_all.loc[mask].reset_index(drop=True)
    classes: list[str] = []
    if task == "classification":
        y_series = y_series.astype(str)
        counts = y_series.value_counts()
        rare = counts[counts < 2].index.tolist()
        if rare:
            keep = ~y_series.isin(rare)
            X, y_series = X.loc[keep].reset_index(drop=True), y_series.loc[keep].reset_index(drop=True)
            notes.append(f"classes with fewer than 2 samples removed: {', '.join(map(str, rare[:10]))}")
        classes = _class_order(sorted(y_series.unique().tolist()), cfg.class_order, notes)
        if len(classes) < 2:
            raise TrainingError("classification needs at least 2 classes with 2+ samples each")
        y = y_series.to_numpy(dtype=object)
    else:
        y_num = pd.to_numeric(y_series, errors="coerce")
        keep = y_num.notna()
        if (~keep).any():
            notes.append(f"{int((~keep).sum())} non-numeric target value(s) removed")
        X, y = X.loc[keep].reset_index(drop=True), y_num.loc[keep].to_numpy(dtype=float)
    n = len(X)
    if n < 10:
        raise TrainingError(f"only {n} usable samples; at least 10 are required")

    # 4) split ----------------------------------------------------------------------------------------
    stratify = None
    if task == "classification":
        n_test = int(np.ceil(cfg.test_size * n))
        if n_test >= len(classes) and n - n_test >= len(classes):
            stratify = y
        else:
            notes.append("test split is not stratified (too few samples per class)")
    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=cfg.test_size, random_state=seed,
                                                        stratify=stratify)

    # 5) fit --------------------------------------------------------------------------------------------
    pre, has_text = _build_preprocessor(X, roles)
    algo, est = _estimator(task, cfg.algorithm, len(X_train), has_text, cfg.balance_classes, seed)
    pipe = Pipeline([("prep", pre), ("model", est)])
    progress(0.55 if image_mode else 0.2, f"training {algo} on {len(X_train)} samples")
    t_fit = time.time()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        pipe.fit(X_train, y_train)
    fit_s = time.time() - t_fit
    progress(0.7, "evaluating on held-out test split")

    metrics: dict = {}
    cm_labels = classes
    y_pred = pipe.predict(X_test)
    if task == "classification":
        y_pred = np.asarray(y_pred).astype(str)
        y_test_s = np.asarray(y_test).astype(str)
        metrics = {
            "accuracy": float(accuracy_score(y_test_s, y_pred)),
            "balanced_accuracy": float(balanced_accuracy_score(y_test_s, y_pred)),
            "f1_macro": float(f1_score(y_test_s, y_pred, average="macro", zero_division=0)),
            "f1_weighted": float(f1_score(y_test_s, y_pred, average="weighted", zero_division=0)),
            "cohen_kappa": float(cohen_kappa_score(y_test_s, y_pred)),
        }
        if hasattr(pipe, "predict_proba"):
            try:
                proba = pipe.predict_proba(X_test)
                model_classes = [str(c) for c in pipe.named_steps["model"].classes_]
                if len(model_classes) == 2:
                    metrics["roc_auc"] = float(roc_auc_score((y_test_s == model_classes[1]).astype(int), proba[:, 1]))
                else:
                    metrics["roc_auc_ovr_macro"] = float(roc_auc_score(y_test_s, proba, multi_class="ovr",
                                                                       average="macro", labels=model_classes))
            except Exception as exc:
                notes.append(f"ROC AUC not computed: {exc}")
        report = classification_report(y_test_s, y_pred, labels=cm_labels, output_dict=True, zero_division=0)
        result["per_class"] = [{"class": c, "precision": report[c]["precision"], "recall": report[c]["recall"],
                                "f1": report[c]["f1-score"], "support": int(report[c]["support"])}
                               for c in cm_labels if c in report]
        cm = confusion_matrix(y_test_s, y_pred, labels=cm_labels)
        result["confusion_matrix"] = {"labels": cm_labels, "matrix": cm.astype(int).tolist()}
        plots.plot_confusion_matrix(cm, cm_labels, f"{title} - Confusion Matrix", out_dir / "confusion_matrix.png")
        with np.errstate(invalid="ignore", divide="ignore"):
            cm_norm = np.nan_to_num(cm / cm.sum(axis=1, keepdims=True))
        plots.plot_confusion_matrix(cm_norm, cm_labels, f"{title} - Confusion Matrix (row-normalised recall)",
                                    out_dir / "confusion_matrix_normalized.png", normalized=True)
        result["artifacts"] += ["confusion_matrix.png", "confusion_matrix_normalized.png"]
        result["classes"] = cm_labels
        result["class_counts"] = {c: int((np.asarray(y) == c).sum()) for c in cm_labels}
    else:
        rmse = float(np.sqrt(mean_squared_error(y_test, y_pred)))
        metrics = {"mae": float(mean_absolute_error(y_test, y_pred)), "rmse": rmse,
                   "r2": float(r2_score(y_test, y_pred)),
                   "median_absolute_error": float(median_absolute_error(y_test, y_pred))}
        if np.all(np.asarray(y_test) != 0):
            metrics["mape"] = float(np.mean(np.abs((y_test - y_pred) / y_test)))
        plots.plot_pred_vs_actual(np.asarray(y_test), np.asarray(y_pred), f"{title} - Predicted vs Actual",
                                  str(target_name), out_dir / "pred_vs_actual.png")
        result["artifacts"].append("pred_vs_actual.png")
        result["target_summary"] = {"min": float(np.min(y)), "max": float(np.max(y)), "mean": float(np.mean(y))}

    if cfg.cv_folds >= 2:
        progress(0.75, f"{cfg.cv_folds}-fold cross-validation on the training split")
        from sklearn.base import clone

        if task == "classification" and stratify is not None:
            splitter = StratifiedKFold(cfg.cv_folds, shuffle=True, random_state=seed)
        else:
            splitter = KFold(cfg.cv_folds, shuffle=True, random_state=seed)
        scoring = "f1_macro" if task == "classification" else "r2"
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                scores = cross_val_score(clone(pipe), X_train, y_train, cv=splitter, scoring=scoring, n_jobs=1)
            metrics[f"cv_{scoring}_mean"] = float(scores.mean())
            metrics[f"cv_{scoring}_std"] = float(scores.std())
        except Exception as exc:
            notes.append(f"cross-validation failed: {exc}")

    # 6) importance -----------------------------------------------------------------------------------
    progress(0.8, "feature importance")
    try:
        result["feature_importance"] = _importances(pipe, X_test, y_test, task, seed, notes)
    except Exception as exc:
        notes.append(f"feature importance failed: {exc}")
        result["feature_importance"] = []
    if result["feature_importance"]:
        fi = result["feature_importance"][:20]
        plots.plot_feature_importance([f["feature"] for f in fi], [f["importance"] for f in fi],
                                      f"{title} - Top feature importance", out_dir / "feature_importance.png")
        result["artifacts"].append("feature_importance.png")

    # 7) embedding ------------------------------------------------------------------------------------
    if cfg.embedding != "none":
        progress(0.85, "computing 2-D embedding (the first UMAP run compiles kernels and can take ~30 s)")
        idx = _sample_indices(len(X), cfg.max_embedding_points, y if task == "classification" else None, seed)
        M = _dense(pipe.named_steps["prep"].transform(X.iloc[idx]), seed)
        coords, method = _embed(M, cfg.embedding, seed, notes)
        heading = ("High-Content Latent Morphology Embedding Space" if image_mode
                   else "Latent Feature Embedding Space")
        etitle = f"{heading} ({method} 2D Projection)\n{title}"
        if task == "classification":
            labels = [str(v) for v in np.asarray(y)[idx]]
            plots.plot_embedding(coords, labels, None, cm_labels, etitle, method, out_dir / "embedding.png")
        else:
            plots.plot_embedding(coords, None, np.asarray(y)[idx], None, etitle, method, out_dir / "embedding.png",
                                 legend_title=str(target_name))
        result["artifacts"].append("embedding.png")
        result["embedding"] = {"method": method, "points": int(len(idx))}
        (out_dir / "embedding.json").write_text(json.dumps({
            "method": method, "x": coords[:, 0].round(4).tolist(), "y": coords[:, 1].round(4).tolist(),
            "label": [str(v) for v in np.asarray(y)[idx]]}))

    # 8) save ---------------------------------------------------------------------------------------------
    progress(0.95, "saving model")
    artifact = {"format_version": 1, "pipeline": pipe, "task": task, "kind": loaded.kind,
                "feature_columns": feature_columns, "column_roles": roles, "target": target_name,
                "classes": cm_labels if task == "classification" else None, "image_size": cfg.image_size}
    joblib.dump(artifact, out_dir / "model.joblib", compress=3)
    result.update({
        "algorithm": algo, "algorithm_params": {k: to_jsonable(v) for k, v in est.get_params().items()
                                                 if isinstance(v, (int, float, str, bool, type(None)))},
        "metrics": metrics, "n_samples": int(n), "n_train": int(len(X_train)), "n_test": int(len(X_test)),
        "test_size": cfg.test_size, "random_seed": seed,
        "timings": {"fit_s": round(fit_s, 2), "total_s": round(time.time() - t_start, 2)},
        "evaluation_note": "Metrics are computed on a held-out test split not used for fitting. "
                           "They describe this dataset only and do not validate the model for other data.",
    })
    (out_dir / "metadata.json").write_text(json.dumps(result, default=to_jsonable, indent=2))
    return result


def _sample_indices(n: int, k: int, y, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    if n <= k:
        return np.arange(n)
    if y is None:
        return np.sort(rng.choice(n, size=k, replace=False))
    y = np.asarray(y)
    out = []
    for c in np.unique(y):
        idx = np.nonzero(y == c)[0]
        take = max(1, int(round(k * len(idx) / n)))
        out.append(rng.choice(idx, size=min(take, len(idx)), replace=False))
    return np.sort(np.concatenate(out))


def _train_clustering(cfg, X, roles, out_dir, title, image_mode, result, progress, t_start) -> dict:
    notes = result["notes"]
    seed = cfg.random_seed
    pre, has_text = _build_preprocessor(X, roles)
    progress(0.55 if image_mode else 0.2, "preprocessing features for clustering")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        Z = pre.fit_transform(X)
    reducer = None
    if sparse.issparse(Z):
        reducer = TruncatedSVD(n_components=max(2, min(50, Z.shape[1] - 1)), random_state=seed)
        Z = reducer.fit_transform(Z)
    Z = np.asarray(Z, dtype=float)
    n = len(Z)
    if n < 10:
        raise TrainingError(f"only {n} samples; clustering needs at least 10")
    rng = np.random.default_rng(seed)
    sample = rng.choice(n, size=min(n, 3000), replace=False)
    scores: dict[int, float] = {}
    if cfg.n_clusters:
        k = cfg.n_clusters
    else:
        for k_try in range(2, min(10, n - 1) + 1):
            km = KMeans(n_clusters=k_try, random_state=seed, n_init=4).fit(Z[sample])
            if len(set(km.labels_)) > 1:
                scores[k_try] = float(silhouette_score(Z[sample], km.labels_))
        k = max(scores, key=scores.get) if scores else 2
        notes.append(f"number of clusters chosen by silhouette score: k={k}")
    progress(0.7, f"fitting KMeans (k={k})")
    km = KMeans(n_clusters=k, random_state=seed, n_init=10).fit(Z)
    labels = km.labels_
    metrics = {"k": int(k)}
    if len(set(labels)) > 1:
        metrics["silhouette"] = float(silhouette_score(Z[sample], labels[sample]))
        metrics["davies_bouldin"] = float(davies_bouldin_score(Z, labels))
        metrics["calinski_harabasz"] = float(calinski_harabasz_score(Z, labels))
    steps = [("prep", pre)] + ([("svd", reducer)] if reducer is not None else []) + [("model", km)]
    pipe = Pipeline(steps)
    names = [f"Cluster {i}" for i in range(k)]
    sizes = {names[i]: int((labels == i).sum()) for i in range(k)}
    if cfg.embedding != "none":
        progress(0.85, "computing 2-D embedding")
        idx = _sample_indices(n, cfg.max_embedding_points, labels, seed)
        coords, method = _embed(_dense(Z[idx], seed), cfg.embedding, seed, notes)
        heading = "High-Content Latent Morphology Embedding Space" if image_mode else "Latent Feature Embedding Space"
        plots.plot_embedding(coords, [names[i] for i in labels[idx]], None, names,
                             f"{heading} ({method} 2D Projection)\n{title} - unsupervised clusters", method,
                             out_dir / "embedding.png")
        result["artifacts"].append("embedding.png")
        result["embedding"] = {"method": method, "points": int(len(idx))}
    joblib.dump({"format_version": 1, "pipeline": pipe, "task": "clustering", "kind": result["kind"],
                 "feature_columns": result["feature_columns"], "column_roles": roles, "target": None,
                 "classes": names, "image_size": cfg.image_size}, out_dir / "model.joblib", compress=3)
    result.update({"algorithm": "kmeans", "algorithm_params": {"n_clusters": int(k)}, "metrics": metrics,
                   "classes": names, "cluster_sizes": sizes, "k_selection": scores, "n_samples": int(n),
                   "n_train": int(n), "n_test": 0, "random_seed": seed,
                   "timings": {"total_s": round(time.time() - t_start, 2)},
                   "evaluation_note": "Unsupervised clustering: clusters are groupings found in the data, "
                                      "not validated phenotypes."})
    (out_dir / "metadata.json").write_text(json.dumps(result, default=to_jsonable, indent=2))
    return result
