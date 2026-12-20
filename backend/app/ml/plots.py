"""Result figures in the style of the project's reference charts:
an annotated 'Blues' confusion matrix and a 2-D embedding scatter coloured by class."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

PALETTE = ["#e74c3c", "#e67e22", "#f1c40f", "#9b59b6", "#2ecc71", "#3498db", "#1abc9c", "#34495e",
           "#e84393", "#a0522d", "#7f8c8d", "#16a085", "#c0392b", "#8e44ad", "#27ae60", "#d35400"]
FIGSIZE = (10.24, 7.68)
DPI = 100


def class_colors(classes: list[str]) -> dict[str, str]:
    colors: dict[str, str] = {}
    tab = plt.get_cmap("tab20")
    for i, c in enumerate(classes):
        colors[c] = PALETTE[i] if i < len(PALETTE) else matplotlib.colors.to_hex(tab(i % 20))
    return colors


def plot_confusion_matrix(cm: np.ndarray, labels: list[str], title: str, path: Path, normalized: bool = False) -> None:
    n = len(labels)
    size = (max(FIGSIZE[0], 0.9 * n + 4), max(FIGSIZE[1], 0.75 * n + 3)) if n > 8 else FIGSIZE
    fig, ax = plt.subplots(figsize=size, dpi=DPI)
    data = cm.astype(float)
    im = ax.imshow(data, cmap="Blues", aspect="auto", vmin=0, vmax=max(1e-9, data.max()))
    fig.colorbar(im, ax=ax)
    thresh = data.max() / 2.0 if data.size else 0
    for i in range(n):
        for j in range(n):
            text = f"{data[i, j]:.2f}" if normalized else f"{int(cm[i, j])}"
            ax.text(j, i, text, ha="center", va="center", fontsize=12 if n <= 10 else 8,
                    color="white" if data[i, j] > thresh else "#222222")
    ax.set_xticks(range(n), labels=labels, fontsize=11, rotation=0 if n <= 6 else 45,
                  ha="center" if n <= 6 else "right")
    ax.set_yticks(range(n), labels=labels, fontsize=11, rotation=90 if n <= 6 else 0, va="center")
    ax.set_xlabel("Predicted Class", fontsize=13)
    ax.set_ylabel("Ground Truth Class", fontsize=13)
    ax.set_title(title, fontsize=14, fontweight="bold")
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_embedding(coords: np.ndarray, labels: list[str] | None, values: np.ndarray | None,
                   class_order: list[str] | None, title: str, method: str, path: Path,
                   legend_title: str | None = None) -> None:
    fig, ax = plt.subplots(figsize=FIGSIZE, dpi=DPI)
    if labels is not None:
        order = class_order or sorted(set(labels))
        colors = class_colors(order)
        arr = np.asarray(labels)
        for c in order:
            mask = arr == c
            if mask.any():
                ax.scatter(coords[mask, 0], coords[mask, 1], s=28, alpha=0.8, color=colors[c],
                           label=f"{c}", edgecolors="none")
        ax.legend(loc="upper right", fontsize=10, framealpha=0.9, title=legend_title,
                  markerscale=1.2, ncol=1 if len(order) <= 12 else 2)
    else:
        sc = ax.scatter(coords[:, 0], coords[:, 1], s=26, alpha=0.8, c=values, cmap="viridis", edgecolors="none")
        fig.colorbar(sc, ax=ax, label=legend_title or "value")
    ax.set_xlabel(f"{method} Dimension 1", fontsize=12)
    ax.set_ylabel(f"{method} Dimension 2", fontsize=12)
    ax.set_title(title, fontsize=14, fontweight="bold")
    ax.grid(True, linestyle="--", alpha=0.35)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_feature_importance(names: list[str], values: list[float], title: str, path: Path) -> None:
    k = len(names)
    fig, ax = plt.subplots(figsize=(10.24, max(4.0, 0.32 * k + 1.5)), dpi=DPI)
    y = np.arange(k)[::-1]
    ax.barh(y, values, color="#3b7dd8")
    ax.set_yticks(y, labels=names, fontsize=9)
    ax.set_xlabel("Importance")
    ax.set_title(title, fontsize=13, fontweight="bold")
    ax.grid(True, axis="x", linestyle="--", alpha=0.35)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_pred_vs_actual(y_true: np.ndarray, y_pred: np.ndarray, title: str, target: str, path: Path) -> None:
    fig, ax = plt.subplots(figsize=FIGSIZE, dpi=DPI)
    ax.scatter(y_true, y_pred, s=22, alpha=0.7, color="#3b7dd8", edgecolors="none")
    lo = float(min(np.min(y_true), np.min(y_pred)))
    hi = float(max(np.max(y_true), np.max(y_pred)))
    ax.plot([lo, hi], [lo, hi], "--", color="#e74c3c", label="ideal (y = x)")
    ax.set_xlabel(f"Actual {target}")
    ax.set_ylabel(f"Predicted {target}")
    ax.set_title(title, fontsize=14, fontweight="bold")
    ax.legend()
    ax.grid(True, linestyle="--", alpha=0.35)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
