"""`ontofactory replay`: recompute an item's decision lines from the factory log (gates/MISSION.md, "Commands").

Inputs come from the line itself (the issue text the router read, its labels, the base and head), git objects
in --repo, the untracked <repo>/.ontofactory/upstream/ snapshot and, for Bend, the protected evidence archive.
Replay reads git objects without changing the --repo working tree or consulting GitHub or any other remote service.

The runner routes with route_at, the function replay recomputes route lines with: the [router] config and [rules]
modes of the base's tree, read from git objects, and the local model trained in this process, over the issue text
alone. Routing reads no ontology, so route_at builds nothing. A route line matches when the lane, its lane_source and
the router probabilities to 4 decimals are the same, and so are the snapshot's digest, which the line pins for the
item's check lines (compared first, so a changed snapshot is named as the cause), the thresholds and modes of the
base's config, the training digest, FEATURE_VERSION, the question wording's digest and the rule version. A line of
backend md, which Microsoft Decision-1.1 answered, is recomputed from the reply it records and never by calling the
service: the reply must name no error, the routing state rebuilt from the issue text must have the sha256 the line
records, the reply then goes through the same policy, and who answered each question must match too. A line of
backend rule (the lean factory's keyword lane) is recomputed from its issue text alone, and so is --lean's verdict
for any route line. A router-downgrade line matches when
the route line before it, recomputed (a line of backend md under the same checks), has a router lane below the
keyword rule's, the downgrade's verdict, whether it acted (the base's router-downgrade mode) and the same rule
version. An agent-escalation line matches when the item is in the test lane and the agent line just before it is
the named agent's call, whose recorded RESULT line is NEEDS_PROOF. A check-escalation line matches when every rule it
names fires, recomputed on the base and head it names in the test lane. A check line is recomputed with
`ontofactory check` (lifecycle/check.py) on the base and head it names, in the lane the item's lines before it set
(lane_of), and matches when the verdict and rule_version are the same; on an empty diff (head equal to base) only
R-GUARD can fire. A fail-to-pass line matches when the tests it ran are the first of the tests base..commit adds or
changes (read from git objects), it stopped at the first that failed on the base and passed on the branch or ran
them all, and its verdict and the test it names follow from the outcomes it records; replay runs no test. A
frozen-check line matches when the manifest, the check and its frozen version at the commit, read from git objects,
give its digests and assertion floor, and its verdict follows from the floor and the reviewer reply it records.
A held-out line matches when its verdict follows from the exit code and counts it records, by the rule verify judges
the repository tests with; replay runs no test.
A review-diff line matches when the diff from the base to the head it names, built from git objects without the files
it lists as left out, has the sha256 it records, its verdict follows from the reviewer reply it records (the RESULT
line and the findings), the head it names is the line's own commit (sha) and its rule_version is the runner's;
replay calls no agent.
A bend-verification line checks the protected historical receipt, kernel diagnostics and exact Git anchors in
every mode. It neither runs a checker nor consults live approval; graph, ontology and lean do not replace evidence.
Every other line it cannot recompute is a MISMATCH, and under --graph or --ontology an ERROR.

With --agents, replay recomputes the item's agent lines instead of its decision lines. An agent line matches when its
deployment is the model its role names in the config of the line's commit ([engine] models, else model), and, for a
counted call, when the model its events report is that model too.
"""

from __future__ import annotations

import hashlib
import io
import re
import subprocess
import tarfile
import tempfile
import tomllib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from ..config import CONFIG_FILE, Config, ConfigError, from_dict, load_config
from ..pdd.bend_app_snapshot import _git_command
from ..router.md1 import Md1Error
from ..router.policy import DOWNGRADE, keyword_lane, lane_source, route, router_downgrade
from . import attempts
from .model import WorkItem, route_record

CHECK_RULES = attempts.CHECK_RULES  # `ontofactory check` (lifecycle/check.py)
UPSTREAM = (".ontofactory", "upstream")  # untracked, so read where it is in --repo, never from git
SHA = re.compile(r"[0-9a-f]{40}")
# what a recomputed route line is compared on besides its verdict, lane_source and probabilities
ROUTE_INPUTS = ("thresholds", "train_sha256", "feature_version", "questions_sha256", "rule_version", "modes")


def replay(repo: str | Path, record: str | Path, item: str, at: str, *, lean: bool = False,
           graph: str | Path | None = None, ontology: str | Path | None = None,
           agents: bool = False) -> tuple[list[str], int]:
    """(output lines, exit code) for the decision lines of `item` that ontofactory commit `at` wrote.
    Default: `<seq> match` or `<seq> MISMATCH <detail>`, exit 1 on any mismatch. lean: `<seq> <verdict>`
    of the lean factory. graph or ontology: `<seq> <verdict> graph=<sha256> ontology=<sha256>`, the
    digests of the files the recomputation used (for an input replay built, as saved), and `<seq> ERROR
    <reason>` with exit 1 for a line it cannot recompute, so an ablation that decided nothing is never read
    as a changed verdict. Native lines report historical matches or mismatches in every mode, never a new verdict.
    agents: the item's agent lines in place of its decision lines, each matched as the default matches (_agent)."""
    if not Path(record).is_file():
        raise FileNotFoundError(f"no factory log at {record}")
    mine = [rec for rec, _ in attempts.read(record) if rec.get("item") == item]
    kind = "agent" if agents else "decision"
    lines = [rec for rec in mine if rec.get("kind") == kind and rec.get("ontofactory_commit") == at]
    out, code = [], 0
    with tempfile.TemporaryDirectory(prefix="ontofactory-replay-", ignore_cleanup_errors=True) as tmp:
        inputs = Inputs(repo, tmp, graph, ontology)
        for rec in lines:
            seq = rec["seq"]
            native = rec.get("rule") == attempts.BEND_VERIFICATION
            if lean and not native:
                out.append(f"{seq} {lean_verdict(rec)}")
                continue
            before = [r for r in mine if r["seq"] < seq]
            got = recompute(rec, inputs, before)
            if not native and (graph or ontology):
                if isinstance(got, str):
                    out.append(f"{seq} ERROR {got}")
                    code = 1
                else:
                    used = inputs.at(rec.get("head") or rec.get("base") or rec["sha"])
                    out.append(f"{seq} {got['verdict']} graph={used.graph_sha256} ontology={used.ontology_sha256}")
                continue
            found = [got] if isinstance(got, str) else differences(got, rec)
            status = "MISMATCH " + "; ".join(found) if found else "match"
            note = " (historical Bend verification; no fresh checker run)" if native else ""
            out.append(f"{seq} {status}{note}")
            code = code or int(bool(found))
    return out, code


def recompute(rec: dict, inputs: Inputs, before: list[dict] = ()) -> dict | str:
    """The fields replay compares, recomputed, or why this commit cannot recompute the line. before: the item's lines
    before rec, which give a router-downgrade line its route line, an agent-escalation line the agent line before it,
    and every line the item's lane (lane_of)."""
    if rec.get("kind") == "agent":
        return _agent(rec, inputs)
    if rec.get("rule") == attempts.BEND_VERIFICATION:
        return _historical_bend(rec, inputs)
    from .runner import CHECK_ESCALATION, ESCALATION, FAIL_TO_PASS, FROZEN_CHECK, HELD_OUT, REVIEW_DIFF

    rule, lane = rec.get("rule"), lane_of(before)
    if rule == "route":
        return _route(rec, inputs)
    if rule == FAIL_TO_PASS:
        return _fail_to_pass(rec, inputs)
    if rule == FROZEN_CHECK:
        return _frozen_check(rec, inputs)
    if rule == HELD_OUT:
        return _held_out(rec)
    if rule == REVIEW_DIFF:
        return _review_diff(rec, inputs)
    if rule == DOWNGRADE:
        return _downgrade(inputs, before)
    if rule == ESCALATION:
        return _agent_escalation(rec, before, lane)
    if rule == CHECK_ESCALATION:
        return _check_escalation(rec, inputs, lane)
    if rule in CHECK_RULES:
        from .check import CHECK_RULE_VERSION

        _commits(rec)
        if lane is None:
            return f"{rule}: no route, escalation or lane line of the item comes before it, so its lane is unknown"
        return {"verdict": "fail" if _checks(inputs, rec, lane)[rule] else "pass", "rule_version": CHECK_RULE_VERSION}
    return f"this ontofactory commit cannot recompute rule {rule!r}"


def _agent(rec: dict, inputs: Inputs) -> dict | str:
    """An agent line's deployment: the model its role names in the config of the line's commit ([engine] models, else
    model), which the runner picked the same way (runner._deployment). A counted call's model, the ids its events
    report, must be that model too; a call that was not counted reports none."""
    if "deployment" not in rec:
        return "the line records no deployment: lines written before per-role models have none"
    deployment = inputs.config_at(rec["sha"]).engine.model_for(rec.get("role"))
    return {"deployment": deployment, **({} if rec.get("model") is None else {"model": deployment})}


def _historical_bend(rec: dict, inputs: Inputs) -> dict | str:
    from .bend_receipt import historical_receipt

    if found := attempts.problems(rec):
        return "; ".join(found)
    try:
        receipt = historical_receipt(inputs.repo, rec["item"], rec["gate_sha256"], rec["head"])
        if receipt is None:
            return "archived receipt, gate, kernel or diagnostics missing, stale or corrupt at the recorded commit"
        return attempts.native_decision(receipt, rec["head"])
    except (ValueError, OSError) as exc:
        return f"cannot read historical Bend evidence: {exc}"


def _commits(rec: dict) -> None:
    """Refuse a line whose base or head is not a 40-hex commit before either can reach git as an option."""
    if not all(isinstance(rec.get(key), str) and SHA.fullmatch(rec[key]) for key in ("base", "head")):
        raise ValueError(f"line {rec.get('seq')}: base and head must be 40-hex commits")


def _checks(inputs: Inputs, rec: dict, lane: str) -> dict[str, list[str]]:
    """`ontofactory check` on the base and head rec names, in lane; the item's lines on one head share one run."""
    from .check import run

    _commits(rec)
    key = (rec["base"], rec["head"], rec.get("item"), lane)
    if key not in inputs.checks:
        inputs.checks[key] = run(inputs, *key)
    return inputs.checks[key]


def _downgrade(inputs: Inputs, before: list[dict]) -> dict | str:
    """A router lane below the keyword rule's, from the route line before it recomputed: the lane, and whether it
    acted, from the router-downgrade mode of the base's [rules]."""
    route = next((r for r in reversed(before) if r.get("kind") == "decision" and r.get("rule") == "route"), None)
    if route is None or route.get("backend") not in ("local", "md"):
        return f"{DOWNGRADE}: no route line of the local or md backend before it"
    decision = _decision(route, inputs)
    if isinstance(decision, str):
        return f"{DOWNGRADE}: the route line before it cannot be recomputed: {decision}"
    down, mode = router_downgrade(decision), decision.provenance["modes"][DOWNGRADE]
    if down is None:
        return f"{DOWNGRADE}: the route line before it, recomputed, has no router lane below the keyword rule's"
    if mode == "off":
        return f"{DOWNGRADE}: off in the base's [rules], so the runner writes no line"
    return {"verdict": down, "acted": mode == "block", "rule_version": decision.provenance["rule_version"]}


def _agent_escalation(rec: dict, before: list[dict], lane: str | None) -> dict | str:
    """A test-lane agent's NEEDS_PROOF moves the item to proof: the item is in the test lane, and the agent line just
    before this line is that agent's call (its role), whose RESULT line is NEEDS_PROOF."""
    from .runner import ESCALATING_ROLES, ESCALATION, ESCALATION_VERSION, NEEDS_PROOF

    agent = next((r for r in reversed(before) if r.get("kind") == "agent"), None)
    if lane != "test":
        return f"{ESCALATION}: the item is in the {lane} lane before it, not the test lane"
    if agent is None or agent.get("role") not in ESCALATING_ROLES or agent.get("role") != rec.get("role") \
            or agent.get("result") != NEEDS_PROOF:
        return f"{ESCALATION}: the agent line before it is no {rec.get('role')} call that answered {NEEDS_PROOF!r}"
    return {"verdict": "proof", "rule_version": ESCALATION_VERSION}


def _check_escalation(rec: dict, inputs: Inputs, lane: str | None) -> dict | str:
    """R-MONEY or R-ACCESS acting in the test lane moves the item to proof: the rules it names fire on the base and
    head it names, recomputed with `ontofactory check` (so --graph and --ontology give the lane they would). Its
    verdict is proof when every named rule fires, else the test lane stays."""
    from .runner import CHECK_ESCALATION, CHECK_ESCALATION_VERSION, LANE_RULES

    named = rec.get("checks")
    if lane != "test":
        return f"{CHECK_ESCALATION}: the item is in the {lane} lane before it, not the test lane"
    if not (isinstance(named, list) and named and set(named) <= set(LANE_RULES)):
        return f"{CHECK_ESCALATION}: checks must name {' or '.join(LANE_RULES)}"
    found = _checks(inputs, rec, "test")
    return {"verdict": "proof" if all(found[rule] for rule in named) else "test",
            "rule_version": CHECK_ESCALATION_VERSION}


def _fail_to_pass(rec: dict, inputs: Inputs) -> dict | str:
    """verify's search for a test that fails on the base and passes on the branch, from the tests base..commit adds or
    changes and the outcomes the line records (replay runs no test)."""
    from .integrity import changed_tests, first_fail_to_pass
    from .runner import FAIL_TO_PASS, FAIL_TO_PASS_VERSION

    tried = rec.get("tests")
    if not (isinstance(tried, list) and all(isinstance(t, dict) for t in tried)):
        return f"{FAIL_TO_PASS}: tests is not a list of runs"
    candidates, ran = changed_tests(inputs.repo, rec.get("base"), rec.get("commit")), [t.get("test") for t in tried]
    named = first_fail_to_pass(tried)
    if ran != candidates[:len(ran)]:
        return (f"{FAIL_TO_PASS}: it ran {ran}, which are not the first {len(ran)} of the tests base..commit adds or "
                f"changes, {candidates}")
    if named is None and len(ran) < len(candidates):
        return f"{FAIL_TO_PASS}: it stopped before a test failed on the base and before it ran every test"
    if named is not None and ran[-1] != named:
        return f"{FAIL_TO_PASS}: it ran more tests after {named}, which already failed on the base"
    return {"verdict": "pass" if named else "fail", "rule_version": FAIL_TO_PASS_VERSION, "named": named}


def _frozen_check(rec: dict, inputs: Inputs) -> dict | str:
    """A change to a check frozen with the spec: its digests and assertion floor from git objects at the commit
    (integrity.frozen_check_edits, the spec dir named by that commit's config), and an accepted change only when the
    floor holds and the reviewer reply the line records is SAME_STRENGTH."""
    from .integrity import frozen_check_edits
    from .runner import FROZEN_CHECK, FROZEN_CHECK_VERSION, SAME_STRENGTH

    commit = rec.get("commit")
    config = inputs.config_at(commit)
    spec_rel = f"{config.pdd.specs_dir.strip('/')}/{rec.get('item')}"
    edit = next((e for e in frozen_check_edits(inputs.repo, commit, spec_rel) if e["path"] == rec.get("path")), None)
    if edit is None:
        return f"{FROZEN_CHECK}: {rec.get('path')} is no frozen check of {spec_rel} that changed at {commit[:12]}"
    accepted = not edit["floor"] and rec.get("result") == SAME_STRENGTH
    return {"verdict": "pass" if accepted else "fail", "rule_version": FROZEN_CHECK_VERSION,
            **{key: edit[key] for key in ("frozen_sha256", "sha256", "floor")}}


def _held_out(rec: dict) -> dict | str:
    """A held-out line's verdict from the exit code and counts it records (runner.suite_passed)."""
    from .runner import HELD_OUT, HELD_OUT_VERSION, suite_passed

    code, counts = rec.get("exit_code"), rec.get("counts")
    if not (code is None or type(code) is int):  # type, not isinstance: a bool is no exit code
        return f"{HELD_OUT}: exit_code is not a whole number or null"
    if not (counts is None or isinstance(counts, dict)
            and all(isinstance(k, str) and type(v) is int for k, v in counts.items())):
        return f"{HELD_OUT}: counts is not null or a map of outcome names to whole numbers"
    return {"verdict": "pass" if suite_passed(code, counts) else "fail", "rule_version": HELD_OUT_VERSION}


def _review_diff(rec: dict, inputs: Inputs) -> dict | str:
    """A diff review's line: the sha256 of the diff the reviewer got, rebuilt from git objects for the base, the head
    and the files left out that the line names (integrity.patch), and the verdict that follows from the reply the
    line records, its RESULT line and its findings (runner.review_verdict). Replay calls no agent. The words of a
    finding are taken from the line: the log holds them nowhere else, and replay reads no raw events. The head is the
    line's own commit (sha), which the runner reviews, so a line that names another head is a mismatch."""
    from .integrity import patch
    from .runner import REVIEW_DIFF, REVIEW_DIFF_VERSION, review_verdict

    _commits(rec)
    skip, result, findings = rec.get("skip"), rec.get("result"), rec.get("findings")
    if not (isinstance(skip, list) and all(isinstance(path, str) for path in skip)):
        return f"{REVIEW_DIFF}: skip is not a list of paths"
    if not (result is None or isinstance(result, str)):
        return f"{REVIEW_DIFF}: result is not null or a line of text"
    if not (isinstance(findings, list) and all(isinstance(finding, str) for finding in findings)):
        return f"{REVIEW_DIFF}: findings is not a list of texts"
    return {"verdict": review_verdict(result, findings), "rule_version": REVIEW_DIFF_VERSION, "head": rec.get("sha"),
            "diff_sha256": attempts.sha256(patch(inputs.repo, rec["base"], rec["head"], skip))}


def lane_of(lines: list[dict]) -> str | None:
    """The item's lane after these lines, as the runner's item.route holds it: a route line's lane, an escalation to
    proof (a test-lane agent's, or a check rule's), or a person's lane line (an assigned lane, card D0's test lane)."""
    from .runner import CHECK_ESCALATION, ESCALATION

    lane = None
    for rec in lines:
        if rec.get("kind") == "decision" and rec.get("rule") in ("route", ESCALATION, CHECK_ESCALATION):
            lane = rec.get("verdict")
        elif rec.get("kind") == "human" and rec.get("action") == "lane":
            lane = rec.get("lane")
    return lane


def _route(rec: dict, inputs: Inputs) -> dict | str:
    """The route as the runner decided it (route_at), under the backend the line records. A line of backend md is
    recomputed from the Decision-1.1 reply it records, never by calling the service (_decision)."""
    backend = rec.get("backend")
    if backend == "rule":  # the keyword rule reads the text alone: no config, model or ontology
        title, _, body = rec["issue_text"].partition("\n\n")
        decision = route({"id": rec["item"], "title": title, "body": body, "labels": rec.get("labels") or []},
                         backend="rule")
        return {"verdict": decision.lane, "lane_source": lane_source(decision),
                "probabilities": route_record(decision)["probabilities"],
                "rule_version": decision.provenance["rule_version"]}
    if backend not in ("local", "md"):
        return f"backend {backend}: replay recomputes local, md and rule lines and calls no remote service"
    decision = _decision(rec, inputs)
    if isinstance(decision, str):
        return decision
    prov = decision.provenance
    return {"upstream_sha256": inputs.upstream_sha256, **{key: prov[key] for key in ROUTE_INPUTS},
            **({"answered_by": prov["answered_by"]} if backend == "md" else {}),
            "verdict": decision.lane, "lane_source": lane_source(decision),
            "probabilities": route_record(decision)["probabilities"]}


class _Recorded:
    """Md1Client in replay: hands back the reply a route line recorded, so replay never calls the service."""

    def __init__(self, reply: dict) -> None:
        self.reply = reply

    def ask(self, state, questions) -> dict:
        return self.reply


def _decision(rec: dict, inputs: Inputs):
    """The router's decision for a route line, made as the runner made it, or why it cannot be made (a str). A line of
    backend md takes its Decision-1.1 answers from the reply it records, which must have no error, and only after the
    state rebuilt from its issue text has the digest it records: otherwise the recorded reply answers another state."""
    if rec.get("backend") != "md":
        return route_at(inputs, rec["base"], rec["item"], rec["issue_text"], rec.get("labels") or [], "local")[0]
    if not (isinstance(rec.get("md"), dict) and rec["md"].get("error") is None):
        return "backend md: the line records no Decision-1.1 reply without an error under md"
    try:
        decision = route_at(inputs, rec["base"], rec["item"], rec["issue_text"], rec.get("labels") or [], "md1",
                            client=_Recorded(rec["md"]))[0]
    except Md1Error as exc:
        return f"backend md: {exc}"
    if decision.provenance["state_sha256"] != rec.get("state_sha256"):
        return (f"backend md: the state rebuilt from the issue text has sha256 {decision.provenance['state_sha256']}, "
                f"not the recorded {rec.get('state_sha256')}, so the recorded reply answers another state")
    return decision


def route_at(inputs: Inputs, base: str, item_id: str, issue_text: str, labels, backend: str | None = None,
             client=None):
    """(decision, None) for an issue routed at commit base: the runner's default router with the [router] thresholds
    and [rules] modes of base's config, read from git objects, and the local model trained in this process
    (policy.fresh_model). Routing reads the issue text alone, so nothing is built at base, and the second item is
    always None, kept for callers that unpack a pair. issue_text is the title, a blank line and the body, as the route
    line records it. backend: the line's, when replay recomputes it; None takes base's configured backend, as the
    runner does. client: what stands in for Md1Client (replay's _Recorded); None leaves it to Md1Client.from_env."""
    from .runner import _default_router

    config = inputs.config_at(base)
    if backend is not None:
        config = replace(config, router=replace(config.router, backend=backend))
    title, _, body = issue_text.partition("\n\n")
    return _default_router(config, client)(WorkItem(item_id, title, body, list(labels)), None), None


def lean_verdict(rec: dict) -> str:
    """The lean factory's verdict: the keyword lane for a route line, pass for a check (LEAN runs none)."""
    if rec.get("rule") == "route":
        title, _, body = rec["issue_text"].partition("\n\n")
        return keyword_lane(title, body)
    return "pass" if rec.get("rule") in CHECK_RULES else "none"


def differences(got: dict, rec: dict) -> list[str]:
    """Each recomputed field that differs from the recorded one; probabilities per question.label."""
    found = []
    for key, value in got.items():
        recorded = rec.get(key)
        if key == "probabilities" and isinstance(recorded, dict) and all(isinstance(v, dict) for v in recorded.values()):
            mine, theirs = _flat(value), _flat(recorded)
            found += [f"{k} {mine.get(k)} (recorded {theirs.get(k)})" for k in sorted(mine.keys() | theirs.keys())
                      if mine.get(k) != theirs.get(k)]
        elif value != recorded:
            found.append(f"{key} {value} (recorded {recorded})")
    return found


def _flat(probs: dict) -> dict:
    return {f"{q}.{label}": p for q, labels in probs.items() for label, p in labels.items()}


def upstream_digest(repo: str | Path) -> str | None:
    """Directory digest of <repo>/.ontofactory/upstream/, None when there is no snapshot."""
    path = Path(repo).joinpath(*UPSTREAM)
    return attempts.dir_digest(path) if path.is_dir() else None


class Inputs:
    """The ontology (and the code graph inside it) and the config at a commit, built once per commit the way
    `ontofactory check` reads them, or the files --graph and --ontology name in their place."""

    def __init__(self, repo: str | Path, workdir: str | Path, graph: str | Path | None = None,
                 ontology: str | Path | None = None) -> None:
        self.repo, self.workdir = Path(repo).resolve(), Path(workdir)
        self.graph_file = Path(graph) if graph else None
        self.ontology_file = Path(ontology) if ontology else None
        self._built: dict[str, SimpleNamespace] = {}
        self._upstream: list = []
        self.checks: dict[tuple, dict] = {}  # `ontofactory check` findings per (base, head, item, lane)

    @property
    def upstream_sha256(self) -> str | None:
        """The digest of the snapshot these inputs read, computed once."""
        if not self._upstream:
            self._upstream.append(upstream_digest(self.repo))
        return self._upstream[0]

    def at(self, sha: str) -> SimpleNamespace:
        """ontology, ontology_path, config, graph (None without graph_paths), tree (the commit's files),
        graph_sha256 and ontology_sha256 at commit sha."""
        if sha not in self._built:
            self._built[sha] = self._build(sha)
        return self._built[sha]

    def config_at(self, sha: str) -> Config:
        """The config of commit sha's tree, read from git objects: no tree written and nothing built."""
        from .integrity import show

        raw = show(self.repo, sha, CONFIG_FILE.as_posix())
        where = f"{CONFIG_FILE.as_posix()} at {sha[:12]}"
        try:
            return from_dict(tomllib.loads(raw.decode("utf-8-sig")) if raw else {}, where=where)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{where}: {exc}") from exc

    def _build(self, sha: str) -> SimpleNamespace:
        from ..adapters import available
        from ..ast_index import CodeGraph
        from ..ontology import Ontology
        from .runner import CODE_GRAPH_FILE, repo_code_graph, repo_ontology

        tree = self.workdir / str(sha)
        checkout(self.repo, sha, tree)
        config = load_config(tree)

        def upstream(paths: list[str]) -> list[str]:
            return [str(self.repo / p) if Path(p).parts[:2] == UPSTREAM else p for p in paths]

        for key in ("code_paths", "graph_paths"):
            setattr(config.ontology, key, upstream(getattr(config.ontology, key)))
        settings = config.ontology.settings  # and the adapters' path keys
        for key in sorted({key for adapter in available().values() for key in adapter.path_keys} & set(settings)):
            settings[key] = upstream(settings[key])
        # pyast, never graphify: what the environment has installed must not change a replayed decision
        graph = CodeGraph.load(self.graph_file) if self.graph_file else repo_code_graph(tree, config, "pyast")
        if self.ontology_file:
            onto, path = Ontology.load(self.ontology_file), self.ontology_file
        else:
            onto = repo_ontology(tree, config, graph)[0]
            path = self.workdir / f"ontology-{sha}.json"
            onto.save(path)
        built_graph = tree / CODE_GRAPH_FILE if graph is not None and not self.graph_file else None
        return SimpleNamespace(ontology=onto, ontology_path=path, config=config, graph=graph, tree=tree,
                               ontology_sha256=_digest(path), graph_sha256=_digest(self.graph_file or built_graph))


def checkout(repo: Path, sha: str, dest: Path) -> None:
    """Write the tree of commit sha, read from git objects in repo, to dest. The working tree of repo is
    not touched, and anything but a 40-hex commit is refused before it can reach git as an option."""
    if not (isinstance(sha, str) and SHA.fullmatch(sha)):
        raise ValueError(f"{sha!r} is not a 40-hex commit")
    command, env = _git_command(repo, "archive", "--format=tar", sha)
    proc = subprocess.run(command, capture_output=True, env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ValueError(f"git archive {sha[:12]} in {repo}: {proc.stderr.decode('utf-8', 'replace').strip()}")
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            extract(tar, dest)
    except tarfile.TarError as exc:
        raise ValueError(f"the tree of {sha[:12]} in {repo} cannot be written safely: {exc}") from None


def extract(tar: tarfile.TarFile, dest: Path) -> None:
    """Extract with the "data" filter; on CPython 3.11.0 to 3.11.3, which have no extraction filters, only
    regular files and directories that stay inside dest."""
    if hasattr(tarfile, "data_filter"):
        tar.extractall(dest, filter="data")
        return
    for member in tar.getmembers():
        parts = Path(member.name.replace("\\", "/")).parts
        if not (member.isfile() or member.isdir()) or member.name.startswith(("/", "\\")) or ".." in parts \
                or (parts and ":" in parts[0]):
            raise tarfile.TarError(f"refusing archive member {member.name!r}")
    tar.extractall(dest)


def _digest(path: Path | None) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path is not None else "none"
