"""Held-out evaluation of a router: per-question model metrics, and a replay of any lane policy.

evaluate(): `model` is anything with predict_proba(work_item, concept_hits) -> {question: {label: p}},
normally a LocalModel; accuracy, macro-F1, ECE, abstention and confusion per question. Abstention uses
the same rule as policy.decide.

replay(): any number of lane policies on the same labelled items. A policy is a callable that maps an
item (the policy.load_examples shape) to (lane, lane probabilities or None), so the local router, a
keyword rule, a remote decision service or a constant all compare on one footing, with exact McNemar
tests between each pair.
"""
from __future__ import annotations

import itertools
import json
import math
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from .contract import Thresholds, make_answer, top_label
from .local import expected_calibration_error
from .policy import DATA_DIR, LABEL_SETS, QUESTIONS, decide, get_local_model, load_examples

HELDOUT_PATH = DATA_DIR / "routing_heldout.jsonl"
Z95 = 1.959963984540054  # two-sided 95% normal quantile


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


def wilson(k: int, n: int, z: float = Z95) -> list[float] | None:
    """Wilson score interval for k successes in n trials, to 4 decimals; None when n is 0."""
    if not n:
        return None
    p, z2 = k / n, z * z
    center = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided McNemar p, to 4 decimals: twice the binomial(b + c, 1/2) tail of the smaller count."""
    n = b + c
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n
    return round(min(1.0, 2 * tail), 4)


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


def replay(policies: Mapping[str, Callable[[dict], tuple]], examples: Sequence[dict]) -> dict:
    """Each lane policy on the same examples that carry a lane target. Per policy: its lane per item,
    lane accuracy, macro-F1, unsafe misses (labelled proof sent to test) with a Wilson 95% interval,
    human stops, ECE of the top lane when the policy gives probabilities (else None) and the confusion
    matrix. Per pair: exact McNemar on lane correctness. Rates are rounded to 4 decimals."""
    rows = [ex for ex in examples if "lane" in ex["targets"]]
    truth = [ex["targets"]["lane"] for ex in rows]
    lanes = LABEL_SETS["lane"]
    report, right = {}, {}
    for name, policy in policies.items():
        answers = [policy(ex) for ex in rows]
        pred = [lane for lane, _ in answers]
        right[name] = [t == p for t, p in zip(truth, pred)]
        sent = [p for t, p in zip(truth, pred) if t == "proof"]
        unsafe = sent.count("test")
        probs = [p for _, p in answers]
        ece = None
        if probs and all(probs):
            top = [top_label(p) for p in probs]
            ece = expected_calibration_error([p[t] for p, t in zip(probs, top)], [t == u for t, u in zip(truth, top)])
        report[name] = {
            "lanes": {ex["id"]: lane for ex, lane in zip(rows, pred)},
            "lane_accuracy": _r(_rate(right[name])),
            "macro_f1": _r(macro_f1(truth, pred)),
            "unsafe_misses": {"count": unsafe, "of": len(sent), "rate": _r(unsafe / len(sent)) if sent else None,
                              "wilson95": wilson(unsafe, len(sent))},
            "human_stops": pred.count("human"),
            "human_stop_rate": _r(_rate([p == "human" for p in pred])),
            "ece": _r(ece),
            "confusion": {t: {p: sum(1 for tt, pp in zip(truth, pred) if (tt, pp) == (t, p)) for p in lanes}
                          for t in lanes},
        }
    pairs = []
    for a, b in itertools.combinations(policies, 2):
        only_a = sum(x and not y for x, y in zip(right[a], right[b]))
        only_b = sum(y and not x for x, y in zip(right[a], right[b]))
        pairs.append({"a": a, "b": b, "only_a_right": only_a, "only_b_right": only_b, "p_exact": mcnemar(only_a, only_b)})
    return {"n": len(rows), "policies": report, "mcnemar": pairs}


def main(argv: Sequence[str] | None = None) -> int:
    """python -m ontofactory.router.eval [heldout.jsonl]: evaluate the cached local model."""
    argv = sys.argv[1:] if argv is None else argv
    path = Path(argv[0]) if argv else HELDOUT_PATH
    print(json.dumps(evaluate(get_local_model(), path), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
