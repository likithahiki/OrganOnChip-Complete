"""Image loading and hand-crafted morphology features.

Each image becomes a fixed-length vector of colour, intensity, texture and shape
descriptors (147 values). These are standard, interpretable image statistics; they
do not depend on any pretrained network or internet download.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageSequence
from scipy import ndimage

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".gif", ".webp"}


class ImageLoadError(Exception):
    pass


def _to_float_rgb(arr: np.ndarray) -> np.ndarray:
    arr = np.asarray(arr)
    if arr.ndim == 3 and arr.shape[0] in (1, 3, 4) and arr.shape[-1] not in (1, 3, 4):
        arr = np.moveaxis(arr, 0, -1)  # CHW -> HWC
    if arr.ndim == 2:
        arr = arr[..., None]
    if arr.ndim != 3:
        raise ImageLoadError(f"unsupported image array shape {arr.shape}")
    if arr.shape[-1] == 1:
        arr = np.repeat(arr, 3, axis=-1)
    elif arr.shape[-1] == 2:
        arr = np.concatenate([arr, arr[..., :1]], axis=-1)
    elif arr.shape[-1] > 3:
        arr = arr[..., :3]
    arr = arr.astype(np.float32)
    if not np.isfinite(arr).all():
        arr = np.nan_to_num(arr)
    hi, lo = float(arr.max()), float(arr.min())
    if hi <= 1.0 and lo >= 0.0:
        return arr
    if lo >= 0 and hi <= 255:
        return arr / 255.0
    rng = hi - lo
    return (arr - lo) / rng if rng > 0 else np.zeros_like(arr)


def load_image(path: Path) -> np.ndarray:
    try:
        with Image.open(path) as im:
            frame = next(iter(ImageSequence.Iterator(im)))
            if frame.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
                return _to_float_rgb(np.array(frame))
            if frame.mode in ("RGBA", "LA", "P", "PA"):
                frame = frame.convert("RGBA")
                bg = Image.new("RGBA", frame.size, (255, 255, 255, 255))
                frame = Image.alpha_composite(bg, frame)
            return _to_float_rgb(np.array(frame.convert("RGB")))
    except Image.DecompressionBombError as exc:
        raise ImageLoadError(f"{path.name}: image too large ({exc})") from exc
    except Exception as exc:
        if path.suffix.lower() in (".tif", ".tiff"):
            try:
                import tifffile

                arr = tifffile.imread(str(path))
                while arr.ndim > 3:
                    arr = arr[0]
                return _to_float_rgb(arr)
            except Exception as exc2:  # pragma: no cover - depends on file
                raise ImageLoadError(f"{path.name}: {exc2}") from exc2
        raise ImageLoadError(f"{path.name}: {exc}") from exc


# ---- image sources -----------------------------------------------------------------
@dataclass
class ImageSource:
    """Either file paths or an in-memory array stack, with optional labels."""

    names: list[str]
    paths: list[Path] | None = None
    array: np.ndarray | None = None
    labels: list[str] | None = None
    label_source: str | None = None
    label_table: dict[str, list[str]] = field(default_factory=dict)   # alternative label columns

    def __len__(self) -> int:
        return len(self.names)

    def load(self, i: int) -> np.ndarray:
        if self.array is not None:
            return _to_float_rgb(self.array[i])
        assert self.paths is not None
        return load_image(self.paths[i])

    def labels_for(self, column: str | None) -> list[str] | None:
        if column and column in self.label_table:
            return self.label_table[column]
        return self.labels


# ---- features ------------------------------------------------------------------------
def _hist(x: np.ndarray, bins: int, lo: float = 0.0, hi: float = 1.0) -> np.ndarray:
    h, _ = np.histogram(x, bins=bins, range=(lo, hi))
    total = h.sum()
    return h / total if total else h.astype(float)


def _otsu(gray: np.ndarray) -> float:
    hist, edges = np.histogram(gray, bins=256, range=(0, 1))
    p = hist.astype(float) / max(1, hist.sum())
    omega = np.cumsum(p)
    mu = np.cumsum(p * (edges[:-1] + edges[1:]) / 2)
    mu_t = mu[-1]
    denom = omega * (1 - omega)
    denom[denom == 0] = np.nan
    sigma_b = (mu_t * omega - mu) ** 2 / denom
    idx = int(np.nanargmax(sigma_b)) if np.isfinite(sigma_b).any() else 128
    return float(edges[idx + 1])


def _component_shape(mask: np.ndarray) -> tuple[float, float, float]:
    labels, n = ndimage.label(mask)
    if n == 0:
        return 0.0, 0.0, 0.0
    sizes = ndimage.sum(mask, labels, index=np.arange(1, n + 1))
    largest = int(np.argmax(sizes)) + 1
    ys, xs = np.nonzero(labels == largest)
    frac = float(len(ys) / mask.size)
    ecc = 0.0
    if len(ys) >= 3:
        cov = np.cov(np.vstack([xs, ys]).astype(float))
        ev = np.sort(np.linalg.eigvalsh(cov))[::-1]
        if ev[0] > 0:
            ecc = float(np.sqrt(max(0.0, 1 - ev[1] / ev[0])))
    return float(n), frac, ecc


def _feature_names() -> list[str]:
    names: list[str] = []
    for c in "RGB":
        names += [f"{c}_mean", f"{c}_std", f"{c}_p10", f"{c}_p50", f"{c}_p90"]
    for c in "HSV":
        names += [f"{c}_mean", f"{c}_std"]
    names += [f"H_hist_{i}" for i in range(12)] + [f"S_hist_{i}" for i in range(8)] + [f"V_hist_{i}" for i in range(8)]
    names += [f"gray_hist_{i}" for i in range(16)]
    names += ["grad_mean", "grad_std", "grad_p90", "edge_density"]
    names += ["dark_fraction", "dark_components", "largest_dark_fraction", "largest_dark_eccentricity"]
    names += ["stain_fraction", "stain_blobs"]
    names += ["glcm_contrast_h", "glcm_homogeneity_h", "glcm_contrast_v", "glcm_homogeneity_v"]
    names += [f"radial_ring_{i}" for i in range(4)]
    names += [f"thumb_{r}_{c}" for r in range(8) for c in range(8)]
    return names


FEATURE_NAMES = _feature_names()


def extract_features(img: np.ndarray, size: int = 64) -> np.ndarray:
    u8 = np.ascontiguousarray((np.clip(img, 0, 1) * 255).astype(np.uint8))
    pil = Image.fromarray(u8).convert("RGB").resize((size, size), Image.Resampling.BILINEAR)
    rgb = np.asarray(pil, dtype=np.float32) / 255.0
    hsv = np.asarray(pil.convert("HSV"), dtype=np.float32) / 255.0
    f: list[float] = []
    for ch in range(3):
        x = rgb[..., ch]
        f += [x.mean(), x.std(), *np.percentile(x, [10, 50, 90])]
    for ch in range(3):
        f += [hsv[..., ch].mean(), hsv[..., ch].std()]
    f += list(_hist(hsv[..., 0], 12)) + list(_hist(hsv[..., 1], 8)) + list(_hist(hsv[..., 2], 8))
    gray = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    f += list(_hist(gray, 16))
    gy, gx = np.gradient(gray)
    mag = np.hypot(gx, gy)
    f += [mag.mean(), mag.std(), float(np.percentile(mag, 90)), float((mag > 0.1).mean())]
    t = _otsu(gray)
    dark = gray < t
    n, frac, ecc = _component_shape(dark)
    f += [float(dark.mean()), n, frac, ecc]
    stain = gray < (gray.mean() - 1.5 * gray.std())
    _, n_blobs = ndimage.label(stain)
    f += [float(stain.mean()), float(n_blobs)]
    q = np.minimum((gray * 8).astype(int), 7)
    for a, b in ((q[:, :-1], q[:, 1:]), (q[:-1, :], q[1:, :])):
        d = np.abs(a - b).astype(float)
        f += [float((d**2).mean()), float((1.0 / (1.0 + d)).mean())]
    yy, xx = np.mgrid[0:size, 0:size]
    r = np.hypot(yy - (size - 1) / 2, xx - (size - 1) / 2) / (size / 2)
    for lo, hi in ((0, 0.25), (0.25, 0.5), (0.5, 0.75), (0.75, 1.01)):
        ring = gray[(r >= lo) & (r < hi)]
        f.append(float(ring.mean()) if ring.size else 0.0)
    thumb = np.asarray(Image.fromarray((gray * 255).astype(np.uint8)).resize((8, 8), Image.Resampling.BILINEAR),
                       dtype=np.float32) / 255.0
    f += list(thumb.ravel())
    out = np.asarray(f, dtype=np.float32)
    assert out.shape[0] == len(FEATURE_NAMES)
    return out


def feature_matrix(source: ImageSource, size: int, progress=None) -> tuple[np.ndarray, list[int], list[str]]:
    """Returns (features, kept_indices, errors)."""
    rows: list[np.ndarray] = []
    kept: list[int] = []
    errors: list[str] = []
    n = len(source)
    for i in range(n):
        try:
            rows.append(extract_features(source.load(i), size))
            kept.append(i)
        except ImageLoadError as exc:
            errors.append(str(exc))
        if progress and (i % 50 == 0 or i == n - 1):
            progress(i + 1, n)
    if not rows:
        return np.zeros((0, len(FEATURE_NAMES)), dtype=np.float32), kept, errors
    return np.vstack(rows), kept, errors
