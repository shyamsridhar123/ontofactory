"""`ontofactory replay`: recompute an item's decision lines from the factory log (gates/MISSION.md, "Commands").

Every input comes from the line itself (the issue text the router read, its labels and thresholds, the
base and head), from git objects in --repo and from the untracked <repo>/.ontofactory/upstream/ snapshot.
Replay reads the repository through `git archive` into a temporary directory, so the --repo working tree
stays as it was, and it never consults GitHub or any other remote service.

A route line matches when the lane, its lane_source and the router probabilities to 4 decimals are the
same; a check line when the verdict and rule_version are. This commit has no `ontofactory check`, so the
only check verdict it can recompute is an empty diff (head equal to base), on which B1, B2, B3, R-COPY,
R-MONEY and R-ACCESS pass. Every other line it cannot recompute is a MISMATCH.
"""

from __future__ import annotations

import hashlib
import io
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path
from types import SimpleNamespace

from ..config import Config, RouterConfig, load_config
from ..router.contract import Thresholds
from ..router.policy import keyword_lane, lane_source
from . import attempts
from .model import WorkItem, route_record

CHECK_RULES = ("B1", "B2", "B3", "R-COPY", "R-MONEY", "R-ACCESS", "R-GUARD")  # `ontofactory check` (phase 2)
EMPTY_DIFF_RULES = CHECK_RULES[:6]  # rules over changed code; R-GUARD fires on an empty input
CHECK_RULE_VERSION = 1
UPSTREAM = (".ontofactory", "upstream")  # untracked, so read where it is in --repo, never from git
SHA = re.compile(r"[0-9a-f]{40}")


def replay(repo: str | Path, record: str | Path, item: str, at: str, *, lean: bool = False,
           graph: str | Path | None = None, ontology: str | Path | None = None) -> tuple[list[str], int]:
    """(output lines, exit code) for the decision lines of `item` that ontofactory commit `at` wrote.
    Default: `<seq> match` or `<seq> MISMATCH <detail>`, exit 1 on any mismatch. lean: `<seq> <verdict>`
    of the lean factory. graph or ontology: `<seq> <verdict> graph=<sha256> ontology=<sha256>`, the
    digests of the files the recomputation used (for an input replay built, as saved)."""
    if not Path(record).is_file():
        raise FileNotFoundError(f"no factory log at {record}")
    lines = [rec for rec, _ in attempts.read(record)
             if rec.get("item") == item and rec.get("kind") == "decision" and rec.get("ontofactory_commit") == at]
    out, code = [], 0
    with tempfile.TemporaryDirectory(prefix="ontofactory-replay-", ignore_cleanup_errors=True) as tmp:
        inputs = Inputs(repo, tmp, graph, ontology)
        for rec in lines:
            seq = rec["seq"]
            if lean:
                out.append(f"{seq} {lean_verdict(rec)}")
                continue
            got = recompute(rec, inputs)
            if graph or ontology:
                used = inputs.at(rec.get("head") or rec.get("base"))
                verdict = got["verdict"] if isinstance(got, dict) else "none"
                out.append(f"{seq} {verdict} graph={used.graph_sha256} ontology={used.ontology_sha256}")
                continue
            found = [got] if isinstance(got, str) else differences(got, rec)
            out.append(f"{seq} MISMATCH {'; '.join(found)}" if found else f"{seq} match")
            if found:
                code = 1
    return out, code


def recompute(rec: dict, inputs: Inputs) -> dict | str:
    """The fields replay compares, recomputed, or why this commit cannot recompute the line."""
    rule = rec.get("rule")
    if rule == "route":
        return _route(rec, inputs)
    if rule in EMPTY_DIFF_RULES and rec.get("head") is not None and rec.get("head") == rec.get("base"):
        return {"verdict": "pass", "rule_version": CHECK_RULE_VERSION}
    if rule in CHECK_RULES:
        return (f"{rule}: this ontofactory commit has no `ontofactory check`; it recomputes B1, B2, B3, R-COPY, "
                "R-MONEY and R-ACCESS on an empty diff only")
    return f"this ontofactory commit cannot recompute rule {rule!r}"


def _route(rec: dict, inputs: Inputs) -> dict | str:
    """The route as the runner's default router decides it, under the backend the line records."""
    from .runner import _default_router

    title, _, body = rec["issue_text"].partition("\n\n")
    backend = rec.get("backend")
    if backend == "rule":
        return {"verdict": keyword_lane(title, body), "lane_source": "keyword"}
    if backend != "local":
        return f"backend {backend}: replay recomputes local and rule lines and calls no remote service"
    t = Thresholds(**(rec.get("thresholds") or {}))
    route = _default_router(Config(router=RouterConfig("local", t.choice, t.yes, t.no)))
    decision = route(WorkItem(rec["item"], title, body, list(rec.get("labels") or [])), inputs.at(rec["base"]).ontology)
    return {"verdict": decision.lane, "lane_source": lane_source(decision),
            "probabilities": route_record(decision)["probabilities"]}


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


class Inputs:
    """The ontology (and the code graph inside it) at a commit, built once per commit the way the runner
    builds it, or the files --graph and --ontology name in their place."""

    def __init__(self, repo: str | Path, workdir: str | Path, graph: str | Path | None = None,
                 ontology: str | Path | None = None) -> None:
        self.repo, self.workdir = Path(repo).resolve(), Path(workdir)
        self.graph_file = Path(graph) if graph else None
        self.ontology_file = Path(ontology) if ontology else None
        self._built: dict[str, SimpleNamespace] = {}

    def at(self, sha: str) -> SimpleNamespace:
        """ontology, ontology_path, graph_sha256 and ontology_sha256 at commit sha."""
        if sha not in self._built:
            self._built[sha] = self._build(sha)
        return self._built[sha]

    def _build(self, sha: str) -> SimpleNamespace:
        from ..ast_index import CodeGraph
        from ..ontology import Ontology
        from .runner import CODE_GRAPH_FILE, repo_code_graph, repo_ontology

        tree = self.workdir / str(sha)
        checkout(self.repo, sha, tree)
        config = load_config(tree)
        for key in ("doctype_sources", "code_paths", "graph_paths"):
            setattr(config.ontology, key, [str(self.repo / p) if Path(p).parts[:2] == UPSTREAM else p
                                           for p in getattr(config.ontology, key)])
        graph = CodeGraph.load(self.graph_file) if self.graph_file else None
        if self.ontology_file:
            onto, path = Ontology.load(self.ontology_file), self.ontology_file
            graph = graph if graph is not None else repo_code_graph(tree, config)
        else:
            onto, graph = repo_ontology(tree, config, graph)
            path = self.workdir / f"ontology-{sha}.json"
            onto.save(path)
        built_graph = tree / CODE_GRAPH_FILE if graph is not None else None
        return SimpleNamespace(ontology=onto, ontology_path=path, ontology_sha256=_digest(path),
                               graph_sha256=_digest(self.graph_file or built_graph))


def checkout(repo: Path, sha: str, dest: Path) -> None:
    """Write the tree of commit sha, read from git objects in repo, to dest. The working tree of repo is
    not touched, and anything but a 40-hex commit is refused before it can reach git as an option."""
    if not (isinstance(sha, str) and SHA.fullmatch(sha)):
        raise ValueError(f"{sha!r} is not a 40-hex commit")
    proc = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", sha], capture_output=True)
    if proc.returncode:
        raise ValueError(f"git archive {sha[:12]} in {repo}: {proc.stderr.decode('utf-8', 'replace').strip()}")
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            tar.extractall(dest, filter="data")
    except tarfile.TarError as exc:
        raise ValueError(f"the tree of {sha[:12]} in {repo} cannot be written safely: {exc}") from None


def _digest(path: Path | None) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path is not None else "none"
