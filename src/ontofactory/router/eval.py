"""Held-out evaluation of a router model: accuracy, macro-F1, ECE, abstention, confusion.

`model` is anything with predict_proba(work_item, concept_hits) -> {question: {label: p}},
normally a LocalModel. Abstention uses the same rule as policy.decide.
"""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .contract import Thresholds, make_answer, top_label
from .local import expected_calibration_error
from .policy import DATA_DIR, QUESTIONS, decide, get_local_model, load_examples

HELDOUT_PATH = DATA_DIR / "routing_heldout.jsonl"


def macro_f1(truth: Sequence[str], pred: Sequence[str]) -> float:
    """Unweighted mean F1 over the labels present in truth or predictions."""
    labels = sorted(set(truth) | set(pred))
    scores = []
    for c in labels:
        tp = sum(t == c and p == c for t, p in zip(truth, pred))
        fp = sum(t != c and p == c for t, p in zip(truth, pred))
        fn = sum(t == c and p != c for t, p in zip(truth, pred))
        scores.append(2 * tp / (2 * tp + fp + fn) if tp else 0.0)
    return sum(scores) / len(scores) if scores else 0.0


def _rate(flags: Sequence[bool]) -> float:
    return sum(flags) / len(flags) if flags else 0.0


def evaluate(model, heldout_path: str | os.PathLike, thresholds: Thresholds | None = None) -> dict:
    thresholds = thresholds or Thresholds()
    examples = load_examples(heldout_path)
    pairs: dict[str, list] = {q.name: [] for q in QUESTIONS}
    abstained = []
    for ex in examples:
        probs = model.predict_proba(ex, ex["concepts"])
        answers = {q.name: make_answer(q, probs[q.name], "local", thresholds) for q in QUESTIONS}
        abstained.append(decide(ex["id"], answers).abstained)
        for q in QUESTIONS:
            if q.name in ex["targets"]:
                pairs[q.name].append((ex["targets"][q.name], answers[q.name]))
    report: dict = {"n": len(examples), "accuracy": {}, "macro_f1": {}, "ece": {},
                    "undecided_rate": {}, "decided_accuracy": {}, "confusion": {},
                    "abstain_rate": _rate(abstained)}
    for q in QUESTIONS:
        truth = [t for t, _ in pairs[q.name]]
        answers = [a for _, a in pairs[q.name]]
        pred = [top_label(a.probabilities) for a in answers]
        ok = [t == p for t, p in zip(truth, pred)]
        report["accuracy"][q.name] = _rate(ok)
        report["macro_f1"][q.name] = macro_f1(truth, pred)
        report["ece"][q.name] = expected_calibration_error(
            [a.probabilities[p] for a, p in zip(answers, pred)], ok)
        report["undecided_rate"][q.name] = _rate([not a.decided for a in answers])
        report["decided_accuracy"][q.name] = _rate([o for o, a in zip(ok, answers) if a.decided])
        report["confusion"][q.name] = {t: {p: sum(1 for tt, pp in zip(truth, pred) if (tt, pp) == (t, p))
                                           for p in q.labels} for t in q.labels}
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """python -m ontofactory.router.eval [heldout.jsonl]: evaluate the cached local model."""
    argv = sys.argv[1:] if argv is None else argv
    path = Path(argv[0]) if argv else HELDOUT_PATH
    print(json.dumps(evaluate(get_local_model(), path), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
