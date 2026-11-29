"""SDLC routing policy: the three questions, thresholds, the lane policy and backend choice.

route() runs once per work item at a stage boundary, and the local model answers every question from the issue
text alone. The live lane is the strictest (test, then proof, then human) of the keyword rule (keyword_lane), the
local router's lane and the typed-fact rule's (typed_fact_hits: proof when a Role, or a Field of fieldtype Currency
or Percent, is among the item's ontology concept hits), and lane_source names the part that set it
(gates/MISSION.md, phase 2). The concept hits reach the typed-fact rule only: the router and the decision service
read no concepts, since live concepts did not beat placebo concepts in replay-1. An unsure router does
not stop the factory: an undecided lane whose top answer is not human, or an undecided money or access answer,
abstains to proof, where plan adds decision card D0 unless the typed-fact rule says proof too. A router lane below
the keyword rule's is a router downgrade, logged in shadow unless [rules] puts router-downgrade in block mode;
[rules] modes turn each part of the router's side of the policy on or off (decide). When
ONTOFACTORY_DECISION_ENDPOINT is set ("auto") or backend="md1", Microsoft-Decision-1.1 answers too, in shadow: its
reply goes into the decision's provenance and sets no lane. Backend "rule" is the lean factory's router: the keyword
lane alone, with no model, no service and no concept hits (keyword_route). The local model trains on first use from
data/routing_train.jsonl and is cached as JSON, keyed by a digest of the data and trainer.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Iterable, Sequence
from dataclasses import asdict
from pathlib import Path

from ..config import DEFAULT_MODES
from . import features, local
from .contract import NOUL, Answer, Question, RoutingDecision, Thresholds, make_answer, top_label
from .features import concept_ids, label_names
from .local import LocalModel
from .md1 import Md1Client

log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent / "data"
TRAIN_PATH = DATA_DIR / "routing_train.jsonl"
BACKENDS = ("auto", "local", "md1", "rule")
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

TOUCHES_MONEY_OR_ACCESS = Question("touches_money_or_access", "noul", "Can the requested change "
                                   "alter an amount of money or who can see or do what?", {
    "yes": "It can change prices, discounts, taxes, totals, rounding, payments, refunds, credit, "
           "ledger postings, payroll or commissions, or roles, permissions, approvals, "
           "authentication, sessions, API keys, sharing or data visibility.",
    "no": "It does not change that logic even if it mentions such words, for example a typo in a "
          "Price label, a misaligned Pay button, or a CI job failing with permission denied on a "
          "cache folder.",
})

# needs_code_graph left in phase 2: it was undecided on 4 of 4 real items, and impact text is now always attached
QUESTIONS = (WORK_TYPE, LANE, TOUCHES_MONEY_OR_ACCESS)
LABEL_SETS = {q.name: q.labels for q in QUESTIONS}
# the factory log's route lines record both, so a replay can tell a changed question or rule from noise
QUESTIONS_SHA256 = hashlib.sha256(
    json.dumps([asdict(q) for q in QUESTIONS], sort_keys=True).encode("utf-8")).hexdigest()
RULE_VERSION = 4  # bump when decide() changes how the answers and the typed-fact hits become a lane
RANK = {"test": 0, "proof": 1, "human": 2}  # strictness: tests only, then proof, then a person decides
TYPED_FIELDTYPES = ("Currency", "Percent")  # a Field hit of these types, or any Role hit, is a typed fact
# the parts of the lane policy [rules] gives a mode, and their modes when it does not
ESCALATION, DOWNGRADE, ABSTENTION = "router-escalation", "router-downgrade", "strictest-path-abstention"
ROUTE_MODES = {rule: DEFAULT_MODES[rule] for rule in (ESCALATION, DOWNGRADE, ABSTENTION)}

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


def decide(work_item_id: str, answers: dict[str, Answer], keyword: str | None = None,
           modes: dict[str, str] | None = None, typed_facts: Sequence[str] = ()) -> RoutingDecision:
    """The lane policy. The router's lane: an undecided lane whose top answer is human abstains to human; any
    other undecided lane, or an undecided touches_money_or_access, abstains to proof, where plan adds card D0;
    touches_money_or_access=yes escalates test to proof. Given the keyword rule's lane, the live lane is the
    stricter of the two (RANK), and a tie is the keyword rule's: the lean factory has that lane too. modes ([rules],
    ROUTE_MODES where they say nothing) decide which part acts: a router lane above the keyword rule's sets the lane
    only while router-escalation (strictest-path-abstention for an abstention) is in block mode, and one below it
    only while router-downgrade is; otherwise the keyword rule's lane stands. typed_facts, the ids typed_fact_hits
    found, make the typed-fact rule's lane proof (else test): it raises the lane those parts gave only when it is
    strictly stricter, and then sets lane_source, which a tie leaves as it was. A tie with an abstention to proof gets
    no card D0, since its no could not lower the lane. No [rules] mode governs the typed-fact rule."""
    modes = {**ROUTE_MODES, **(modes or {})}
    wt, lane_a, money = answers["work_type"], answers["lane"], answers["touches_money_or_access"]
    reasons = [_describe(a) for a in answers.values()]
    work_type = wt.choice or top_label(wt.probabilities)
    if not wt.decided:
        reasons.append(f"work_type undecided; using best guess {work_type}")
    lane, source = lane_a.choice or top_label(lane_a.probabilities), "router"
    if lane == "human":
        if not lane_a.decided:
            source = "abstention"
            reasons.append("lane undecided, top answer human; abstain to human")
    elif not (lane_a.decided and money.decided):
        reasons.append(f"{'lane' if not lane_a.decided else money.name} undecided; abstain to proof with "
                       "decision card D0")
        lane, source = "proof", "abstention"
    elif money.choice == "yes" and lane == "test":
        lane = "proof"
        reasons.append("touches_money_or_access=yes escalates lane test to proof")
    router, abstained = lane, source == "abstention"
    if keyword == lane:
        source = "keyword"
    elif keyword is not None:
        rule = DOWNGRADE if RANK[keyword] > RANK[lane] else ABSTENTION if abstained else ESCALATION
        if modes[rule] == "block":
            reasons.append(f"{rule} acts: the router's {lane} over the keyword rule's {keyword}")
        else:
            reasons.append(f"keyword rule: {keyword}; the router's {lane} is a {rule}, {modes[rule]} here, and acts "
                           "on nothing")
            lane, source = keyword, "keyword"
    if typed_facts and RANK[lane] < RANK["proof"]:
        reasons.append(f"typed-fact rule: {', '.join(typed_facts)} among the ontology concepts raises lane {lane} to "
                       "proof")
        lane, source = "proof", "typed-fact"
    elif typed_facts and (lane, source) == ("proof", "abstention"):
        reasons.append(f"no card D0: the typed-fact rule says proof too ({', '.join(typed_facts)} among the ontology "
                       "concepts), so a no could not lower the lane")
    return RoutingDecision(work_item_id, answers, lane, work_type, True, abstained, reasons, lane_source=source,
                           router_lane=router, keyword_lane=keyword)


def lane_source(decision: RoutingDecision) -> str:
    """Which part of the lane policy set the lane, as the factory log's route lines record it. A decision that does
    not say (an injected router's) is an abstention when it abstained, else the router's."""
    return getattr(decision, "lane_source", None) or ("abstention" if decision.abstained else "router")


def router_downgrade(decision: RoutingDecision) -> str | None:
    """The router's own lane when it is below the keyword rule's (the live lane, for a decision that does not name
    the keyword rule's): a router downgrade. It acts only while [rules] router-downgrade is in block mode, and stays
    in shadow until the public replay clears it (gates/MISSION.md, phase 2). None otherwise, and for a decision that
    names no router lane (the rule backend's, an injected router's)."""
    router = getattr(decision, "router_lane", None)
    keyword = getattr(decision, "keyword_lane", None) or decision.lane
    return router if router is not None and RANK[router] < RANK[keyword] else None


def keyword_lane(title: str, body: str = "") -> str:
    """The lean factory's lane rule, from the router's own word lists and no model or ontology: human
    for a title phrased as a question, proof when the money or access words match, test otherwise."""
    if features.question_title(title):
        return "human"
    found = features.flags(features.words(title) + features.words(body))
    return "proof" if {"money", "access"} & set(found) else "test"


def typed_fact_hits(concept_hits: Sequence) -> list[str]:
    """The typed-fact rule's evidence, as replay-1 ran it (experiments/replay-1/make_replay_1.py:112-117): the ids of
    the concept hits that are a Role node, or a Field node whose fieldtype is Currency or Percent. Its lane is proof
    when there is one, test otherwise. A hit is an id, an (id, score) pair or a concepts_for_text hit, the only kind
    that names a Field's fieldtype."""
    return [nid for nid, hit in zip(concept_ids(concept_hits), concept_hits) if nid.startswith("Role:")
            or (nid.startswith("Field:") and getattr(hit, "fieldtype", None) in TYPED_FIELDTYPES)]


def keyword_route(work_item: dict) -> RoutingDecision:
    """The lean factory's route, backend "rule": keyword_lane over the title and body, set by the keyword rule, with
    every answer the rule's (probability 1 for its pick) and no model, ontology or decision service. The rule tells a
    question (a title phrased as one) from other work and nothing more, so any other item is a feature."""
    title, body = str(work_item.get("title") or ""), str(work_item.get("body") or "")
    lane = keyword_lane(title, body)
    words = features.words(title) + features.words(body)
    picked = {"work_type": "question" if features.question_title(title) else "feature", "lane": lane,
              "touches_money_or_access": "yes" if {"money", "access"} & set(features.flags(words)) else "no"}
    answers = {q.name: make_answer(q, {label: float(label == picked[q.name]) for label in q.labels}, "rule")
               for q in QUESTIONS}
    decision = RoutingDecision(str(work_item.get("id", "")), answers, lane, picked["work_type"], True, False,
                               [f"keyword rule: {lane} (backend rule: no model and no ontology)"],
                               lane_source="keyword", keyword_lane=lane)
    decision.provenance = {"rule_version": RULE_VERSION, "labels": work_item.get("labels") or [], "concepts": [],
                           "answered_by": dict.fromkeys(answers, "rule"), "keyword_lane": lane, "router_lane": None}
    return decision


def route(work_item: dict, concept_hits: Iterable = (), backend: str = "auto", *,
          thresholds: Thresholds | None = None, model: LocalModel | None = None,
          model_path: str | os.PathLike | None = None,
          client: Md1Client | None = None, modes: dict[str, str] | None = None) -> RoutingDecision:
    """Route one work item (dict with id, title, body, labels) given its ontology concept hits (ids, (id, score) pairs
    or concepts_for_text hits, which the runner passes). Labels that carry an earlier route's answer (ANSWER_LABELS)
    are ignored. The local model answers every question from the text alone, whatever hits are passed; a decision
    service answers in shadow, from the text alone too; the hits feed the typed-fact rule only (typed_fact_hits);
    modes are the [rules] modes of the lane policy's parts (decide). The decision's provenance records what replay
    needs to recompute it, the typed-fact lane and the hits that made it proof, and under "md" the service's reply
    (Md1Client.ask), which no lane reads. Backend "rule" is keyword_route, which reads no hits."""
    if backend not in BACKENDS:
        raise ValueError(f"backend must be one of {BACKENDS}, got {backend!r}")
    work_item = {**work_item, "labels": [label for label in label_names(work_item.get("labels"))
                                         if not label.lower().startswith(ANSWER_LABELS)]}
    if backend == "rule":
        return keyword_route(work_item)
    thresholds = thresholds or Thresholds()
    hits = list(concept_hits)
    shadow = None
    if backend != "local":
        client = client or Md1Client.from_env()
        if client is None and backend == "md1":
            raise ValueError("backend 'md1' needs ONTOFACTORY_DECISION_ENDPOINT and "
                             "ONTOFACTORY_DECISION_DEPLOYMENT")
        if client is not None:
            shadow = client.ask(state_text(work_item), QUESTIONS)
    used = model or get_local_model(model_path)
    predicted = used.predict_proba(work_item)
    answers = {q.name: make_answer(q, predicted[q.name], "local", thresholds) for q in QUESTIONS}
    keyword = keyword_lane(str(work_item.get("title") or ""), str(work_item.get("body") or ""))
    modes = {**ROUTE_MODES, **(modes or {})}
    typed = typed_fact_hits(hits)
    decision = decide(str(work_item.get("id", "")), answers, keyword, modes, typed)
    decision.provenance = {
        "rule_version": RULE_VERSION, "feature_version": features.FEATURE_VERSION,
        "train_sha256": getattr(used, "meta", {}).get("train_digest"), "questions_sha256": QUESTIONS_SHA256,
        "thresholds": asdict(thresholds), "labels": work_item["labels"],
        "concepts": [h if isinstance(h, str) else list(h) for h in hits],
        "answered_by": dict.fromkeys(answers, "local"), "keyword_lane": keyword, "router_lane": decision.router_lane,
        "typed_fact_lane": "proof" if typed else "test", "typed_fact_hits": typed,
        "modes": modes, **({"md": shadow} if shadow is not None else {}),
    }
    return decision
