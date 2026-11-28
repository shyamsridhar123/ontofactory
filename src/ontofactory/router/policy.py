"""SDLC routing policy: the four questions, thresholds, escalation and backend choice.

route() runs once per work item at a stage boundary. The local model answers by default.
When ONTOFACTORY_DECISION_ENDPOINT is set ("auto") or backend="md1", the Microsoft-Decision
service answers first and every question it cannot answer falls back to the local model; each
Answer records the backend that produced it. The local model trains on first use from
data/routing_train.jsonl and is cached as JSON, keyed by a digest of the data and trainer.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path

from . import features, local
from .contract import NOUL, Answer, Question, RoutingDecision, Thresholds, make_answer, top_label
from .features import concept_ids, label_names
from .local import LocalModel
from .md1 import Md1Client

log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent / "data"
TRAIN_PATH = DATA_DIR / "routing_train.jsonl"
BACKENDS = ("auto", "local", "md1")
STATE_MAX_CHARS = 8000
# route's own answers, which the runner posts on the issue as lane:<lane> and type:<work type>
# (lifecycle/runner.py:205 and :249). A later route of the same issue must not read them back as input.
ANSWER_LABELS = ("lane:", "type:")

WORK_TYPE = Question("work_type", "choice", "What kind of work does this software work item ask for?", {
    "feature": "Asks for new behavior or a change to behavior that works as designed today: a new "
               "field, rule, report, screen, setting, workflow or integration.",
    "bug": "Reports behavior that is wrong compared with what users or the documentation expect, "
           "such as a wrong calculation, an error on one action, or data shown to the wrong people, "
           "with no ongoing production outage.",
    "incident": "Production is degraded or down now or was just hit: alerts fired, many users are "
                "blocked, payments or data are failing at scale, or a security event is in progress. "
                "Mitigation comes first.",
    "question": "Asks for information, an explanation or advice and does not yet ask for a change.",
    "chore": "Maintenance with no intended change in behavior: dependency upgrades, refactors, CI and "
             "build, documentation, tests, typo and copy fixes, renames, cleanup.",
})

LANE = Question("lane", "choice", "Which delivery lane should this work item take in a software "
                "factory that proves money and access logic before it ships?", {
    "proof": "The change alters logic that decides money or access: prices, discounts, taxes, totals, "
             "rounding, invoices, payments, refunds, credit limits, ledger postings, payroll, approval "
             "rules, roles, permissions, authentication or data visibility. It needs executable "
             "contracts and proof.",
    "test": "An ordinary code change that normal tests cover: UI and layout, read-only reports, "
            "integrations, performance, infrastructure, refactors, copy fixes, and validation that "
            "does not decide money or access.",
    "human": "A person must decide or act before any code is written: a policy or business decision, "
             "vague or conflicting requirements, a request that needs no code (a question, an admin "
             "task, a data fix, a vendor or legal matter), or an incident that needs coordination.",
})

NEEDS_CODE_GRAPH = Question("needs_code_graph", "noul", "Does this work item need cross-module "
                            "impact analysis over the code graph (callers, dependents, schema users) "
                            "before it can be done safely?", {
    "yes": "It changes or asks about a shared function, a DocType, schema or field used in several "
           "places, hooks or events, a rename or upgrade that crosses modules, or a failure whose "
           "cause may sit in another module.",
    "no": "It is local to one file, screen, template, report or config value, or needs no code.",
})

TOUCHES_MONEY_OR_ACCESS = Question("touches_money_or_access", "noul", "Can the requested change "
                                   "alter an amount of money or who can see or do what?", {
    "yes": "It can change prices, discounts, taxes, totals, rounding, payments, refunds, credit, "
           "ledger postings, payroll or commissions, or roles, permissions, approvals, "
           "authentication, sessions, API keys, sharing or data visibility.",
    "no": "It does not change that logic even if it mentions such words, for example a typo in a "
          "Price label, a misaligned Pay button, or a CI job failing with permission denied on a "
          "cache folder.",
})

QUESTIONS = (WORK_TYPE, LANE, NEEDS_CODE_GRAPH, TOUCHES_MONEY_OR_ACCESS)
LABEL_SETS = {q.name: q.labels for q in QUESTIONS}
# the factory log's route lines record both, so a replay can tell a changed question or rule from noise
QUESTIONS_SHA256 = hashlib.sha256(
    json.dumps([asdict(q) for q in QUESTIONS], sort_keys=True).encode("utf-8")).hexdigest()
RULE_VERSION = 1  # bump when decide() changes how the answers become a lane

_TARGET_KEYS = ("targets", "expected", "gold", "answers", "labels")
_ITEM_KEYS = ("work_item", "item", "input")
_MODELS: dict[str, LocalModel] = {}


# ---------------------------------------------------------------- data
def _target(question: Question, value: object, where: str) -> str:
    if question.type == NOUL and isinstance(value, bool):
        return "yes" if value else "no"
    text = str(value).strip().lower()
    if question.type == NOUL:
        text = {"true": "yes", "false": "no", "1": "yes", "0": "no"}.get(text, text)
    if text not in question.labels:
        raise ValueError(f"{where}: {question.name}={value!r} is not one of {question.labels}")
    return text


def load_examples(path: str | os.PathLike) -> list[dict]:
    """Read routing jsonl into work items with `concepts` and normalised `targets`.

    Targets sit at the top level ({"work_type": "bug", "lane": "test", ...}) or in an object
    under targets/expected/gold/answers/labels; a `labels` list is GitHub labels. The item text
    may sit at the top level or under work_item/item/input. Noul targets accept true/false or
    "yes"/"no".
    """
    examples = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        where = f"{path}:{n}"
        try:
            rec = json.loads(line)
        except ValueError as e:
            raise ValueError(f"{where}: {e}") from None
        if not isinstance(rec, dict):
            raise ValueError(f"{where}: expected a JSON object")
        item = next((rec[k] for k in _ITEM_KEYS if isinstance(rec.get(k), dict)), rec)
        raw = next((rec[k] for k in _TARGET_KEYS if isinstance(rec.get(k), dict)), rec)
        targets = {q.name: _target(q, raw[q.name], where) for q in QUESTIONS
                   if raw.get(q.name) is not None}
        if not targets:
            raise ValueError(f"{where}: no routing targets ({', '.join(LABEL_SETS)})")
        labels = item.get("labels")
        examples.append({
            "id": str(rec.get("id") or item.get("id") or f"line-{n}"),
            "title": str(item.get("title") or ""),
            "body": str(item.get("body") or item.get("text") or ""),
            "labels": label_names(labels if isinstance(labels, list) else []),
            "concepts": concept_ids(rec.get("concepts") or item.get("concepts") or []),
            "targets": targets,
        })
    return examples


# ---------------------------------------------------------------- local model
def default_cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME")
    return Path(base) / "ontofactory" if base else Path.home() / ".cache" / "ontofactory"


def training_digest(train_path: str | os.PathLike = TRAIN_PATH) -> str:
    """sha256 over the training data and the feature and trainer source, so a change to any of
    them retrains on next use."""
    h = hashlib.sha256()
    for p in (Path(train_path), Path(features.__file__), Path(local.__file__)):
        h.update(p.read_bytes())
    return h.hexdigest()


def _load_matching(path: Path, digest: str) -> LocalModel | None:
    try:
        model = LocalModel.load(path)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return model if model.meta.get("train_digest") == digest else None


def get_local_model(model_path: str | os.PathLike | None = None,
                    train_path: str | os.PathLike = TRAIN_PATH) -> LocalModel:
    """Load the cached model for the current training data, training and caching it on first
    use. `model_path` replaces the default cache file under the user cache dir."""
    digest = training_digest(train_path)
    path = Path(model_path) if model_path else default_cache_dir() / f"router-{digest[:16]}.json"
    key = f"{path.resolve()}|{digest}"
    if key in _MODELS:
        return _MODELS[key]
    model = _load_matching(path, digest)
    if model is None:
        model = _train(train_path, digest)
        try:
            model.save(path)
        except OSError as e:
            log.warning("could not cache router model at %s: %s", path, e)
    _MODELS[key] = model
    return model


def fresh_model(train_path: str | os.PathLike = TRAIN_PATH) -> LocalModel:
    """The local model trained in this process from train_path, never read from a cache file. Route lines
    in the factory log and their replay use it, so no file outside the ontofactory checkout (the user-level
    cache any agent running python can rewrite) decides a logged lane. Kept for the life of the process."""
    digest = training_digest(train_path)
    key = f"fresh|{digest}"
    if key not in _MODELS:
        _MODELS[key] = _train(train_path, digest)
    return _MODELS[key]


def _train(train_path: str | os.PathLike, digest: str) -> LocalModel:
    model = local.train(load_examples(train_path), LABEL_SETS)
    model.meta.update(train_digest=digest, train_path=str(train_path))
    # the weights as the cache keeps them, so the process that trained the model routes exactly as every
    # later one that loads it or trains it again, replay included (it compares probabilities to 4 decimals)
    model.models = {name: local.Softmax.from_json(m.to_json()) for name, m in model.models.items()}
    return model


# ---------------------------------------------------------------- policy
def state_text(work_item: dict, concepts: Iterable[str] = ()) -> str:
    """The work item as plain text for the md1 `state` field."""
    lines = [f"Software work item {work_item.get('id') or ''}: {work_item.get('title') or ''}"]
    labels = label_names(work_item.get("labels"))
    if labels:
        lines.append("Labels: " + ", ".join(labels))
    concepts = list(concepts)
    if concepts:
        lines.append("Ontology concepts matched: " + ", ".join(concepts))
    body = (work_item.get("body") or "").strip()
    if body:
        lines += ["", body]
    return "\n".join(lines)[:STATE_MAX_CHARS]


def _describe(a: Answer) -> str:
    if a.p_yes is not None:
        return f"{a.name}: {a.choice or 'undecided'} (p_yes={a.p_yes:.2f}, {a.backend})"
    top = top_label(a.probabilities)
    return f"{a.name}: {a.choice or 'undecided'} (top {top} p={a.probabilities[top]:.2f}, {a.backend})"


def decide(work_item_id: str, answers: dict[str, Answer]) -> RoutingDecision:
    """Apply the DESIGN.md rules: an undecided lane or an undecided touches_money_or_access
    abstains to `human`; touches_money_or_access=yes escalates `test` to `proof`."""
    wt, lane_a = answers["work_type"], answers["lane"]
    graph, money = answers["needs_code_graph"], answers["touches_money_or_access"]
    reasons = [_describe(a) for a in answers.values()]
    work_type = wt.choice or top_label(wt.probabilities)
    if not wt.decided:
        reasons.append(f"work_type undecided; using best guess {work_type}")
    lane, abstained = lane_a.choice, False
    if not lane_a.decided:
        lane, abstained = "human", True
        reasons.append("lane undecided; abstain to human")
    if not money.decided:
        lane, abstained = "human", True
        reasons.append("touches_money_or_access undecided; abstain to human")
    elif money.choice == "yes" and lane == "test":
        lane = "proof"
        reasons.append("touches_money_or_access=yes escalates lane test to proof")
    load_graph = graph.choice != "no"
    if not graph.decided:
        reasons.append("needs_code_graph undecided; loading graph context")
    return RoutingDecision(work_item_id, answers, lane, work_type, load_graph, abstained, reasons)


def lane_source(decision: RoutingDecision) -> str:
    """Which part of the lane policy set the lane, as the factory log's route lines record it."""
    return "abstention" if decision.abstained else "router"


def keyword_lane(title: str, body: str = "") -> str:
    """The lean factory's lane rule, from the router's own word lists and no model or ontology: human
    for a title phrased as a question, proof when the money or access words match, test otherwise."""
    if features.question_title(title):
        return "human"
    found = features.flags(features.words(title) + features.words(body))
    return "proof" if {"money", "access"} & set(found) else "test"


def route(work_item: dict, concept_hits: Iterable = (), backend: str = "auto", *,
          thresholds: Thresholds | None = None, model: LocalModel | None = None,
          model_path: str | os.PathLike | None = None,
          client: Md1Client | None = None) -> RoutingDecision:
    """Route one work item (dict with id, title, body, labels) given its ontology concept hits
    (ids or (id, score) pairs). Labels that carry an earlier route's answer (ANSWER_LABELS) are ignored.
    The decision's provenance records what replay needs to recompute it."""
    if backend not in BACKENDS:
        raise ValueError(f"backend must be one of {BACKENDS}, got {backend!r}")
    work_item = {**work_item, "labels": [label for label in label_names(work_item.get("labels"))
                                         if not label.lower().startswith(ANSWER_LABELS)]}
    thresholds = thresholds or Thresholds()
    hits = list(concept_hits)
    concepts = concept_ids(hits)
    probs: dict[str, dict[str, float]] = {}
    source: dict[str, str] = {}
    notes: list[str] = []
    used = None  # the local model, when it answered
    if backend != "local":
        client = client or Md1Client.from_env()
        if client is None and backend == "md1":
            raise ValueError("backend 'md1' needs ONTOFACTORY_DECISION_ENDPOINT and "
                             "ONTOFACTORY_DECISION_DEPLOYMENT")
        if client is not None:
            got, error = client.ask(state_text(work_item, concepts), QUESTIONS)
            for name, p in got.items():
                if p is not None:
                    probs[name], source[name] = p, "md1"
            missing = [q.name for q in QUESTIONS if q.name not in probs]
            if error:  # reasons reach a public issue comment: the details stay in the local log
                notes.append("md1 unavailable; local model answered every question")
            elif missing:
                notes.append(f"md1 gave no usable answer for {', '.join(missing)}; local answered")
    if len(probs) < len(QUESTIONS):
        used = model or get_local_model(model_path)
        predicted = used.predict_proba(work_item, concepts)
        for q in QUESTIONS:
            if q.name not in probs:
                probs[q.name], source[q.name] = predicted[q.name], "local"
    answers = {q.name: make_answer(q, probs[q.name], source[q.name], thresholds) for q in QUESTIONS}
    decision = decide(str(work_item.get("id", "")), answers)
    decision.reasons[:0] = notes
    decision.provenance = {
        "rule_version": RULE_VERSION, "feature_version": features.FEATURE_VERSION,
        "train_sha256": getattr(used, "meta", {}).get("train_digest"), "questions_sha256": QUESTIONS_SHA256,
        "thresholds": asdict(thresholds), "labels": work_item["labels"],
        "concepts": [h if isinstance(h, str) else list(h) for h in hits], "answered_by": source,
    }
    return decision
