"""ontofactory command line: one subcommand per factory step (docs/DESIGN.md).

Every command takes --repo (default: the current directory) and, except replay, reads
<repo>/.ontofactory/config.toml through ontofactory.config. Component modules are imported
inside the command that needs them, so --help never loads the router model or the pdd engine.
Exit codes: 0 done, 1 the check failed (prove problems, validation problems, a failed stage),
2 usage or configuration error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

from . import __version__
from .config import ConfigError, load_config, load_operator_env

ONTOLOGY_FILE = Path(".ontofactory") / "ontology.json"
DEFAULT_CROSSHAIR = (Path(__file__).resolve().parents[2] / ".tools" / "verify"
                     / ("Scripts/crosshair.exe" if os.name == "nt" else "bin/crosshair"))
VERIFY_METHODS = ("auto", "exhaustive", "property", "sampled", "symbolic", "verus")
EVIDENCE_CLIP = 300


class CliError(Exception):
    """A user-facing problem: printed without a traceback, exit code 2."""


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a cp1252 pipe must not crash on a non-ASCII label
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser().parse_args(argv)
    load_operator_env()
    repo = Path(args.repo).resolve()
    try:
        # replay and check read the config of a commit, never the working tree's
        return args.func(args, repo, None if args.command in ("replay", "check") else load_config(repo)) or 0
    except (CliError, ConfigError, ValueError, FileNotFoundError, TimeoutError) as exc:
        print(f"ontofactory {args.command}: {exc}", file=sys.stderr)
        return 2


def parser() -> argparse.ArgumentParser:
    from .lifecycle.model import STAGES

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=".", help="target repository (default: the current directory)")
    top = argparse.ArgumentParser(
        prog="ontofactory",
        description="Software factory: AST code graph, lifecycle ontology and decision routing, "
                    "with Proof-Driven Development gates. Reads <repo>/.ontofactory/config.toml.")
    top.add_argument("--version", action="version", version=f"ontofactory {__version__}")
    sub = top.add_subparsers(dest="command", required=True, metavar="command")

    def command(name: str, func, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common], help=help, description=help)
        p.set_defaults(func=func)
        return p

    def person(p: argparse.ArgumentParser) -> None:
        p.add_argument("--approver-kind", choices=("person", "simulated", "agent"),
                       help="who acted in this run, as the factory log records it (default: simulated when "
                            "[approval] approver is set, else person)")
        p.add_argument("--active-minutes", type=float, default=0.0, metavar="MIN",
                       help="that person's minutes on it, for the log (default 0)")

    p = command("index", cmd_index, "build the code graph of [ontology] graph_paths (graphify, else pyast)")
    p.add_argument("--backend", choices=("auto", "graphify", "pyast"), default="auto")

    p = command("ontology", cmd_ontology, "build .ontofactory/ontology.json, print its stats or problems, migrate "
                                            "a saved ontology to this version, export it as RDF, or check it with "
                                            "SHACL")
    p.add_argument("action", choices=("build", "stats", "validate", "migrate", "export", "shacl"))
    p.add_argument("--in", dest="source", metavar="FILE", help="a saved ontology to read in place of "
                                                                ".ontofactory/ontology.json (migrate: required)")
    p.add_argument("--out", metavar="FILE", help="migrate and export: where to write (export prints without it)")
    p.add_argument("--format", choices=("nt", "owl", "shacl", "ttl", "jsonld"), default="nt",
                   help="export: nt for N-Triples (default), owl for the schema and shacl for the shapes, both in "
                        "Turtle; ttl (Turtle) and jsonld (JSON-LD) need the semantica extra")
    p.add_argument("--check", action="store_true", help="export: read the N-Triples back and compare the nodes "
                                                        "and edges with the source")

    p = command("catalog", cmd_catalog, "write .ontofactory/catalog/<name>.json: the tables, views, columns, keys, "
                                        "triggers and grants of a database, read with SELECTs only; the sql adapter "
                                        "builds from it")
    p.add_argument("action", choices=("dump",))
    p.add_argument("--name", required=True, help="the catalog's name: the file is .ontofactory/catalog/<name>.json")
    p.add_argument("--dsn", required=True, help="sqlite:<path>, docker-postgres:<container>/<db>?user=<role> or "
                                                "docker-mysql:<container>/<db>?user=<role>; a password comes from "
                                                "ONTOFACTORY_DB_PASSWORD")
    p.add_argument("--tables", default="", metavar="GLOBS", help="comma-separated globs over <table> or "
                                                                 "<schema>.<table> (default: every table and view)")

    p = command("infer", cmd_infer, "Auto Ontology's facts: normalize a harvest into "
                                    ".ontofactory/inferred/autoontology.json, or certify or reject one fact in "
                                    ".ontofactory/inferred/decisions.jsonl")
    p.add_argument("action", choices=("normalize", "certify", "reject"))
    p.add_argument("key", nargs="?", help="certify and reject: the fact's key, <kind>|<target id>|<value>")
    p.add_argument("--name", help="normalize: the catalog the harvest read, .ontofactory/catalog/<name>.json")
    p.add_argument("--by", help="certify and reject: the person who decides (one of [approval] card_approvers "
                                "when it is set)")
    p.add_argument("--note", default="", help="certify: a note for the decision")
    p.add_argument("--reason", default="", help="reject: why (required)")

    p = command("route", cmd_route, "route a work item: the lane the factory would take, and the work type")
    p.add_argument("title", nargs="+", help="the issue title, or its whole text")
    p.add_argument("--body", default="", help="the issue body")
    p.add_argument("--label", action="append", default=[], help="an issue label (repeatable)")
    p.add_argument("--id", default="CLI-1", help="work item id (default: CLI-1)")
    p.add_argument("--backend", choices=("auto", "local", "md1", "rule"), help="default: [router] backend")
    p.add_argument("--json", action="store_true", help="print the full decision as JSON")

    p = command("plan", cmd_plan, "run intake, route and plan for an item, then show its spec landscape "
                                  "and decision cards")
    p.add_argument("item", help="work item id, e.g. LFS-1")
    p.add_argument("--issue", help="GitHub issue number or URL (needed the first time)")
    p.add_argument("--replan", action="store_true", help="run the plan stage again, e.g. after cards were answered")
    person(p)

    p = command("qualify-frappe", cmd_qualify_frappe,
                "qualify pinned Frappe application tests locally; never enroll, write approval, or release")
    p.add_argument("item")
    p.add_argument("--profile", type=Path, required=True, help="private operator-reviewed profile outside Git")
    p.add_argument("--native-sha256", required=True, help="independently reviewed native contract SHA256")
    p.add_argument("--spec-sha256", required=True, help="independently reviewed full specification SHA256")

    p = command("bend-approval", cmd_bend_approval, "inspect the Bend law pins, or approve them as the local operator")
    p.add_argument("item")
    p.add_argument("--native-sha256", help="exact reviewed native approval digest")
    p.add_argument("--spec-sha256", help="exact reviewed decision-card, checks and spec digest")

    p = command("prove", cmd_prove, "check specs/<item>: verification, mutation check, trusted-boundary tests")
    p.add_argument("items", nargs="*", metavar="item")
    p.add_argument("--method", choices=VERIFY_METHODS, default="auto")
    p.add_argument("--ci", action="store_true", help="always check all Bend enrollments; with no item, discover "
                                                     "every spec. Fail on open cards and changes after approval")
    p.add_argument("--no-trusted-run", action="store_true",
                   help="legacy Python only: check trusted-boundary tests exist without running them "
                        "(for CI where another job runs the repository's tests)")

    p = command("receipt", cmd_receipt, "write and print the item receipt; Bend requires a current accepted "
                                        "gate and does not run the kernel again")
    p.add_argument("item")
    p.add_argument("--method", choices=VERIFY_METHODS, default="auto")
    p.add_argument("--diagnostics", metavar="SHA256", help="Bend only: read the exact protected checker log by hash, "
                                                          "without creating a receipt or rerunning a check")

    p = command("brief", cmd_brief, "print the ontology brief an agent prompt gets for a work item text")
    p.add_argument("text", nargs="+")
    p.add_argument("--max-tokens", type=int, default=400)

    p = command("run", cmd_run, "run or resume an item through the lifecycle stages")
    p.add_argument("item", nargs="?", help="work item id, e.g. LFS-1")
    p.add_argument("--issue", help="GitHub issue number or URL (needed the first time)")
    p.add_argument("--restart-from", choices=STAGES, help="run this stage and every later one again")
    p.add_argument("--incident", metavar="TITLE", help="open an incident issue, then run it")
    p.add_argument("--body", default="", help="incident description")
    p.add_argument("--suspects", metavar="PR_URL", help="the pull request the incident points to")
    p.add_argument("--lane", choices=("proof", "test"),
                   help="a person sends an item the router handed to the human lane on to this lane")
    p.add_argument("--by", help="who decided the --lane (default: [approval] approver)")
    person(p)

    command("shift", cmd_shift, "one scheduled pass: run at most one ready factory:go issue, unless STOP is set, "
                                "the day cap is reached or another shift holds the lease")

    p = command("metrics", cmd_metrics, "summarize factory-runs/lifecycle.json")
    p.add_argument("--router", action="store_true", help="also evaluate the local router on the held-out set")

    p = command("replay", cmd_replay, "recompute an item's decision lines in the factory log from the recorded "
                                      "inputs and git objects; prints <seq> match or <seq> MISMATCH per line")
    p.add_argument("--record", required=True, help="the factory log: factory-runs/attempts.jsonl or a copy")
    p.add_argument("--item", required=True, help="work item id")
    p.add_argument("--at", required=True, metavar="COMMIT", help="replay the lines this ontofactory commit wrote")
    p.add_argument("--lean", action="store_true", help="print the lean factory's verdict for each line instead")
    p.add_argument("--graph", metavar="FILE", help="a saved code graph to use in place of the one replay builds")
    p.add_argument("--ontology", metavar="FILE", help="a saved ontology to use in place of the one replay builds")

    p = command("check", cmd_check, "run the ontofactory check rules on the change between two commits, read from git "
                                    "objects as verify reads it; prints each rule's verdict and findings")
    p.add_argument("--base", required=True, metavar="COMMIT", help="the full SHA the change starts from")
    p.add_argument("--head", required=True, metavar="COMMIT", help="the full SHA of the head to check")
    p.add_argument("--item", required=True, help="work item id: the rules read its spec dir at the head")
    p.add_argument("--lane", required=True, choices=("proof", "test"), help="the item's lane")
    p.add_argument("--graph", metavar="FILE", help="a saved code graph to use in place of the one built at the head")
    p.add_argument("--ontology", metavar="FILE", help="a saved ontology to use in place of the one built at the head")
    return top


# ---------------------------------------------------------------- code graph and ontology
def cmd_index(args, repo: Path, config) -> int:
    from .lifecycle.runner import CODE_GRAPH_FILE, repo_code_graph

    if not config.ontology.graph_paths:
        raise CliError("[ontology] graph_paths is empty: list the source directories to index")
    graph = repo_code_graph(repo, config, args.backend)
    print(f"code graph: {graph.backend} {graph.backend_version}, {len(graph.nodes)} nodes, {len(graph.edges)} edges")
    print("paths: " + ", ".join(graph.paths))
    print("nodes: " + _tally(n["kind"] for n in graph.nodes))
    print("edges: " + _tally(e["rel"] for e in graph.edges))
    for note in graph.notes:
        print(f"note: {note}")
    print(f"saved {(repo / CODE_GRAPH_FILE).as_posix()}")
    return 0


def cmd_ontology(args, repo: Path, config) -> int:
    from .lifecycle.runner import repo_ontology
    from .ontology import summary

    if args.action == "build":
        start = time.perf_counter()
        onto, graph = repo_ontology(repo, config)
        onto.save(repo / ONTOLOGY_FILE)
        code = f"{graph.backend} {graph.backend_version}" if graph else "none ([ontology] graph_paths is empty)"
        report = summary(onto) | {"code_graph": code, "seconds": round(time.perf_counter() - start, 1),
                                  "saved": (repo / ONTOLOGY_FILE).as_posix()}
        print(json.dumps(report, indent=2))
        return 0
    if args.action == "migrate":
        if not (args.source and args.out):
            raise CliError("migrate needs --in FILE and --out FILE")
        from .ontology import SCHEMA_VERSION, Ontology

        onto = Ontology.load(args.source)
        onto.save(args.out)
        print(f"wrote {Path(args.out).as_posix()}: version {SCHEMA_VERSION}, {len(onto.nodes)} nodes, "
              f"{len(onto.edges)} edges, {len(onto.validate())} problem(s)")
        return 0
    if args.action == "export":
        return _export(args, repo, config)
    onto = _saved_ontology(repo, config, args.source)
    if args.action == "stats":
        print(json.dumps(summary(onto), indent=2))
        return 0
    if args.action == "shacl":
        from .ontology import rdf, rdf_extra

        conforms, results = _with_extra(rdf_extra.shacl, rdf.to_ntriples(onto), rdf.shapes(onto))
        for focus, path, message in results:
            print(f"{_short(focus)} {_short(path) or '-'}: {message}")
        print(f"{'conforms' if conforms else f'{len(results)} result(s)'}: SHACL over {len(onto.nodes)} nodes and "
              f"{len(onto.edges)} edges")
        return 0 if conforms else 1
    problems = onto.validate()
    for problem in problems:
        print(problem)
    print(f"{len(problems)} problem(s) in {len(onto.nodes)} nodes and {len(onto.edges)} edges")
    return 1 if problems else 0


def _export(args, repo: Path, config) -> int:
    """`ontology export`: N-Triples, OWL or SHACL shapes in the core; Turtle and JSON-LD through the semantica
    extra. --check reads the N-Triples back and compares the nodes and edges with the source."""
    from .ontology import rdf

    onto = _saved_ontology(repo, config, args.source) if args.format != "owl" or args.check else None
    nt = rdf.to_ntriples(onto) if onto is not None else ""
    if args.format == "owl":
        text = rdf.owl()
    elif args.format == "shacl":
        text = rdf.shapes(onto)
    elif args.format == "nt":
        text = nt
    else:
        from .ontology import rdf_extra

        text = _with_extra(rdf_extra.serialize, nt, args.format)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
    elif hasattr(sys.stdout, "buffer"):  # the bytes --out writes, UTF-8 with LF, whatever the console's code page
        sys.stdout.flush()
        sys.stdout.buffer.write(text.encode("utf-8"))
        sys.stdout.buffer.flush()
    else:  # a text stream with no bytes under it, such as io.StringIO
        sys.stdout.write(text)
    if not args.check:
        return 0
    back = rdf.from_ntriples(nt)
    bad = [f"{part} {key!r}" for part, got, want in (("node", back.nodes, onto.nodes), ("edge", back.edges, onto.edges))
           for key in sorted(want.keys() | got.keys(), key=repr) if got.get(key) != want.get(key)]
    if bad:
        print(f"check: {len(bad)} record(s) differ when the N-Triples are read back, first {bad[0]}", file=sys.stderr)
        return 1
    print(f"check: the N-Triples read back to the same {len(onto.nodes)} nodes and {len(onto.edges)} edges",
          file=sys.stderr)
    return 0


def _with_extra(fn, *args):
    """fn from ontology.rdf_extra; a missing extra is a usage error that names the install command."""
    try:
        return fn(*args)
    except ImportError as exc:
        raise CliError(str(exc)) from None


def _short(iri: str) -> str:
    """A node id for a node IRI, the local name for a schema or prop IRI, else the IRI."""
    from .ontology.rdf import NODE, PROP, SCHEMA

    for namespace in (NODE, SCHEMA, PROP):
        if iri.startswith(namespace):
            return unquote(iri[len(namespace):])
    return iri


def _saved_ontology(repo: Path, config, source: str | None = None):
    from .lifecycle.runner import repo_ontology
    from .ontology import Ontology
    from .pdd.bend_manifest import proof_inventory

    path = Path(source) if source else repo / ONTOLOGY_FILE
    if not path.is_file():
        raise CliError(f"no {path.as_posix()}: run `ontofactory ontology build` first")
    saved = Ontology.load(path)
    has_native = any(n["prov"].get("source", "").startswith("bend.") for n in saved.nodes.values())
    if source:
        if has_native:
            print("Reading an explicit historical ontology snapshot; native evidence is not freshly checked.", file=sys.stderr)
        return saved
    if has_native or proof_inventory(repo, config.pdd)[1]:
        # A saved graph outlives failed reruns and source edits. It is not a trusted current receipt.
        return repo_ontology(repo, config)[0]
    return saved


def cmd_catalog(args, repo: Path, config) -> int:
    """`catalog dump`: the sql adapter's catalog snapshot of a database."""
    from .adapters import sql

    if not sql.NAME.fullmatch(args.name):
        raise CliError(f"--name {args.name!r} is not a plain name (letters, digits, '.', '_' and '-')")
    catalog = sql.dump(args.dsn, [glob.strip() for glob in args.tables.split(",") if glob.strip()])
    path = sql.write_catalog(repo, args.name, catalog)
    tables = [t for s in catalog["schemas"] for t in s["tables"]]
    print(f"wrote {path.as_posix()}: {len(tables)} tables and views, {sum(len(t['columns']) for t in tables)} "
          f"columns, {catalog['dialect']} {catalog['server_version']}")
    return 0


def cmd_infer(args, repo: Path, config) -> int:
    """`infer normalize` writes the snapshot of a harvest; `infer certify` and `infer reject` append a decision."""
    from .ontology import inferred

    if args.action == "normalize":
        if not args.name:
            raise CliError("normalize needs --name, the catalog the harvest read")
        path, facts = inferred.normalize(repo, args.name)
        kinds = Counter(f["kind"] for f in facts)
        print(f"wrote {path.as_posix()}: {len(facts)} facts, "
              + ", ".join(f"{kinds[kind]} {kind}" for kind in inferred.KINDS))
        return 0
    if not (args.key and args.by):
        raise CliError(f"{args.action} needs a fact KEY and --by NAME")
    certify = args.action == "certify"
    if args.reason if certify else args.note:
        raise CliError("--note goes with certify, and --reason with reject")
    line = inferred.decide(repo, config.ontology.inferred, args.key, "certified" if certify else "rejected", args.by,
                           args.note if certify else args.reason, config.approval.card_approvers)
    print(f"{line['verdict']} {line['key']} by {line['by']} on {line['on']}: "
          f"{inferred.DECISIONS.as_posix()}")
    return 0


def _ontology(repo: Path, config):
    """The saved ontology, or one built in memory when none is saved."""
    from .lifecycle.runner import repo_ontology

    if (repo / ONTOLOGY_FILE).is_file():
        return _saved_ontology(repo, config)
    print(f"no {ONTOLOGY_FILE.as_posix()}: building the ontology in memory "
          "(`ontofactory ontology build` saves it)", file=sys.stderr)
    return repo_ontology(repo, config)[0]


def cmd_brief(args, repo: Path, config) -> int:
    from .adapters import words
    from .ontology import brief, estimate_tokens

    text = brief(_ontology(repo, config), " ".join(args.text), args.max_tokens, words(config))
    if not text:
        print("no ontology concept matched this text", file=sys.stderr)
        return 0
    print(text)
    print(f"({estimate_tokens(text)} of {args.max_tokens} tokens)", file=sys.stderr)
    return 0


# ---------------------------------------------------------------- routing
def cmd_route(args, repo: Path, config) -> int:
    from .lifecycle.model import WorkItem
    from .router.contract import Thresholds
    from .router.policy import ROUTE_MODES, route

    item = WorkItem(args.id, " ".join(args.title), args.body, list(args.label))
    thresholds = Thresholds(config.router.act_threshold, config.router.noul_yes, config.router.noul_no)
    decision = route(item.to_dict(), backend=args.backend or config.router.backend, thresholds=thresholds,
                     modes={rule: config.mode(rule) for rule in ROUTE_MODES})
    record = decision.route_record()
    if args.json:
        print(json.dumps({"route": record, "decision": decision.to_dict()}, indent=2))
        return 0
    print(f"{item.id}: lane {record['lane']} (set by {decision.lane_source}), work type {record['work_type']}, "
          f"abstained {record['abstained']}, backend {record['backend']}")
    for name, answer in decision.answers.items():
        probs = ", ".join(f"{k} {v:.2f}" for k, v in sorted(answer.probabilities.items(), key=lambda kv: -kv[1]))
        print(f"  {name}: {answer.choice or 'undecided'} ({probs})")
    print("reasons:")
    for reason in decision.reasons:
        print(f"  - {reason}")
    return 0


# ---------------------------------------------------------------- lifecycle
def _runner(repo: Path, config):
    from .lifecycle.runner import Runner

    return Runner(repo, config)


def cmd_qualify_frappe(args, repo: Path, config) -> int:
    from .lifecycle import bend_gate as gates, bend_state
    from .lifecycle.checkout_lease import checkout_lease
    from .pdd.bend import check_bend
    from .pdd.bend_build import build_bend
    from .pdd.bend_evidence import BendOutcome
    from .pdd.bend_manifest import load_manifest
    from .pdd.frappe_gate import run_frappe_tests
    from .pdd.frappe_profile import load_profile
    import hashlib
    import tempfile

    # Qualification pins are supplied out of band. Do not initialize an approval epoch or issue a receipt.
    profile = load_profile(args.profile, repo)
    if (
        profile.item != args.item
        or config.project.app_package != profile.app
        or Path(tempfile.gettempdir()).resolve().is_relative_to(repo)
    ):
        raise CliError("profile does not match the selected item, package, or staging location")
    with checkout_lease(repo):
        manifest = load_manifest(repo, config.pdd.specs_dir, args.item)
        gates.require_clean(repo, manifest.spec)
        if bend_state.contract_pins(repo, args.item, config.pdd.specs_dir) != (
            args.native_sha256,
            args.spec_sha256,
        ):
            raise CliError("Frappe qualification requires both independently reviewed specification digests")
        revision = gates.head_commit(repo)
        base = gates.base_commit(repo, config, revision)
        if base != profile.base_commit:
            raise CliError("profile base differs from the selected checkout base")
        check = check_bend(
            repo, manifest, revision=revision, expected_approval=args.native_sha256, image=gates.CPU_IMAGE
        )
        if check.evidence.outcome != BendOutcome.KERNEL_ACCEPTED:
            raise CliError(f"kernel did not accept the Frappe candidate: {check.evidence.outcome.value}")
        kernel = check.evidence.to_bytes()
        built = build_bend(
            repo,
            manifest,
            revision=revision,
            evidence=kernel,
            host_record_sha256=hashlib.sha256(kernel).hexdigest(),
            expected_approval=args.native_sha256,
            image=gates.CPU_IMAGE,
            entry=gates.entrypoint(manifest),
            reviewed_profile=profile,
        )
        try:
            results = run_frappe_tests(
                repo,
                manifest,
                revision=revision,
                base=base,
                artifact=built,
                python_image=gates.test_image(),
                profile=profile,
            )
        except RuntimeError as exc:
            raise CliError(str(exc)) from exc
        if (
            load_profile(args.profile, repo) != profile
            or gates.head_commit(repo) != revision
            or gates.base_commit(repo, config, revision) != base
            or bend_state.contract_pins(repo, args.item, config.pdd.specs_dir)
            != (args.native_sha256, args.spec_sha256)
        ):
            raise CliError("Frappe qualification inputs changed during execution")
        gates.require_clean(repo, manifest.spec)
        print(
            json.dumps(
                dict(
                    scope="local Frappe qualification only; not approval or a release receipt",
                    base=base,
                    revision=revision,
                    profile_sha256=profile.sha256,
                    accepted_laws=list(check.evidence.accepted_laws),
                    binary_sha256=built.binding.binary_sha256,
                    suite=results.suite,
                    fail_to_pass=results.fail_to_pass,
                    boundary=results.boundary,
                ),
                sort_keys=True,
            )
        )
    return 0


def cmd_bend_approval(args, repo: Path, config) -> int:
    from .lifecycle.checkout_lease import checkout_lease

    with checkout_lease(repo):
        return _bend_approval(args, repo, config)


def _bend_approval(args, repo: Path, config) -> int:
    from .lifecycle.bend_state import contract_pins, operator_approve
    from .lifecycle.runner import PddProver
    from .pdd.bend_manifest import requires_bend

    if not requires_bend(repo, config.pdd, args.item):
        raise CliError(f"{args.item} is not enrolled for Bend")
    spec = repo / config.pdd.specs_dir / args.item
    native, frozen = contract_pins(repo, args.item, specs_dir=config.pdd.specs_dir)
    if args.native_sha256 is None and args.spec_sha256 is None:
        print(f"{args.item}: native {native}\nspec {frozen}\nNo approval written.")
        return 0
    if (args.native_sha256, args.spec_sha256) != (native, frozen):
        raise CliError("both reviewed digests must match the current specification")
    problems = PddProver(repo, card_approvers=config.approval.card_approvers).validate_cards(spec)
    if problems:
        raise CliError("cannot approve open decision cards: " + "; ".join(problems))
    approval = operator_approve(repo, args.item, specs_dir=config.pdd.specs_dir, native_sha256=native,
                                spec_sha256=frozen, max_repairs=config.pdd.max_fix_attempts)
    print(f"{args.item}: approved law epoch {approval.epoch} by {approval.by}; no code executed")
    return 0


def cmd_plan(args, repo: Path, config) -> int:
    from .pdd.bend_manifest import requires_bend

    native = requires_bend(repo, config.pdd, args.item)
    if native and not config.engine.cell:
        raise CliError(f"{args.item}: Bend verification is required; authoring requires [engine] cell = true")
    runner = _runner(repo, config)
    item = runner.run(args.item, issue=args.issue, restart_from="plan" if args.replan else None, stop_after="plan",
                      **_who(args))
    _print_item(item)
    spec_dir = repo / config.pdd.specs_dir / args.item
    if (spec_dir / "intent.md").is_file() and not native:
        _print_landscape(spec_dir)
    if (spec_dir / "decision-cards.md").is_file():
        _print_cards(spec_dir, runner.prover)
    return _status(item)


def cmd_run(args, repo: Path, config) -> int:
    from .pdd.bend_manifest import refuse_python_fallback, requires_bend

    if bool(args.item) == bool(args.incident):
        raise CliError("give either an item id or --incident TITLE")
    if args.item and args.lane == "test":
        refuse_python_fallback(repo, config.pdd, [args.item])
    if args.item and requires_bend(repo, config.pdd, args.item) and not config.engine.cell:
        raise CliError(f"{args.item}: Bend verification is required; authoring requires [engine] cell = true")
    runner = _runner(repo, config)
    who = _who(args)
    if args.lane:
        by = args.by or config.approval.approver
        if not (args.item and by):
            raise CliError("--lane needs an item id and a person: --by NAME or [approval] approver")
        runner.assign_lane(args.item, args.lane, by=by, **who)
        who = {}  # the person's minutes went on the lane line; the run that follows adds none
    if args.incident:
        item = runner.run(runner.observe_incident(args.incident, args.body, args.suspects).id, **who)
    else:
        item = runner.run(args.item, issue=args.issue, restart_from=args.restart_from, **who)
    _print_item(item)
    todo = runner.pending(item)
    if todo:
        waiting = item.stage(todo[0])
        why = f": {waiting.evidence}" if waiting is not None and waiting.status == "waiting" else ""
        print(f"next: {todo[0]} (`ontofactory run {item.id}` resumes there){why}")
    elif (item.route or {}).get("lane") == "human":
        print("next: a person; the factory stops human-lane items after route")
    else:
        print("next: nothing; every stage passed")
    return _status(item)


def _who(args) -> dict:
    """approver_kind and active_minutes for the runner, as --approver-kind and --active-minutes give them."""
    return {"approver_kind": args.approver_kind, "active_minutes": args.active_minutes}


def _print_item(item) -> None:
    print(f"{item.id}: {item.title or '(title not read yet)'} {item.issue_url}".rstrip())
    for stage in item.stages:
        evidence = stage.evidence if len(stage.evidence) <= EVIDENCE_CLIP else stage.evidence[:EVIDENCE_CLIP - 3] + "..."
        print(f"  {stage.name:<9} {stage.status:<8} {evidence}")
    if item.pr_url:
        print(f"pull request: {item.pr_url}")


def _status(item) -> int:
    return 1 if item.stages and item.stages[-1].status == "failed" else 0


def _print_landscape(spec_dir: Path) -> None:
    from .pdd.intent import parse_intent
    from .pdd.landscape import build_landscape

    intent = parse_intent((spec_dir / "intent.md").read_text(encoding="utf-8"))
    print("spec landscape (no evidence until `ontofactory prove`):")
    for row in build_landscape(intent, None):
        print(f"  {row.requirement} -> {', '.join(row.clauses) or 'nothing mapped'}: {row.wording}")


def _print_cards(spec_dir: Path, prover) -> None:
    from .pdd.intent import parse_cards

    cards = parse_cards((spec_dir / "decision-cards.md").read_text(encoding="utf-8"))
    print(f"decision cards ({len(cards)}):")
    for card in cards:
        state = "approved" if card.answered and card.approved else "answered, no approver" if card.answered else "open"
        print(f"  D{card.number} [{state}] {card.question}")
    problems = prover.validate_cards(spec_dir)
    print(f"decide waits on {len(problems)} card problem(s)" if problems
          else "every card has an answer and an approver: `ontofactory run` continues at decide")


# ---------------------------------------------------------------- proof
def _spec_dir(repo: Path, config, item: str) -> Path:
    spec_dir = repo / config.pdd.specs_dir / item
    for name in ("intent.md", "contracts.py"):
        if not (spec_dir / name).is_file():
            raise CliError(f"no {(spec_dir / name).as_posix()}: plan this item first")
    return spec_dir


def _prove(repo: Path, config, item: str, method: str, run_trusted: bool = True, cell: bool = False):
    from .lifecycle.runner import PddProver, command_argv, prove_spec

    approver = config.approval.approver
    notes = [f"Approvals in this sandbox are simulated: {approver}."] if approver else []
    trusted = command_argv(config.tests.trusted_command) or None
    if cell:  # contracts.py and the code it checks are agent-written: they run in the prove cell, not here
        prover = PddProver(repo, notes, trusted_command=trusted, cell=True)
        return prover.prove(_spec_dir(repo, config, item), method, run_trusted)
    return prove_spec(_spec_dir(repo, config, item), repo, notes, method=method, crosshair=_crosshair(config),
                      trusted_command=trusted, run_trusted=run_trusted)


def _crosshair(config) -> str | None:
    """[tools] crosshair, else the factory's .tools install, else None (pdd.verify searches PATH)."""
    if config.tools.crosshair:
        return config.tools.crosshair
    return str(DEFAULT_CROSSHAIR) if DEFAULT_CROSSHAIR.is_file() else None


def _approval_problems(repo: Path, config, item: str) -> list[str]:
    """What keeps a spec from counting as approved in CI: open or unreadable decision cards, and a
    spec that no longer has the hash decide froze in approved.sha256."""
    from .lifecycle.runner import APPROVED_FILE, PddProver, spec_hash

    spec_dir = repo / config.pdd.specs_dir / item
    problems = PddProver(repo, card_approvers=config.approval.card_approvers).validate_cards(spec_dir)
    approved = spec_dir / APPROVED_FILE
    if not approved.is_file():
        problems.append(f"no {APPROVED_FILE}: decide never approved this spec")
    elif (frozen := approved.read_text(encoding="utf-8").strip()) != (current := spec_hash(spec_dir)):
        problems.append(f"the spec changed after it was approved (approved {frozen[:12]}, now {current[:12]})")
    return problems


def _counts(receipt: dict) -> str:
    clauses = ", ".join(f"{n} {label}" for label, n in receipt.items() if label != "requirements")
    per_requirement = ", ".join(f"{n} {label}" for label, n in (receipt.get("requirements") or {}).items())
    return f"clauses {clauses}; requirements {per_requirement}"


def _uses_direct_gate(repo: Path, config, item: str, bend_checkout: bool) -> bool:
    from .pdd.bend_manifest import requires_bend

    if requires_bend(repo, config.pdd, item):
        return True
    if bend_checkout:
        # Even the legacy prove cell can run a configured trusted test command on the host.
        raise CliError("legacy Python verification not run: no isolated legacy prover for a Bend checkout")
    return False


def _report_direct_gate(repo: Path, config, item: str, method: str, *, no_trusted_run: bool = False) -> int:
    try:
        from .lifecycle.bend_gate import direct_gate

        direct_gate(repo, config, item, method=method, no_trusted_run=no_trusted_run)
    except Exception as exc:
        print(f"{item}: Bend verification is required; {exc}")
        return 1
    print(f"{item}: Bend kernel and application gates passed")
    return 0


def cmd_prove(args, repo: Path, config) -> int:
    from .pdd.bend_manifest import proof_inventory

    items = list(args.items)
    specs = repo / config.pdd.specs_dir
    if not items and not args.ci:
        raise CliError(f"name an item, or pass --ci to prove every spec under {specs.as_posix()}")
    found, bend_checkout = proof_inventory(repo, config.pdd, discover=args.ci and not items)
    if args.ci:
        items = list(dict.fromkeys([*items, *sorted(found)]))
        if not items:
            print(f"no contracts.py under {specs.as_posix()}: nothing to prove")
            return 0
    if not args.ci and not bend_checkout:
        for item in items:
            if not _uses_direct_gate(repo, config, item, bend_checkout):
                _spec_dir(repo, config, item)  # a missing Python spec is a usage error before any proof runs
    failed = 0
    for item in items:
        try:
            if _uses_direct_gate(repo, config, item, bend_checkout):
                failed += _report_direct_gate(repo, config, item, args.method, no_trusted_run=args.no_trusted_run)
                continue
            proof = _prove(repo, config, item, args.method, run_trusted=not args.no_trusted_run,
                           cell=config.engine.cell and not args.ci)
        except Exception as exc:  # one broken spec must not hide the results of the others
            print(f"{item}: could not prove: {type(exc).__name__}: {exc}")
            failed += 1
            continue
        score = "n/a" if proof.mutation_score is None else f"{proof.mutation_score:.2f}"
        print(f"{item}: {_counts(proof.receipt)}; mutation score {score}")
        problems = proof.problems() + (_approval_problems(repo, config, item) if args.ci else [])
        for problem in problems:
            print(f"  problem: {problem}")
        if proof.survivors:
            print(f"  {len(proof.survivors)} surviving mutant(s): `ontofactory receipt {item}` shows their diffs")
        failed += bool(problems)
    return 1 if failed else 0


def cmd_receipt(args, repo: Path, config) -> int:
    from .pdd.bend_manifest import proof_inventory

    _, bend_checkout = proof_inventory(repo, config.pdd)
    if _uses_direct_gate(repo, config, args.item, bend_checkout):
        from .lifecycle.bend_receipt import direct_receipt
        try:
            if args.diagnostics is not None:
                from .lifecycle.bend_state import evidence_reader
                if args.method != "auto":
                    raise ValueError("diagnostic lookup does not select a verification method")
                with evidence_reader(repo, args.item) as reader:
                    data = reader.diagnostics(args.diagnostics)
                if hasattr(sys.stdout, "buffer"):
                    sys.stdout.flush()
                    sys.stdout.buffer.write(data)
                else:
                    sys.stdout.write(data.decode("utf-8"))
                return 0
            receipt = direct_receipt(repo, config, args.item, method=args.method)
        except Exception as exc:
            print(f"{args.item}: Bend verification is required; {exc}", file=sys.stderr)
            return 1
        print(json.dumps(receipt, sort_keys=True, indent=2))
        return 0
    if args.diagnostics is not None:
        raise CliError("--diagnostics is only for a Bend item's protected checker log")
    from .lifecycle.runner import RECEIPT_FILE, RECEIPT_JSON

    proof = _prove(repo, config, args.item, args.method, cell=config.engine.cell)
    path = repo / config.pdd.specs_dir / args.item / RECEIPT_FILE
    path.write_text(proof.receipt_md, encoding="utf-8", newline="\n")
    path.with_name(RECEIPT_JSON).write_text(json.dumps(proof.evidence, indent=2) + "\n", encoding="utf-8",
                                            newline="\n")
    print(proof.receipt_md, end="")
    print(f"wrote {path.as_posix()} and {RECEIPT_JSON}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------- measurement
def cmd_shift(args, repo: Path, config) -> int:
    """One pass, with a line in the shift log, which a pass that Task Scheduler starts has instead of a console."""
    from datetime import datetime, timezone

    from .lifecycle import shift

    try:
        said, code = shift.shift(repo, config), 0
    except Exception as exc:  # the log line is the only trace a scheduled pass leaves
        said, code = f"failed: {type(exc).__name__}: {exc}", 1
    said = " ".join(said.split())  # one line per pass
    shift.LOG.parent.mkdir(parents=True, exist_ok=True)
    with shift.LOG.open("a", encoding="utf-8") as log:
        log.write(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {repo.name}: {said}\n")
    print(said)
    return code


def cmd_metrics(args, repo: Path, config) -> int:
    from .lifecycle.metrics import summarize
    from .lifecycle.model import load
    from .lifecycle.runner import RECORD_FILE

    record = repo / RECORD_FILE
    run = load(record)
    out = {
        "record": record.as_posix(),
        "summary": summarize(run),
        "items": [{"id": i.id, "type": i.type, "lane": (i.route or {}).get("lane"), "pr_url": i.pr_url,
                   "stages": {s.name: s.status for s in i.stages}, "receipt": i.receipt, "metrics": i.metrics}
                  for i in run.items],
        "experiments": {"brief_vs_random_concepts_control": "not run"},  # DESIGN.md, Measurement
    }
    if args.router:
        from .router.contract import Thresholds
        from .router.eval import HELDOUT_PATH, evaluate
        from .router.policy import get_local_model

        thresholds = Thresholds(config.router.act_threshold, config.router.noul_yes, config.router.noul_no)
        out["router_heldout"] = evaluate(get_local_model(), HELDOUT_PATH, thresholds)
    print(json.dumps(out, indent=2))
    return 0


def cmd_replay(args, repo: Path, config) -> int:
    from .lifecycle.replay import replay

    if args.lean and (args.graph or args.ontology):
        raise CliError("--lean prints the lean factory's verdicts and takes no --graph or --ontology")
    out, code = replay(repo, args.record, args.item, args.at, lean=args.lean, graph=args.graph,
                       ontology=args.ontology)
    for line in out:
        print(line)
    return code


def cmd_check(args, repo: Path, config) -> int:
    import tempfile

    from .lifecycle.check import run
    from .lifecycle.replay import Inputs

    with tempfile.TemporaryDirectory(prefix="ontofactory-check-", ignore_cleanup_errors=True) as tmp:
        found = run(Inputs(repo, tmp, args.graph, args.ontology), args.base, args.head, args.item, args.lane)
    for rule, findings in found.items():
        print(f"{rule} {'fail' if findings else 'pass'}")
        for finding in findings:
            print(f"  {finding}")
    return 1 if any(found.values()) else 0


def _tally(values) -> str:
    return ", ".join(f"{k} {n}" for k, n in sorted(Counter(values).items())) or "none"


if __name__ == "__main__":
    sys.exit(main())
