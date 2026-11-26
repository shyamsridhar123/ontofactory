"""Stdlib multinomial logistic regression with temperature scaling, one model per question.

Training is mini-batch gradient descent on softmax cross-entropy with an L2 penalty and a
fixed shuffle seed. Each question holds out a stratified validation split; a temperature is
fitted on it by minimising negative log-likelihood, and the before/after validation NLL and
ECE are kept in the model's calibration record.
"""
from __future__ import annotations

import json
import math
import os
import random
import tempfile
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .features import DIM, FEATURE_VERSION, featurize

FORMAT = "ontofactory.router.local/1"
EPOCHS = 20
LR = 2.0
L2 = 1e-3
BATCH_SIZE = 16
SEED = 0
VAL_FRACTION = 0.2
T_MIN, T_MAX = 0.25, 8.0


def softmax(z: Sequence[float]) -> list[float]:
    m = max(z)
    e = [math.exp(v - m) for v in z]
    s = sum(e)
    return [v / s for v in e]


@dataclass
class Softmax:
    labels: list[str]
    bias: list[float]
    weights: dict[int, list[float]]
    temperature: float = 1.0
    calibration: dict = field(default_factory=dict)

    def logits(self, x: dict[int, float]) -> list[float]:
        z = list(self.bias)
        for f, v in x.items():
            w = self.weights.get(f)
            if w is not None:
                for j, wj in enumerate(w):
                    z[j] += v * wj
        return z

    def proba(self, x: dict[int, float]) -> dict[str, float]:
        t = self.temperature
        return dict(zip(self.labels, softmax([v / t for v in self.logits(x)])))

    def to_json(self) -> dict:
        return {
            "labels": self.labels,
            "bias": [round(b, 6) for b in self.bias],
            "temperature": self.temperature,
            "calibration": self.calibration,
            "weights": {str(f): [round(v, 6) for v in w] for f, w in self.weights.items()},
        }

    @classmethod
    def from_json(cls, d: dict) -> Softmax:
        return cls(list(d["labels"]), [float(b) for b in d["bias"]],
                   {int(f): [float(v) for v in w] for f, w in d["weights"].items()},
                   float(d.get("temperature", 1.0)), dict(d.get("calibration", {})))


def train_softmax(X: Sequence[dict[int, float]], y: Sequence[int], labels: Sequence[str], *,
                  epochs: int = EPOCHS, lr: float = LR, l2: float = L2,
                  batch_size: int = BATCH_SIZE, seed: int = SEED) -> Softmax:
    """Fit softmax regression on featurize() vectors (binary features, one value per example).

    The last label is the reference class with weights fixed at zero (the identifiable form of
    multinomial logistic regression; for two labels it is plain logistic regression). Gradients
    are summed over each mini-batch using the weights from before the batch. The L2 penalty is
    applied as weight decay once per epoch over all weights.
    """
    if any(len(set(x.values())) > 1 for x in X):
        raise ValueError("train_softmax expects featurize() vectors: one value per example")
    k = len(labels)
    feats = sorted(set().union(*X))
    pos = {f: n for n, f in enumerate(feats)}
    rows = [([pos[f] for f in x], next(iter(x.values()), 0.0)) for x in X]
    W = [[0.0] * len(feats) for _ in range(k - 1)]
    bias = [0.0] * (k - 1)
    rng = random.Random(seed)
    order = list(range(len(rows)))
    n_batches = -(-len(order) // batch_size)
    decay = (1.0 - lr * l2) ** n_batches
    for _ in range(epochs):
        rng.shuffle(order)
        for start in range(0, len(order), batch_size):
            steps = []
            for i in order[start:start + batch_size]:
                idx, v = rows[i]
                z = [b + v * sum(map(w.__getitem__, idx)) for b, w in zip(bias, W)]
                p = softmax(z + [0.0])
                p[y[i]] -= 1.0
                steps.append((idx, v, p))
            for idx, v, p in steps:
                for w, d in zip(W, p):
                    c = -lr * v * d
                    for f in idx:
                        w[f] += c
            for j in range(k - 1):
                bias[j] -= lr * sum(p[j] for _, _, p in steps) / len(steps)
        W = [list(map(decay.__mul__, w)) for w in W]
    weights = {f: [W[j][n] for j in range(k - 1)] + [0.0] for f, n in pos.items()}
    return Softmax(list(labels), bias + [0.0], weights)


def nll(logits: Sequence[Sequence[float]], y: Sequence[int], temperature: float = 1.0) -> float:
    total = 0.0
    for z, yi in zip(logits, y):
        total -= math.log(max(softmax([v / temperature for v in z])[yi], 1e-12))
    return total / max(len(y), 1)


def fit_temperature(logits: Sequence[Sequence[float]], y: Sequence[int]) -> float:
    """Temperature in [T_MIN, T_MAX] (log grid) minimising validation NLL; 1.0 unless beaten."""
    best_t, best = 1.0, nll(logits, y)
    for i in range(81):
        t = T_MIN * (T_MAX / T_MIN) ** (i / 80)
        score = nll(logits, y, t)
        if score < best - 1e-12:
            best_t, best = t, score
    return best_t


def expected_calibration_error(confidences: Sequence[float], correct: Sequence[bool],
                               bins: int = 10) -> float:
    """ECE with equal-width confidence bins: sum over bins of |accuracy - confidence| * share."""
    if not confidences:
        return 0.0
    gap = [0.0] * bins
    for c, ok in zip(confidences, correct):
        b = min(int(c * bins), bins - 1)
        gap[b] += (1.0 if ok else 0.0) - c
    return sum(abs(g) for g in gap) / len(confidences)


def stratified_split(y: Sequence[int], fraction: float, seed: int) -> tuple[list[int], list[int]]:
    """Per-label shuffle; floor(fraction * n) of each label goes to validation."""
    rng = random.Random(seed)
    by_label: dict[int, list[int]] = {}
    for i, label in enumerate(y):
        by_label.setdefault(label, []).append(i)
    train, val = [], []
    for label in sorted(by_label):
        idx = by_label[label]
        rng.shuffle(idx)
        n_val = int(len(idx) * fraction)
        val += idx[:n_val]
        train += idx[n_val:]
    return sorted(train), sorted(val)


def _calibration(model: Softmax, X: Sequence[dict[int, float]], y: Sequence[int]) -> dict:
    logits = [model.logits(x) for x in X]
    t = fit_temperature(logits, y)

    def ece(temp: float) -> float:
        probs = [softmax([v / temp for v in z]) for z in logits]
        conf = [max(p) for p in probs]
        return expected_calibration_error(conf, [p.index(max(p)) == yi for p, yi in zip(probs, y)])

    hits = sum(z.index(max(z)) == yi for z, yi in zip(logits, y))
    return {"temperature": round(t, 4), "n_val": len(y), "val_accuracy": round(hits / len(y), 4),
            "val_nll_before": round(nll(logits, y), 4), "val_nll_after": round(nll(logits, y, t), 4),
            "val_ece_before": round(ece(1.0), 4), "val_ece_after": round(ece(t), 4)}


def train_question(X: Sequence[dict[int, float]], y: Sequence[int], labels: Sequence[str], *,
                   val_fraction: float = VAL_FRACTION, seed: int = SEED, **hyper) -> Softmax:
    """Train on the stratified train split, then fit the temperature on the validation split."""
    tr, va = stratified_split(y, val_fraction, seed)
    model = train_softmax([X[i] for i in tr], [y[i] for i in tr], labels, seed=seed, **hyper)
    if len(va) < 2:
        model.calibration = {"temperature": 1.0, "n_val": len(va),
                             "note": "validation split too small; temperature left at 1.0"}
        return model
    model.calibration = _calibration(model, [X[i] for i in va], [y[i] for i in va])
    model.temperature = model.calibration["temperature"]
    return model


@dataclass
class LocalModel:
    models: dict[str, Softmax]
    dim: int = DIM
    meta: dict = field(default_factory=dict)

    def predict_proba(self, work_item: dict, concept_hits: Iterable = ()) -> dict[str, dict[str, float]]:
        x = featurize(work_item, concept_hits, self.dim)
        return {name: m.proba(x) for name, m in self.models.items()}

    def save(self, path: str | os.PathLike) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"format": FORMAT, "dim": self.dim, "meta": self.meta,
                "models": {name: m.to_json() for name, m in self.models.items()}}
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, separators=(",", ":"))
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return path

    @classmethod
    def load(cls, path: str | os.PathLike) -> LocalModel:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("format") != FORMAT:
            raise ValueError(f"{path}: not a {FORMAT} model")
        meta = data.get("meta", {})
        if meta.get("feature_version") != FEATURE_VERSION:
            raise ValueError(f"{path}: feature version {meta.get('feature_version')} != {FEATURE_VERSION}")
        models = {name: Softmax.from_json(m) for name, m in data["models"].items()}
        return cls(models, int(data["dim"]), meta)


def train(examples: Sequence[dict], label_sets: dict[str, Sequence[str]], *, dim: int = DIM,
          seed: int = SEED, val_fraction: float = VAL_FRACTION, **hyper) -> LocalModel:
    """One model per question. Each example is a work item dict (title, body, labels) with
    `concepts` (ontology ids) and `targets` ({question: label}); missing targets are skipped."""
    started = time.perf_counter()
    X = [featurize(ex, ex.get("concepts") or (), dim) for ex in examples]
    models = {}
    for name, labels in label_sets.items():
        labels = list(labels)
        rows = [(x, labels.index(ex["targets"][name])) for x, ex in zip(X, examples)
                if name in ex.get("targets", {})]
        if not rows:
            raise ValueError(f"no training examples carry a {name!r} target")
        xs, ys = zip(*rows)
        models[name] = train_question(xs, ys, labels, val_fraction=val_fraction, seed=seed, **hyper)
    meta = {"feature_version": FEATURE_VERSION, "n_examples": len(examples), "seed": seed,
            "val_fraction": val_fraction,
            "hyper": {"epochs": EPOCHS, "lr": LR, "l2": L2, "batch_size": BATCH_SIZE, **hyper},
            "train_seconds": round(time.perf_counter() - started, 3)}
    return LocalModel(models, dim, meta)
