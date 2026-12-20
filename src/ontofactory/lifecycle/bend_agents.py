"""File authoring for an already selected Bend item. No backend selection or proof verdict here.

The caller checks out and locks the item, authorizes a draft or validates the frozen approval
before granting candidate writes, and owns commits, checkpoints, attempt limits and the native
gate. A blocked result stops authoring; the caller retains any guarded card and routes it to a
person. Never commit a failed call or infer acceptance from the agent log.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from ..pdd.bend_build import render_discount_io
from ..pdd.bend_manifest import _checked_path, load_manifest, validate_items
from ..pdd.intent import clear_answers, parse_cards, unreadable_cards
from .bend_gate import entrypoint
from .integrity import FROZEN_FILE, TEST_FILE, check_digest, frozen_paths, test_side
from .replay import upstream_digest


@dataclass(frozen=True)
class AuthoringResult:
    """Card numbers added/emptied; blocked is a request for human attention, never a verdict."""

    new_cards: tuple[int, ...] = ()
    cleared_cards: tuple[int, ...] = ()
    blocked: str | None = None


ROLES = ("plan_bend", "review_bend_intent", "review_bend_scope", "plan_bend_checks",
         "implement_bend", "prove_bend", "fix_bend")
_DRAFTS = ("intent.md", "decision-cards.md", "LAWS.bend", "bend.json", "build-plan.md")


def _require_cell(runner):
    from .runner import StageError

    # Config alone does not establish that the engine which will receive the call is isolated.
    if runner.config.engine.cell is not True or getattr(runner.engine, "cell", False) is not True:
        raise StageError("Bend authoring requires both [engine] cell and an engine running in the agent cell")


def _context(runner, item):
    from .runner import StageError, _issue_sha, _issue_values

    _require_cell(runner)
    validate_items([item.id])
    spec = f"{runner.config.pdd.specs_dir}/{item.id}"
    if spec.split("/")[0].lower() in ("proofs", "factory-runs"):
        raise StageError("Bend specs_dir overlaps a reserved root")
    _safe_files(runner, (f"{spec}/decision-cards.md",))
    wi = runner._work_item(item)
    if item.metrics.get("issue_sha") not in (None, _issue_sha(wi)):
        raise StageError("issue changed since intake; restart from intake before authoring Bend files")
    return {**runner._values(item), **_issue_values(wi), "spec_dir": spec}


def _safe_files(runner, paths):
    """A manifest, including an unapproved check-writer request, cannot grant host/tooling access."""
    from .runner import PROTECTED, StageError, _under

    reserved = (*PROTECTED, "factory-runs/", "tools/", "src/ontofactory/", "CHECK.bend",
                *runner._record_paths(), *runner.config.project.protected_paths, *runner.config.tests.heldout_paths)
    prefixes = tuple(p.replace("\\", "/").removeprefix("./").casefold() for p in reserved)
    for path in paths:
        if _under(path.casefold(), prefixes):
            raise StageError(f"Bend authoring names a protected path: {path}")
        _checked_path(runner.repo, path, must_exist=False)


def _append_cards(path, before):
    """Keep the original *bytes*, including options and line endings, not just card signatures.

    _settle's card guard handles a new file. For an append, clear only the suffix: rewriting
    the whole file to clear a new answer could otherwise normalize a person's signed prefix.
    """
    after = path.read_bytes() if path.is_file() else None
    if before is None or before == after:
        return ()
    if after is None or not after.startswith(before):
        raise ValueError("existing decision cards are append-only")
    suffix = after[len(before):].decode("utf-8")
    old = parse_cards(before.decode("utf-8-sig"))
    new = parse_cards(suffix)
    first = suffix.lstrip("\r\n").partition("\n")[0]
    if (not parse_cards(first) or not new or unreadable_cards(suffix)
            or parse_cards(after.decode("utf-8-sig")) != old + new
            or len({c.number for c in old + new}) != len(old + new)):
        raise ValueError("only new, uniquely numbered decision cards may be appended")
    filled = {i for i, card in enumerate(new) if card.answer or card.approved_by}
    if filled:
        path.write_bytes(before + clear_answers(suffix, filled).encode("utf-8"))
    return tuple(new[i].number for i in sorted(filled))


def _call(runner, item, role, values, paths=()):
    from .runner import StageError, _blocked, _clip, _require_ok

    allowed = tuple(paths)
    _safe_files(runner, allowed)
    card_path = f"{values['spec_dir']}/decision-cards.md"
    tools = ["Read", "Grep", "Glob"]
    for path in allowed:
        tools.append(f"Edit(./{path})")
        if path != card_path or role == "plan_bend":
            tools.append(f"Write(./{path})")
    writes = "\n".join(f"- `{p}`" for p in allowed) or "(none; read-only review)"
    prompt, brief = runner._render(role, {**values, "write_paths": writes})
    cards = runner._cards_bytes(item)
    before, upstream, calls = runner._snapshot(), upstream_digest(runner.repo), []
    emptied = ()
    try:
        _require_cell(runner)
        calls.append((role, brief, runner._call(item, prompt, tools, role)))
    finally:
        try:
            # Runner paths can match descendants. A literal file permission never owns a directory,
            # case alias or link, even if the engine didn't enforce its own exact tool rules.
            for path in allowed:
                _checked_path(runner.repo, path, must_exist=False)
            if card_path in allowed:
                emptied = _append_cards(runner.repo / card_path, cards)
        except (ValueError, OSError) as exc:
            allowed = ()  # revoke this call's writes; the usual guard restores them before logging
            raise StageError(f"{role}: {exc}") from exc
        finally:
            new, cleared = runner._settle(item, role, before, upstream, cards, calls, allowed=allowed)
    reply = _require_ok(calls[0][2])
    blocked = _blocked(reply.text)
    if new and role != "plan_bend" and not blocked:
        blocked = "New decision card requires a human answer"
    return AuthoringResult(tuple(new), (*emptied, *cleared), _clip(blocked, 512) if blocked else None)


def _manifest(runner, item):
    from .runner import StageError

    manifest = load_manifest(runner.repo, runner.config.pdd.specs_dir, item.id)
    _safe_files(runner, manifest.candidate_files)
    # A legacy smoke/contract entry or a second specs root may not widen a role's rights.
    if any(p.casefold().startswith("specs/") for p in manifest.candidate_files):
        raise StageError("Bend candidate files may not be under specs/")
    if any(p.endswith(".py") and p not in manifest.boundary_files and test_side(p.casefold())
           for p in manifest.candidate_files):
        raise StageError("a Bend runtime glue file cannot be a test or test harness")
    for name in ("contracts.py", "build-plan.md"):
        _checked_path(runner.repo, f"{manifest.spec}/{name}", must_exist=False)
    if set(frozen_paths(runner.repo / manifest.spec, bend=manifest)) != set(manifest.boundary_files):
        raise StageError("every frozen Bend check must be a declared manifest boundary test")
    return manifest


def plan(runner, item) -> AuthoringResult:
    """Draft the five plan files, run two independent read-only reviews, then author and freeze
    only the declared boundary test files. The host writes checks.json, not an approval.
    New planning cards normally go to decide; a blocked review returns its bounded finding.
    """
    from .runner import StageError

    values = _context(runner, item)
    spec = values["spec_dir"]
    drafts = tuple(f"{spec}/{name}" for name in _DRAFTS)
    result = _call(runner, item, "plan_bend", values, drafts)
    if result.blocked:
        return result
    for path in drafts:
        _checked_path(runner.repo, path)
    manifest = _manifest(runner, item)
    tests = manifest.boundary_files
    if bad := [p for p in tests if not TEST_FILE.search(p)]:
        # Before approval, naming app/main.py::test_something must not grant writes to app/main.py.
        raise StageError(f"boundary authoring requires dedicated test_*.py or *_test.py files: {', '.join(bad)}")
    for review in ("review_bend_intent", "review_bend_scope"):
        if finding := _call(runner, item, review, values).blocked:
            return replace(result, blocked=finding)
    if tests and (finding := _call(runner, item, "plan_bend_checks", values, tests).blocked):
        return replace(result, blocked=finding)
    dest = _checked_path(runner.repo, f"{spec}/{FROZEN_FILE}", must_exist=False)
    if tests:
        digests = {p: check_digest(_checked_path(runner.repo, p).read_bytes()) for p in tests}
        dest.write_text(json.dumps({"checks": digests}, indent=2) + "\n", encoding="utf-8", newline="\n")
    else:
        dest.unlink(missing_ok=True)
    runner._refresh_view(item)
    return result


def _reference_discount_io(manifest):
    try:
        entry = entrypoint(manifest)
    except ValueError as exc:
        return f"No reference IO source supplied: {exc}."
    return f"Reference discount IO for `{entry}`:\n\n```bend\n{render_discount_io(manifest, entry)}```"


def _candidate(runner, item):
    values = _context(runner, item)
    manifest = _manifest(runner, item)
    values["reference_discount_io"] = _reference_discount_io(manifest)
    cards = f"{manifest.spec}/decision-cards.md"
    _checked_path(runner.repo, cards)
    proof = tuple(p for p in manifest.candidate_files if p.startswith(f"proofs/{item.id}/"))
    readonly_or_proof = set(manifest.boundary_files) | set(proof)
    code = tuple(p for p in manifest.candidate_files if p not in readonly_or_proof)
    return values, manifest, code, proof, cards


def implement(runner, item) -> AuthoringResult:
    """Author only declared implementation/glue, then only declared proofs. A new card stops
    the sequence even if the agent claimed success. A complete file set is not a checked proof.
    """
    values, manifest, code, proof, cards = _candidate(runner, item)
    for role, files in (("implement_bend", code), ("prove_bend", proof)):
        result = _call(runner, item, role, values, (*files, cards))
        if result.blocked:
            return result
    manifest.candidate_digest(runner.repo)  # all declared files must now exist
    return result


def repair(runner, item, diagnostics: str) -> AuthoringResult:
    """One file-only repair after the caller recorded a repairable native rejection. Supply the
    host's bounded diagnostic text (not a filename, agent reply or verdict). Recheck independently.
    """
    from .runner import StageError, _clip, _fenced

    if not isinstance(diagnostics, str) or not diagnostics.strip():
        raise StageError("Bend repair needs diagnostic text from the host verifier")
    values, manifest, code, proof, cards = _candidate(runner, item)
    values["diagnostics"] = _fenced("CHECKER DIAGNOSTICS", _clip(diagnostics, 4096))
    result = _call(runner, item, "fix_bend", values, (*code, *proof, cards))
    if not result.blocked:
        manifest.candidate_digest(runner.repo)
    return result
