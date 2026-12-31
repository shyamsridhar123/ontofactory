"""Stage machine for one work item, resumable from lifecycle.json.

Stages run in order (model.STAGES; incidents start with observe). Each records its start,
finish and evidence. A stage passes (or is skipped), waits, or fails. It waits for a person at
decide and approve, and for a later run when STOP or the day cap refused its agent call (Paused).
Waiting or failing stops the run and the next run() starts again at that stage.
Human-lane items stop after route.

Lanes. A proof-lane item takes the PDD path: plan writes intent, decision cards and contracts;
decide waits until a person answers every card and freezes the spec; verify proves it. A
test-lane item (an ordinary change) gets a short plan, no cards (decide is skipped), and a
verify that runs the repository tests and says in the receipt that no proof was attempted.
The lane is the strictest of the keyword rule and the router (router/policy.py), the router's part acting as [rules]
says. With [router] backend md1 the router is Microsoft Decision-1.1, deciding from the issue text alone
(router/state.py). When the router abstained to the proof lane, plan adds card D0,
"Does this change alter money or access logic?", and a person's no at decide moves the item to the test lane.
When the plan_test or the implement_test agent answers `RESULT: needs proof lane`, the item moves to the proof
lane and plans there, and the log keeps the disagreement as an agent-escalation line.

The fix loop's last check is `ontofactory check` (lifecycle/check.py) on base..verified head, read from git
objects the way replay reads them: a decision line per rule that [rules] does not turn off, then an
ontofactory/check commit status on the head. A rule in shadow mode (the default) only logs what it
found. A rule in block mode that fired acts: verify fails and the fix agent gets its findings, each time
it fires, until it stops firing or max_fix_attempts run out, so no head whose status is a failure is ever
pushed. R-MONEY or R-ACCESS acting in the test lane moves the item to the proof lane instead (a
check-escalation line), and plan starts again there.

When no check rule acted, a separate agent reviews the change (#59, _review_diff, [rules] review-diff). It
gets the issue title and the diff from the base to that head, without the item's spec folder, and no brief:
the item's diff alone. It reads and may change nothing. Its verdict is a review-diff decision line on that
head, which replay recomputes, so the last one of a verify that passes names the verified head. In shadow
mode (the default) the line changes nothing. In block mode its findings go to the fix agent as a check
rule's do and count against max_fix_attempts, and a review with no verdict fails verify for a person.
Verify fails when HEAD is another commit at its end than the one the checks and the reviewer read
(_verified_head), since merge trusts the verified head.

Verification fixes both pilot arms share (gates/MISSION.md, phase 2). Once the tests pass, verify needs
a test that fails on the base and passes on the branch: it runs the tests the branch adds or changes
(integrity.changed_tests) one at a time, at the head and then at the base with the branch's test files
laid over it, names the first that fails there in the receipt, and logs the search as a fail-to-pass
decision line; without one, the fix agent is told to write one. With [tests] trusted_command set, a base run
needs [tests] reset_command, so the base never reuses the environment the head's run built. In the proof lane
a separate agent call at plan writes the trusted-boundary tests and smoke scenarios the spec names, and
specs/<id>/checks.json freezes their digests inside the spec hash decide records (card D0 answered no drops
it with contracts.py). At verify a frozen check that changed since
is refused when it is weaker on its face (integrity.weaker) and otherwise goes to a separate reviewer
agent, which can change nothing; a frozen-check decision line accepts the change only when the
reviewer answers `RESULT: same strength`. prove_spec's receipt flags each requirement a decision card
may have rewritten (pdd.intent.rewrites), for the issue author to accept.

Agent stages are fenced. Issue text reaches a prompt only as quoted data. After each agent run
the runner restores, and fails the stage on, any path that stage may not change: the planning
agents may touch only specs/<id>/; implement and fix may touch nothing under specs/,
.ontofactory/, .claude/, .github/, .gitea/, the run record or [project] protected_paths, except to append
a card to the item's own decision-cards.md. Existing decision cards stay exactly as they were,
and any answer or approver an agent writes on a new card is emptied before the commit, so only
a person answers a card. The runner's own git calls never run repository hooks or fsmonitor.

A call that stops the run. A call that is not counted (metrics.counted: it left no accounting record with all four
token counts, a cost and raw events, and a lost sign-in or network would fail every later call the same way), a call
whose raw events hold a credential shape or a role token of the local Gitea server, a call after which the digest file
gives no digest while [crew] repository is set, and a call during which a file the git guard watches changed stop the
run as systemic: no other agent call starts, nothing the call changed is committed, and the stage fails with evidence
that starts `systemic:` and names the call's line once it is written. The git guard watches the files that tell a
person's git which config and hooks to use. In git's common folder, which run() asks git for once, these are config,
config.worktree, commondir and every file under hooks/. Under its worktrees/ they are each folder, with the commondir
and config.worktree in it. The checkout's .git counts too when it is a file. In a linked worktree the common folder is
the main clone's .git. A checkout whose own git folder is neither the common folder nor one under its worktrees/ is
refused. So is a run with GIT_DIR in its environment: outside a Bend lease the runner's git follows it, and a person's
git does not. Agent-written code also runs outside agent calls, and a repository's own commands may run it on the
host (docs/DESIGN.md, "Where agent-written code runs"), so these files must stay as run() found them: a change seen
before a call starts refuses the call, and one seen when a stage ends fails the stage, both as systemic. The runner's
own git writes none of them, except the check cell's folder under worktrees/, which it removes within the ci stage.
When git cannot remove that folder, the ci evidence names the check cell's worktree. The check cell of another run, in
a checkout that shares the common folder, adds and removes such a folder too, so it can stop this run.
Once the item's calls cost spend_ceiling_usd by Claude Code's estimates, the next call is refused, starting nothing.
While STOP is set, or once the UTC day's agent calls cost [engine] day_cap_usd, the next call is refused too, and its
stage waits for a later run instead of failing (a diff review in shadow mode is the exception: verify goes on without
it). In cell mode the day's cost is the model gateway's meter when that is more than Claude Code's estimates, since a
script an agent wrote can call the gateway too (engine/cell/gateway.py).

The factory log. lifecycle.json keeps one record per stage and a restart drops records, so every
stage attempt, route decision, agent call, human action, push, CI round and end of an item is also
a line in factory-runs/attempts.jsonl (lifecycle/attempts.py; gates/MISSION.md, "Factory log"),
written wherever the runner changes lifecycle.json. Each line names the ontofactory commit this runner
started from; the runner refuses to start from a checkout with uncommitted changes or one that moved after
the process loaded its code, and stops appending once the checkout moves. Before the next stage starts,
each line's sha256 is posted as an ontofactory/log/<item> commit status on the line's commit: the route base
until the item pushes, then the pushed head; a fix line's commit reaches GitHub first too. For a qualification
item, a local-only commit holds its line and all later statuses pending until operator publication. Agent lines are
written after the stage's path guard ran, so
the guard restores and fails any change an agent makes to the log, and the runner refuses to append to a log
whose chain is broken or whose last line is not the one it wrote. A route line is decided the way replay
recomputes it (lifecycle/replay.route_at: the router config and [rules] modes of the base's tree, the issue
text alone and a model trained in this process; backend rule, the lean factory's keyword lane, uses no model, and no
backend builds or reads an ontology) and records the digest of the untracked .ontofactory/upstream/ snapshot that the
item's check lines read, which may not change once a line recorded it and may hold no link. A route line Decision-1.1
answered says backend md and records the state's digest, what trimming cut from the body, and the reply. A router
lane below the keyword rule's is a router-downgrade line after the route line, acted only when [rules]
router-downgrade is in block mode.

Dependencies are injected; None wires the default named on the right:
  engine.run(prompt, cwd=, allowed_tools=, max_turns=, timeout=, model=) -> result with text, usage
      (the four token kinds), cost_usd, model, cli, the raw events as bytes, duration_s, and
      ok/error when the engine reports failure (claude.EngineResult); model is the one the call's
      role names in the config of its line's commit (_deployment)          engine.ClaudeEngine
  github: issue_view, issue_comment, issue_add_labels, issue_create, pr_create, pr_edit,
      pr_checks_wait, pr_comment, pr_merge, status; a `calls` list, when present, is
      appended to factory-runs/<item>.gh.jsonl after every stage             engine.GitHub
  router_fn(work_item, ontology) -> RoutingDecision; the runner passes
      ontology None, since routing reads none                               replay.route_at at the base
  ontology_fn(work_item) -> (ontology, brief, impact text); an optional
      ontology_fn.refresh() drops a cached build                            ontology build/brief/impact
  prover.validate_cards(spec_dir) -> [blocking problems]
  prover.prove(spec_dir) -> Proof                                           PddProver (pdd package)
  clock.now() -> timezone-aware datetime
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import math
import os
import secrets
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from functools import cache, partial
from pathlib import Path, PurePosixPath

from ..adapters import words as adapter_words
from ..config import REVIEW_DIFF, Config, gitea_digest_set, gitea_digests, load_config
from ..pdd.verify import PYTEST_FLAGS
from ..router.policy import DOWNGRADE

from . import attempts, intake
from .integrity import (
    FROZEN_FILE, changed_tests, check_digest, diff, first_fail_to_pass, frozen_check_edits, frozen_manifest,
    integrity_problems, patch, run_outcome, test_side,
)
from .metrics import add_engine_result, counted, item_metrics
from .model import DONE, OBSERVE, STAGES, Item, Stage, WorkItem, load, route_record, save_items
from .replay import UPSTREAM, Inputs, route_at, upstream_digest

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "engine" / "prompts"
SRC_DIR = str(Path(__file__).resolve().parents[2])  # the directory that holds ontofactory/
FACTORY_ROOT = Path(__file__).resolve().parents[3]  # the ontofactory checkout whose commit the log names
_LOADED_FROM = attempts.head(FACTORY_ROOT)  # its HEAD when this process imported the runner (None: no checkout)
CONVENTIONS_FILE = Path(".ontofactory") / "conventions.md"
RECORD_FILE = Path("factory-runs") / "lifecycle.json"
LOG_FILE = "attempts.jsonl"  # the factory log, beside the run record
ANCHORED_FILE = "attempts.anchored"  # sha256 of the last log line whose status is posted
EVENTS_DIR = "events"  # beside the log: each agent call's raw events, kept for the gate to recount
NOT_COUNTED = "the engine reported no accounting record (four token counts and a cost) with raw events for this call"
# scratch/gate-v2-evidence/cred_scan.py's shapes: a hit is a shape, not proof of a live secret, and is never shown
CREDENTIAL_SHAPES = {
    "anthropic": re.compile(rb"sk-ant-[a-z]{3,5}\d{2}-[A-Za-z0-9_-]{20,}"),
    "github": re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})"),
    "aws_key_id": re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    "jwt": re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "bearer": re.compile(rb"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}"),
}
# a line break or tab inside a stream-json string is a backslash and a letter (two backslashes for JSON text inside a
# result), which \b takes for no boundary, so a token at the start of a line went unseen: read as a space instead
_ESCAPES = re.compile(rb"\\+(?:u[0-9a-fA-F]{4}|[nrtbf])")
# per item, by Claude Code's estimates: the engine design's default (risk Q7), a protocol value the user may change
SPEND_CEILING_USD = 60.0
# the kill switch: while this file exists no stage and no agent call starts (Runner.run, Runner._call)
STOP_FILE = Path.home() / ".ontofactory" / "STOP"
CACHE_DIR = Path(".ontofactory") / "cache"  # code graph and graphify output
CODE_GRAPH_FILE = CACHE_DIR / "code-graph.json"
# never in an item commit
FACTORY_OUTPUTS = (".ontofactory/ontology.json", CACHE_DIR.as_posix(), ".hypothesis", ".pytest_cache")
SPEC_FILES = ("intent.md", "decision-cards.md", "contracts.py", "build-plan.md")  # the proof-lane plan writes these
TEST_LANE_FILES = ("intent.md", "build-plan.md")
CARDS_FILE = "decision-cards.md"
RECEIPT_FILE = "receipt.md"  # written by verify, outside the frozen spec hash
RECEIPT_JSON = "receipt.json"  # the evidence behind receipt.md, read by the ontology build
APPROVED_FILE = "approved.sha256"  # the spec hash decide froze; `prove --ci` checks the spec still has it
# -P: a py_compile.py an agent writes into the working folder is never imported, so planners run no agent code
PLAN_TOOLS = ["Read", "Grep", "Glob", "Edit", "Write", "Bash(python -P -m py_compile:*)"]
REVIEW_TOOLS = ["Read", "Grep", "Glob", "Edit"]
# no linter: no factory check runs one, so these rules name none, and the agent cell has none
CODE_TOOLS = ["Read", "Grep", "Glob", "Edit", "Write", "Bash(python -m pytest:*)", "Bash(pytest:*)",
              "Bash(python -m py_compile:*)"]
AGENT_FORMS = tuple(t[len("Bash("):-len(":*)")] for t in CODE_TOOLS if t.startswith("Bash("))  # commands they allow
PROMPT_TOOLS = {"plan": PLAN_TOOLS, "plan_test": PLAN_TOOLS, "plan_checks": PLAN_TOOLS,
                "review_intent": REVIEW_TOOLS, "review_overpromise": REVIEW_TOOLS}
CHECK_REVIEW_TOOLS = ["Read", "Grep", "Glob"]  # the check reviewer and the diff reviewer read and change nothing
# beside specs/ and the record
PROTECTED = (".ontofactory/", ".claude/", ".github/", ".gitea/", ".gitattributes", ".gitmodules")
NO_CONVENTIONS = f"No {CONVENTIONS_FILE.as_posix()} in this repository: follow the existing code and tests."
PLAN_PROMPTS = ("plan", "review_intent", "review_overpromise")
FIX_REQUIRED = ("ontology_brief", "uncovered_requirements", "vacuous_clauses")  # fix.md has no slot for these
SUITE = ("-m", "pytest", *PYTEST_FLAGS)  # the default repository tests, and with a test id the default one-test run
NEEDS_PROOF = "RESULT: needs proof lane"
FIXED = "RESULT: fixed"  # the fix agent's reply when it says the problems are gone
IMPACT_MAX_TOKENS = 400  # the brief's budget too (brief.py), estimated as characters / 4
# decision lines the lane policy writes besides route lines (gates/MISSION.md, phase 2), each recomputed by replay;
# DOWNGRADE (policy.router_downgrade): the router's lane below the keyword rule's, acted only in block mode ([rules])
ESCALATION, ESCALATION_VERSION = "agent-escalation", 1  # a test-lane agent's NEEDS_PROOF moves the item to proof
ESCALATING_ROLES = ("plan_test", "implement_test")  # the test-lane agents whose NEEDS_PROOF moves the item
# R-MONEY or R-ACCESS acting in the test lane moves the item to proof, where its plan writes decision cards
CHECK_ESCALATION, CHECK_ESCALATION_VERSION = "check-escalation", 1
LANE_RULES = ("R-MONEY", "R-ACCESS")
# verification fixes both pilot arms share (gates/MISSION.md, phase 2), each a decision line replay recomputes
FAIL_TO_PASS, FAIL_TO_PASS_VERSION = "fail-to-pass", 1  # verify's test that fails on the base and passes on the branch
FROZEN_CHECK, FROZEN_CHECK_VERSION = "frozen-check", 1  # a change to a check frozen with the spec, reviewed
HELD_OUT, HELD_OUT_VERSION = "held-out", 1  # [tests] heldout_command, run once after verify's fix loop passed
SAME_STRENGTH = "RESULT: same strength"  # the check reviewer's only reply that accepts a change
NO_FAIL_TO_PASS = "no test the branch adds or changes fails on the base and passes on the branch"
# the check a failed verify attempt's fingerprint names first: these two, FAIL_TO_PASS, a check rule id or REVIEW_DIFF
PROOF_CHECK, TESTS_CHECK = "proof", "repository-tests"
CHECK_CONTEXT = "ontofactory/check"  # the status after the check lines: what fired, a failure only when a rule acted
# the diff reviewer after verify's checks (#59, [rules] REVIEW_DIFF): one decision line per review, replayed
REVIEW_DIFF_VERSION = 1
NO_FINDINGS = "RESULT: 0 findings"  # the diff reviewer's only reply that passes
NO_VERDICT = "unknown"  # a review that is no pass and no fail: no call, a failed call, or a reply in no asked form
# shortcut: three first estimates with no run behind them, set them from the shadow lines of the first real items;
# review_diff.md and docs/DESIGN.md give the two limits on findings as numbers too
REVIEW_DIFF_MAX = 200_000  # characters of diff text the reviewer still gets; a longer diff gets no call
REVIEW_MAX_FINDINGS, REVIEW_FINDING_MAX = 20, 500  # the findings a line keeps, and the characters of each
D0_CARD = """## D0: Does this change alter money or access logic?

Source: router abstention
Why it matters: the router could not tell whether this change alters money or access logic, so the item took the strictest path, the proof lane. If it alters neither, the item moves to the test lane.

Context: the router's lane, or its answer to whether the change can alter an amount of money or who can see or do what, did not reach its threshold. The route comment on the issue shows the probabilities.

Options:
- A. Yes: it alters money or access logic (recommended while unsure). Consequence: the item stays in the proof lane, and every card needs an answer.
- B. No: it alters neither. Consequence: the item moves to the test lane, with the repository tests and no formal spec, and the other cards need no answer.

Answer:
Approved by:
"""
_CLEAN = object()  # a path git does not report as changed
_JUNCTION = 0xA0000003  # the reparse tag of a junction, a mount point
_UNLOGGED_ROUTE = ("{item} was routed before the factory log had a line for it, so no route line names its issue: "
                   "restart it from intake (--restart-from intake), which logs a route line before any lane label, "
                   "or run the work under a new item id")


class StageError(Exception):
    """A stage failed for a stated reason; the message becomes the stage evidence."""


class Paused(StageError):
    """STOP or the day cap refused an agent call: the stage waits, so a later run resumes it."""


@dataclass
class Proof:
    """What prove found for one spec: the receipt, and everything that sends verify to the fix prompt."""

    # per ensures clause and trusted entry: proved, checked, trusted, uncovered; "requirements": per requirement
    receipt: dict
    receipt_md: str
    refuted: list[str] = field(default_factory=list)  # clause with its counterexample
    uncovered: list[str] = field(default_factory=list)  # requirement ids with no evidence
    vacuous: list[str] = field(default_factory=list)  # ensures clauses that killed no mutant
    failed_tests: list[str] = field(default_factory=list)  # trusted-boundary tests not passing
    survivors: list[str] = field(default_factory=list)  # surviving mutants: shown to the fixer, not blocking
    mutation_score: float | None = None
    untested: list[str] = field(default_factory=list)  # clauses no behaviour-changing mutant could test
    spec_problems: list[str] = field(default_factory=list)  # spec files that do not read cleanly
    evidence: dict = field(default_factory=dict)  # receipt.json: clause and test results, with the spec hash

    def problems(self) -> list[str]:
        return ([f"refuted {x}" for x in self.refuted]
                + [f"uncovered requirement {x}" for x in self.uncovered]
                + [f"vacuous clause {x} (killed no mutant)" for x in self.vacuous]
                + [f"clause {x} untested (no mutant changed the target's behaviour)" for x in self.untested]
                + [f"failing test {x}" for x in self.failed_tests]
                + list(self.spec_problems))

    def fingerprint(self, spec: str) -> str:
        """proof, the id of the first problem in problems() order and the kind of that problem (failure_fingerprint).
        A trusted test keeps its test id. A clause or requirement id gets the spec folder in front, as in
        specs/LFS-1::C1, because each spec numbers its own, and a spec problem has the spec folder as its id. The ids
        come from the evidence and the id lists, never from the text of a problem."""
        evidence = self.evidence if isinstance(self.evidence, dict) else {}
        clauses, trusted = ([r for r in evidence.get(k) or () if isinstance(r, dict)] for k in ("clauses", "trusted"))
        kinds = (("refuted", self.refuted, [f"{spec}::{r.get('clause')}" for r in clauses
                                            if r.get("status") in ("refuted", "error")]),
                 ("uncovered", self.uncovered, [f"{spec}::{x}" for x in self.uncovered]),
                 ("vacuous", self.vacuous, [f"{spec}::{x}" for x in self.vacuous]),
                 ("untested", self.untested, [f"{spec}::{x}" for x in self.untested]),
                 ("failing-test", self.failed_tests, [str(r.get("test")) for r in trusted
                                                      if r.get("status") not in ("passed", "listed")]),
                 ("spec-problem", self.spec_problems, [spec]))
        return next((f"{PROOF_CHECK}|{next(iter(ids), '')}|{kind}" for kind, found, ids in kinds if found), PROOF_CHECK)


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


def load_authoring_config(repo, item_id):
    """Caller holds the checkout lease. Without config, only the named item's pending activation can be undone."""
    try:
        return load_config(repo)
    except (ValueError, OSError) as error:
        from .bend_state import item_lease

        try:
            with item_lease(repo, item_id, existing_only=True) as lease:
                journal = lease.delivery_checkpoint() if lease else {}
                if (journal.get("context", {}).get("item") == item_id
                        and journal.get("activation") and not journal.get("smoked")):
                    from .bend_release import abort_pending
                    abort_pending(lease)
        except Exception as cleanup_error:
            raise error from cleanup_error
        raise


def _reconcile_routing_delivery(repo, pdd, item_id, lease, journal, get_runner):
    from ..pdd.bend_manifest import enrolled_items
    from .bend_release import EnrollmentMismatch, abort_pending, require_single_item, revoke_ticket

    activation = journal.get("activation")
    ticket = not (activation or journal.get("merged")) and (journal.get("revoking") or journal.get("attempt"))
    if not (activation or ticket):
        return None
    refusal = None
    try:
        require_single_item(enrolled_items(repo, pdd), item_id)
    except (ValueError, OSError) as exc:
        refusal = exc
        if activation:
            abort_pending(lease)
    # A recorded withdrawal survives restored enrollment. Unreadable inputs cannot select a new remote write.
    if ticket and (journal.get("revoking") or isinstance(refusal, EnrollmentMismatch)):
        runner = get_runner()
        runner._factory_commit()
        revoke_ticket(runner, runner._bound_release_policy(), lease, journal)
    return refusal


class Runner:
    def __init__(self, repo_path: str | Path, config: Config | None = None, engine=None, github=None,
                 router_fn=None, ontology_fn=None, prover=None, clock=None, *,
                 record_path: str | Path | None = None, prompts_dir: str | Path | None = None,
                 timeout_s: float = 3600.0, ci_timeout_s: float = 3600.0, ci_poll_s: float = 30.0,
                 spend_ceiling_usd: float = SPEND_CEILING_USD) -> None:
        self.commit = _default_commit()  # the ontofactory commit every line of this runner names
        self.repo = Path(repo_path).resolve()
        self.config = config or load_config(self.repo)
        self.engine = engine or _default_engine(self.config)
        self.github = github or _default_github(self.config)
        self.router_fn = router_fn  # None: replay.route_at, with the config at the route base
        self.ontology_fn = ontology_fn or _default_ontology(self.repo, self.config)
        self.prover = prover or PddProver(self.repo, notes=_sandbox_notes(self.config), timeout_s=timeout_s,
                                          card_approvers=self.config.approval.card_approvers,
                                          trusted_command=command_argv(self.config.tests.trusted_command) or None,
                                          cell=self.config.engine.cell, pass_env=self.config.tests.pass_env,
                                          heldout_paths=self.config.tests.heldout_paths)
        self.clock = clock or SystemClock()
        self.record_path = Path(record_path) if record_path else self.repo / RECORD_FILE
        self.log_path = self.record_path.parent / LOG_FILE
        self.prompts_dir = Path(prompts_dir) if prompts_dir else PROMPTS_DIR
        self._words = adapter_words(self.config)
        self.timeout_s, self.ci_timeout_s, self.ci_poll_s = timeout_s, ci_timeout_s, ci_poll_s
        self.spend_ceiling_usd = spend_ceiling_usd
        self._issues: dict[str, WorkItem] = {}
        self._views: dict[str, tuple] = {}
        self._gh_logged = len(getattr(self.github, "calls", None) or [])  # earlier calls are not this run's
        self._stage: str | None = None  # the stage running, named on its agent lines
        self._human: dict | None = None  # approver_kind and active_minutes of the card answers this run accepts
        self._tail: str | None = None  # sha256 of the last line this runner wrote
        self._published: set[str] = set()  # commits GitHub has
        self._stop: tuple[object, str] | None = None  # (result, why) of the call that stops this run (_call)
        self._stopped: str | None = None  # the stage evidence for it, naming its line once that is written
        self._asked: dict[tuple[str, str], str | None] = {}  # (item, role) -> the model its last call asked for
        self._git_common: Path | None = None  # git's common folder, which _git_state asks git for once per run
        self._git_seen: dict | None = None  # the git files _git_state reads, as run() found them (_call, _run_stage)
        self._gitea_known: set[str] = set()  # each digest of a Gitea role token that this runner read (_gitea_now)
        self._day: tuple[str, float, float] = ("", 0.0, 0.0)  # (UTC day, its day_spent(), item spend) at run()
        self._paused = False  # a refused call (Paused) left a stage waiting: the run ends stopped
        self._bend_lease = None  # set only while a trusted host holds this enrolled item's lock
        self._bend_transport_policy = None

    # ------------------------------------------------------------ public
    @staticmethod
    def _run_requires_bend(repo, config, item_id, get_runner):
        """Route under the checkout lease. Losing enrollment allows cleanup, never a delivery stage."""
        from ..pdd.bend_manifest import proof_inventory, requires_bend
        from .bend_state import item_lease

        live = load_authoring_config(repo, item_id).pdd
        refusal = None
        with item_lease(repo, item_id, existing_only=True) as lease:
            try:
                enrolled = requires_bend(repo, live, item_id)
            except (ValueError, OSError) as exc:
                enrolled = False
                refusal = exc
            journal = lease.delivery_checkpoint() if lease else {}
            unfinished = journal and (journal.get("revoking") or not journal.get("smoked"))
            # The ledger key folds case. A newly enrolled spelling does not inherit the original journal.
            if unfinished and journal.get("context", {}).get("item") != item_id:
                raise refusal or ValueError(f"{item_id}: mismatched enrollment for unfinished protected delivery")
            if unfinished:
                delivery_error = _reconcile_routing_delivery(repo, live, item_id, lease, journal, get_runner)
                if not enrolled and refusal is None:
                    refusal = ValueError(f"{item_id}: Bend verification is required; unfinished protected delivery")
                refusal = refusal or delivery_error
        if refusal is not None:
            raise refusal
        # Cached declarations may block authoring, but never grant delivery or trigger withdrawal.
        stale = live.specs_dir != config.pdd.specs_dir or set(live.bend_items) != set(config.pdd.bend_items)
        if enrolled and stale:
            raise ValueError(f"{item_id}: Bend enrollment configuration changed; reload before running this item")
        # The legacy suite executes the whole checkout, not just this item's files.
        if not enrolled and (proof_inventory(repo, live)[1] or (stale and proof_inventory(repo, config.pdd)[1])):
            raise ValueError("no isolated legacy runner for a Bend checkout")
        return enrolled

    def _bound_release_policy(self):
        from ..config import bend_release_policy
        from ..engine.github import GitHub

        if isinstance(self.github, GitHub):
            self.github.bind_checkout(self.repo)
        return bend_release_policy(self.repo)

    def run(self, item_id: str, issue: int | str | None = None, restart_from: str | None = None,
            stop_after: str | None = None, *, approver_kind: str | None = None,
            active_minutes: float = 0.0) -> Item:
        """Start or resume an item. A new item needs its GitHub issue (number or URL).
        restart_from drops that stage and every later record so they run again (for example
        "plan" after a decision card changed the contract). stop_after runs no stage past it
        (ontofactory plan stops after "plan"). approver_kind (person, simulated or agent) and
        active_minutes describe who acted in this run and for how long: who answered the decision
        cards it accepts, or who sent a human-lane item on by restarting it from intake or route;
        the runner does not time people, so a driver that does passes them (default: _person)."""
        from .bend_state import item_lease
        from .checkout_lease import checkout_lease

        args = (item_id, issue, restart_from, stop_after, approver_kind, active_minutes)
        with checkout_lease(self.repo):
            if not self._run_requires_bend(self.repo, self.config, item_id, lambda: self):
                return self._run_item(*args)
            if not self.config.engine.cell or getattr(self.engine, "cell", False) is not True:
                raise ValueError("Bend verification is required; native authoring needs the isolated agent cell")
            with item_lease(self.repo, item_id) as lease:
                from .bend_release import abort_pending, require_binding
                try:
                    policy = self._bound_release_policy()
                    if policy:
                        require_binding(self, policy)
                    saved = lease.delivery_checkpoint()
                    if (saved.get("activation") and not saved.get("smoked") and
                            (not policy or saved["context"]["policy"] != policy.sha256)):
                        raise ValueError("operator release authorization changed during provisional activation")
                except Exception:
                    abort_pending(lease)
                    raise
                self._bend_transport_policy = policy
                self._bend_lease = lease
                try:
                    return self._run_item(*args)
                except (Exception, KeyboardInterrupt):
                    abort_pending(lease)
                    raise
                finally:
                    self._bend_lease = None
                    self._bend_transport_policy = None

    def _gitea_ready(self) -> None:
        """Refuse while [crew] repository is set and the digest file gives no digest, since the scan of an agent call
        for a Gitea role token would have none from the file. A run asks this before its first stage. An incident and
        a lane assignment ask it too, before the issue, the comment and the label that a refused run would leave on
        GitHub. end() makes no agent call and does not ask."""
        if self.config.crew.repository and not self._gitea_now():
            raise ValueError(f"refused: [crew] repository is set and {gitea_digests().name} in the operator's "
                             ".ontofactory/gitea folder is missing or gives no digest, so no agent call can be scanned "
                             "for a Gitea role token with its digests: run tools/gitea_setup.py")

    def _gitea_now(self) -> set[str]:
        """The digests of the Gitea role tokens that the digest file gives now (gitea_digest_set). The runner keeps
        each digest that it read (_gitea_known), and _call scans with all of them: a file that is changed or removed
        after a read then hides no token whose digest that read gave."""
        now = gitea_digest_set()
        self._gitea_known |= now
        return now

    def _run_item(self, item_id, issue, restart_from, stop_after, approver_kind, active_minutes):
        self._ready(item_id)
        self._gitea_ready()
        self._stop = self._stopped = None  # a rerun after a systemic stop is the protocol's to decide
        self._paused = False
        self._git_common = None  # asked again for this run
        try:
            self._git_seen = self._git_state()
        except StageError as exc:  # before any stage: a refusal like the others here, which cli.main reports
            raise ValueError(str(exc)) from exc
        person = self._person(approver_kind, active_minutes)
        if restart_from is not None and restart_from not in STAGES:  # observe is recorded once, and always kept
            raise ValueError(f"unknown stage {restart_from!r}; expected one of {', '.join(STAGES)}")
        item = load(self.record_path).item(item_id)
        if item is None:
            if issue is None:
                raise ValueError(f"{item_id} is not in {self.record_path}: give its GitHub issue number or URL")
            item = Item(id=item_id, issue_url=self._issue_url(issue))
        self._unlogged_pushes(item)
        routes = self._route_lines(item.id)
        rerouting = restart_from in ("intake", "route")
        if item.done("route") and not routes and not rerouting:
            raise ValueError(_UNLOGGED_ROUTE.format(item=item.id))
        if rerouting and routes and routes[-1]["verdict"] == "human":
            # a person sends a human-lane item on by having it routed again: check 8 wants their line before a plan
            self._log(item, "human", action="override", **person, restart_from=restart_from)
        if restart_from:
            self._restart(item, restart_from)
        if self._bend_lease is not None:
            from .bend_release import audit_progress
            audit_progress(self, item)
        self._human = person
        day = self.clock.now().date().isoformat()
        self._day = (day, self.day_spent(day), item.metrics.get("agent_cost_usd", 0.0))
        last = _order(item).index(stop_after) if stop_after else None
        ran, stopped = None, False
        while todo := self.pending(item):
            if last is not None and _order(item).index(todo[0]) > last:
                break
            if stopped := STOP_FILE.exists():  # the kill switch: no stage starts
                if self._bend_lease is not None:
                    from .bend_release import abort_pending
                    abort_pending(self._bend_lease)
                break
            ran = todo[0]
            if not self._run_stage(item, todo[0]):
                break
        self._save(item)
        if ran is not None and (stopped or self._paused or not self.pending(item)
                                or item.stage(ran).status == "failed"):
            # delivered once merged, even when a later stage (deploy, smoke) failed
            self._record(item, "end", "end", outcome="delivered" if item.done("merge") else "stopped")
        return item

    def day_spent(self, day: str | None = None) -> float:
        """What the agent calls of day (UTC, YYYY-MM-DD; default today) cost, every item's: the factory log's agent
        lines by Claude Code's estimates, or in cell mode the model gateway's meter when that is more."""
        day = day or self.clock.now().date().isoformat()
        estimated = sum(rec.get("cost_usd") or 0.0 for rec, _ in attempts.read(self.log_path)
                        if rec["kind"] == "agent" and str(rec["ts"]).startswith(day))
        return max(estimated, self._metered(day))

    def _metered(self, day: str) -> float:
        """What the model gateway metered on day (UTC): every model call in the agent cell, Claude Code's or a script's.
        0 outside cell mode, where no gateway runs."""
        if not self.config.engine.cell:
            return 0.0
        from ontofactory.engine import claude
        from ontofactory.engine.cell.gateway import spent

        return spent(claude.GATEWAY_LOG, day)

    def pending(self, item: Item) -> list[str]:
        """Stages still to run, in order; none once a human-lane item has been routed."""
        if item.done("route") and (item.route or {}).get("lane") == "human":
            return []
        return [name for name in _order(item) if not item.done(name)]

    def dirty_branch(self) -> str | None:
        """The branch checked out in the repository when it has uncommitted changes to tracked files, else None.
        A person answers decision cards there, and decide commits the answers."""
        if not self._git("status", "--porcelain", "--untracked-files=no"):
            return None
        return self._git("branch", "--show-current") or "a detached HEAD"

    def observe_incident(self, title: str, body: str, suspects_pr_url: str | None = None) -> Item:
        """Open an issue labeled incident and record an incident item with a passed observe stage.
        run(item.id) then takes it through intake, route and the rest."""
        from .checkout_lease import checkout_lease

        with checkout_lease(self.repo):
            return self._observe_incident(title, body, suspects_pr_url)

    def _observe_incident(self, title, body, suspects_pr_url):
        self._ready()
        self._gitea_ready()
        started = self._now()
        text = body + (f"\n\nSuspected change: {suspects_pr_url}" if suspects_pr_url else "")
        url = self.github.issue_create(title, text, ["incident"])
        item = Item(id=f"INC-{url.rstrip('/').rsplit('/', 1)[-1]}", type="incident", title=title, issue_url=url,
                    suspects=[suspects_pr_url] if suspects_pr_url else [])
        evidence = f"opened incident issue {url}" + (f"; suspects {suspects_pr_url}" if suspects_pr_url else "")
        item.stages.append(Stage(OBSERVE, "passed", started, self._now(), evidence))
        self._record(item, OBSERVE, "stage", stage=OBSERVE, status="passed")
        return item

    def assign_lane(self, item_id: str, lane: str, by: str, *, approver_kind: str | None = None,
                    active_minutes: float = 0.0) -> Item:
        """A person sends an item the router handed to the human lane on to the proof or test lane.
        The route record keeps the router's answer and its abstention and names who decided; the
        router is not asked again. run(item_id) then goes on from plan. approver_kind and
        active_minutes go on the log's lane line, as for run()."""
        from .checkout_lease import checkout_lease
        from ..pdd.bend_manifest import refuse_python_fallback

        with checkout_lease(self.repo):
            if lane == "test":
                refuse_python_fallback(self.repo, self.config.pdd, [item_id])
            return self._assign_lane(item_id, lane, by, approver_kind, active_minutes)

    def _assign_lane(self, item_id, lane, by, approver_kind, active_minutes):
        if lane not in ("proof", "test"):
            raise ValueError(f"a person assigns the proof or test lane, not {lane!r}")
        item = load(self.record_path).item(item_id)
        if item is None or not item.done("route") or (item.route or {}).get("lane") != "human":
            raise ValueError(f"{item_id} is not an item the router sent to the human lane")
        self._ready()
        self._gitea_ready()
        person = self._person(approver_kind, active_minutes)
        if not self._route_lines(item.id):  # its lane label would name an issue no route line names
            raise ValueError(_UNLOGGED_ROUTE.format(item=item.id))
        item.route.update(lane=lane, routed_by=by, router_lane="human")
        stage = item.stage("route")
        stage.evidence = _clip(f"{stage.evidence}; {by} assigned the {lane} lane", 2000)
        self.github.issue_comment(item.issue_url, f"{by} assigned {item.id} to the {lane} lane after the "
                                                  "router handed it to a person.")
        self.github.issue_add_labels(item.issue_url, [f"lane:{lane}"])
        self._record(item, "route", "human", action="lane", **person, lane=lane, by=by)
        return item

    def end(self, item_id: str, outcome: str) -> Item:
        """End an item outside run(): outcome stopped when a cap or a stop rule ended it, infra when an
        infrastructure failure did, so the run does not count as finished (gates/MISSION.md, "Factory log"). The
        last end line counts, so a later run() that merges the item still ends it delivered. A merged item is
        delivered, and run() writes that end line, so it is refused here."""
        from .checkout_lease import checkout_lease

        with checkout_lease(self.repo):
            return self._end_item(item_id, outcome)

    def _end_item(self, item_id, outcome):
        if outcome not in ("stopped", "infra"):
            raise ValueError(f"an end line outside run() has outcome stopped or infra, not {outcome!r}")
        item = load(self.record_path).item(item_id)
        if item is None:
            raise ValueError(f"{item_id} is not in {self.record_path}")
        if item.done("merge"):
            raise ValueError(f"{item_id} is merged, so it is delivered: run() writes its end line")
        self._ready()
        self._record(item, "end", "end", outcome=outcome)
        return item

    # ------------------------------------------------------------ stage machine
    def _run_stage(self, item: Item, name: str) -> bool:
        stage = item.stage(name)
        if stage is None:
            stage = Stage(name, "running", self._now())
            item.stages.append(stage)
        else:  # a re-run keeps its first start, so time spent waiting counts toward the stage
            stage.status, stage.finished_at = "running", None
        self._save(item)
        self._stage = name
        try:
            if self._bend_lease is not None and name in ("pr", "ci", "approve", "merge", "deploy", "smoke"):
                from .bend_release import run_stage
                status, evidence = run_stage(self, item, name)
            else:
                status, evidence = getattr(self, f"_{name}")(item)
        except Paused as exc:  # STOP or the day cap refused an agent call: a later run resumes the stage
            status, evidence, self._paused = "waiting", str(exc), True
        except Exception as exc:  # the stage boundary: record any failure and stop
            status, evidence = "failed", str(exc) if isinstance(exc, StageError) else f"{type(exc).__name__}: {exc}"
        moved = _changed(self._git_seen, self._git_state()) if self._stop is None else []  # a stop names it already
        if moved:  # agent-written code ran in the stage outside any call: prove, the test runs, deploy or smoke
            status, evidence = "failed", (f"systemic: {_git_moved(moved, f'during {name}, outside any agent call')}; "
                                          f"{evidence}")
        stage.status, stage.evidence, stage.finished_at = status, _clip(evidence, 2000), self._now()
        self._record(item, name, "stage", stage=name, status=status)
        return status in DONE

    def _restart(self, item: Item, name: str) -> None:
        if self._bend_lease is not None and STAGES.index(name) < STAGES.index("merge"):
            from .bend_release import reconcile_before_rewind
            journal = self._bend_lease.delivery_checkpoint()
            if reset := reconcile_before_rewind(self.github, self._bend_transport_policy, journal):
                self._bend_lease.save_delivery(reset)
        keep = {OBSERVE, *STAGES[:STAGES.index(name)]}  # observe is recorded once, by observe_incident, and kept
        item.stages = [s for s in item.stages if s.name in keep]
        if self._bend_lease is not None and STAGES.index(name) <= STAGES.index("verify"):
            item.receipt = None
            for key in ("verified_sha", "bend_gate_sha256", "bend_receipt_commit", "bend_tested_commit",
                        "receipt_counts", "bend_receipt_counts", "bend_last_check_commit", "bend_last_check_gate_sha256",
                        "bend_delivery"):
                item.metrics.pop(key, None)

    # ------------------------------------------------------------ stages
    def _intake(self, item: Item) -> tuple[str, str]:
        # [intake] allow: only an issue an allowed login opened and labeled factory:go. An incident comes from
        # observe_incident, which only the operator's CLI calls, so it has no author to check.
        if self.config.intake.allow and not item.stage(OBSERVE):
            if why := intake.check(self.github, item.issue_url, self.config.intake.allow):
                raise StageError(f"not admitted: {why}")
        wi = self._work_item(item, refresh=True)
        item.title, item.issue_url = wi.title, wi.issue_url
        item.metrics["issue_sha"] = _issue_sha(wi)
        labels = ", ".join(wi.labels) or "none"
        return "passed", f"read {wi.issue_url}: {wi.title!r}, {len(wi.body)} chars, labels: {labels}"

    def _route(self, item: Item) -> tuple[str, str]:
        """Route the issue as replay recomputes the line: at the base the line names, over the text it records. A
        router lane below the keyword rule's gets a router-downgrade line of its own, which acts on nothing."""
        from ..router.policy import lane_source, router_downgrade

        wi = self._work_item(item)
        text = f"{wi.title}\n\n{wi.body}".replace("\r\n", "\n")  # as the router reads it, factory labels left out
        base, upstream = self._base(item), self._pinned_upstream()
        if self.router_fn is None:
            with tempfile.TemporaryDirectory(prefix="ontofactory-route-", ignore_cleanup_errors=True) as tmp:
                decision, _ = route_at(Inputs(self.repo, tmp), base, item.id, text, wi.labels)
        else:
            decision = self.router_fn(wi, None)
        if decision.lane == "human" and self._planned(item.id):
            raise StageError(f"the router now sends {item.id} to the human lane, but it already reached plan, and the "
                             "factory log can never show a person's lane before that plan: run the work under a new "
                             "item id")
        item.route = route_record(decision)
        if item.type != "incident":
            item.type = decision.work_type
        # before the lane label, which must come after its line
        self._route_line(item, wi, decision, text, base, upstream_sha256=upstream)
        downgrade, prov = router_downgrade(decision), getattr(decision, "provenance", None) or {}
        mode = (prov.get("modes") or {}).get(DOWNGRADE) or self.config.mode(DOWNGRADE)
        if downgrade and mode != "off":
            self._log(item, "decision", rule=DOWNGRADE, verdict=downgrade, acted=mode == "block", base=base,
                      lane=decision.lane, rule_version=prov.get("rule_version"))
        self.github.issue_comment(item.issue_url, _route_comment(item, getattr(decision, "reasons", [])))
        self.github.issue_add_labels(item.issue_url, [f"lane:{item.route['lane']}", f"type:{item.type}"])
        r = item.route
        stop = "; human lane, the factory stops here" if r["lane"] == "human" else ""
        shadow = (f"; router downgrade to {downgrade} " + ("acted" if mode == "block" else "logged in shadow")
                  if downgrade and mode != "off" else "")
        return "passed", (f"lane {r['lane']} (set by {lane_source(decision)}), work type {r['work_type']}, "
                          f"abstained {r['abstained']}, backend {r['backend']}; comment and labels posted{shadow}{stop}")

    def _plan(self, item: Item) -> tuple[str, str]:
        """The planning agents of the item's lane. A plan_test agent that answers NEEDS_PROOF moves the item to the
        proof lane (an acted agent-escalation line) and the proof-lane agents plan it. An item in the proof lane only
        because the router abstained (_abstained) gets card D0, which asks a person whether it changes money or access
        logic."""
        from ..pdd.intent import parse_cards

        branch = self._checkout(item)
        if self._bend_lease is not None:
            from . import bend_agents
            from .bend_state import review_pins

            self._bend_lease.invalidate_review()
            authored = bend_agents.plan(self, item)
            if authored.blocked:
                raise StageError(f"Bend plan needs a person: {authored.blocked}")
            sha = self._commit(f"{item.id}: draft Bend laws and independent boundary checks")
            self._bend_lease.record_review(*review_pins(self.repo, item.id, specs_dir=self.config.pdd.specs_dir))
            return "passed", f"{branch} at {sha or self._git('rev-parse', 'HEAD')}: Bend laws drafted, not approved"
        wi = self._work_item(item)
        if item.metrics.get("issue_sha") not in (None, _issue_sha(wi)):
            raise StageError(f"{item.issue_url} changed since intake read it: rerun with --restart-from intake "
                             "to plan from the new text")
        lane, note = self._lane(item), ""
        values = {**self._values(item), **_issue_values(wi)}
        prompts = PLAN_PROMPTS if lane == "proof" else ("plan_test",)
        results, cleared = self._planning(item, prompts, values)
        if lane == "test" and _result_line(results[0].text) == NEEDS_PROOF:
            self._escalate(item, "plan_test", role="plan_test", result=NEEDS_PROOF)
            lane, prompts, note = "proof", PLAN_PROMPTS, "; the plan_test agent asked for the proof lane and got it"
            results, cleared = self._planning(item, prompts, values)
        required = SPEC_FILES if lane == "proof" else TEST_LANE_FILES
        missing = [name for name in required if not (self._spec_dir(item) / name).is_file()]
        if missing:
            raise StageError(f"plan did not write {', '.join(missing)} in {self._spec_rel(item)}")
        cards_file = self._spec_dir(item) / CARDS_FILE
        if lane == "proof" and self._abstained(item) and not any(
                c.number == 0 for c in parse_cards(cards_file.read_text(encoding="utf-8"))):
            text = cards_file.read_text(encoding="utf-8").rstrip("\n")
            cards_file.write_text(f"{text}\n\n{D0_CARD}", encoding="utf-8", newline="\n")
            note += "; added card D0, since the router abstained to the proof lane"
        if lane == "proof" and (checks := self._write_checks(item, values)):
            note += f"; the checks agent wrote {len(checks)} frozen check(s)"
        sha = self._commit(f"{item.id}: plan, intent and decision cards" if lane == "proof"
                           else f"{item.id}: plan (test lane)")
        self._refresh_view(item)  # implement and fix get a brief that knows this item's spec
        said = "; ".join(f"{name}: {_last_line(r.text)}" for name, r in zip(prompts, results))
        if cleared:
            note += f"; emptied the answers and approvers agents wrote on {_cards(cleared)}"
        return "passed", f"{branch} commit {sha}; {lane} lane; brief {item.metrics['brief_tokens']} tokens; {said}{note}"

    def _write_checks(self, item: Item, values: dict) -> list[str]:
        """The trusted-boundary tests and smoke scenarios the spec names (integrity.frozen_paths), written by an agent
        call of their own, which may change those files and nothing else, before the spec is approved. Their digests go
        to specs/<id>/checks.json, inside the spec hash decide freezes. A check on a path implement and fix may not
        change, or outside the repository, is refused before any agent writes it. Returns the checks."""
        from ..pdd.bend_manifest import frozen_bend_paths

        spec_dir = self._spec_dir(item)
        paths, manifest = frozen_bend_paths(self.repo, self.config.pdd, item.id), spec_dir / FROZEN_FILE
        if not paths:
            manifest.unlink(missing_ok=True)  # the runner alone writes it, and a replan may drop every check
            return []
        bad = [p for p in paths if p.startswith("/") or ":" in p or ".." in PurePosixPath(p).parts
               or _under(p, self._code_rules(item)["forbidden"])]
        if bad:
            raise StageError(f"the spec names frozen checks at protected paths or outside the repository: "
                             f"{', '.join(bad)}; a person moves them or changes [project] protected_paths or "
                             "[tests] heldout_paths")
        self._planning(item, ("plan_checks",), {**values, "checks": "\n".join(f"- `{p}`" for p in paths)},
                       allowed=paths, who="checks agent")
        missing = [p for p in paths if not (self.repo / p).is_file()]
        if missing:
            raise StageError(f"the checks agent did not write {', '.join(missing)}")
        digests = {p: check_digest((self.repo / p).read_bytes()) for p in paths}
        manifest.write_text(json.dumps({"checks": digests}, indent=2) + "\n", encoding="utf-8", newline="\n")
        return paths

    def _planning(self, item: Item, prompts: Sequence[str], values: dict, allowed: Sequence[str] | None = None,
                  who: str = "planning agents") -> tuple[list, list[int]]:
        """Run planning agents in order (a failed call, or one that stops the run, ends the run, so the later agents do
        not run), then guard what they changed (allowed: the item's spec dir unless given) and log their calls. Returns
        their results and the cards whose agent answers were emptied."""
        cards = self._cards_bytes(item)
        before, upstream, calls = self._snapshot(), upstream_digest(self.repo), []
        try:
            for name in prompts:
                prompt, brief = self._render(name, values)
                calls.append((name, brief, self._call(item, prompt, PROMPT_TOOLS[name], name)))
                if not getattr(calls[-1][2], "ok", True) or self._stop:
                    break
        finally:  # a failed agent run is checked too: what it left behind must not reach the next run
            _, cleared = self._settle(item, who, before, upstream, cards, calls,
                                      allowed=[f"{self._spec_rel(item)}/"] if allowed is None else allowed)
        return [_require_ok(result) for _, _, result in calls], cleared

    def _escalate(self, item: Item, who: str, rule: str = ESCALATION, **fields) -> None:
        """The item moves from the test lane to the proof lane, because a test-lane agent judged that the work
        changes money, approval or access logic (rule ESCALATION, the agent's role and reply in fields), or because
        R-MONEY or R-ACCESS acted on it (CHECK_ESCALATION, the rules and the change they read in fields). The decision
        line comes before the lane:proof label, as check 4 reads labels."""
        version = CHECK_ESCALATION_VERSION if rule == CHECK_ESCALATION else ESCALATION_VERSION
        self._log(item, "decision", rule=rule, verdict="proof", acted=True, rule_version=version, from_lane="test",
                  **fields)
        item.route.update(lane="proof", router_lane=item.route.get("router_lane") or "test", escalated_by=who)
        why = (f"ontofactory check {who} acted on {item.id}, which only the proof lane can clear"
               if rule == CHECK_ESCALATION else
               f"The {who} agent judged that {item.id} changes money, approval or access logic")
        self.github.issue_comment(item.issue_url, f"{why}, so the factory moved it from the test lane to the proof "
                                                  "lane.")
        self.github.issue_add_labels(item.issue_url, ["lane:proof"])

    def _abstained(self, item: Item) -> bool:
        """The item is in the proof lane only because the router abstained there: its last lane line is a route line
        with verdict proof and lane_source abstention (an escalation since then is a lane of its own)."""
        lines = [r for r in self._lines(item.id)
                 if r["kind"] == "decision" and r["rule"] in ("route", ESCALATION, CHECK_ESCALATION)]
        return (self._lane(item) == "proof" and bool(lines) and lines[-1]["rule"] == "route"
                and (lines[-1]["verdict"], lines[-1]["lane_source"]) == ("proof", "abstention"))

    def _decide(self, item: Item) -> tuple[str, str]:
        from ..pdd.intent import parse_cards

        self._checkout(item)
        lane = self._lane(item)
        native = self._bend_lease is not None
        if not native and lane != "proof":
            return "skipped", f"{lane} lane: no formal spec and no decision cards; a person reviews the pull request"
        spec_dir = self._spec_dir(item)
        if not native and self._abstained(item):
            d0 = self._card_d0(item, spec_dir)
            if d0 is not None:
                return d0
        problems = self.prover.validate_cards(spec_dir)
        if problems:
            return "waiting", f"{len(problems)} decision card(s) need an answer and an approver: " + "; ".join(problems)
        if native:
            from .bend_workflow import assert_current_issue, current_approval

            assert_current_issue(self, item)
            approval = current_approval(self, item, self._bend_lease)
            if approval is None:
                return "waiting", f"review both law pins with `ontofactory bend-approval {item.id}`"
            item.metrics["bend_epoch"] = approval.epoch
            # The protected operator action, not the identity of this resume caller, is what decide records.
            self._human = {"approver_kind": "person", "active_minutes": 0.0}
        cards = parse_cards((spec_dir / CARDS_FILE).read_text(encoding="utf-8"))
        approvals = {str(c.number): _card_sig(c) for c in cards}
        contract = spec_hash(spec_dir, skip=(CARDS_FILE,))
        approved_contract, approved = item.metrics.get("contract_hash"), item.metrics.get("approvals") or {}
        if approved_contract and contract != approved_contract and all(
                approved.get(n) == sig for n, sig in approvals.items()):
            return "waiting", (f"{self._spec_rel(item)} changed since it was approved (contract "
                               f"{approved_contract[:12]}, now {contract[:12]}) and no decision card was added or "
                               "re-approved: a person approves the change on a card, or restores the spec")
        frozen = spec_hash(spec_dir)
        (spec_dir / APPROVED_FILE).write_text(frozen + "\n", encoding="utf-8", newline="\n")
        sha = self._commit(f"{item.id}: decision cards answered")
        answered = sorted(c.number for c in cards if approved.get(str(c.number)) != approvals[str(c.number)])
        item.metrics.update(spec_hash=frozen, contract_hash=contract, approvals=approvals)
        names = "; ".join(sorted({" ".join(c.approved_by.split()) for c in cards}))
        if answered:  # the answers a person gave since decide last passed
            self._log(item, "human", action="card", **(self._human or self._person(None, 0.0)), cards=answered,
                      by=names)
        simulated = (f"; Bend laws approved by local operator {approval.by}" if native else
                     "; approvals in this sandbox are simulated" if self.config.approval.approver else "")
        return "passed", (f"every decision card answered; approved by {names}{simulated}; spec frozen at "
                          f"{frozen[:12]}" + (f"; commit {sha}" if sha else ""))

    def _card_d0(self, item: Item, spec_dir: Path) -> tuple[str, str] | None:
        """Card D0 of an item the router abstained to proof on. Answered no by an approver, it moves the item to the
        test lane (a person's lane line, then the lane:test label) and decide passes without the other cards; an
        answer other than yes or no waits. None: yes, or not answered yet, so every card goes to validate_cards."""
        from ..pdd.intent import parse_cards

        path = spec_dir / CARDS_FILE
        d0 = next((c for c in parse_cards(path.read_text(encoding="utf-8") if path.is_file() else "")
                   if c.number == 0), None)
        approvers = self.config.approval.card_approvers
        if d0 is None or not (d0.answered and d0.approved) or (approvers and not _approver_ok(d0.approved_by,
                                                                                              approvers)):
            return None
        word = (re.findall(r"[a-z]+", d0.answer.lower()) or [""])[0]
        if word in ("yes", "a"):
            return None
        if word not in ("no", "b"):
            return "waiting", f"card D0 needs the answer yes (A) or no (B), not {_clip(d0.answer.strip(), 80)!r}"
        by = " ".join(d0.approved_by.split())
        item.route.update(lane="test", router_lane=item.route.get("router_lane") or "proof", routed_by=by)
        # a test-lane item has no formal spec; `prove --ci` would otherwise fail its CI on the cards left open. Decide
        # froze nothing, so the checks the plan wrote stay as ordinary tests and their manifest goes too.
        (spec_dir / "contracts.py").unlink(missing_ok=True)
        (spec_dir / FROZEN_FILE).unlink(missing_ok=True)
        sha = self._commit(f"{item.id}: decision card D0 answered no, test lane")
        self._log(item, "human", action="lane", **(self._human or self._person(None, 0.0)), lane="test", cards=[0],
                  by=by)
        self.github.issue_comment(item.issue_url, f"{by} answered decision card D0: {item.id} alters no money or "
                                                  "access logic, so it moves to the test lane.")
        self.github.issue_add_labels(item.issue_url, ["lane:test"])
        return "passed", (f"card D0 answered no by {by}: the item moved to the test lane, so no other card needs an "
                          "answer" + (f"; commit {sha}" if sha else ""))

    def _implement(self, item: Item) -> tuple[str, str]:
        """The implement agent of the item's lane. An implement_test agent that answers NEEDS_PROOF moves the item to
        the proof lane, as a plan_test agent does: what it changed is undone, an acted agent-escalation line comes
        before the lane:proof label, and plan starts again in the proof lane (this stage is skipped)."""
        branch = self._checkout(item)
        if self._bend_lease is not None:
            from . import bend_agents
            from .bend_workflow import assert_current_issue, current_approval

            assert_current_issue(self, item)
            approval = current_approval(self, item, self._bend_lease)
            if approval is None or approval.epoch != item.metrics.get("bend_epoch"):
                return "waiting", "Bend approval changed; restart from decide"
            self._bend_lease.reserve_implementation(approval)
            authored = bend_agents.implement(self, item)
            sha = self._commit(f"{item.id}: author approved Bend component and proof")
            if authored.blocked:
                self._block(item, "Bend implementation", authored.blocked, list(authored.new_cards), [])
            return "passed", f"{branch} at {sha or self._git('rev-parse', 'HEAD')}: proof authored, not verified"
        name = "implement" if self._lane(item) == "proof" else "implement_test"
        # before the snapshot: a rebuilt ontology writes its cache
        prompt, brief = self._render(name, self._values(item))
        cards = self._cards_bytes(item)
        before, upstream, calls = self._snapshot(), upstream_digest(self.repo), []
        try:
            calls.append((name, brief, self._call(item, prompt, CODE_TOOLS, name)))
        finally:
            new, _ = self._settle(item, "implement agent", before, upstream, cards, calls, **self._code_rules(item))
        result = _require_ok(calls[0][2])
        if name == "implement_test" and _result_line(result.text) == NEEDS_PROOF:
            self._undo(before)
            self._escalate(item, name, role=name, result=NEEDS_PROOF)
            self._restart(item, "plan")
            return "skipped", f"the {name} agent asked for the proof lane and got it: the item plans again there"
        if blocked := _blocked(result.text):
            self._commit(f"{item.id}: implement blocked")
            self._block(item, "implement agent", blocked, new, [])
        sha = self._commit(f"{item.id}: implement {item.title}")
        if sha is None:
            raise StageError("the implement agent changed no files")
        return "passed", f"{branch} commit {sha}; {_last_line(result.text)}"

    def _verify(self, item: Item) -> tuple[str, str]:
        self._checkout(item)
        if self._bend_lease is not None:
            from ..pdd.bend_report import profiled_witness
            from .attempts import native_decision
            from .bend_gate import runner_gate
            from .bend_receipt import publish, record_publication

            gate = runner_gate(self, item)
            receipt = publish(self.repo, self.config, item.id, self._bend_lease)
            outputs = [f"{self._spec_rel(item)}/{f}" for f in (RECEIPT_FILE, RECEIPT_JSON)]
            commit = self._git("rev-parse", "HEAD")
            if not self._bend_lease.has_publication(receipt["gate_sha256"], commit):
                self._git("add", "--", *outputs)
                self._git("commit", "--no-verify", "--only", "-m", f"{item.id}: verified Bend receipt", "--", *outputs)
                commit = self._git("rev-parse", "HEAD")
                record_publication(self.repo, self.config, item.id, self._bend_lease, receipt, commit)
            counts = {s: sum(r["status"] == s for r in receipt["requirements"].values())
                      for s in ("bend-proved", "runtime-tested")}
            item.receipt = {"schema": receipt["schema"], "gate_sha256": receipt["gate_sha256"], "requirements": counts}
            approval = self._bend_lease.approval(gate["approval_sha256"], gate["spec_sha256"])
            item.metrics.update(bend_gate_sha256=receipt["gate_sha256"], bend_tested_commit=receipt["gate"]["revision"],
                                bend_receipt_commit=commit, verified_sha=commit, bend_last_check_commit=gate["revision"],
                                bend_last_check_gate_sha256=self._bend_lease.checkpoint(approval).application_sha256)
            self._log(item, "decision", **native_decision(receipt, commit))
            witness = profiled_witness(gate) or f"fails before this change: {gate['fail_to_pass']}"
            return "passed", f"Bend kernel and application gates passed; {gate['suite']}; {witness}"
        held = self._held_out_files()  # before verify runs code that agents wrote on the host
        try:
            result = (self._verify_tests if self._lane(item) != "proof" else self._verify_proof)(item, held)
        except Exception as exc:  # failed, paused or broke first: a retry must not start from changed files
            if note := self._put_back_held_out(held):
                said = exc if isinstance(exc, StageError) else f"{type(exc).__name__}: {exc}"
                raise StageError(f"{note}. Verify had already failed: {said}") from exc
            raise
        except BaseException as exc:  # Ctrl-C: put back all the same, and the interrupt goes on up as it came
            try:
                if note := self._put_back_held_out(held):
                    exc.add_note(note)
            except Exception as failed:
                exc.add_note(f"verify could not check the files under [tests] heldout_paths: {failed}")
            raise
        sha = item.metrics.pop("verified_sha", None)  # a merge trusts it, so it is set again after the last check
        if note := self._put_back_held_out(held):  # a last check, after _held_out's own clean-up
            raise StageError(note)
        if sha is not None:
            item.metrics["verified_sha"] = sha
        return result

    def _verify_proof(self, item: Item, held: Mapping[str, bytes | _Link | None]) -> tuple[str, str]:
        """Proof lane: the proof and the repository tests, with the fix loop, then the held-out tests. held:
        _held_out_files() when verify started."""
        spec_dir = self._spec_dir(item)
        frozen = item.metrics.get("spec_hash")
        if not frozen:
            raise StageError("no frozen spec hash: decide has not passed")
        attempts, fixed, seen = 0, False, []  # seen: the fingerprint of each failed attempt
        while True:
            self._check_frozen(item, frozen)
            self._check_test_integrity(item)
            self._check_frozen_checks(item)
            proof = self.prover.prove(spec_dir)
            item.receipt, item.metrics["mutation_score"] = dict(proof.receipt), proof.mutation_score
            item.metrics["fix_attempts"] = attempts
            if not attempts:  # reset with fix_attempts, so both counts describe this verify loop
                item.metrics["fixed_then_failed"] = 0  # fix attempts that said FIXED and whose next verify run failed
            # The proof covers the target and the trusted tests; the rest of the repository's tests
            # run here too, so a regression outside them reaches the fix agent and not only CI.
            suite_ok, summary, shown, detail, fingerprint = self._repo_tests()
            problems, findings = proof.problems() + ([] if suite_ok else [f"`{shown}` failed: {summary}"]), ""
            if suite_ok and proof.problems():  # a failed suite keeps its fingerprint, with its test and exception type
                fingerprint = proof.fingerprint(self._spec_rel(item))
            named, f2p = self._fail_to_pass(item, held) if not problems else (None, "")
            if not problems and not named:
                problems, fingerprint = [NO_FAIL_TO_PASS], FAIL_TO_PASS
            if not problems:
                (spec_dir / RECEIPT_FILE).write_text(f"{proof.receipt_md.rstrip()}\n\n{f2p}\n", encoding="utf-8",
                                                     newline="\n")
                (spec_dir / RECEIPT_JSON).write_text(json.dumps(proof.evidence, indent=2) + "\n", encoding="utf-8",
                                                     newline="\n")
                sha = self._commit(f"{item.id}: receipt")
                checked = self._git("rev-parse", "HEAD")  # the head _check and the diff reviewer read
                acted, said = self._check(item)
                if not acted:  # the diff reviewer reads the head the checks passed; in block mode its findings act
                    acted, note = self._review_diff(item)
                    said += note
                if not acted:
                    break
                problems, fingerprint = _flagged(acted), next(iter(acted))  # a block rule fails verify while it fires
                findings = "\n".join(problems)
            item.metrics["fixed_then_failed"] += int(fixed)
            seen.append(fingerprint)
            if attempts >= self.config.pdd.max_fix_attempts:
                raise StageError(_repeats(f"still failing after {attempts} fix attempt(s): " + "; ".join(problems),
                                          seen))
            attempts += 1
            values = {**self._fix_values(item, proof), "check_findings": findings,
                      "fail_to_pass": "" if named else f2p}
            if not suite_ok:
                suite = f"`{shown}`:" + chr(10) + (detail or summary)
                values["failing_tests"] = chr(10).join(filter(None, [values["failing_tests"], suite]))
            fixed = self._fix(item, values, problems, attempts, fingerprint)
        held_out = self._held_out(item, held)
        item.metrics["verified_sha"] = self._verified_head(checked)
        counts = ", ".join(f"{v} {k}" for k, v in proof.receipt.items() if k != "requirements")
        return "passed", (f"{counts}; mutation score {proof.mutation_score}; `{shown}` passed ({summary}); "
                          f"{attempts} fix attempt(s); fails on the base and passes here: {named}; receipt commit "
                          f"{sha}; {said}{held_out}")

    def _check_test_integrity(self, item: Item) -> None:
        """Refuse a branch that deleted tests, removed test functions or assertions, added skip markers, or changed a
        conftest.py or a pytest setting (integrity_problems). A person decides. Under [tests] heldout_paths only commits
        count, since _put_back_held_out finds what code that verify runs changes there."""
        try:
            problems = integrity_problems(self.repo, self.config.project.default_branch,
                                          lambda path: _under(path, self.config.tests.heldout_paths))
        except RuntimeError as exc:
            raise StageError(f"test-integrity check could not run: {exc}") from exc
        item.metrics["test_integrity"] = "clean" if not problems else problems
        if problems:
            raise StageError("test integrity: the branch weakened the test suite, a person must decide: "
                             + "; ".join(problems))

    def _check_frozen_checks(self, item: Item) -> None:
        """integrity.frozen_check_edits at HEAD: each check the spec froze that changed since. One that is weaker on its
        face is refused; any other goes to a separate reviewer agent, and a frozen-check decision line accepts it only
        when the reviewer answers SAME_STRENGTH. A version accepted once is not reviewed again. A frozen check with
        uncommitted changes is refused first, so the reviewer, the log and replay all read the same commit. Every
        refusal raises StageError: a person decides."""
        spec_rel, head = self._spec_rel(item), self._git("rev-parse", "HEAD")
        manifest = frozen_manifest(self.repo, head, spec_rel)
        if not manifest:
            return
        if dirty := self._git("status", "--porcelain", "--", *manifest):
            raise StageError(f"frozen checks have uncommitted changes ({_clip(dirty, 300)}): a person restores them, "
                             "or commits them so the check reviewer compares them with the frozen version")
        accepted = {(r["path"], r["sha256"]) for r in self._lines(item.id)
                    if r["kind"] == "decision" and r.get("rule") == FROZEN_CHECK and r["verdict"] == "pass"}
        for edit in frozen_check_edits(self.repo, head, spec_rel):
            if (edit["path"], edit["sha256"]) in accepted:
                continue
            frozen, text = edit.pop("frozen"), edit.pop("text")
            result = None if edit["floor"] else self._review_check(item, edit["path"], frozen, text)
            self._log(item, "decision", rule=FROZEN_CHECK, verdict="pass" if result == SAME_STRENGTH else "fail",
                      acted=True, rule_version=FROZEN_CHECK_VERSION, commit=head, result=result, **edit)
            if result != SAME_STRENGTH:
                why = "; ".join(edit["floor"]) or f"the check reviewer answered {result!r}"
                raise StageError(f"frozen check {edit['path']} changed since plan froze it and is weaker ({why}): a "
                                 "person must decide")

    def _review_check(self, item: Item, path: str, frozen: str | None, text: str | None) -> str:
        """The separate reviewer of a change to a frozen check: an agent call that gets both versions as quoted data,
        reads, and may change nothing. Like every agent but the diff reviewer it gets the item's brief ([rules]
        brief-impact). Returns its RESULT line."""
        values = {**self._values(item), "path": path, "frozen": _fenced("FROZEN VERSION", frozen or ""),
                  "changed": _fenced("CHANGED VERSION", text or "")}
        prompt, brief = self._render("review_check", values)
        cards = self._cards_bytes(item)
        before, upstream, calls = self._snapshot(), upstream_digest(self.repo), []
        try:
            calls.append(("review_check", brief, self._call(item, prompt, CHECK_REVIEW_TOOLS, "review_check")))
        finally:
            self._settle(item, "check reviewer", before, upstream, cards, calls, allowed=[])
        return _result_line(_require_ok(calls[0][2]).text)

    def _review_diff(self, item: Item) -> tuple[dict[str, list[str]], str]:
        """The diff reviewer (#59), on the head `ontofactory check` just passed: a separate agent call that gets the
        issue title as quoted data and the change from the base to HEAD between marker lines (integrity.patch, without
        the changed files under the item's spec folder and [tests] heldout_paths, which _under finds as the path guard
        does, and without those whose real path is at or under the real path of a held-out one, which _leads_into
        finds as the cell's copy does), reads, and may change nothing (_settle). It gets no brief and no impact text,
        whatever [rules] brief-impact says: the item's diff alone. One review-diff decision line on that head records
        the verdict (review_verdict), the base, the head, the mode, the files left out, the diff's sha256, the reply's
        RESULT line and its findings (review_findings). Replay recomputes the digest from git objects and the verdict
        from the recorded reply. The review posts no status of its own.

        [rules] review-diff: off makes no call and writes no line. shadow changes nothing: verify goes on whatever the
        reply says, and the line has verdict NO_VERDICT where no call starts (a diff over REVIEW_DIFF_MAX, the item's
        spend at the ceiling, STOP or the day cap) and where the call fails after its accounting record. block returns
        the findings as a check rule's ({REVIEW_DIFF: findings}), so the fix loop sends them to the fix agent and
        counts the attempt; a review with no verdict fails verify for a person, and STOP and the day cap make verify
        wait. In every mode a reviewer that changes a file the path guard sees fails the stage and a call that is not
        counted stops the run, as for any agent. Returns the findings that acted and a note for the stage evidence."""
        mode = self.config.mode(REVIEW_DIFF)
        if mode == "off":
            return {}, ""
        head, base = self._git("rev-parse", "HEAD"), self._base(item)
        held = self.config.tests.heldout_paths
        ends = [_end(self.repo / path) for path in held]  # where each one leads, when it is a link or behind one
        # the changed files the reviewer does not get, by the names git has, so replay leaves out the same on any host
        skip = sorted(path for _, path in diff(self.repo, base, head)
                      if _under(path, [self._spec_rel(item), *held]) or _leads_into(self.repo / path, ends))
        text = patch(self.repo, base, head, skip)
        result, findings, why = None, [], ""
        if len(text) > REVIEW_DIFF_MAX:
            why = f"the diff has {len(text)} characters, over the limit of {REVIEW_DIFF_MAX}"
        elif mode == "shadow" and item.metrics.get("agent_cost_usd", 0.0) >= self.spend_ceiling_usd:
            why = "the item's agent calls reached the spend ceiling"  # _call would fail a verify that passes
        else:
            values = {"item_id": item.id, "issue_title": _quoted(item.title), "spec_dir": self._spec_rel(item),
                      "diff": _fenced("DIFF", text)}
            prompt, brief = self._render("review_diff", values, required=())
            cards = self._cards_bytes(item)
            before, upstream, calls = self._snapshot(), upstream_digest(self.repo), []
            try:
                calls.append(("review_diff", brief, self._call(item, prompt, CHECK_REVIEW_TOOLS, "review_diff")))
            except Paused:
                if mode != "shadow":
                    raise
                why = "STOP or the day cap refused the call"  # a shadow review holds no verify back
            finally:
                self._settle(item, "diff reviewer", before, upstream, cards, calls, allowed=[])
            if calls and getattr(calls[0][2], "ok", True):
                result, findings = _result_line(calls[0][2].text), review_findings(calls[0][2].text)
            elif calls:
                why = "the reviewer's call failed"
        verdict = review_verdict(result, findings)
        acted = mode == "block" and verdict != "pass"
        self._log(item, "decision", rule=REVIEW_DIFF, verdict=verdict, acted=acted, rule_version=REVIEW_DIFF_VERSION,
                  base=base, head=head, mode=mode, skip=skip, diff_sha256=attempts.sha256(text), result=result,
                  findings=findings)
        if acted and verdict != "fail":
            raise StageError(f"the diff reviewer gave no verdict on {head[:12]} "
                             f"({why or 'its reply is in neither form it was asked for'}), "
                             "and [rules] review-diff is block, so a person decides: run the item again for a new "
                             "review, set review-diff to shadow, or split the change")
        said = f"no verdict, {why}" if why else f"{verdict}, {len(findings)} finding(s)"
        return ({REVIEW_DIFF: findings} if acted else {}), f"; diff review on {head[:12]} ({mode}): {said}"

    def _verified_head(self, checked: str) -> str:
        """HEAD at the end of verify, which must still be checked: the commit that `ontofactory check` and the diff
        reviewer read. Code that verify runs on the host, such as [tests] heldout_command, and another process can
        commit after them. No check and no review covers such a commit, and merge trusts verified_sha, so a person
        decides."""
        head = self._git("rev-parse", "HEAD")
        if head != checked:
            raise StageError(f"HEAD moved from {checked[:12]} to {head[:12]} after verify's checks read it, so no "
                             "check and no diff review covers the new commit: a person decides")
        return head

    def _fail_to_pass(self, item: Item, held: Mapping[str, bytes | _Link | None]) -> tuple[str | None, str]:
        """The test verify names: each test the branch adds or changes (integrity.changed_tests) runs alone at HEAD, and
        when it passes there, at the base with the branch's test files laid over it, until one fails at the base. One
        fail-to-pass decision line records every run; replay recomputes it from the tests base..HEAD adds or changes and
        the outcomes it records. Both runs see the committed files under [tests] heldout_paths (_held_out_edits_aside;
        held: _held_out_files() when verify started). Returns (the test, the receipt's section about it), or (None,
        what the fix agent is told)."""
        base, head = self._base(item), self._git("rev-parse", "HEAD")
        tried = []
        with self._held_out_edits_aside(held):
            for test in changed_tests(self.repo, base, head):
                run = {"test": test, "head": self._one_test(test), "base": None}
                if run["head"] == "passed":
                    run["base"] = self._at_base(item, base, head, test)
                tried.append(run)
                if run["base"] == "failed":
                    break
        named = item.metrics["fail_to_pass"] = first_fail_to_pass(tried)
        self._log(item, "decision", rule=FAIL_TO_PASS, verdict="pass" if named else "fail", acted=True,
                  rule_version=FAIL_TO_PASS_VERSION, base=base, commit=head, tests=tried, named=named)
        if named:
            return named, (f"### Fails on the base, passes on the branch\n\n`{named}` fails on the base ({base[:12]}) "
                           f"and passes on this branch ({head[:12]}).")
        if not tried:
            return None, (f"The branch adds or changes no test, and verify needs one that fails on the base "
                          f"({base[:12]}) and passes on this branch. Add a test that fails without the change and "
                          "passes with it.")
        runs = "; ".join(f"`{t['test']}` {t['head']} on this branch"
                         + (f", {t['base']} on the base" if t["base"] else "") for t in tried)
        return None, (f"No test the branch adds or changes fails on the base ({base[:12]}) and passes on this branch: "
                      f"{runs}. Add or change a test so that it fails without the change and passes with it.")

    def _one_test(self, test: str) -> str:
        """integrity.run_outcome of one test run alone with [tests] trusted_command (this interpreter's pytest when it
        is empty), writing no bytecode into the tree. A run that changed a file under [tests] heldout_paths fails
        verify here: _at_base and _held_out_edits_aside write over the change, so verify's last check may not see it."""
        from ..pdd.verify import command_argv as test_argv

        template = command_argv(self.config.tests.trusted_command) or [sys.executable, *SUITE]
        held = self._held_out_files()
        try:
            proc = subprocess.run(test_argv(template, test), cwd=self.repo, capture_output=True, encoding="utf-8",
                                  errors="replace", timeout=self.timeout_s, stdin=subprocess.DEVNULL,
                                  env={**command_env(self.config.tests.pass_env), "PYTHONDONTWRITEBYTECODE": "1"})
        except (OSError, subprocess.TimeoutExpired):
            outcome = "not run"
        else:
            outcome = run_outcome(proc.stdout + "\n" + proc.stderr, proc.returncode)
        unread: list[str] = []
        now = self._held_out_files(unread)
        if changed := {*unread, *(p for p in held.keys() | now.keys() if held.get(p, _CLEAN) != now.get(p, _CLEAN))}:
            raise StageError(f"{test} changed files under [tests] heldout_paths when verify ran it alone, or they "
                             f"cannot be read now: {_names(sorted(changed))}. Verify puts back what it can, and a "
                             "person decides")
        return outcome

    def _at_base(self, item: Item, base: str, head: str, test: str) -> str:
        """One test run at the base: the base's tree with the branch's test-side files (integrity.test_side) laid over
        it, between two runs of [tests] reset_command, then factory/<item> checked out again. [tests] trusted_command
        runs tests in the repository's own environment (a framework's test site), which the head's run just migrated, so
        with it set and no reset_command the base run is refused: it could pass on what the head built."""
        reset = self.config.tests.reset_command
        if self.config.tests.trusted_command and not reset:
            raise StageError(f"verify cannot run {test} at the base: [tests] trusted_command is set and [tests] "
                             "reset_command is empty, so the base run would reuse the environment the head's run "
                             "migrated; set reset_command, for example bash sandbox/test-app.sh --drop")
        if dirty := self._git("status", "--porcelain", "--untracked-files=no"):
            raise StageError(f"verify cannot check out the base to run {test}: tracked files changed "
                             f"({_clip(dirty, 300)})")
        overlay = [path for status, path in diff(self.repo, base, head) if status != "D" and test_side(path)]
        if reset:
            self._shell(reset, item, self.config.tests.pass_env)
        try:
            self._git("checkout", "-q", "--detach", base)
            if overlay:
                self._git("checkout", head, "--", *overlay)
            return self._one_test(test)
        finally:
            self._git("checkout", "-q", "-f", f"factory/{item.id}")
            if reset:
                self._shell(reset, item, self.config.tests.pass_env)

    @contextlib.contextmanager
    def _held_out_edits_aside(self, held: Mapping[str, bytes | _Link | None]) -> Iterator[None]:
        """Set each tracked file under [tests] heldout_paths that differs from HEAD, as it did when verify started
        (held), back to HEAD, and put each one back after, also when another fails: a person's edit there, which no
        factory commit takes (_commit), would make _at_base refuse the checkout, and its checkout -f would drop it.
        git keeps a copy of each edit, which the error, or a note on Ctrl-C, names if one cannot go back. A new link in
        the place of an edit or of a folder above it goes, and nothing is written through it, nor through a link from
        before that ends somewhere else now (_at). A staged change there is refused first; a link or other entry that is
        not a regular file and a change made during verify stay as they are, and _at_base refuses them."""
        if staged := self._held_out_changes("--cached"):
            raise StageError(f"verify cannot run a test at the base: changes under [tests] heldout_paths are staged "
                             f"({_clip(', '.join(staged), 300)}); unstage them and keep them in the working tree")
        start = {os.path.normcase(p): b for p, b in held.items()}  # git and the config may spell a folder apart
        kept = {p: start.get(os.path.normcase(p)) for p in self._held_out_changes("--diff-filter=MD")
                if _plain(self.repo / p) and _read_bytes(self.repo / p) == start.get(os.path.normcase(p))}
        files = [p for p in kept if kept[p] is not None]
        ids = self._git("hash-object", "-w", "--no-filters", "--", *files).split() if files else []
        copies, stopped = dict(zip(files, ids, strict=True)), None
        try:
            if kept:
                self._git("checkout", "-q", "--", *(f":(literal){p}" for p in kept))
            yield
        except BaseException as exc:
            stopped = exc
            raise
        finally:
            lost = []
            for p in kept:  # one at a time, so that one which fails keeps no other from going back
                try:
                    self._clear_way(start, p)
                    self._restore({**held, **kept}, [p])
                except (OSError, StageError) as exc:
                    if _links_to(self.repo, [p]) or _state_bytes(self.repo / p) != kept[p]:  # else _put_back_own has it
                        lost.append(f"{p} ({exc}"
                                    + (f"; git cat-file -p {copies[p]} prints it)" if p in copies else ")"))
            if lost:  # _verify tries once more from held
                said = f"verify could not put back a local change under [tests] heldout_paths: {'; '.join(lost)}"
                if stopped is None or isinstance(stopped, Exception):
                    raise StageError(said + (f". Verify had already failed: {stopped}" if stopped else ""))
                stopped.add_note(said)  # Ctrl-C goes on up as it came

    def _verify_tests(self, item: Item, held: Mapping[str, bytes | _Link | None]) -> tuple[str, str]:
        """Test lane: the repository tests, with the fix loop; the receipt says no proof was attempted. R-MONEY or
        R-ACCESS acting here moves the item to the proof lane (_check_escalate) instead of calling the fix agent. held:
        _held_out_files() when verify started."""
        attempts, fixed, seen = 0, False, []  # seen: the fingerprint of each failed attempt
        while True:
            self._check_test_integrity(item)
            self._check_frozen_checks(item)
            passed, summary, shown, detail, fingerprint = self._repo_tests()
            item.metrics["fix_attempts"] = attempts
            if not attempts:  # reset with fix_attempts, so both counts describe this verify loop
                item.metrics["fixed_then_failed"] = 0  # fix attempts that said FIXED and whose next verify run failed
            problems, findings = ([] if passed else [f"`{shown}` failed: {summary}"]), ""
            named, f2p = self._fail_to_pass(item, held) if passed else (None, "")
            if passed and not named:
                problems, fingerprint = [NO_FAIL_TO_PASS], FAIL_TO_PASS
            if not problems:
                receipt = "\n".join(["## Receipt", "", *_sandbox_notes(self.config), "",
                                     "Test lane: the router judged this an ordinary change, so the factory attempted "
                                     "no proof. No requirement here is proved, checked or trusted by the PDD engine.",
                                     "", f"Repository tests: `{shown}` passed: {summary}.", "", f2p]
                                    ).replace("\n\n\n", "\n\n")
                (self._spec_dir(item) / RECEIPT_FILE).write_text(receipt + "\n", encoding="utf-8", newline="\n")
                sha = self._commit(f"{item.id}: receipt (test lane)")
                checked = self._git("rev-parse", "HEAD")  # the head _check and the diff reviewer read
                acted, said = self._check(item)
                if not acted:  # the diff reviewer reads the head the checks passed; in block mode its findings act
                    acted, note = self._review_diff(item)
                    said += note
                if not acted:
                    break
                if moved := [rule for rule in LANE_RULES if rule in acted]:
                    if note := self._put_back_held_out(held):  # before _check_escalate removes verify
                        raise StageError(note)
                    return self._check_escalate(item, moved, said)
                problems, fingerprint = _flagged(acted), next(iter(acted))  # a block rule fails verify while it fires
                findings = "\n".join(problems)
            item.metrics["fixed_then_failed"] += int(fixed)
            seen.append(fingerprint)
            if attempts >= self.config.pdd.max_fix_attempts:
                raise StageError(_repeats((f"still failing after {attempts} fix attempt(s): " + "; ".join(problems))
                                          if passed else f"repository tests still failing after {attempts} fix "
                                                         f"attempt(s): `{shown}`: {summary}", seen))
            attempts += 1
            values = {**self._values(item), "counterexamples": "", "surviving_mutants": "",
                      "failing_tests": "" if passed else f"`{shown}`:" + chr(10) + (detail or summary),
                      "uncovered_requirements": "", "vacuous_clauses": "", "check_findings": findings,
                      "fail_to_pass": "" if named else f2p}
            fixed = self._fix(item, values, problems, attempts, fingerprint)
        held_out = self._held_out(item, held)
        item.receipt = dict.fromkeys(("proved", "checked", "trusted", "uncovered"), 0)
        item.metrics["mutation_score"] = None
        item.metrics["verified_sha"] = self._verified_head(checked)
        return "passed", (f"test lane, no proof attempted: `{shown}` passed ({summary}); "
                          f"{attempts} fix attempt(s); fails on the base and passes here: {named}; receipt commit "
                          f"{sha}; {said}{held_out}")

    def _pr(self, item: Item) -> tuple[str, str]:
        branch = self._checkout(item)
        receipt = self._spec_dir(item) / RECEIPT_FILE
        if not receipt.is_file():
            raise StageError(f"no {RECEIPT_FILE} in {self._spec_rel(item)}: verify has not passed")
        self._push(branch)  # no -u: the runner's git writes nothing to .git/config (_run_stage)
        body = self._pr_body(item, receipt.read_text(encoding="utf-8"))
        if item.pr_url:  # a re-run after verify: the PR body must carry the receipt verify just wrote
            self.github.pr_edit(item.pr_url, body)
            said = f"pushed {branch}; receipt in {item.pr_url} updated"
        else:
            item.pr_url = self.github.pr_create(branch, self.config.project.default_branch,
                                                f"{item.id}: {item.title}", body)
            said = f"pushed {branch}; PR {item.pr_url}"
        self._log(item, "push", head=self._git("rev-parse", "HEAD"), pr=_number(item.pr_url))
        return "passed", said

    def _ci(self, item: Item) -> tuple[str, str]:
        """Wait for CI on the head the item last pushed, and log that head: the PR head GitHub checks, never a
        local commit. A wait that runs out of time has no verdict: the stage waits and the next run waits again."""
        pushed = [rec["head"] for rec in self._lines(item.id) if rec["kind"] == "push"]
        if not pushed:
            raise StageError(f"{item.id} has no push line in the factory log: restart from pr")
        if self.config.ci.command:  # the check cell decides, and the repository's own checks do not gate
            passed, said = self._check_cell(pushed[-1])
            self._log(item, "ci", head=pushed[-1], passed=passed)
            if not passed:
                raise StageError(said)
            return "passed", said
        passed, checks = self.github.pr_checks_wait(item.pr_url, timeout_s=self.ci_timeout_s, poll_s=self.ci_poll_s,
                                                    head=pushed[-1])
        summary = ", ".join(f"{c.get('name') or c.get('context') or '?'} "
                            f"{(c.get('conclusion') or c.get('state') or c.get('status') or 'pending').lower()}"
                            for c in checks)
        if passed is None:
            return "waiting", (f"CI on {pushed[-1][:12]} had not finished after {self.ci_timeout_s:g} s "
                               f"({summary or 'no checks reported'}); `ontofactory run {item.id}` waits again")
        self._log(item, "ci", head=pushed[-1], passed=bool(passed))
        if not passed:
            raise StageError(f"CI did not pass for {item.pr_url}: {summary or 'no checks reported'}")
        return "passed", f"{len(checks)} check(s): {summary}"

    def _check_cell(self, head: str) -> tuple[bool, str]:
        """[ci] command on a clean checkout of head, a detached worktree, so only the pushed commit counts; its result
        goes on head as the App's factory-ci check run. Returns whether it passed and what the stage says. The command
        gets the KEEP environment only: its output goes into the public check run, and a shift's environment holds
        operator.env. When git cannot remove the worktree, what the stage says names it: the git guard sees a folder it
        leaves under worktrees/ as a change, and fails the stage as systemic."""
        from ontofactory.engine.claude import host_env

        command = self.config.ci.command
        work = Path(tempfile.mkdtemp(prefix="ontofactory-ci-"))
        try:
            self._git("worktree", "add", "--detach", str(work), head)
            try:
                proc = subprocess.run(command_argv(command), cwd=work, capture_output=True, encoding="utf-8",
                                      errors="replace", timeout=self.timeout_s, env=host_env())
                passed, tail = proc.returncode == 0, _tail(proc.stdout + proc.stderr)
            except subprocess.TimeoutExpired:
                passed, tail = False, f"timed out after {self.timeout_s:g} s"
        finally:
            removed = self._git_proc("worktree", "remove", "--force", str(work))
            shutil.rmtree(work, ignore_errors=True)
        verdict, tail = "passed" if passed else "failed", _scrub_home(tail)  # the check run is public
        self.github.check_run(head, "success" if passed else "failure", f"`{command}` {verdict}", tail or "no output")
        said = f"check cell: `{command}` on a clean checkout of {head[:12]} {verdict}: {tail}"
        if removed.returncode:
            why = _scrub_home(_tail(removed.stderr + removed.stdout)) or f"exit code {removed.returncode}"
            said += (f"; git worktree remove failed ({why}), so the check cell's worktree {work.name} can stay under "
                     "worktrees/ in git's common folder")
        return passed, said

    def _approve(self, item: Item) -> tuple[str, str]:
        approver = self.config.approval.approver
        if not approver:
            return "waiting", "[approval] approver is not set: a person must approve this pull request"
        self.github.pr_comment(item.pr_url, (
            f"Approved by {approver}.\n\nThis approval is simulated in the {self.config.project.name} sandbox: "
            "it records the configured sandbox approver, not a review by a real person."))
        self._log(item, "human", action="approval", approver_kind="simulated", active_minutes=0, by=approver)
        return "passed", f"approved by {approver} (simulated in the sandbox); comment on {item.pr_url}"

    def _merge(self, item: Item) -> tuple[str, str]:
        verified = item.metrics.get("verified_sha")
        if not verified:
            raise StageError("no verified commit recorded: restart from verify")
        self.github.pr_merge(item.pr_url, method="squash", match_head_commit=verified)
        return "passed", f"squash-merged {item.pr_url} at the verified head {verified[:12]}"

    def _deploy(self, item: Item) -> tuple[str, str]:
        command = self.config.deploy.command
        if not command:
            return "skipped", "no [deploy] command configured"
        branch = self.config.project.default_branch
        self._git("checkout", branch)
        self._git("pull", "--ff-only", "origin", branch)
        sha = self._git("rev-parse", "--short", "HEAD")
        said = self._shell(command, item, self.config.deploy.pass_env)
        return "passed", f"deployed {branch} at {sha} with `{command}`: {said}"

    def _smoke(self, item: Item) -> tuple[str, str]:
        command = self.config.smoke.command
        if not command:
            return "skipped", "no [smoke] command configured"
        try:
            said = self._shell(command, item, self.config.smoke.pass_env)
        except StageError as exc:
            if not (rollback := self.config.deploy.rollback_command):
                raise
            try:  # the release guard: the last good release goes back, and smoke checks it
                back = self._shell(rollback, item, self.config.deploy.pass_env)
                self._shell(command, item, self.config.smoke.pass_env)
            except StageError as again:
                raise StageError(f"{exc}; the rollback to the last good release failed: {again}") from exc
            raise StageError(f"{exc}; rolled back with `{rollback}`, and smoke passes on the last good release: "
                             f"{back}") from exc
        if good := self.config.deploy.good_command:
            said += f"; marked the last good release: {self._shell(good, item, self.config.deploy.pass_env)}"
        return "passed", f"`{command}`: {said}"

    # ------------------------------------------------------------ verify helpers
    def _check(self, item: Item) -> tuple[dict[str, list[str]], str]:
        """`ontofactory check` (lifecycle/check.py) on base..HEAD, the head verify just passed, over the inputs replay
        rebuilds from git objects. Each rule [rules] does not turn off gets a line, acted when it fired in block mode;
        then the head gets an ontofactory/check status, a failure only when a line acted. Returns the findings of the
        rules that acted and what the stage evidence says about the check."""
        from .check import CHECK_RULE_VERSION, run

        modes = {rule: self.config.mode(rule) for rule in attempts.CHECK_RULES}
        live = [rule for rule, mode in modes.items() if mode != "off"]
        if not live:
            return {}, "every check rule is off"
        head, base, lane = self._git("rev-parse", "HEAD"), self._base(item), self._lane(item)
        with tempfile.TemporaryDirectory(prefix="ontofactory-check-", ignore_cleanup_errors=True) as tmp:
            inputs = Inputs(self.repo, tmp)
            found, used = run(inputs, base, head, item.id, lane), inputs.at(head)
        acted = {rule: found[rule] for rule in live if found[rule] and modes[rule] == "block"}
        for rule in live:  # each line's status is posted before the next line, and all before the check's own
            self._log(item, "decision", rule=rule, verdict="fail" if found[rule] else "pass", acted=rule in acted,
                      rule_version=CHECK_RULE_VERSION, base=base, head=head, lane=lane, mode=modes[rule],
                      findings=found[rule], graph_sha256=used.graph_sha256, ontology_sha256=used.ontology_sha256)
        shadow = [rule for rule in live if found[rule] and rule not in acted]
        said = "; ".join(([f"failed: {', '.join(acted)}"] if acted else [])
                         + ([f"shadow: {', '.join(shadow)}"] if shadow else [])) or "no rule fired"
        self.github.status(head, CHECK_CONTEXT, said, "failure" if acted else "success")
        return acted, f"check on {head[:12]}: {said}"

    def _check_escalate(self, item: Item, rules: list[str], said: str) -> tuple[str, str]:
        """R-MONEY or R-ACCESS acted in the test lane: money or access logic changed, which only the proof lane can
        clear, so no fix agent runs. The item moves to the proof lane (a check-escalation line naming the rules and
        the change they read, then lane:proof) and plan starts again there, writing decision cards; this verify is
        skipped, and the next one checks the proof-lane work."""
        head, base = self._git("rev-parse", "HEAD"), self._base(item)
        self._escalate(item, ", ".join(rules), rule=CHECK_ESCALATION, checks=rules, base=base, head=head)
        self._restart(item, "plan")
        return "skipped", (f"{said}; {', '.join(rules)} acted in the test lane, so the item moved to the proof lane "
                           "and plans again there")

    def _fix(self, item: Item, values: dict, problems: list[str], attempt: int, fingerprint: str) -> bool:
        """One fix agent call for a failed verify attempt. Its fix line names the attempt's commit and the
        fingerprint of the failure it fixes (failure_fingerprint). Returns whether the agent said FIXED, which the
        next verify run may contradict."""
        prompt, brief = self._render("fix", values, FIX_REQUIRED)
        cards = self._cards_bytes(item)
        before, upstream = self._snapshot(), upstream_digest(self.repo)
        result = commit = guard = None
        try:
            try:
                result = self._call(item, prompt, CODE_TOOLS, "fix")
            finally:
                new, _ = self._settle(item, "fix agent", before, upstream, cards, **self._code_rules(item))
            if getattr(result, "ok", True) and self._stop is None:  # a blocked fixer's new card is kept on the branch;
                # a call that stops the run leaves its work uncommitted and unpushed, for the operator to look at
                commit = self._commit(f"{item.id}: fix attempt {attempt}") and self._git("rev-parse", "HEAD")
        except StageError as exc:
            guard = exc
        finally:  # the fix line names the attempt's commit, so it comes after the commit
            if result is not None:
                self._agent_line(item, "fix", brief, result, commit=commit, fingerprint=fingerprint)
                self._anchor()
        self._raise_stop(guard)
        _require_ok(result)
        if blocked := _blocked(result.text):
            self._block(item, "fix agent", blocked, new, problems)
        return _result_line(result.text) == FIXED

    def _block(self, item: Item, who: str, line: str, new: list[int], problems: list[str]) -> None:
        """An agent stopped on a contract problem. In the proof lane its new card reopens decide, so
        the next run waits there until a person answers it. Always raises StageError."""
        still = "; open problems: " + "; ".join(problems) if problems else ""
        if (self._bend_lease is None and self._lane(item) != "proof") or not new:
            missing = "" if new else f" but appended no decision card to {CARDS_FILE}"
            raise StageError(f"{who} stopped with {line!r}{missing}: a person must look{still}")
        decide = item.stage("decide")
        if decide is not None:
            decide.status, decide.finished_at = "waiting", self._now()
            decide.evidence = (f"{_cards(new)} raised by the {who} needs an answer and an approver; if the answer "
                               f"changes the contract, run `ontofactory plan {item.id} --replan` before resuming")
            self._log(item, "stage", stage="decide", status="waiting")
        raise StageError(f"{who} blocked on {_cards(new)}: decide waits for a person{still}")

    def _check_frozen(self, item: Item, frozen: str) -> None:
        spec_dir = self._spec_dir(item)
        current = spec_hash(spec_dir)
        approved_file = spec_dir / APPROVED_FILE
        approved = approved_file.read_text(encoding="utf-8").strip() if approved_file.is_file() else ""
        if current != frozen or approved != frozen:
            moved = "" if approved == frozen else f", {APPROVED_FILE} {approved[:12] or 'missing'}"
            raise StageError(f"refused: {self._spec_rel(item)} changed after decide (frozen {frozen[:12]}, now "
                             f"{current[:12]}{moved}); restore it, or answer the new cards and restart from plan")

    def _repo_tests(self) -> tuple[bool, str, str, str, str]:
        """(passed, output tail, command as shown, failure detail, fingerprint) for the repository tests ([tests]
        command). The detail adds the distinct exception lines from the whole output, which a verbose traceback
        pushes far above the tail (LFS-3: the fix agent saw only the summary and guessed). A failed run's fingerprint
        names its first failing test and exception type (failure_fingerprint); a passed run's is empty."""
        from ..pdd.verify import summary_counts

        command = self.config.tests.command
        argv = command_argv(command) if command else [sys.executable, *self._suite()]
        shown = self._suite_shown()
        try:
            proc = subprocess.run(argv, cwd=self.repo, capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=self.timeout_s, env=command_env(self.config.tests.pass_env))
        except subprocess.TimeoutExpired:
            return False, f"timed out after {self.timeout_s:g} s", shown, "", TESTS_CHECK
        except OSError as exc:
            return False, f"could not start: {exc}", shown, "", TESTS_CHECK
        output = proc.stdout + "\n" + proc.stderr
        if suite_passed(proc.returncode, summary_counts(output)):
            return True, _tail(output), shown, "", ""
        return False, _tail(output), shown, failure_excerpt(output), failure_fingerprint(TESTS_CHECK, output)

    def _suite_shown(self) -> str:
        """[tests] command as written, or the default _repo_tests falls back to, as a person types it. The default's
        --ignore of [tests] heldout_paths (_suite) is left out: prompts name no held-out path."""
        return self.config.tests.command or "python " + " ".join(SUITE)

    def _suite(self) -> list[str]:
        """The default repository tests after the interpreter: SUITE, with an --ignore for each of [tests]
        heldout_paths, whose output must never reach a fix agent."""
        return [*SUITE, *(f"--ignore={path}" for path in self.config.tests.heldout_paths)]

    def _held_out_changes(self, *args: str) -> list[str]:
        """The paths under [tests] heldout_paths that git diff --name-only lists with args (--cached: the staged
        ones), as git spells them; a link in a held-out folder's place counts too."""
        if not (paths := [p.rstrip("/") for p in self.config.tests.heldout_paths]):
            return []
        proc = self._git_proc("diff", "--name-only", "-z", "--no-renames", *args)
        if proc.returncode != 0:
            raise StageError(f"git diff failed: {(proc.stderr or proc.stdout).strip()}")
        return [p for p in proc.stdout.split("\0") if p and _under(p, paths)]  # a path may start with a space

    def _held_out_files(self, unread: list[str] | None = None) -> dict[str, bytes | _Link | None]:
        """Content of each file under [tests] heldout_paths by its path, as the file system finds them: tracked,
        untracked, ignored or in a nested repository, in any case where the file system ignores case. A link or a
        junction in the place of a held-out path, above it or below it counts too, as a _Link, and one below it is not
        followed, so what it leads to is not held out. .git and __pycache__ folders and bytecode are left out. A file
        or folder there that cannot be read is an error, or, given unread, its path goes into that list instead."""
        def unreadable(exc: OSError) -> None:  # a folder left out would look new later, and its files would go
            if isinstance(exc, (FileNotFoundError, NotADirectoryError)):  # a path that matches no folder
                return
            if unread is None:
                raise StageError(f"cannot read {exc.filename} under [tests] heldout_paths: {exc.strerror}")
            unread.append(Path(exc.filename).relative_to(self.repo).as_posix())

        links = _links_to(self.repo, self.config.tests.heldout_paths)
        files: list[Path] = []
        for held in self.config.tests.heldout_paths:
            top = self.repo / held
            try:
                files += [top] if top.is_file() else []
            except OSError as exc:
                unreadable(exc)
                continue
            for root, dirs, names in os.walk(top, onerror=unreadable):
                linked = [d for d in dirs if _is_link(Path(root, d))]
                links += [Path(root, d).relative_to(self.repo).as_posix() for d in linked]
                dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", *linked)]
                files += [Path(root, name) for name in names]
        found = dict.fromkeys(links) | self._read_each([p.relative_to(self.repo).as_posix() for p in files], unread)
        return {p: _Link(way, _end(self.repo / p), content) if (way := _way(self.repo / p)) else content
                for p, content in found.items()}

    def _read_each(self, paths: Iterable[str], unread: list[str] | None) -> dict[str, bytes | None]:
        """Content of each of paths, bytecode left out; None where there is no file. A file that cannot be read is an
        error, or, given unread, its path goes into that list instead."""
        found: dict[str, bytes | None] = {}
        for p in paths:
            if p and not _bytecode(p):
                try:
                    found[p] = _read_bytes(self.repo / p)
                except OSError:
                    if unread is None:
                        raise
                    unread.append(p)
        return found

    def _held_out(self, item: Item, before: Mapping[str, bytes | _Link | None]) -> str:
        """[tests] heldout_command, once, after verify's fix loop passed (#60): tests kept out of every agent call,
        since the agent cell's and the prove cell's copies leave out [tests] heldout_paths and implement and fix may
        not change them. Code that verify ran on the host can still reach them, so a held-out file that changed since
        verify started (before: _held_out_files() then) is put back and fails verify for a person, and the command
        does not run. What the command writes or changes in the checkout is put back too (_clean_up), so its output
        reaches no later agent copy, commit or prompt. A held-out decision line records the exit code and counts,
        after that clean-up, also when it failed, as on a read-only file. A failure fails verify for a person with no
        fix attempt, and its output goes to the stage evidence, into no prompt. Returns a note for the evidence;
        empty with no command."""
        from ..pdd.verify import summary_counts

        command = self.config.tests.heldout_command
        if not command:
            return ""
        if note := self._put_back_held_out(before):
            raise StageError(f"{note}. The held-out tests did not run")
        checkout = self._checkout_state()
        env = {**command_env(self.config.tests.pass_env), "PYTHONDONTWRITEBYTECODE": "1"}  # beside a held-out file,
        # bytecode would lie under no held-out path
        try:
            proc = subprocess.run(command_argv(command), cwd=self.repo, capture_output=True, encoding="utf-8",
                                  errors="replace", timeout=self.timeout_s, env=env)
            code, output = proc.returncode, proc.stdout + "\n" + proc.stderr
        except subprocess.TimeoutExpired:
            code, output = None, f"timed out after {self.timeout_s:g} s"
        except (OSError, ValueError) as exc:  # ValueError: a command split_command cannot parse
            code, output = None, f"could not start: {exc}"
        except BaseException as exc:  # Ctrl-C: subprocess.run stopped the command; clean up, and let it go on up
            try:
                self._clean_up(*checkout)
            except Exception as failed:
                exc.add_note(f"the runner could not put back all that the held-out tests wrote or changed in the "
                             f"checkout: {failed}")
            raise
        stuck, unlogged = None, ""
        try:  # before the line: posting it can fail, and the clean-up must not take it back
            self._clean_up(*checkout)
        except (OSError, StageError) as exc:  # a read-only file, or git failing: the line still records the run
            stuck = exc
        counts = summary_counts(_ANSI.sub("", output))  # pytest --color=yes colours the summary line
        verdict = "pass" if suite_passed(code, counts) else "fail"
        try:
            self._log(item, "decision", rule=HELD_OUT, verdict=verdict, acted=True, rule_version=HELD_OUT_VERSION,
                      commit=self._git("rev-parse", "HEAD"), exit_code=code, counts=counts)
        except Exception as exc:
            if stuck is None:
                raise
            unlogged = f". Logging that run failed too: {type(exc).__name__}: {exc}"  # after what is not back
        if stuck is not None:
            raise StageError(f"the held-out tests ran ({verdict}), but the runner could not put back all that they "
                             f"wrote or changed in the checkout: {stuck}. A person puts it right before a retry, which "
                             f"can commit it{unlogged}") from stuck
        if verdict == "fail":
            raise StageError(f"the held-out tests failed after the fix loop passed, so a person decides and no fix "
                             f"agent runs: `{command}`: {_tail(output)}")
        return f"; held-out tests passed: {_tail(output, 1)}"

    def _checkout_state(self) -> tuple[dict[str, bytes | None], list[str], dict[str, tuple[str, str] | None],
                                       _Snapshot]:
        """What _clean_up needs to know from before the held-out command: _rule_files(), the _way() of each link, and
        _snapshot(). The links are those that _remove_new_links would find if the command changed nothing
        (_git_links()), and the linked folders that git does not show until the command writes a file behind them
        (_linked_folders())."""
        rules, blind = self._rule_files()
        before = self._snapshot()
        links = (*self._git_links(before), *self._linked_folders())
        return rules, blind, {p: _way(self.repo / p) for p in links}, before

    def _git_links(self, paths: Iterable[str]) -> list[str]:
        """Each link and junction in the place of, or above, one of paths (_snapshot()'s) or a tracked file. _undo would
        write and remove through it: on Windows git lists the files behind a junction as files of the checkout, and
        npm install makes junctions in a workspace."""
        tracked = {PurePosixPath(p).parent.as_posix() for p in self._git("ls-files", "-z").split("\0")}
        return _links_to(self.repo, {*paths, *tracked})

    def _linked_folders(self) -> list[str]:
        """Each link or junction to a folder in the checkout, whether git sees it or not, also in a nested repository.
        None is followed. A folder that cannot be read counts too, since it can hold one."""
        found: list[Path] = []
        for root, dirs, _ in os.walk(self.repo, onerror=lambda exc: found.append(Path(exc.filename))):
            linked = [d for d in dirs if _is_link(Path(root, d))]
            found += [Path(root, d) for d in linked]
            dirs[:] = [d for d in dirs if d != ".git" and d not in linked]
        return [p.relative_to(self.repo).as_posix() for p in found]

    def _clean_up(self, rules: Mapping[str, bytes | None], blind: Sequence[str],
                  links: Mapping[str, tuple[str, str] | None], before: _Snapshot) -> None:
        """Put the checkout back as _checkout_state() found it before the held-out command: each .gitignore first
        (_put_back_rules), so that git sees what it saw, then new links (_remove_new_links), then the rest (_undo). The
        first path that cannot be read or put back stops it, since going on in a checkout that is not as expected can
        cost a person a file. Only a person's own files are still tried then (_put_back_own). The error names the paths
        that are still changed or cannot be read, as git shows them: a .gitignore that is not back can hide more."""
        try:
            self._put_back_rules(rules, blind)
            self._remove_new_links(links, before)
            self._undo(before)
        except (OSError, StageError) as exc:
            unread: list[str] = []
            keep = self._record_paths()
            self._put_back_own(before, [p for p in before if not _under(p, keep)])  # _undo may not have run
            now = self._snapshot(unread, links=False)
            left = sorted(p for p in {*before, *now, *unread} if not _under(p, keep)
                          and (p in unread or before.get(p, _CLEAN) != now.get(p, _CLEAN)))
            also = f". Still changed, or not readable: {_names(left)}" if left else ""
            raise StageError(f"{exc}{also}") from exc

    def _remove_new_links(self, links: Mapping[str, tuple[str, str] | None], before: Iterable[str]) -> None:
        """Remove each link that _git_links() finds and that was not there before the held-out command (links), so that
        _undo goes through none. A link from before that leads the same way stays, with each link behind it, but not one
        in a folder that took such a link's place. Another new link that .gitignore covers stays, as any such file, and
        so does one in the run record's folder."""
        gone = [f"{p}/" for p, way in links.items() if way != _way(self.repo / p)]
        keep = [*(p for p in links if not _under(f"{p}/", gone)), *self._record_paths()]
        for link in self._git_links({*before, *self._snapshot(links=False)}):
            if not _under(link, keep):
                _remove(self.repo / link)

    def _put_back_held_out(self, before: Mapping[str, bytes | _Link | None]) -> str:
        """Put back each file under [tests] heldout_paths that changed since before (_held_out_files() when verify
        started), each one alone and as before has it, never from HEAD: a file that was not there goes. What cannot be
        read now stays as it is, since nothing tells whether it changed or is new. Names them, first each one that is
        not back; empty when none changed. Code that verify runs on the host can change them. A new link or junction
        goes, and nothing behind it is read as held out, written or removed: a person's own files can be there."""
        unread: list[str] = []
        now = self._held_out_files(unread)
        new_links = [f"{p}/" for p in now if isinstance(now[p], _Link) and now[p] != before.get(p)]
        now = {p: content for p, content in now.items() if not _under(p, new_links)}
        changed = sorted(p for p in before.keys() | now.keys()
                         if before.get(p, _CLEAN) != now.get(p, _CLEAN) and not _under(p, unread))
        lost = dict.fromkeys(unread, "cannot be read")
        for p in sorted(changed, key=lambda p: p in before):  # new spellings and links first, as _restore orders them
            if _under(p, [f"{q}/" for q in lost]):  # never through a link that is still there
                lost[p] = "the path above it is not back"
            elif p in before and (not isinstance(before[p], bytes) or _is_link(self.repo / p)):  # nor in a file's place
                lost[p] = "it is a link, or was one"
            else:
                try:
                    self._restore({**before, p: before.get(p)}, [p])
                except (OSError, StageError) as exc:
                    if before.get(p) is None or _state_bytes(self.repo / p) != before[p]:  # else _put_back_own has it
                        lost[p] = getattr(exc, "strerror", None) or str(exc)
        if not changed and not lost:
            return ""
        back = _names([p for p in changed if p not in lost])
        if not lost:
            return (f"files under [tests] heldout_paths changed during verify: {back}. Code that verify ran on the "
                    "host can change them. The runner put them back, and a person decides")
        return ("files under [tests] heldout_paths changed during verify, or cannot be read now. The runner could not "
                "put back " + _names([f"{p} ({why})" for p, why in lost.items()])
                + (f". It put back {back}" if back else "")
                + ". Code that verify ran on the host can change them, and a person decides")

    # ------------------------------------------------------------ guards around agent runs
    def _snapshot(self, unread: list[str] | None = None, links: bool = True) -> _Snapshot:
        """Content of every path git reports as changed or untracked (ignored files and bytecode left out), of every
        ignored file under [project] protected_paths and [tests] heldout_paths: a script there may read one, as a
        sandbox script reads an ignored .env file (2026-12-05 review), so a stage that plants or changes one fails like
        any other; and of every file under [tests] heldout_paths as the file system finds it (_held_out_files), since
        git lists a repository of its own there as one folder (PR #112 review). A file or folder that cannot be read is
        an error, or, given unread, its path goes into that list instead. links=False leaves out _links_by_place() and
        git's list of files, which only a snapshot from before a stage needs."""
        # --no-renames: a rename's old name is a second, bare field, and git marks the rename in either status column.
        proc = self._git_proc("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
        if proc.returncode != 0:
            raise StageError(f"git status failed: {(proc.stderr or proc.stdout).strip()}")
        paths = {entry[3:] for entry in proc.stdout.split("\0") if len(entry) > 3}
        if protected := [*self.config.project.protected_paths, *self.config.tests.heldout_paths]:
            proc = self._git_proc("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", *protected)
            if proc.returncode != 0:
                raise StageError(f"git ls-files failed: {(proc.stderr or proc.stdout).strip()}")
            paths.update(proc.stdout.split("\0"))
        # ponytail: holds the bytes of every held-out file; keep digests instead if held-out folders grow large
        found = _Snapshot({**self._read_each(paths, unread), **self._held_out_files(unread)})
        found.ends = {p: _end(self.repo / p, fold=False) for p in (".", *_links_to(self.repo, filter(_encodes, found)))}
        found.inodes = {path: _inode(path) for end in found.ends.values() for path in (end, os.path.dirname(end))}
        found.links, found.walked = self._links_by_place() if links else ({}, [])
        # listed now, so that a put-back asks git nothing new: one call that fails would stop it
        found.tracked = self._git("ls-files", "-z").split("\0") if links else []
        return found

    def _links_by_place(self) -> tuple[dict[str, tuple[str, tuple[str, str] | None, str]], list[str]]:
        """Each link and junction in the checkout's folders by its _place(), with its path from the checkout as git
        spells it, its _way() and its _end(). git lists no junction, so only a look through the folders finds one that
        leads to an empty folder or that .gitignore covers. A symbolic link is not followed, as git follows none. git
        goes into a junction, so what one leads to outside the checkout is looked at too, unless git ignores it, and
        those folders come with the links. A folder that cannot be read is in too, with None for its way, since it can
        hold a link."""
        # ponytail: lists every folder, ignored ones too, at each snapshot; keep the list between stages if it shows
        found: dict[str, tuple[str, tuple[str, str] | None, str]] = {}
        walked: list[str] = []
        top = os.path.realpath(self.repo)
        todo = [(top, "")]  # a folder, and its path from the checkout as git spells it
        while todo:
            folder, named = todo.pop()
            try:
                with os.scandir(folder) as listed:
                    entries = list(listed)
            except OSError:
                found[_place(folder, top)] = named.rstrip("/"), None, ""
                continue
            for entry in entries:
                if entry.name == ".git":
                    continue
                name = f"{named}{entry.name}"
                # stat() reads the tag from the listing itself on Windows, so this costs no call for each file
                if entry.is_symlink() or (os.name == "nt"
                                          and entry.stat(follow_symlinks=False).st_reparse_tag == _JUNCTION):
                    way, end = _way(Path(entry.path)), _end(entry.path)
                    found[_place(entry.path, top)] = name, way, end
                    # each folder once, and not one that holds the checkout, as a junction to its parent does
                    if (way and way[1] == "junction" and os.path.isdir(end) and os.path.isabs(at := _place(end, top))
                            and not _inside(at, walked) and not _inside(os.path.normcase(top), [end])
                            and not self._ignored(name)):
                        walked.append(at)
                        todo.append((end, f"{name}/"))
                elif entry.is_dir(follow_symlinks=False):
                    todo.append((entry.path, f"{name}/"))
        return found, walked

    def _link_state(self, before: _Snapshot, q: str, through: str | None = None) -> str | None:
        """What the link at q is now, next to what was there before the stage. None: the same link. "new": the stage
        made it, or moved it over a file or a folder. "redirected": one was there, with another text or kind. "chain":
        the same text, but it ends somewhere else. "moved": it was elsewhere, and nothing was in this place. "unknown":
        nothing tells. through is a path of before that is q or behind it."""
        path, top = self.repo / q, os.path.realpath(self.repo)
        at, way = _place(path, top), _way(path)
        if at in before.links:
            _, had, end = before.links[at]
            if had is None:
                return "unknown"
            if way and way[1] == had[1] and (_end(path) == end if end else way == had):
                return None
            return "chain" if way == had else "redirected"
        unread = (str(f) in before.links and before.links[str(f)][1] is None for f in Path(at).parents)
        if os.path.isabs(at) and not _inside(at, before.walked) or any(unread):
            # before.ends has each link that was on the way to a path of before
            had_one = os.path.normcase(q) in map(os.path.normcase, before.ends)
            return "new" if through in before and not had_one else "unknown"
        # git has no junction, and it lists a person's own symbolic link, so that one is in before. Its old path can
        # still reach it, through a link that the stage made to where it is now. git or _restore() make such a link
        # again only when git has it as it was, or it is held out
        if any(had and had == way and (had[1] == "junction" or spelt in before)
               and (_way(self.repo / spelt) != had
                    or _place(self.repo / spelt, top) != key
                    and not (spelt in before.tracked and spelt not in before or isinstance(before.get(spelt), _Link)))
               for key, (spelt, had, _) in before.links.items()):
            # over a file or a folder that was there, it goes all the same, so that this can come back
            files = [*before.tracked, *(p for p, was in before.items() if was is not None or p.endswith("/"))]
            return "new" if any(_under(p, [q]) for p in files) else "moved"
        return "new"

    def _changed_links(self, before: _Snapshot, paths: Iterable[str],
                       through: Sequence[str] = ()) -> Iterator[tuple[str, str]]:
        """Each link or junction above or in the place of one of paths that is not as before, with its _link_state(),
        the outermost ones only: what is behind such a link is not in this place, so nothing there is judged. through
        is as in _link_state(), among which each link finds its own."""
        changed: list[str] = []
        for q in _links_to(self.repo, filter(_encodes, paths)):  # sorted, so a link comes before those behind it
            if not _under(q, changed):
                state = self._link_state(before, q, next((p for p in through if p in before and _under(p, [q])), None))
                if state:
                    changed.append(f"{q}/")
                    yield q, state

    def _held(self, before: Mapping[str, object]) -> list[str]:
        """The held-out paths and links of before: _restore() has the rules for them and for what is behind them."""
        return [*self.config.tests.heldout_paths, *(p for p, was in before.items() if isinstance(was, _Link))]

    def _new_junctions(self, before: _Snapshot, paths: Iterable[str]) -> dict[str, str]:
        """Each junction that the stage made above or in the place of one of paths, with where it leads. The files
        behind it can read as before, so no comparison of their content finds it."""
        keep = [*self._record_paths(), *self._held(before)]
        return {q: os.readlink(self.repo / q) for q, state in self._changed_links(before, paths)
                if state == "new" and _way(self.repo / q)[1] == "junction" and not _under(q, keep)}

    def _unlink_junctions(self, before: _Snapshot, paths: list[str],
                          also: Iterable[str]) -> tuple[list[str], list[str], set[str]]:
        """Before _restore() gets paths: git takes a junction for a folder, so a put-back would write and remove through
        one above or in the place of one of paths or also (#117, items 9 and 10). A junction that the stage made goes,
        never what it leads to. Returns paths, with each file that was behind such a junction and is not there now, then
        the other links that are not as before, behind which nothing may be done, and those of them that must stay as
        they are: one that was moved there, and one that another link leads somewhere else now."""
        went, kept, stay = [], [], set()
        for q, state in self._changed_links(before, (*paths, *also), paths):
            # _restore() has the rules for a held-out link, and removes a symbolic link that a stage renamed there
            renamed = (self.repo / q).is_symlink() and _under(q, self.config.tests.heldout_paths)
            if isinstance(before.get(q), _Link) or renamed:
                continue
            if state == "new":
                way = _way(self.repo / q)
                if way is None:  # a junction that went just now, under another name
                    went.append(q)
                elif way[1] == "junction":  # git lists a new symbolic link, and _restore() removes it
                    _remove(self.repo / q)
                    went.append(q)
            else:
                kept.append(q)
                if state in ("moved", "chain"):
                    stay.add(q)
        if went:
            record = self._record_paths()  # what the runner wrote there since before stays
            paths = sorted({*paths, *(p for p in {*before, *before.tracked} if p and _under(p, went)
                                      and not _under(p, record) and not os.path.lexists(self.repo / p))})
        return paths, kept, stay

    def _unlink_stage_links(self, before: dict, p: str) -> None:
        """Before a file is written or removed at p, remove each link that the stage put above p or in its place (#117,
        item 10). That is also one in p's own place that the stage led elsewhere, so a person's link can come back as
        a plain file. Any other link that was there and is not the same now, or that nothing tells about, stays, and so
        does p. What is held out has rules of its own, and so does _put_back_held_out(), whose before is no
        _Snapshot."""
        if not isinstance(before, _Snapshot) or _under(p, self._held(before)):
            return
        for q in _links_to(self.repo, [p]):
            path = self.repo / q
            if not _is_link(path):  # it went with a link above it
                continue
            state = self._link_state(before, q, p)
            if state == "new" or state == "redirected" and q == p:  # in p's own place, what goes is the stage's link
                _remove(path)
            elif state:
                raise StageError(f"{q} is not the link that was there, so {p} stays as it is")

    def _links_left(self, before: _Snapshot, kept: Iterable[str]) -> list[str]:
        """Each link of kept that the stage itself redirected or moved and that still stands, and for a moved one the
        place where it was."""
        here = [q for q in kept if _is_link(self.repo / q) and self._link_state(before, q) in ("redirected", "moved")]
        ways = [_way(self.repo / q) for q in here]
        was = [spelt for spelt, had, _ in before.links.values() if had in ways and not _is_link(self.repo / spelt)]
        return sorted({*here, *was})

    def _guard_paths(self, who: str, before: _Snapshot, allowed: Sequence[str] | None = None,
                     forbidden: Sequence[str] = (), exempt: Iterable[str] = ()) -> None:
        """Fail the stage, after restoring them, when the agents changed paths outside `allowed`
        (when given) or inside `forbidden` (other than `exempt`)."""
        after = self._snapshot(links=False)
        changed = sorted(p for p in before.keys() | after.keys() if before.get(p, _CLEAN) != after.get(p, _CLEAN))
        bad = [p for p in changed if (not _under(p, allowed) if allowed is not None
                                      else _under(p, forbidden) and not _under(p, exempt))]
        # a new junction above a tracked file or a person's one can leave each file reading as before
        made = self._new_junctions(before, [*before.tracked, *before]) if os.name == "nt" else {}
        if bad := sorted({*bad, *made}):
            self._put_back_paths(before, after, bad)
            shown = ", ".join(bad[:8]) + (f" and {len(bad) - 8} more" if len(bad) > 8 else "")
            led = "".join(f"; {q} was a junction to {to}, where what git ignores may still be"
                          for q, to in made.items())
            raise StageError(f"the {who} changed paths this stage may not change: {shown}; they were restored{led}")

    def _settle(self, item: Item, who: str, before: dict, upstream: str | None, cards: bytes | None,
                calls: Sequence = (), **rules) -> tuple[list[int], list[int]]:
        """The guards after an agent stage: paths, then cards (even when the path guard failed), then the
        untracked .ontofactory/upstream/ snapshot, which git does not see (its digest before the stage was
        `upstream`). Then the log lines of the stage's agent calls ((role, brief, result) each), written only
        now, so the path guard also restores any change an agent made to the factory log. Every line is
        appended before any status is posted, so a status GitHub refuses costs no line (the next run posts it).
        A call that stops the run (_call) fails the stage as systemic once its line is written, with any guard
        failure after it. Returns the card guard's (new cards, emptied cards)."""
        guard = None
        try:
            try:
                self._guard_paths(who, before, **rules)
            finally:
                found = self._guard_cards(item, who, cards, before)
            if upstream_digest(self.repo) != upstream:
                raise StageError(f"the {who} changed .ontofactory/upstream/, the snapshot route lines replay against "
                                 "and git does not track: restore it before any item routes again")
        except StageError as exc:
            guard = exc
        finally:
            for role, brief, result in calls:
                self._agent_line(item, role, brief, result)
            self._anchor()
        self._raise_stop(guard)
        return found

    def _raise_stop(self, guard: StageError | None) -> None:
        """The stage's failure once its agent lines are written: a call that stops the run fails it as systemic, with
        the guard's failure after that; otherwise the guard's failure, if any."""
        if self._stopped:
            raise StageError(self._stopped + (f"; {guard}" if guard else "")) from guard
        if guard is not None:
            raise guard

    def _code_rules(self, item: Item) -> dict:
        """Implement and fix: nothing under specs/ (but appending to the item's own cards), the
        factory's config, the agent and CI settings, the run record, [project] protected_paths or
        [tests] heldout_paths."""
        forbidden = [f"{self.config.pdd.specs_dir.strip('/')}/", *PROTECTED, *self._record_paths(),
                     *self.config.project.protected_paths, *self.config.tests.heldout_paths]
        return {"forbidden": forbidden, "exempt": [f"{self._spec_rel(item)}/{CARDS_FILE}"]}

    def _undo(self, before: _Snapshot) -> None:
        """Put back every path an agent changed since the snapshot `before`, leaving the run record and the factory
        log, which the runner wrote since, as they are."""
        after, keep = self._snapshot(links=False), self._record_paths()
        # a folder that a junction took the place of can read as before, so ask about each tracked file and a person's
        self._put_back_paths(before, after, sorted(
            p for p in before.keys() | after.keys()
            if before.get(p, _CLEAN) != after.get(p, _CLEAN) and not _under(p, keep)),
            also=[*before.tracked, *before])

    def _put_back_paths(self, before: _Snapshot, after: _Snapshot, paths: list[str], also: Iterable[str] = ()) -> None:
        """_restore() paths, each changed between the snapshots before and after, and lose no file that the stage
        renamed. The old name of such a file can still read as before, through a link to the new name or, on Windows, by
        its old spelling. Then only the new name is in paths, and the content goes with it. So each of a person's files
        that is in paths or still reads as before must be there at the end, also after an error. The same holds for each
        path, a person's own link too, that reads as before once _restore() is done. One that is gone comes back as a
        file (place), and new links on the way go. So does one that a link leads elsewhere now, one that is still as the
        stage left it, and one with a text that before has or that _restore() can have from HEAD. Any other text can be
        what a person saved while this ran, and stays. A junction that the stage made goes before _restore()
        (_unlink_junctions, which looks above the paths in also too). _restore() gets nothing behind a link that was
        there before the stage and is not the same now, and the error names each one that the stage moved or
        redirected, or behind which a change stays. It also gets nothing from a repository of its own that a junction
        leads to. A person's link that has to stay as it is (stay) is not written, and a file behind it only where the
        link still leads to it (_write_where_it_leads). Each of them, and each person's file behind a link that
        _restore() got nothing behind, counts as lost when it does not read as before, and git keeps its text for the
        error (_kept)."""
        def reads(p: str) -> bool:
            return _state_bytes(self.repo / p) == before[p]

        def written(path: Path) -> int | None:
            """The time of the last write to the file that path leads to."""
            with contextlib.suppress(OSError):
                return os.stat(path).st_mtime_ns if path.is_file() else None
            return None

        def harmed(p: str) -> bool:
            if (now := _state_bytes(self.repo / p)) == before[p]:
                return False
            links = _links_to(self.repo, [p])
            led = any(_end(self.repo / q, fold=False) not in (before.ends.get(q), after.ends.get(q)) for q in links)
            known = now in texts and (now != b"" or bool(links))  # an editor can empty a file before it writes there
            return led or known or written(self.repo / p) in left

        def place(p: str) -> tuple[Path, PurePosixPath]:
            """The folder where p comes back, and its path from there. This is where p was, to which a person's own link
            can lead. When that link is gone, or leads elsewhere now while another text is there, p comes back in the
            place of the link."""
            ways = [(self.repo / q, Path(before.ends[str(q)]), PurePosixPath(p).relative_to(q))
                    for q in PurePosixPath(p).parents if str(q) in before.ends]  # the last is the checkout
            _, folder, name = ways[0]
            if any(_is_link(link) and _end(link) != os.path.normcase(end) for link, end, _ in ways) and (
                    _state_bytes(folder / name) in (before[p], None)):
                return folder, name  # a link on the way leads elsewhere now, and no other text is there
            for link, folder, name in ways:
                if _is_link(link) and _end(link) == _end(folder):
                    break  # p leads there
            return folder, name

        behind = [f"{p}/" for p, was in before.items() if isinstance(was, _Link)]  # held out: _restore() has the rules
        had = {p for p, was in before.items() if isinstance(was, bytes) and not _under(p, behind)}
        mine = {p for p in had - before.ends.keys() if after.get(p) == before[p] or p in paths or reads(p)}
        back, left, own = set(), {written(self.repo / p) for p in paths}, set()
        kept, stay, unknown = [], set(), []
        stopped = None
        try:
            # in here, so that a person's own files still come back when a junction cannot go
            paths, kept, stay = self._unlink_junctions(before, paths, also)
            # before has a repository of its own as one folder, so behind a junction nothing tells which files are new
            unseen = [p for p in before if p.endswith("/") and _encodes(p) and _links_to(self.repo, [p])]
            unknown = [p for p in paths if p not in unseen and _under(p, unseen)]
            self._restore(before, [p for p in paths if p not in stay
                                   and not _under(p, [*unseen, *(f"{q}/" for q in kept)])])
            own = before.keys()  # these came from before, so HEAD's text in one of them is a save
        except BaseException as exc:
            stopped = exc
            raise
        finally:
            texts = {None, *(getattr(was, "content", was) for was in before.values())}
            with contextlib.suppress(OSError, StageError, subprocess.TimeoutExpired):  # git can be what failed
                names = {*self._git("ls-tree", "-r", "-z", "--name-only", "HEAD").split("\0")} & {*after} - own
                gits = {p: _state_bytes(self.repo / p) for p in filter(_encodes, names) if not _is_link(self.repo / p)}
                # asked after the read, so that a file that a person saves in between counts as changed
                changed = {*self._git("diff", "--name-only", "-z", "--no-renames", "HEAD", "--").split("\0")}
                texts |= {text for p, text in gits.items() if p not in changed}
            mine |= {*filter(reads, had - mine)}
            # writing one of these back would take a link of a person's away, so what is behind it comes back below
            mine = {p for p in mine if not _under(p, stay)}
            while wrong := [*filter(harmed, mine - back)]:  # once each, and again when a link went
                wrong.sort(key=lambda p: (p in before.ends, p))  # a file can bring back what a link reads
                for p in filter(harmed, wrong):  # asked again in its turn, since a person can save it before that
                    back.add(p)
                    folder, name = place(p)
                    top, to = Path(before.ends["."]), Path(_end(folder, fold=False))
                    moved = _inode(to) == before.inodes.get(str(folder)) and not to.is_relative_to(top)
                    if moved or top.is_relative_to(folder):
                        folder = to  # the checkout, or this folder outside it, can be elsewhere now: a link to it stays
                    else:
                        folder, name = folder.parent, folder.name / name  # a link in its place is new, and goes
                    try:
                        links = _links_to(folder, [name])
                        # not through a new link above that, and a link of theirs that reads right there stays
                        if _end(folder) == os.path.normcase(folder) and (
                                _state_bytes(folder / name) != before[p] or links and p not in before.ends):
                            for q in links:
                                _remove(folder / q)
                                back = {p}  # what was behind that link can come back again
                            (folder / name).parent.mkdir(parents=True, exist_ok=True)
                            (folder / name).write_bytes(before[p])
                    except OSError:  # the others are still tried
                        left.add(written(folder / name))  # half a write, as on a full disk, is harm too
            # a link of a person's that has to stay can end elsewhere only since the way there changed, as when a stage
            # moved the folder it leads to
            led = {p for p in had if _under(p, stay)}
            for p in filter(harmed, led):
                with contextlib.suppress(OSError):
                    self._write_where_it_leads(before, p)
            # each person's text that is not back: what was to be written, and all behind a link that _restore() got
            # nothing behind, held-out files too
            astray = {p for p, was in before.items() if isinstance(was, bytes) and _under(p, kept)}
            lost = sorted(filter(harmed, back | astray))
            # an error skips the code below, so name what is behind a link here; other errors stay as they are
            if stopped and (behind_links := [p for p in lost if p in astray]):
                said = f"the runner could not put back what a person had in {self._kept(before, behind_links)}"
                if not isinstance(stopped, Exception):
                    stopped.add_note(said)  # Ctrl-C goes on up as it came
                else:
                    kind = "" if isinstance(stopped, StageError) else f"{type(stopped).__name__}: "
                    raise StageError(f"{kind}{stopped}; {said}") from stopped
        # what the stage changed behind a link that has to stay is not put back, so that link is named too
        stays = sorted({*self._links_left(before, kept),
                        *(q for q in stay if any(p not in before and _under(p, [f"{q}/"]) for p in paths))})
        note = f"the stage moved or redirected {_names(stays)}, so the runner changed nothing through such a link"
        if lost:
            raise StageError(f"{note + ', and it' if stays else 'the runner'} could not put back what a person had in "
                             f"{self._kept(before, lost)}")
        if stays:
            raise StageError(f"{note}: a person puts it right")
        if unknown:
            raise StageError(f"the runner left {_names(unknown)} as it is: a junction leads there, to what was a "
                             "repository of its own, so nothing tells what is new in it")

    def _blob(self, text: bytes) -> str | None:
        """The id of a blob in which git now holds text, which nothing points to and no push sends, or None."""
        with (contextlib.suppress(OSError, StageError, subprocess.TimeoutExpired),  # git or the disk can have failed
              tempfile.TemporaryDirectory(prefix="ontofactory-kept-", ignore_cleanup_errors=True) as tmp):
            (file := Path(tmp, "text")).write_bytes(text)
            return self._git("hash-object", "-w", "--no-filters", "--", str(file))
        return None

    def _kept(self, before: _Snapshot, paths: Sequence[str]) -> str:
        """paths for an error, each with the command that prints what it had before the stage (_blob). Where those do
        not all fit in the stage evidence, one more blob lists them."""
        said = [f"{p} (git cat-file -p {blob} prints it)" if (blob := self._blob(before[p])) else p for p in paths]
        if len(", ".join(said)) > 1200 and (listed := self._blob("\n".join(said).encode(errors="replace"))):
            return f"{_names(paths)}; git cat-file -p {listed} lists each with the command that prints it"
        return _names(said, 1200)

    def _write_where_it_leads(self, before: _Snapshot, p: str) -> None:
        """Write p's text from before where a person's link on the way to it leads now, when that is still their file:
        the same path, in the checkout as it is now, or the same folder, which a stage can move and leave a link to,
        told by its inode. A link of the stage's goes first only when nothing else is reached through it: one on the
        way that leads to nothing or to an empty folder, or a file link in p's place."""
        q = next(q for q in (p, *map(str, PurePosixPath(p).parents)) if q in before.ends)  # the last is "."
        if not before.ends[q]:
            return  # Windows cannot tell where it led
        old, top = Path(before.ends[q]) / PurePosixPath(p).relative_to(q), Path(before.ends["."])
        here = Path(_end(self.repo, fold=False)) / old.relative_to(top) if old.is_relative_to(top) else old
        folder = next((f for f in old.parents if str(f) in before.inodes), None)  # the link's end, or what holds it

        def resolved(path: Path) -> Path:
            """path with the links to its folder followed, which Windows leaves in the path to a missing file."""
            return Path(_end(path.parent, fold=False) or path.parent) / path.name

        def theirs(file: Path) -> bool:
            return file == here or folder is not None and any(
                f / old.relative_to(folder) == file and _inode(f) == before.inodes[str(folder)] for f in file.parents)

        for link in reversed(old.parents):  # before.ends had each link followed, so a link here is a new one
            if _is_link(link) and (not link.exists() or link.is_dir() and not any(link.iterdir())):
                _remove(link)
        if _is_link(spot := resolved(old)) and theirs(spot):
            _remove(spot)
        if (end := _end(self.repo / p, fold=False)) and theirs(file := resolved(Path(end))):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(before[p])

    def _rule_files(self) -> tuple[dict[str, bytes | None], list[str]]:
        """Each .gitignore in the checkout by path, with its content, whether git sees it or not (None for a link,
        which git does not read), and the folders that could not be read, each ending in /. git opens .gitignore, so
        .GITIGNORE is one too where the disk ignores case, as on Windows. .git folders, links, junctions and nested
        repositories are not entered."""
        found: dict[str, bytes | None] = {}
        blind: list[str] = []
        # ponytail: walks the whole checkout, ignored folders too, since git lists no file that a rule hides
        for root, dirs, names in os.walk(self.repo, onerror=lambda exc: blind.append(exc.filename)):
            if Path(root) != self.repo and ".git" in (*dirs, *names):  # a nested repository
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d != ".git" and not _is_link(Path(root, d))]
            for name in names:
                if name == ".gitignore" or (name.lower() == ".gitignore" and ".gitignore" not in (*dirs, *names)
                                            and os.path.lexists(Path(root, ".gitignore"))):
                    rule = Path(root, name)
                    found[rule.relative_to(self.repo).as_posix()] = None if rule.is_symlink() else _read_bytes(rule)
        return found, [Path(b).relative_to(self.repo).as_posix() + "/" for b in blind if b]

    def _put_back_rules(self, before: Mapping[str, bytes | None], blind: Sequence[str]) -> None:
        """Give each .gitignore the content that `before` (_rule_files()) has, and remove each new one, so that git
        ignores what it ignored then. Else a file that a changed rule stopped hiding would look new to _undo and be
        removed, and one that a new rule hides would stay. New paths go first: on Windows a new spelling can name an
        old file. A link is removed, never written through, and one in the place of a folder above is an error, since
        nothing tells what else was in that folder. A .gitignore in the run record's folder, or in a folder that could
        not be read before (blind), stays as it is."""
        now, keep = self._rule_files()[0], [*blind, *self._record_paths()]
        for p in sorted(now.keys() - before.keys()):
            if not _under(p, keep):
                _remove(self.repo / p)
        for p, content in sorted(before.items()):
            if content is not None and now.get(p) != content and not _under(p, keep):
                if links := _links_to(self.repo, [PurePosixPath(p).parent.as_posix()]):
                    raise StageError(f"cannot put back {p}, because {links[0]} is a link now")
                _remove(target := self.repo / p)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)

    def _restore(self, before: dict, paths: list[str]) -> None:
        """Put each of paths back as the snapshot `before` has it, else as HEAD has it, else remove it. What is new goes
        first, all over the checkout: on Windows Cases.csv and cases.csv are one file, which removing the new name after
        writing the old one back would remove. A held-out link (_Link) comes back as the same link, before the paths
        behind it, but a junction cannot be made again. Nothing goes through a link that is new there or that ends
        somewhere else now (_at). The first error stops it, but a person's own files are still tried (_put_back_own)."""
        held = {p: was for p, was in before.items() if isinstance(was, _Link)}
        known = {os.path.normcase(p): was for p, was in held.items()}
        paths = [p for p in paths if p in held or os.path.normcase(p) not in known]  # not git's own spelling of one
        head = {p: self._git_proc("cat-file", "-t", f"HEAD:{p}").stdout.strip() for p in paths if p not in before}
        from_git = {p: [p] for p in head if head[p]}
        fresh: dict[str, set[str]] = {}  # what comes back with each folder
        changed = {*paths}  # what the caller asks for, while paths can get more here
        for p in [p for p in head if head[p] == "tree" or _is_link(self.repo / p)]:  # new in the place of a folder
            folder, link = f"{p.rstrip('/')}/", _is_link(self.repo / p)  # git lists a repository of its own as p/
            names = self._git_proc("ls-tree", "-r", "-z", "--name-only", f"HEAD:{p}").stdout.split("\0")
            files = {folder + name for name in names if name}
            # git also writes through a junction below a folder, so nothing goes behind one that has to stay
            above = {PurePosixPath(f).parent.as_posix() for f in files} if isinstance(before, _Snapshot) else ()
            stale = [f"{q}/" for q, state in self._changed_links(before, above) if state != "new"]
            fresh[p] = put = {q for q in files if not _under(f"{q}/", [*(f"{h}/" for h in held), *stale])}
            if put != files:  # one by one, else git puts a file or a folder in the place of such a link
                from_git[p] = sorted(put)
            # then what a person had there, which can read as before through a link to where the folder is now
            paths = sorted({*paths, *(q for q in before if q in put or link and _under(q, [folder]))})
        links = {p: held[p] for p in paths if p in held}
        ours, behind = [*self.config.tests.heldout_paths, *links], [f"{p}/" for p in links]
        below = [f"{q}/" for back in fresh.values() for q in back]  # only a link that is back leads to such a path
        at = partial(self._at, known, ours)
        had = {p: was.content if isinstance(was, _Link) else was for p, was in before.items()}
        contents = {*had.values()}
        moved: dict[bytes | None, str] = {}  # by content that a person had, the new name that a stage gave it

        def theirs(p: str) -> bool:
            """The link at p is the one that was there before the stage, which never goes."""
            return isinstance(before, _Snapshot) and _is_link(self.repo / p) and not self._link_state(before, p)

        def take_away(p: str) -> None:
            if p in before:  # what a person had deleted, when it is in the way of a link
                goes = before[p] is None and _under(p, behind)
            else:  # what is new
                goes = head[p] != "blob"
            # git lists the files behind a junction and never the junction, so one in the place of p is new
            if (goes or p not in links and (_way(self.repo / p) or ("", ""))[1] == "junction") and not theirs(p):
                if (content := _state_bytes(self.repo / p)) in contents:
                    moved[content] = p
                _remove(at(p))

        def empty(p: str) -> None:
            if not _is_link(self.repo / p):
                _remove_folders(at(p))

        def make_room(folder: str) -> None:
            """Remove what git has just brought back with folder in the way of what a person had: what is above it, and
            in the place of a file a folder, or a link that reads otherwise."""
            for p in [p for p in paths if before.get(p) is not None and _under(p, [f"{folder.rstrip('/')}/"])]:
                was, place = before[p], self.repo / p
                way = [q for q in fresh[folder] if _under(p, [f"{q}/"])]
                if isinstance(was, bytes) and _read_bytes(place) != was and (_is_link(place) or place.is_dir()):
                    way += [q for q in fresh[folder] if _under(q, [p])]
                for q in way:
                    _remove(self.repo / q)
                if way:
                    empty(p)

        def put_back(p: str) -> None:
            was = before.get(p)
            if p in head:
                for q in from_git.get(p, ()):
                    self._unlink_stage_links(before, q)  # git writes through a junction
                    at(q)
                    # q as written, never a pattern (z[1].txt also matches z1.txt). The flag, not :(literal): with a
                    # Bend lease _git_proc already passes it, and git then takes :(literal) as part of the name.
                    self._git("--literal-pathspecs", "checkout", "HEAD", "--", q)
                if p in fresh:
                    make_room(p)
            # a person had deleted it. None can also mean a link, which stays: their own behind a link that is back, and
            # one that came back with its folder, when the stage had changed only the folder
            elif was is None and not _under(p, [*behind, *below]):
                # what is not there went under another name, and nothing has to stop here
                if os.path.lexists(self.repo / p) and (p in changed or not _is_link(self.repo / p)):
                    self._unlink_stage_links(before, p)  # else this goes through one that the stage put above p
                    if not theirs(p):
                        _remove(at(p))
            elif p in links and was.way != _way(self.repo / p):
                link, (leads_to, kind) = at(p), was.way
                if kind == "junction":
                    raise StageError(f"cannot make the junction {p} again")
                _remove(link)
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(leads_to, target_is_directory=kind == "folder")
            elif isinstance(was, bytes) and _read_bytes(self.repo / p) != was:  # a person's edit from before the stage
                # else it goes through a link that git has and that came back with its folder
                if _is_link(self.repo / p) and any(_under(q, [p]) for back in fresh.values() for q in back):
                    _remove(at(p))
                self._unlink_stage_links(before, p)
                at(p, write=True).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / p).write_bytes(was)

        def fill(p: str) -> None:
            if (content := links[p].content) is not None and _read_bytes(self.repo / p) != content:
                if _end(self.repo / p) != links[p].end:
                    raise StageError(f"the link {p} ends somewhere else now, so its file stays as it is")
                (self.repo / p).write_bytes(content)

        steps = ((partial(self._clear_way, known), links),  # first, since the paths behind another link look new
                 (take_away, paths),
                 (empty, links),  # a folder in a link's place, before Windows gives a link that leads there its kind
                 (put_back, sorted(paths, key=lambda p: p in links or 2 * _under(p, behind))),  # a link, then behind it
                 (fill, links))  # after that, since what a link leads to may be back by now
        try:
            for step, some in steps:
                for p in some:
                    step(p)
        except (OSError, StageError):
            self._put_back_own(before, paths)
            lost = {was for p, was in had.items() if _state_bytes(self.repo / p) != was}
            for content in moved.keys() & lost:  # its place is taken, so it stays under its new name if that is free
                if not os.path.lexists(self.repo / moved[content]):
                    self._put_back_own({moved[content]: content}, [moved[content]])
            raise

    def _put_back_own(self, before: Mapping[str, bytes | _Link | None], paths: Iterable[str]) -> None:
        """After an error, give each of a person's own files among paths its content back all the same: a stage can have
        changed or renamed the file, and then only before has the content. It goes where the file was, which for one
        behind a held-out link (_Link) is where that link led, else to its path in the checkout, but never through a
        link that is on the way there now. A folder in its place goes when no file or link is in it or below it. A file
        that still reads as before stays as it is."""
        top = _end(self.repo)
        ends = {".": top} | {os.path.normcase(p): was.end for p, was in before.items() if isinstance(was, _Link)}
        for p in map(PurePosixPath, paths):
            was = before.get(p.as_posix())
            content = was.content if isinstance(was, _Link) else was
            link = next(q for q in (p, *p.parents) if os.path.normcase(q) in ends)
            for file in (Path(ends[os.path.normcase(link)], p.relative_to(link)), Path(top, p)):
                if content is None or _state_bytes(self.repo / p) == content:
                    break
                if _end(file) == os.path.normcase(file):
                    with contextlib.suppress(OSError):
                        if _read_bytes(file) != content:
                            _remove_folders(file)
                            file.parent.mkdir(parents=True, exist_ok=True)
                            file.write_bytes(content)
                        break

    def _links_on_the_way(self, links: Mapping[str, object], p: str,
                          back: Iterable[str] = ()) -> Iterator[tuple[str, _Link | None]]:
        """Each link above p or in its place, the outermost first, with its _Link in links, or None. links has
        os.path.normcase of each path, since git and the config may spell a folder apart. What is behind a link below a
        path of [tests] heldout_paths is not held out, so no link there is in links (_held_out_files), and this ends at
        such a link. It goes on to another of heldout_paths behind that link, and behind one of `back`: a link that
        comes back now shows links that nothing has looked at."""
        held, back = [path.rstrip("/") for path in self.config.tests.heldout_paths], {*map(os.path.normcase, back)}
        last = None
        for q in _links_to(self.repo, [p]):
            if last and not any(_under(h, [last]) and (_under(h, [q]) or _under(q, [h])) for h in held):
                return
            was = links.get(os.path.normcase(q))
            yield q, was if isinstance(was, _Link) else None
            if isinstance(was, _Link) and _under(q, [f"{h}/" for h in held]) and os.path.normcase(q) not in back:
                last = q

    def _clear_way(self, links: Mapping[str, object], p: str) -> None:
        """Remove each link above p or in its place that is new or leads elsewhere than its _Link in links says."""
        for q, was in self._links_on_the_way(links, p):
            if was is None or was.way != _way(self.repo / q):
                _remove(self._at(links, (), q))

    def _at(self, links: Mapping[str, object], ours: Iterable[str], p: str, write: bool = False) -> Path:
        """p in the checkout, to remove it or, with write, to write it. An error when a link above it ends somewhere
        else than its _Link in links says, since a person's own file can be there. For p under one of the paths ours,
        also when a link above it, or for a write one in its place, is not in links."""
        for q, was in self._links_on_the_way(links, p, ours):
            if q == p and not write:  # a link goes, never what it leads to
                break
            if was is None and _under(p, ours):
                raise StageError(f"the link {q} is new, so {p} stays as it is")
            if was is not None and was.end != _end(self.repo / q):
                raise StageError(f"the link {q} ends somewhere else now, so {p} stays as it is")
        return self.repo / p

    def _cards_bytes(self, item: Item) -> bytes | None:
        return _read_bytes(self._spec_dir(item) / CARDS_FILE)

    def _guard_cards(self, item: Item, who: str, before: bytes | None,
                     snapshot: _Snapshot) -> tuple[list[int], list[int]]:
        """Existing cards must come out of an agent stage exactly as they went in (else the file is
        restored and the stage fails); answers and approvers on new cards are emptied, because only
        a person answers a card. snapshot is the checkout from before the stage. Returns (new card numbers, numbers
        whose answers were emptied)."""
        from ..pdd.intent import clear_answers, parse_cards

        path = self._spec_dir(item) / CARDS_FILE
        # first, since a link that the stage made can pass the path guard, and this writes the cards
        self._unlink_stage_links(snapshot, f"{self._spec_rel(item)}/{CARDS_FILE}")
        after_raw = _read_bytes(path)
        after_text = after_raw.decode("utf-8-sig", errors="replace") if after_raw is not None else ""
        old = parse_cards(before.decode("utf-8-sig", errors="replace") if before is not None else "")
        new = parse_cards(after_text)
        old_keys = {(c.number, _card_sig(c)) for c in old}  # a renumbered card counts as removed
        new_keys = {(c.number, _card_sig(c)) for c in new}
        lost = sorted({c.number for c in old if (c.number, _card_sig(c)) not in new_keys})
        if lost:
            if before is None:
                _remove(path)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)  # an agent can delete the whole folder
                path.write_bytes(before)
            raise StageError(f"the {who} removed or changed decision card(s) {_cards(lost)}; existing cards stay "
                             f"exactly as they are, so {CARDS_FILE} was restored")
        fresh = [i for i, c in enumerate(new) if (c.number, _card_sig(c)) not in old_keys]
        filled = [i for i in fresh if new[i].answer.strip() or new[i].approved_by.strip()]
        if filled:
            path.write_text(clear_answers(after_text, set(filled)), encoding="utf-8", newline="\n")
        return [new[i].number for i in fresh], [new[i].number for i in filled]

    # ------------------------------------------------------------ helpers
    def _now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    def _save(self, item: Item) -> None:
        item.metrics = item_metrics(item)
        save_items(self.record_path, [item], repo=self.config.project.github or self.config.project.name)

    def _log_gh(self, item: Item, stage: str) -> None:
        """Append the gh calls made since the last flush to factory-runs/<item>.gh.jsonl."""
        calls = getattr(self.github, "calls", None)
        if not isinstance(calls, list) or len(calls) <= self._gh_logged:
            return
        path = self.record_path.parent / f"{item.id}.gh.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as log:
            for call in calls[self._gh_logged:]:
                log.write(json.dumps({"stage": stage, "call": call}, default=str, ensure_ascii=False) + "\n")
        self._gh_logged = len(calls)

    # ------------------------------------------------------------ the factory log
    def _ready(self, item_id=None) -> None:
        """Before anything happens: refuse an ontofactory tree with uncommitted changes or a moved HEAD, and
        retry pending statuses. Qualification can continue locally while an object awaits operator publication."""
        from ..engine.github import GhError
        from .bend_release import check_delivery_enrollment, profile_on_resume
        from .bend_state import status_only_log

        self._factory_commit()
        journal = {}
        if item_id is not None and self._bend_lease is not None:
            journal = self._bend_lease.delivery_checkpoint()
            if journal.get("revoking") or (journal.get("attempt") and not journal.get("merged")):
                # Neither a failed log anchor nor a failed candidate checkout can strand this ticket.
                check_delivery_enrollment(self, item_id, journal)
        if profile := profile_on_resume(self, journal):
            status_only_log(self.repo, profile.item, self._bend_lease, remember=True)
        try:
            self._anchor()
        except (StageError, GhError) as exc:  # a refusal like the others here, which cli.main reports
            raise ValueError(f"the factory log's pending statuses could not be posted: {exc}") from exc

    def _factory_commit(self) -> str:
        """The commit this runner started from, after checking the checkout still has it, with nothing uncommitted."""
        now = _default_commit()
        if now != self.commit:
            raise ValueError(f"the ontofactory checkout moved from {self.commit[:12]} to {now[:12]} while this runner "
                             "ran, so no later line can name the code that runs: start a new run")
        return self.commit

    def _lines(self, item_id: str) -> list[dict]:
        return [rec for rec, _ in attempts.read(self.log_path) if rec["item"] == item_id]

    def _unlogged_pushes(self, item: Item) -> None:
        """Refuse an item that pushed to factory/<item> before it had a line: GitHub keeps those pushes
        and the log cannot, so the mission gate's check 2 would never pass for the item. Seen from this
        clone (a PR, or a remote-tracking branch), so a push this clone never fetched goes unnoticed."""
        if self._lines(item.id):
            return
        ref = f"refs/remotes/origin/factory/{item.id}"
        if item.pr_url or self._git_proc("rev-parse", "--verify", "--quiet", ref).returncode == 0:
            raise ValueError(f"{item.id} pushed to factory/{item.id} before the factory log had a line for it: "
                             "run the work under a new item id")

    def _record(self, item: Item, gh_stage: str, kind: str, **fields) -> None:
        """A line that goes with a lifecycle.json change: append it, save the record, then post the
        line's status. The record is saved even when GitHub refuses, so it agrees with the log, and
        the next run posts what is missing before its first stage."""
        self._append(item, kind, **fields)
        self._save(item)
        try:
            self._anchor()
        finally:
            self._log_gh(item, gh_stage)

    def _log(self, item: Item, kind: str, **fields) -> None:
        """A line inside a stage (decision, agent call, human action, push, CI round), posted at once."""
        self._append(item, kind, **fields)
        self._anchor()

    def _append(self, item: Item, kind: str, **fields) -> dict:
        """Append one line and return it. Its commit (sha) is the route base on a route line, the head on a line
        that has one, else the item's previous line's, else the base the item's branch starts from (_sha)."""
        lines = attempts.read(self.log_path)
        if self._tail is not None and (lines[-1][1] if lines else None) != self._tail:
            raise ValueError(f"{self.log_path} changed since this runner last wrote it: refusing to append")
        sha = (fields.get("head") or (fields.get("base") if fields.get("rule") == "route" else None)
               or self._sha(item, lines))
        line = {"ts": self._now(), "item": item.id, "sha": sha, "kind": kind,
                "ontofactory_commit": self._factory_commit(), **fields}
        rec, self._tail = attempts.append(self.log_path, line, lines)
        return rec

    def _sha(self, item: Item, lines: list[tuple[dict, str]]) -> str:
        """The commit of the item's next line that names no head and is no route line, such as an agent line: the
        item's previous line's, else the base the item's branch starts from."""
        return next((r["sha"] for r, _ in reversed(lines) if r["item"] == item.id), None) or self._base(item)

    def _deployment(self, item: Item, role: str) -> str | None:
        """The model an agent call in this role asks for, picked as `replay --agents` recomputes its line: the role's
        model ([engine] models, else model) in the config of the commit the line names, never the working tree's, as
        routing reads the base's. The agents cannot change that config: .ontofactory/ is protected."""
        sha = self._sha(item, attempts.read(self.log_path))
        with tempfile.TemporaryDirectory(prefix="ontofactory-config-", ignore_cleanup_errors=True) as tmp:
            return Inputs(self.repo, tmp).config_at(sha).engine.model_for(role)

    def _anchor(self) -> None:
        """Post the ontofactory/log/<item> status of every line not yet anchored, oldest first: the
        line's sha256 on the line's commit. ANCHORED_FILE holds the last posted line's sha256. A fix line's
        commit must be present too. Qualification logs wait for publication instead of transferring Git objects."""
        from ..config import bend_release_policy
        from ..engine.github import GitHub
        from .bend_release import require_binding, require_private_pilot
        from .bend_state import log_owners, log_policy
        from .bend_transport import log_boundary
        from ..pdd.bend_manifest import enrolled_items

        lines = attempts.read(self.log_path)
        mark = self.log_path.with_name(ANCHORED_FILE)
        done = mark.read_text(encoding="utf-8").strip() if mark.is_file() else ""
        digests = [digest for _, digest in lines]
        pending = lines[digests.index(done) + 1 if done in digests else 0:]
        if not pending:
            return
        # end(), assign_lane() and incident handling can retry a log outside run()'s item lease.
        policy = self._bend_transport_policy or bend_release_policy(self.repo)
        if policy is not None:
            if isinstance(self.github, GitHub):
                self.github.bind_checkout(self.repo)
            require_binding(self, policy)
            require_private_pilot(self.github, policy)
        named, pins = {}, {}
        for rec, _ in lines:
            for key in ("sha", "commit", "tested_commit"):
                if rec.get(key):
                    named.setdefault(rec["item"], set()).add(rec[key])
            if rec.get("rule") == attempts.BEND_VERIFICATION:
                pins.setdefault(rec["item"], set()).add(rec.get("gate_sha256"))

        known = named.keys() | enrolled_items(self.repo, self.config.pdd)
        if self._bend_lease is not None:
            known.add(self._bend_lease._item)
        guarded, owners = set(), set()
        for owner, indexed in log_owners(self.repo, known, self._bend_lease).items():
            restricted, archived = log_policy(self.repo, owner, self._bend_lease, pins.get(owner, ()), indexed=indexed)
            if restricted or indexed:
                guarded.update(indexed | archived | named.get(owner, set()))
                owners.add(owner)
        on_remote = cache(self._remote_log_commit)

        @cache
        def boundary(sha):
            return log_boundary(self.repo, sha, guarded)

        def published(item, sha):
            return any(on_remote(i, sha) for i in dict.fromkeys((item, *sorted(owners))))

        for rec, digest in pending:
            item, status_only = rec["item"], False
            objects = [rec["sha"]]
            if rec["kind"] == "agent" and rec.get("role") == "fix" and rec.get("commit"):
                objects.append(rec["commit"])
            for sha in objects:
                if not guarded:
                    self._publish(item, sha, policy)
                else:
                    status_only = True
                    if published(item, sha):
                        continue
                    shared = None if sha in guarded else boundary(sha)
                    if (shared is None or sha in shared or not all(published(item, p) for p in shared)
                            or not self._push_log_to_confirmed_repo(item, sha, policy)):
                        return  # Preserve the ordered suffix. Uncertain history never falls back to a push.
            self.github.status(rec["sha"], f"ontofactory/log/{item}", digest,
                               **({"github_com": True} if status_only or policy is not None else {}))
            mark.write_text(digest + "\n", encoding="utf-8")

    def _push_log_to_confirmed_repo(self, item, sha, policy):
        """Only for reference work sharing already-published ancestry. Do not send it to a different origin."""
        from .bend_state import _read_git
        from .bend_transport import _origin, push_log

        repository = self.config.project.github
        if not repository or repository != getattr(self.github, "repo", None):
            return False
        if policy is not None:
            if policy.repository != repository:
                return False
        else:
            url, protocol = _origin(repository)
            # Even without a lease, only the private push may use the operator's sign-in.
            try:
                destinations = _read_git(self.repo, "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
                                         "-c", "credential.helper=", "remote", "get-url", "--push", "--all", "origin")
            except (ValueError, OSError):
                return False
            canonical = url.encode()
            allowed = (canonical, canonical.removesuffix(b".git")) if protocol == "https" else (canonical,)
            rows = destinations.splitlines()
            if len(rows) != 1 or rows[0] not in allowed:
                return False
        legacy = policy is None and not self.config.project.github_app
        push_log(self.repo, repository, self.github, item, sha, legacy=legacy)
        return True

    def _remote_log_commit(self, item: str, sha: str) -> bool:
        from ..config import bend_release_policy
        from ..engine.github import GitHub
        from .bend_release import require_binding

        if isinstance(self.github, GitHub):
            self.github.bind_checkout(self.repo)
        if policy := bend_release_policy(self.repo):
            require_binding(self, policy)
        if not self.config.project.github or self.config.project.github != getattr(self.github, "repo", None):
            return False
        return any(self.github.branch_contains(ref, sha) is True
                   for ref in (self.config.project.default_branch, f"factory/{item}"))

    def _publish(self, item_id: str, sha: str, policy) -> None:
        """GitHub takes a status only on a commit it has. A commit no remote branch holds (a head that
        verify checked but did not push) goes to refs/ontofactory/<item>/<sha>, which starts no
        workflow and opens no PR round."""
        if sha not in self._published:
            if not self._git("branch", "-r", "--contains", sha):
                if policy is not None:
                    from .bend_transport import push_log
                    push_log(self.repo, policy.repository, self.github, item_id, sha)
                else:
                    self._push(f"{sha}:refs/ontofactory/{item_id}/{sha}")
            self._published.add(sha)

    def _base(self, item: Item) -> str:
        """The commit factory/<item> starts from: the default branch now, or where the branch left it."""
        default = self.config.project.default_branch
        branch = f"refs/heads/factory/{item.id}"
        if self._git_proc("rev-parse", "--verify", "--quiet", branch).returncode == 0:
            return self._git("merge-base", default, branch)
        return self._git("rev-parse", "--verify", f"{default}^{{commit}}")

    def _route_line(self, item: Item, wi: WorkItem, decision: object, text: str, base: str, **read) -> None:
        """The route decision with what replay needs: the issue text as the router read it (CRLF as LF,
        factory labels left out), the base, the probabilities, the router's provenance, and the digest of the
        upstream snapshot (read). A decision that asked Decision-1.1 is a line of backend md, whose provenance holds
        the reply and the state's digest that replay recomputes it from."""
        from ontofactory.router.policy import lane_source

        r, prov = item.route, dict(getattr(decision, "provenance", None) or {})
        backend = "md" if "md" in prov else getattr(decision.answers.get("lane"), "backend", r["backend"])
        self._log(item, "decision", rule="route", verdict=r["lane"], acted=True,
                  rule_version=prov.pop("rule_version", None), issue=_number(wi.issue_url), base=base,
                  backend={"md1": "md"}.get(backend, backend), lane_source=lane_source(decision),
                  issue_text=text, issue_sha256=attempts.sha256(text), work_type=r["work_type"],
                  load_graph=r["load_graph"], abstained=r["abstained"], probabilities=r["probabilities"],
                  reasons=list(getattr(decision, "reasons", [])), **read, **prov)

    def _route_lines(self, item_id: str) -> list[dict]:
        return [rec for rec in self._lines(item_id) if rec["kind"] == "decision" and rec.get("rule") == "route"]

    def _planned(self, item_id: str) -> bool:
        return any(rec["kind"] == "stage" and rec["stage"] == "plan" for rec in self._lines(item_id))

    def _pinned_upstream(self) -> str | None:
        """The digest of .ontofactory/upstream/ (None without one). Replay reads the snapshot as it is when it
        runs, so once a route line recorded a digest, no item routes against a different snapshot. A snapshot that
        holds a link is refused: the digest counts regular files only, and the mission gate copies the snapshot with
        shutil.copytree, which fails on a link that points nowhere."""
        if links := _links(self.repo.joinpath(*UPSTREAM)):
            shown = ", ".join(f".ontofactory/upstream/{p}" for p in links[:5]) + (
                f" and {len(links) - 5} more" if len(links) > 5 else "")
            raise StageError(f".ontofactory/upstream/ holds links ({shown}): the snapshot digest counts regular files "
                             "only and the mission gate's copy of the snapshot fails on a link that points nowhere, so "
                             "remove them, or put what they point to in their place, before any item routes")
        now = upstream_digest(self.repo)
        for rec, _ in attempts.read(self.log_path):
            if rec.get("rule") == "route" and "upstream_sha256" in rec and rec["upstream_sha256"] != now:
                raise StageError(f".ontofactory/upstream/ is not the snapshot line {rec['seq']} routed against "
                                 f"({str(rec['upstream_sha256'])[:12]}, now {str(now)[:12]}), and every route line "
                                 "replays against the snapshot as it is: restore it")
        return now

    def _agent_line(self, item: Item, role: str, brief: str, result: object, **extra) -> None:
        """One agent call, appended (its caller posts the status), as mission gate version 2 reads it: the four token
        counts and the cost_usd of the call's last accounting record, the model ids (as parsed, so drift shows in
        checks 7 and 8) and the Claude Code version its events report, its raw events kept under factory-runs/events/
        byte for byte and hashed, digests of the prompt templates and of the brief and impact text it got, and the
        reply's RESULT line (what replay recomputes an agent-escalation line from). deployment is the model the call
        asked for, the one its role names in the config of the line's commit (_deployment), which `replay --agents`
        recomputes. engine_env_sha256, foundry_resource and azure_tenant ride along for the pilot driver, and survivors
        names what the engine killed or found still running after the call; the gate reads none of them. A call that
        is not counted (metrics.counted: a refusal, a start failure, a call cut off before its first accounting
        record, an engine that kept no events) is a failed call: an error, none of the counts and the events that
        arrived, so it is counted as unmetered and never as a call with a null. A counted call that stopped badly
        after its record (a turn cap, a budget stop, a timeout or a crash) keeps its counts, its error under detail."""
        raw, events, digest = getattr(result, "events", None), None, None
        if isinstance(raw, bytes) and raw:  # stored as they arrived, so the gate hashes and reads the same bytes
            digest = attempts.sha256(raw)
            path = (self.log_path.parent / EVENTS_DIR / item.id / f"{digest[:16]}.jsonl").resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            events = path.relative_to(self.repo).as_posix() if path.is_relative_to(self.repo) else path.as_posix()
        if counted(result):
            fields = {"tokens": {k: result.usage[k] for k in attempts.TOKENS}, "cost_usd": result.cost_usd,
                      "model": getattr(result, "model", None), "claude_cli": getattr(result, "cli", None)}
            if not getattr(result, "ok", True):
                fields["detail"] = getattr(result, "error", None)
        else:
            fields = {**dict.fromkeys(("tokens", "cost_usd", "model", "claude_cli")),
                      "error": getattr(result, "error", None) or NOT_COUNTED}
        asked = (item.id, role)  # a call's line comes before the next call in its role (_planning, _fix)
        rec = self._append(item, "agent", stage=self._stage, role=role, **fields, events=events, events_sha256=digest,
                           prompts_sha256=attempts.dir_digest(self.prompts_dir), brief_sha256=attempts.sha256(brief),
                           deployment=self._asked.pop(asked) if asked in self._asked else self._deployment(item, role),
                           duration_s=round(getattr(result, "duration_s", None) or 0.0, 3),
                           result=_result_line(getattr(result, "text", None) or ""),
                           engine_env_sha256=getattr(result, "env_sha256", None),
                           foundry_resource=getattr(result, "foundry_resource", None),
                           azure_tenant=getattr(result, "azure_tenant", None),
                           survivors=list(getattr(result, "survivors", None) or []), **extra)
        if self._stop is not None and self._stop[0] is result and not self._stopped:
            self._stopped = f"systemic: line {rec['seq']} ({role}): {self._stop[1]}"

    def _person(self, kind: str | None, minutes: float) -> dict:
        """approver_kind and active_minutes of a human line. The sandbox approver ([approval] approver)
        is simulated, and so is every approval made in its sandbox unless the caller says who answered.
        Refuses a kind other than person, simulated or agent and a negative or missing time."""
        kind = kind or ("simulated" if self.config.approval.approver else "person")
        if kind not in attempts.APPROVER_KINDS:
            raise ValueError(f"approver_kind must be one of {', '.join(attempts.APPROVER_KINDS)}, not {kind!r}")
        if not attempts.number(minutes) or minutes < 0:
            raise ValueError(f"active_minutes must be a number of minutes, 0 or more, not {minutes!r}")
        return {"approver_kind": kind, "active_minutes": minutes}

    def _log_files(self) -> list[str]:
        """The log, its anchor mark and the kept events, relative to the repo when inside it (never committed)."""
        try:
            folder = self.log_path.resolve().parent.relative_to(self.repo).as_posix()
        except ValueError:
            return []
        prefix = "" if folder == "." else f"{folder}/"
        return [f"{prefix}{LOG_FILE}", f"{prefix}{ANCHORED_FILE}", f"{prefix}{EVENTS_DIR}/"]

    def _issue_url(self, issue: int | str) -> str:
        ref = str(issue).lstrip("#")
        if ref.startswith(("http://", "https://")):
            return ref
        if not self.config.project.github:
            raise ValueError("[project] github is not set: give the issue as a URL")
        return f"https://github.com/{self.config.project.github}/issues/{ref}"

    def _work_item(self, item: Item, refresh: bool = False) -> WorkItem:
        if refresh or item.id not in self._issues:
            data = self.github.issue_view(item.issue_url)
            labels = [x if isinstance(x, str) else x.get("name", "") for x in data.get("labels") or []]
            self._issues[item.id] = WorkItem(item.id, data.get("title", ""), data.get("body") or "", labels,
                                             data.get("url") or item.issue_url)
        return self._issues[item.id]

    def _lane(self, item: Item) -> str:
        return (item.route or {}).get("lane") or "proof"  # unrouted: the strictest lane

    def _view(self, item: Item) -> tuple:
        if item.id not in self._views:
            self._views[item.id] = self.ontology_fn(self._work_item(item))
        return self._views[item.id]

    def _refresh_view(self, item: Item) -> None:
        self._views.pop(item.id, None)
        getattr(self.ontology_fn, "refresh", lambda: None)()

    def _values(self, item: Item) -> dict:
        """Prompt values shared by every template (engine/prompts/*.md placeholders). The impact text goes to every
        agent whose template has its slot, the fix agent's included: no routing question decides it since phase 2.
        Only while [rules] brief-impact is in block mode: otherwise no agent gets the brief or the impact text."""
        _, brief, impact = self._view(item) if self.config.mode("brief-impact") == "block" else (None, "", "")
        item.metrics["brief_tokens"] = math.ceil(len(brief) / 4)  # the brief.py estimate: chars / 4
        item.metrics["impact_tokens"] = math.ceil(len(impact) / 4)
        conventions = self.repo / CONVENTIONS_FILE
        rules = conventions.read_text(encoding="utf-8") if conventions.is_file() else NO_CONVENTIONS
        return {
            **self._words,  # the adapter's words fill the prompts' framework passages (adapters.words)
            "item_id": item.id,
            "issue_title": _quoted(item.title),
            "ontology_brief": brief,
            "impact": impact,
            "check_findings": "",  # the fix agent's, when a block-mode check rule or the diff reviewer acted
            "fail_to_pass": "",  # the fix agent's, when no test fails on the base and passes on the branch
            "test_command": self._test_command_note(),  # the implement, implement_test and fix agents'
            "repo_conventions": rules.rstrip() + "\n\n" + self._protected_note(item),
        }

    def _test_command_note(self) -> str:
        """The command verify runs for the repository tests, and whether the code agents' Bash rules (AGENT_FORMS) let
        them run it inside their own call. In the agent cell they run it with the cell's Python, not verify's. On the
        host the default's `python` is the first one on PATH, and verify runs the default with sys.executable."""
        shown = self._suite_shown()
        said = f"Verify runs the repository tests with `{shown}`."
        if not any(shown == form or shown.startswith(form + " ") for form in AGENT_FORMS):
            return (f"{said} Your Bash rules do not allow that command, so you cannot run it here. Run the tests it "
                    "covers with `python -m pytest <args>` where they can run.")
        if self.config.engine.cell:
            return (f"{said} You can run it in the agent cell, but the cell's Python is not the one verify uses: it "
                    "has only pytest and its dependencies.")
        if not self.config.tests.command:
            return (f"{said} You can run it, but your `python` comes from PATH and may not be the Python that verify "
                    "uses.")
        return f"{said} You can run that command as written."

    def _protected_note(self, item: Item) -> str:
        """The paths the path guard refuses for code stages, stated up front so a plan does not schedule
        work there (2026-11-26: the LFS-3 plan scheduled an edit to the protected smoke harness). Paths under [tests]
        heldout_paths are left out: prompts name no held-out path, and the guard still refuses them (#60)."""
        held_out = self.config.tests.heldout_paths
        paths = ", ".join(f"`{p}`" for p in self._code_rules(item)["forbidden"]
                          if not _under(p.rstrip("/") + "/", held_out))
        return (f"Paths agents may not change in implement or fix (the runner restores them and fails the "
                f"stage): {paths}. If the work needs a change there, do not plan or make it: say that a person "
                f"must change that path, and why.")

    def _fix_values(self, item: Item, proof: Proof) -> dict:
        untested = [f"{x} (untested: no mutant changed the target's behaviour)" for x in proof.untested]
        return {**self._values(item),
                "counterexamples": "\n".join(proof.refuted), "surviving_mutants": "\n".join(proof.survivors),
                "failing_tests": "\n".join(proof.failed_tests),
                "uncovered_requirements": "\n".join([*proof.uncovered, *proof.spec_problems]),
                "vacuous_clauses": "\n".join([*proof.vacuous, *untested])}

    def _render(self, name: str, values: dict, required: Sequence[str] = ("ontology_brief",)) -> tuple[str, str]:
        return render_template(name, values, required, self.prompts_dir)

    def _call(self, item: Item, prompt: str, tools: list[str], role: str):
        """One agent call, on the model its role names (_deployment), counted in the item's metrics.
        Its log line is written once the stage's guards ran (_settle), or after the fix attempt's commit (_fix).
        Refused, starting nothing, once a call stopped the run (whatever the caller does next), once the item's calls
        cost the spend ceiling by Claude Code's estimates, and as systemic when the git files _git_state reads differ
        from what run() found. A call that is not counted, whose raw events hold a credential shape or a Gitea role
        token, at whose end the digest file gives no digest while [crew] repository is set, or during which one of
        those files changed stops the run (_stop): no later agent call starts, and the stage fails as systemic once
        the call's line is written. The scan for a role token uses each digest that this runner read from the digest
        file (_gitea_now): before each call and after it, and in _gitea_ready while [crew] repository is set."""
        if self._stop is not None:
            raise StageError(self._stopped or self._stop[1])
        if STOP_FILE.exists():
            raise Paused(f"refused: STOP is set ({STOP_FILE.name} in the operator's .ontofactory folder), so no "
                         "agent call starts")
        spent = item.metrics.get("agent_cost_usd", 0.0)
        # ponytail: a run that crosses midnight UTC counts its spend on the day it started, so it stops early, not late
        day, logged, at_start = self._day
        today = max(logged + spent - at_start, self._metered(day))
        if (cap := self.config.engine.day_cap_usd) and today >= cap:
            raise Paused(f"refused: the agent calls of {day} (UTC) cost {today:.4f} USD by Claude Code's estimates "
                         f"or, in the agent cell, the model gateway's meter, the day cap of {cap:g} USD ([engine] "
                         "day_cap_usd), so no agent call starts")
        if spent >= self.spend_ceiling_usd:
            raise StageError(f"refused: {item.id}'s agent calls cost {spent:.4f} USD by Claude Code's estimates, the "
                             f"per-run ceiling of {self.spend_ceiling_usd:g} USD, so no further agent call starts")
        git_before = self._git_state()
        if moved := _changed(self._git_seen, git_before):  # agent-written code ran outside a call: prove, the tests
            self._stop = (None, f"systemic: {_git_moved(moved, 'outside any agent call since the run started')}")
            raise StageError(self._stop[1])
        tree_before = self._git_tree() if self.config.engine.cell else None
        self._gitea_now()  # before the call: one that changes the digest file hides no token of the file as it was
        model = self._asked[item.id, role] = self._deployment(item, role)
        result = self.engine.run(prompt, cwd=str(self.repo), allowed_tools=tools,
                                 max_turns=self.config.engine.max_turns, timeout=self.timeout_s, model=model)
        add_engine_result(item.metrics, result)
        git_after, why = self._git_state(), []
        digests = self._gitea_now()  # with [crew] repository empty too: the digest of a new token counts
        # the two reasons that say what to do with a secret come first and are short: the command line cuts a stage's
        # evidence that has more than 300 characters, and it must print both behind the start of a stop. A later reason
        # can lose its end there, and so can these two where _verify puts its note on held-out files before the stop
        if gitea_token_seen(getattr(result, "events", None), self._gitea_known):
            why.append("its raw events hold a Gitea role token: delete the role token files and run "
                       "tools/gitea_setup.py before anything else runs")
        if kinds := credential_shapes(getattr(result, "events", None)):
            why.append(f"its raw events hold a {', '.join(kinds)} credential shape: rotate the secret before anything "
                       "else runs")
        if not counted(result):
            why.append(f"the call was not counted ({getattr(result, 'error', None) or NOT_COUNTED}), so no later "
                       "call starts: a lost sign-in or network would fail it the same way")
        if self.config.crew.repository and not digests:
            why.append(f"[crew] repository is set and {gitea_digests().name} in the operator's .ontofactory/gitea "
                       "folder is missing or gives no digest at the end of this call, so its scan for a Gitea role "
                       "token had only earlier digests: run tools/gitea_setup.py before anything else runs")
        if changed := _changed(git_before, git_after):
            why.append(_git_moved(changed, "during the call"))
        if tree_before is not None and (tampered := [p for p in _changed(tree_before, self._git_tree())
                                                     if p not in changed]):
            why.append(f".git changed during the call ({', '.join(tampered)}), though the agent cell works on a copy "
                       "with no .git: something reached the checkout's .git, so the clone's history or index may be "
                       "altered; compare the clone with origin first")
        if why and self._stop is None:
            self._stop = (result, "; ".join(why))
        return result

    def _git_state(self) -> dict[str, bytes | None]:
        """The files that tell a later git, run by a person, which config and hooks to use (module docstring, "A call
        that stops the run"). That git executes a hook, or an fsmonitor in config; the runner's own git disables both
        (_git_proc). A commondir or a .git file sends git to the folder it names. The common folder is asked for once
        per run, so a pointer file rewritten later cannot move what this reads. Its files are named from the folder
        that holds it, so .git/hooks/post-checkout is the main clone's in a linked worktree. A reply that names no
        folder refuses the run, since nothing read there could change. So does a checkout whose own git folder is
        neither the common folder nor one under its worktrees/: the commondir there, which names the common folder,
        would go unwatched. So does GIT_DIR in the factory's environment. Outside a Bend lease the runner's git follows
        it and a person's git does not, so this could read another folder. Each folder under worktrees/ counts too, so a
        folder that git removes only in part shows. A file there does not, since git skips it and a prune deletes it. A
        watched file that cannot be read, held locked by a process an agent started, say, reads as its error, and so
        does an entry under worktrees/ whose is_dir() raises. Either shows as a change."""
        if self._git_common is None and "GIT_DIR" in os.environ:  # the runner's git follows it outside a Bend lease
            raise StageError(f"GIT_DIR is set ({os.environ['GIT_DIR']}), so the git guard could watch a folder other "
                             "than the one a person's git uses in this checkout: unset it")
        if self._git_common is None:  # without --path-format, which git before 2.31 echoes in its reply
            common = self.repo / self._git("rev-parse", "--git-common-dir")  # a relative reply is from the checkout
            if not common.is_dir():  # as when git echoes an option it does not know
                raise StageError(f"git rev-parse --git-common-dir named no folder ({common}), so the git guard "
                                 "cannot watch git's config and hooks")
            here = (self.repo / self._git("rev-parse", "--git-dir")).resolve()
            if here != common.resolve() and here.parent != (common / "worktrees").resolve():
                raise StageError(f"this checkout's git folder ({here}) is neither the common folder ({common}) nor "
                                 "one under its worktrees/, so the git guard cannot watch the commondir there")
            self._git_common = common
        common = self._git_common
        worktrees = list((common / "worktrees").glob("*"))  # each reads through _entry_state, which never raises
        files = [common / "config", common / "config.worktree", common / "commondir",
                 *(p for p in (common / "hooks").rglob("*") if p.is_file()),
                 *(p / name for p in worktrees for name in ("commondir", "config.worktree"))]
        state = {p.relative_to(common.parent).as_posix(): _state_bytes(p) for p in files}
        state |= {p.relative_to(common.parent).as_posix(): _entry_state(p) for p in worktrees}
        if (dot_git := self.repo / ".git").is_file():
            state[".git"] = _state_bytes(dot_git)
        return state

    def _git_tree(self) -> dict[str, bytes | None]:
        """What an agent call in the cell may not change: every file under .git but logs/ and the index file, and the
        index's staged entries (a stat refresh rewrites the file alone). The cell works on a copy with no .git
        (claude.copy_checkout), so this is the check behind that: until 2026-12-05 the cell mounted .git read-only,
        and on Windows a case variant or the 8.3 short name of .git reached it through the writable checkout. Each
        file is kept as its sha256, so a large pack is not held in memory. A worktree's .git is a file naming its
        folder."""
        git_dir = self.repo / ".git"
        if not git_dir.is_dir():
            return {".git": _state_bytes(git_dir)}
        skip = ("logs", "index")
        state = {p.relative_to(self.repo).as_posix(): hashlib.sha256(_state_bytes(p) or b"").digest()
                 for p in git_dir.rglob("*") if p.is_file() and p.relative_to(git_dir).parts[0] not in skip}
        state[".git/index (staged entries)"] = self._git_proc("ls-files", "--stage", "-z").stdout.encode()
        return state

    def _spec_dir(self, item: Item) -> Path:
        return self.repo / self.config.pdd.specs_dir / item.id

    def _spec_rel(self, item: Item) -> str:
        return f"{self.config.pdd.specs_dir.strip('/')}/{item.id}"

    def _pr_body(self, item: Item, receipt_md: str) -> str:
        route = item.route or {}
        receipt = receipt_md if receipt_md.lstrip().startswith("## Receipt") else "## Receipt\n\n" + receipt_md
        lines = [f"Closes {item.issue_url}", "",
                 f"Work item {item.id}, built by ontofactory on branch factory/{item.id}. "
                 f"Route: lane {route.get('lane')}, work type {route.get('work_type')}, "
                 f"backend {route.get('backend')}. Spec, decision cards and receipt: {self._spec_rel(item)}/.", ""]
        if self.config.approval.approver:
            lines += [f"Approvals in this sandbox are simulated ({self.config.approval.approver}).", ""]
        return "\n".join(lines) + receipt

    def _checkout(self, item: Item) -> str:
        """Check out factory/<item-id>, creating it from the default branch the first time."""
        branch = f"factory/{item.id}"
        if self._git_proc("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
            self._git("checkout", branch)
        else:
            self._git("checkout", "--no-track", "-b", branch, self.config.project.default_branch)
        return branch

    def _commit(self, message: str) -> str | None:
        """Stage everything except the run record, the factory's own outputs and [tests] heldout_paths, and commit;
        None when nothing changed. Verify puts back a held-out file that code it ran changed (_put_back_held_out),
        which it could not do from a commit. A change that a person staged there is refused first: the add would
        replace it in the index with the file on disk, and the reset would then drop it."""
        if staged := self._held_out_changes("--cached"):
            raise StageError(f"changes under [tests] heldout_paths are staged ({_clip(', '.join(staged), 300)}), and a "
                             "factory commit would drop them from the index; unstage them and keep them in the "
                             "working tree")
        held = [path.rstrip("/") for path in self.config.tests.heldout_paths]  # without the /, a link there matches
        magic = "literal,icase" if os.name == "nt" else "literal"
        # The exclude keeps add -A off a nested repository with no commit, on which it fails. git refuses an exclude
        # that names an ignored path, so the reset takes out what the add still stages there: a tracked file.
        self._git("add", "-A", "--", ".", *self._exclude_record(),
                  *(f":(exclude,{magic}){path}" for path in held if self._ignored(path) is False))
        if held:
            self._git("reset", "-q", "--", *(f":({magic}){path}" for path in held))
        if self._git_proc("diff", "--cached", "--quiet").returncode == 0:
            return None
        self._git("commit", "--no-verify", "-m", message)
        return self._git("rev-parse", "--short", "HEAD")

    def _record_paths(self) -> list[str]:
        """The run record's directory, relative to the repo, when it lies inside it."""
        try:
            return [self.record_path.resolve().parent.relative_to(self.repo).as_posix().rstrip("/") + "/"]
        except ValueError:
            return []

    def _exclude_record(self) -> list[str]:
        """Pathspecs that keep the factory's outputs, the run record, the gh call logs and the factory
        log out of commits. Paths .gitignore already keeps out are left off: `git add -A` never stages
        them, and git refuses an exclude pathspec that names an ignored path ("The following paths are
        ignored")."""
        paths = list(FACTORY_OUTPUTS)
        try:
            record = self.record_path.resolve().relative_to(self.repo).as_posix()
        except ValueError:
            record = None
        if record is not None:
            folder = record.rsplit("/", 1)[0] + "/" if "/" in record else ""
            paths += [record, f"{folder}*.gh.jsonl"]
        paths += self._log_files()
        return [f":(exclude){path}" for path in paths if not self._ignored(path)]

    def _ignored(self, path: str) -> bool | None:
        """Whether .gitignore rules cover path (a glob is checked with its * filled in), or None when git cannot tell,
        as beyond a link."""
        code = self._git_proc("check-ignore", "-q", "--no-index", "--", path.replace("*", "x")).returncode
        return {0: True, 1: False}.get(code)

    def _git(self, *args: str, env: dict | None = None) -> str:
        proc = self._git_proc(*args, env=env)
        if proc.returncode != 0:
            raise StageError(f"git {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
        return proc.stdout if "-z" in args else proc.stdout.strip()  # a path in a -z list can start with a space

    def _git_proc(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        if self._bend_lease is not None:
            from ..pdd.bend import _git as native_git
            from ..pdd.bend_app_snapshot import _FILTER_KEYS, _git_command, _require_no_filters

            try:
                _require_no_filters(native_git(self.repo, *_FILTER_KEYS))
                command, safe_env = _git_command(self.repo, "-c", "credential.helper=",
                                                "-c", "commit.gpgsign=false", *args)
            except (ValueError, OSError) as exc:
                raise StageError(str(exc)) from exc
            if args and args[0] in ("add", "reset", "check-ignore"):
                # _exclude_record and _commit supply host-owned pathspecs, and check-ignore takes paths only, and
                # refuses the flag.
                command.remove("--literal-pathspecs")
            if env is not None:
                if (env.get("GIT_CONFIG_KEY_0") != "http.https://github.com/.extraheader"
                        or not isinstance(env.get("GIT_CONFIG_VALUE_0"), str)):
                    raise StageError("native Git transport requires the factory App's authentication header")
                safe_env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=env["GIT_CONFIG_KEY_0"],
                                GIT_CONFIG_VALUE_0=env["GIT_CONFIG_VALUE_0"])
            safe_env["GIT_ALLOW_PROTOCOL"] = "file:https" if args and args[0] == "push" else ""
            return subprocess.run(command, cwd=self.repo, capture_output=True, encoding="utf-8", errors="replace",
                                  env=safe_env, stdin=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        # an agent can write .git/hooks; the runner's own git never runs them or an fsmonitor, and is git from PATH,
        # never a git.exe in the folder the factory runs from (resolve_program). It starts no automatic maintenance
        # either, since a worktree prune there changes files the git guard watches.
        hardened = ["-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
                    "-c", "maintenance.auto=false", "-c", "gc.auto=0"]
        # git refuses _restore's flag while GIT_GLOB_ or GIT_ICASE_PATHSPECS is set; other calls keep the operator's.
        if args and args[0] == "--literal-pathspecs":
            env = {k: v for k, v in (env or os.environ).items() if not k.endswith("_PATHSPECS")}
        return subprocess.run([*resolve_program(["git"]), *hardened, *args], cwd=self.repo, capture_output=True,
                              encoding="utf-8", errors="replace", env=env, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def _push(self, refspec: str) -> None:
        """git push to origin; as the App when the GitHub wrapper has its token (GitHub.git_env), never the operator."""
        git_env = getattr(self.github, "git_env", None)
        env = git_env() if git_env else None
        if env is not None and self._git("remote", "get-url", "--push", "origin").startswith(("git@", "ssh://")):
            raise StageError("origin pushes over SSH with the operator's key: the App pushes over https only")
        self._git("push", "origin", refspec, env=env)

    def _shell(self, command: str, item: Item, pass_env: Sequence[str]) -> str:
        """Run a configured command (no shell; {item} becomes the item id) with command_env(pass_env), where pass_env is
        the list of the section that configures it; returns its output tail."""
        try:
            proc = subprocess.run(command_argv(command.replace("{item}", item.id)), cwd=self.repo,
                                  capture_output=True, encoding="utf-8", errors="replace", timeout=self.timeout_s,
                                  env=command_env(pass_env))
        except subprocess.TimeoutExpired as exc:
            raise StageError(f"`{command}` timed out after {self.timeout_s:g} s") from exc
        except OSError as exc:  # no such program, say; the callers, the release guard among them, catch StageError
            raise StageError(f"`{command}` could not start: {exc}") from exc
        tail = _tail(proc.stdout + proc.stderr)
        if proc.returncode != 0:
            raise StageError(f"`{command}` exited {proc.returncode}: {tail}")
        return tail


def render_template(name: str, values: dict, required: Sequence[str] = ("ontology_brief",),
                    prompts_dir: str | Path = PROMPTS_DIR) -> tuple[str, str]:
    """Fill prompts/<name>.md like engine.render_prompt (unknown placeholders stay as written).
    A required value the template has no placeholder for is appended as its own section:
    DESIGN.md puts the ontology brief into every agent prompt but the diff reviewer's, which
    passes required=(). Returns the prompt and the brief
    and impact text it carries (what the agent line's brief_sha256 hashes)."""
    fill = _Values(values)
    text = (Path(prompts_dir) / f"{name}.md").read_text(encoding="utf-8").format_map(fill).rstrip()
    for key in required:
        if key not in fill.used and values.get(key):
            text += f"\n\n# {key.replace('_', ' ').capitalize()}\n\n{values[key]}"
            fill.used.add(key)
    given = "\n\n".join(values[key] for key in ("ontology_brief", "impact") if key in fill.used and values[key])
    return text + "\n", given


class _Values(dict):
    """format_map values that remember which keys the template used; unknown keys stay as written."""

    def __init__(self, values: dict) -> None:
        super().__init__(values)
        self.used: set[str] = set()

    def __getitem__(self, key: str) -> object:
        if key in self:
            self.used.add(key)
        return super().__getitem__(key)

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def spec_hash(spec_dir: str | Path, skip: tuple[str, ...] = ()) -> str:
    """sha256 of specs/<id> without the receipt, the approval record and bytecode (pdd.intent.spec_dir_hash)."""
    from ..pdd.intent import spec_dir_hash

    return spec_dir_hash(spec_dir, skip)


def split_command(command: str) -> list[str]:
    """argv of a configured command, run without a shell. On Windows a backslash is a path separator,
    so the command splits without POSIX escapes and quotes around a whole argument are dropped:
    quote an argument that holds spaces, as in "C:\\Program Files\\Git\\bin\\bash.exe" deploy.sh.
    A bare program name is resolved through PATH (see resolve_program)."""
    if os.name != "nt":
        return shlex.split(command)
    parts = shlex.split(command, posix=False)
    return [p[1:-1] if len(p) > 1 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def command_argv(command: str) -> list[str]:
    """argv to launch a configured command: split without a shell, program resolved through PATH.
    Every place that runs a configured command uses this (the repository tests, trusted-boundary
    tests, deploy and smoke), so none can fall back to CreateProcess's System32-first search."""
    return resolve_program(split_command(command))


def command_env(pass_env: Sequence[str]) -> dict[str, str]:
    """The environment of a configured command: host_env() (engine/claude.py), each name of pass_env that the factory's
    environment sets, and NoDefaultCurrentDirectoryInExePath, which importing ontofactory sets for the processes the
    factory starts. pass_env is the list of the section that configures the command, so a token in the operator's
    environment reaches a repository's script only when that list names it."""
    from ..engine.claude import host_env

    return host_env([*pass_env, "NoDefaultCurrentDirectoryInExePath"])


def suite_passed(exit_code: int | None, counts: Mapping[str, int] | None) -> bool:
    """A test command passed: it exited 0 and, when its output has a summary (summary_counts), at least one test
    passed. Replay judges a held-out line with it too."""
    return exit_code == 0 and (counts is None or counts.get("passed", 0) > 0)


def resolve_program(argv: list[str]) -> list[str]:
    """Replace a bare program name with its match in the PATH folders (claude.on_path), never one in the working
    folder: shutil.which and CreateProcess look there first on Windows, and the factory runs from the checkout that
    agents write, so a python.bat there stood in for python (2026-12-05 review). A bare name on no PATH folder raises
    FileNotFoundError. Without a shell, Windows CreateProcess also looks in System32 before PATH, so "bash" ran WSL's
    bash.exe instead of Git Bash (2026-11-26, item LFS-3 on the sandbox app: WSL's docker saw no sandbox containers).
    A PATH without Git's bash still finds WSL's first, as under Phoenix and Task Scheduler (2026-12-05: the release
    drill built and started the sandbox in WSL's docker), so a bare "bash" that would start WSL becomes Git for
    Windows' bash. To run WSL's bash, give its full path."""
    if argv and not os.path.dirname(argv[0]):
        from ..engine.claude import on_path

        found = on_path(argv[0])
        if found and argv[0].lower() in ("bash", "bash.exe") and _starts_wsl(found):
            found = _git_bash()
            if not found:
                raise FileNotFoundError("the bash on PATH starts WSL, whose docker is not the sandbox's, and there is "
                                        "no Git for Windows bash above the git on PATH")
        if not found:
            raise FileNotFoundError(f"{argv[0]} is in no folder on PATH")
        return [found, *argv[1:]]
    return argv


def _starts_wsl(path: str) -> bool:
    """System32\\bash.exe and the WindowsApps alias bash.exe start WSL."""
    p = path.lower()
    return p.startswith(os.environ.get("SystemRoot", r"C:\Windows").lower() + os.sep) or "\\windowsapps\\" in p


def _git_bash() -> str | None:
    """Git for Windows' bin\\bash.exe, which puts Git's own tools on PATH, in a folder above the git that PATH finds
    (cmd\\git.exe, or mingw64\\bin\\git.exe in a Git Bash shell)."""
    from ..engine.claude import on_path

    git = on_path("git")
    return next((str(b) for d in Path(git).parents if (b := d / "bin" / "bash.exe").is_file()), None) if git else None


def _order(item: Item) -> tuple[str, ...]:
    return (OBSERVE, *STAGES) if item.stage(OBSERVE) else STAGES


def _route_comment(item: Item, reasons: Sequence[str]) -> str:
    r = item.route
    lines = [f"ontofactory routed {item.id}: lane {r['lane']}, work type {item.type}, backend {r['backend']}"
             + (", abstained" if r["abstained"] else "") + ".", "", "Probabilities:"]
    for name, probs in r["probabilities"].items():
        lines.append(f"- {name}: " + ", ".join(f"{k} {v:.2f}" for k, v in sorted(probs.items(), key=lambda kv: -kv[1])))
    if reasons:
        lines += ["", "Reasons:", *[f"- {x}" for x in reasons]]
    if r["lane"] == "human":
        lines += ["", "This item needs a person, so the factory stops here."]
    return "\n".join(lines)


def _result_line(text: str) -> str:
    """The reply's last line that starts with `RESULT:`, wherever it sits; "" when there is none."""
    found = [line.strip() for line in (text or "").splitlines() if line.strip().startswith("RESULT:")]
    return found[-1] if found else ""


def _blocked(text: str) -> str | None:
    """The agent's `RESULT: blocked...` line, if it stopped on a contract problem."""
    line = _result_line(text)
    return line if line.startswith("RESULT: blocked") else None


def _flagged(acted: dict[str, list[str]]) -> list[str]:
    """The findings of the check rules that acted, as the fix agent gets them. The diff reviewer's findings are named
    as its own: an agent wrote them, `ontofactory check` did not."""
    return [f"{'diff reviewer' if rule == REVIEW_DIFF else f'ontofactory check {rule}'}: {finding}"
            for rule, found in acted.items() for finding in found]


_FINDING = "FINDING:"
_RESULT_FINDINGS = re.compile(r"RESULT: [1-9][0-9]* findings?")


def review_findings(text: str) -> list[str]:
    """The diff reviewer's findings as its decision line keeps them: the text after `FINDING:` of each reply line that
    starts with it, lines read as _result_line reads them. A character that is not printable becomes a space and a
    text over REVIEW_FINDING_MAX characters is cut, so no finding takes a line break or a control character into the
    log or the fix prompt. The first REVIEW_MAX_FINDINGS are kept."""
    found = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith(_FINDING):
            said = "".join(ch if ch.isprintable() else " " for ch in line[len(_FINDING):]).strip()
            if said:
                found.append(_clip(said, REVIEW_FINDING_MAX))
    return found[:REVIEW_MAX_FINDINGS]


def review_verdict(result: str | None, findings: Sequence[str]) -> str:
    """A diff review's verdict from the reply's RESULT line and its findings, the two fields its decision line records,
    so replay computes it as the runner did. pass: NO_FINDINGS and no finding. fail: `RESULT: <n> findings`, n of 1 or
    more, and at least one finding. NO_VERDICT: any other reply, and no reply at all (result None)."""
    if result == NO_FINDINGS and not findings:
        return "pass"
    if findings and isinstance(result, str) and _RESULT_FINDINGS.fullmatch(result):
        return "fail"
    return NO_VERDICT


def _require_ok(result: object) -> object:
    if not getattr(result, "ok", True):
        raise StageError(f"engine run failed: {getattr(result, 'error', None) or _last_line(result.text)}")
    return result


def credential_shapes(data: object) -> list[str]:
    """The kinds of credential shape (CREDENTIAL_SHAPES) in a call's raw event bytes, each JSON escape of a line break
    or tab read as a space (_ESCAPES): kinds only, never a match."""
    text = _ESCAPES.sub(b" ", data) if isinstance(data, bytes) else b""
    return [kind for kind, shape in CREDENTIAL_SHAPES.items() if shape.search(text)]


def gitea_token_seen(data: object, digests: set[str]) -> bool:
    """Whether a call's raw event bytes hold a Gitea role token, which is 40 lower-case hex characters: true when the
    sha256 of 40 such characters in a row is in digests (gitea_digest_set). Each window of each longer run is hashed,
    since hex characters can stand right beside a token, the b of a JSON escape before it, say. A window is cut from
    data itself, since the bytes of a match are copied each time they are read, a megabyte for each window of a run
    that long. The runner reads digests only, so it holds no token, and the answer is yes or no, never a match."""
    if not digests or not isinstance(data, bytes):
        return False
    return any(hashlib.sha256(data[start:start + 40]).hexdigest() in digests
               for run in re.finditer(rb"[0-9a-f]{40,}", data) for start in range(run.start(), run.end() - 39))


def _changed(before: dict | None, after: dict) -> list[str]:
    """The paths whose bytes differ between two Runner._git_state readings; none without a reading to compare with."""
    return [] if before is None else sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))


def _git_moved(paths: Sequence[str], when: str) -> str:
    return (f"{', '.join(paths)} changed {when}: the next git command a person runs in the clone uses the config and "
            "hooks these files hold or name, so a hook or an fsmonitor there runs; restore them first")


def _number(url: str | None) -> int | None:
    """The issue or pull request number a GitHub URL ends with."""
    tail = (url or "").rstrip("/").rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else None


def _default_commit() -> str:
    """HEAD of this ontofactory checkout. Refused when the tree has uncommitted changes, or when HEAD moved after
    this process imported the runner: the lines must name the commit whose code runs."""
    commit = attempts.factory_commit(FACTORY_ROOT)
    if _LOADED_FROM is not None and commit != _LOADED_FROM:
        raise ValueError(f"the ontofactory checkout moved from {_LOADED_FROM[:12]} to {commit[:12]} after this process "
                         "loaded its code: start a new process")
    return commit


def _last_line(text: str) -> str:
    return next((line.strip() for line in reversed((text or "").splitlines()) if line.strip()), "")


_EXCEPTION_LINE = re.compile(r"^(?:[\w.]+\.)?(?:\w*Error|\w*Exception|\w*Failure|AssertionError)\b")


def failure_excerpt(output: str, limit: int = 10) -> str:
    """The last `limit` distinct exception lines in a test run's output, then its tail. Framework test runners and
    pytest print the decisive error far above the summary, often inside a traceback of local variables."""
    found: list[str] = []
    for line in output.splitlines():
        text = line.strip()
        if _EXCEPTION_LINE.match(text) and text not in found:
            found.append(text)
    lines = [_clip(x, 400) for x in found[-limit:]]
    tail = _tail(output, lines=8)
    return chr(10).join(["Exception lines:", *lines, "", f"Output tail: {tail}"]) if lines else tail


_FAILED_TEST = re.compile(r"(FAILED|ERROR) (\S+?\.py(?:::.*?)?)(?= - |$)")  # a test id in pytest's short test summary
# unittest's line above the traceback of a failure, `ERROR: test_x (module.Class.test_x)`; some runners print no colon
_UNITTEST_TEST = re.compile(r"(?:FAIL|ERROR):?\s+(\w+) \(([\w.]+)\)")
_CRASH_LINE = re.compile(r"\S+\.py:\d+: ([A-Za-z_][\w.]*)")  # pytest's `path:line: ExceptionType` under a failure
_RULE = re.compile(r"={3,}(?: (.+?) =+)?")  # a pytest banner such as `=== FAILURES ===`, or unittest's line of =


def failure_fingerprint(check: str, output: str = "") -> str:
    """The fingerprint of a failed verify attempt: the check that failed, the first failing test id and the first
    exception type in the check's output, joined by |, without empty parts at the end. The test id is the first one
    in pytest's short test summary, or else the dotted id on unittest's first FAIL or ERROR line. The type comes from
    the part of the output that holds that test: pytest's `path:line: ExceptionType` line, or else the first exception
    line that failure_excerpt keeps, with pytest's `E` marker taken off. Without a test id, the whole output gives the
    type. No message, line number or other output text goes in, so one failure keeps one fingerprint across attempts
    and items."""
    lines = [line.strip() for line in _ANSI.sub("", output).splitlines()]
    test, part = "", lines
    if found := next(filter(None, map(_FAILED_TEST.match, lines)), None):
        # the FAILURES or ERRORS part of the output holds its tests in the order of the summary
        test, banner = found[2], "FAILURES" if found[1] == "FAILED" else "ERRORS"
        start = next((n for n, line in enumerate(lines) if (rule := _RULE.fullmatch(line)) and rule[1] == banner), None)
        part = lines if start is None else _until_rule(lines[start + 1:])
    elif found := next(filter(None, map(_UNITTEST_TEST.match, lines)), None):
        name, test = found[1], found[2]
        test = test if test.endswith(f".{name}") else f"{test}.{name}"  # before Python 3.11 the id has no method name
        part = _until_rule(lines[lines.index(found.string) + 1:])
    error = (next((m[1] for m in map(_CRASH_LINE.fullmatch, part) if m), "")
             or next((m[0] for m in (_EXCEPTION_LINE.match(re.sub(r"^E\s+", "", x)) for x in part) if m), ""))
    return "|".join((check, test, error)).rstrip("|")


def _until_rule(lines: list[str]) -> list[str]:
    """lines up to the next pytest banner or unittest line of =, where the next part of a test run's output starts."""
    return lines[:next((n for n, line in enumerate(lines) if _RULE.fullmatch(line)), len(lines))]


def _repeats(evidence: str, seen: list[str]) -> str:
    """The evidence of a verify that gave up, then how many of its failed attempts had the last one's fingerprint.
    The evidence is clipped first, so the count stays inside a stage's 2,000 characters."""
    count = f"; {seen.count(seen[-1])} attempt(s) had fingerprint {seen[-1]}"
    return _clip(evidence, 2000 - len(count)) + count


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _tail(text: str, lines: int = 5) -> str:
    """Last lines of command output, without terminal colour codes (bench colours its test report)."""
    text = _ANSI.sub("", text)
    kept = [line.strip() for line in text.splitlines() if line.strip()][-lines:]
    return _clip(" | ".join(kept), 600)


def _scrub_home(text: str) -> str:
    """text with the operator's home folder as ~, in each form a Windows tool prints it, its 8.3 short form among
    them: TEMP is often C:\\Users\\ABCDEF~1\\AppData\\Local\\Temp."""
    for home in {str(Path.home()), _short_path(str(Path.home()))}:
        for form in {home, home.replace("\\", "/"), "/" + home[:1].lower() + home[2:].replace("\\", "/")}:
            text = re.sub(re.escape(form), "~", text, flags=re.IGNORECASE)
    return text


def _short_path(path: str) -> str:
    """path's 8.3 short form on Windows; path itself elsewhere, or when the file system has no short name for it."""
    if os.name != "nt":
        return path
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
    return buf.value if 0 < n < len(buf) else path


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _quoted(text: str) -> str:
    """Untrusted one-line text (an issue title) as a quoted string literal."""
    return json.dumps(" ".join(text.split())[:300], ensure_ascii=False)


def _issue_values(wi: WorkItem) -> dict:
    """The issue as prompt data: the title quoted, the body between marker lines nobody can predict."""
    return {"issue_title": _quoted(wi.title),
            "issue_body": _fenced("ISSUE TEXT", wi.body.strip() or "(the issue has no body)")}


def _fenced(label: str, text: str) -> str:
    """Untrusted text as prompt data, between BEGIN and END lines that carry a random marker nobody can predict. Of
    the white space at the end of text only the line breaks go: the last line of a diff keeps its spaces, which the
    review-diff line's digest covers."""
    marker, body = secrets.token_hex(6).upper(), text.rstrip("\n")
    return f"----- BEGIN {label} {marker} -----\n{body}\n----- END {label} {marker} -----"


def _issue_sha(wi: WorkItem) -> str:
    return hashlib.sha256(f"{wi.title}\0{wi.body}".encode()).hexdigest()[:16]


def _card_sig(card: object) -> str:
    text = "\0".join((card.question, card.answer, card.approved_by))  # type: ignore[attr-defined]
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _cards(numbers: Iterable[int]) -> str:
    return ", ".join(f"D{n}" for n in numbers)


def _under(path: str, prefixes: Iterable[str]) -> bool:
    """path is one of the entries, or inside one (an entry ending in / is a directory). Windows
    paths compare without case, as the file system does."""
    fold = str.lower if os.name == "nt" else str
    path = fold(path)
    return any(path.startswith(p) if p.endswith("/") else path == p or path.startswith(p + "/")
               for p in map(fold, prefixes))


def _leads_into(path: Path, ends: Sequence[str]) -> bool:
    """path is at or inside one of ends (each an _end()) once every link on its way is followed, as the cell's copy
    finds a held-out file under another name (claude.copy_checkout). With an entry in ends, also true where _end
    gives no path for path, which Windows can cause: a file that may be a held-out one stays out of the diff
    reviewer's prompt. A link that leads nowhere, or back to itself, has a path of its own there. An empty entry of
    ends matches no path: the cell's copy fails on that held-out path, so the engine starts no agent."""
    if not ends:
        return False
    end = _end(path)
    return not end or any(end == e or end.startswith(e.rstrip(os.sep) + os.sep) for e in ends if e)


def _names(paths: Sequence[str], limit: int = 400) -> str:
    """paths in one line, cut at limit characters with their number after it: the stage evidence holds 2,000."""
    line = ", ".join(paths)
    return line if len(line) <= limit else f"{_clip(line, limit)} ({len(paths)} in all)"


def _bytecode(path: str) -> bool:
    return "__pycache__/" in f"/{path}" or path.endswith(".pyc")


def _read_bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _state_bytes(path: Path) -> bytes | None:
    try:
        return _read_bytes(path)
    except OSError as exc:  # a change like any other, never an error that loses the call's line
        return f"unreadable: errno {exc.errno}".encode()


def _entry_state(path: Path) -> bytes | None:
    """An entry under worktrees/: a folder, which git takes for a worktree, or None, as a missing file reads."""
    try:
        return b"folder" if path.is_dir() else None
    except OSError as exc:  # as in _state_bytes
        return f"unreadable: errno {exc.errno}".encode()


def _links(root: Path) -> list[str]:
    """The paths under root that are symbolic links or junctions, relative to root with forward slashes; a linked
    directory is listed, never entered."""
    found: list[Path] = []
    for folder, dirs, files in os.walk(root):
        linked = [d for d in dirs if _is_link(Path(folder, d))]  # os.walk goes into a junction
        found += [Path(folder, name) for name in (*linked, *files) if _is_link(Path(folder, name))]
        dirs[:] = [d for d in dirs if d not in linked]
    return sorted(p.relative_to(root).as_posix() for p in found)


def _is_link(path: Path) -> bool:
    """path is a symbolic link or, on Windows, a junction (os.path.isjunction needs Python 3.12). What it leads to lies
    somewhere else, and os.walk and git go into a junction as if it were a folder."""
    try:
        found = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(found.st_mode) or getattr(found, "st_reparse_tag", 0) == _JUNCTION


def _place(path: str | Path, top: str) -> str:
    """Where path is on the disk: from the folder top when it is in it, so that it is the same after top has moved."""
    at = os.path.normcase(os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path)))
    return at.removeprefix(os.path.normcase(os.path.join(top, "")))


def _inside(path: str, folders: Iterable[str]) -> bool:
    """path is one of folders or in one, each as the disk spells it."""
    return any(Path(path).is_relative_to(folder) for folder in folders)


def _encodes(p: str) -> bool:
    """The locale's encoding has the name p. os.lstat() raises for one that it lacks, which reads as a missing file."""
    try:
        return bool(os.fsencode(p))
    except UnicodeEncodeError:
        return False


def _links_to(repo: Path, paths: Iterable[str]) -> list[str]:
    """Each of paths, and each folder above one in repo, that is a link or a junction."""
    parts = {q for p in map(PurePosixPath, paths) for q in (p, *p.parents) if q.parts}
    return sorted(q.as_posix() for q in parts if _is_link(repo / q))


def _way(path: Path) -> tuple[str, str] | None:
    """Where the link at path leads, as it is written there, and its kind, since Windows has links to a file, links to a
    folder and junctions. None when path is no link."""
    if not _is_link(path):
        return None
    folder = getattr(os.lstat(path), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_DIRECTORY
    return os.readlink(path), "junction" if not path.is_symlink() else "folder" if folder else "file"


def _end(link: Path, fold: bool = True) -> str:
    """The path at the end of link, through each link on the way, to compare with another, or as the disk spells it when
    fold is False. Empty when Windows cannot tell, as for a folder's link that leads to a file."""
    with contextlib.suppress(OSError):
        return os.path.normcase(os.path.realpath(link)) if fold else os.path.realpath(link)
    return ""


def _inode(path: str | Path) -> tuple[int, ...]:
    """The inode and device of path, which a move on the same disk does not change. Empty when nothing is there."""
    with contextlib.suppress(OSError):
        return os.stat(path)[1:3]
    return ()


class _Snapshot(dict):
    """Runner._snapshot(). ends has the _end() of the checkout, as ".", and of each link or junction in the place of one
    of the paths or above it, as the disk spells it. inodes has the _inode() of each of these ends and of the folder
    that holds it. links and walked are Runner._links_by_place(), and tracked the files that git listed."""

    ends: dict[str, str]
    inodes: dict[str, tuple[int, ...]]
    links: dict[str, tuple[str, tuple[str, str] | None, str]]
    walked: list[str]
    tracked: list[str]


@dataclass(frozen=True)
class _Link:
    """A link or junction at, above or below a path of [tests] heldout_paths, in Runner._held_out_files."""

    way: tuple[str, str]  # _way()
    end: str = field(compare=False)  # _end(): a link that another one on the way leads elsewhere is still the same
    content: bytes | None  # of the file it leads to; None when it leads to no file


def _plain(path: Path) -> bool:
    """path is a regular file that is no link, or nothing."""
    return not os.path.lexists(path) or (path.is_file() and not path.is_symlink())


def _remove(path: Path) -> None:
    if path.is_file() or _is_link(path):  # a link goes, never what it leads to
        path.unlink()


def _remove_folders(top: Path) -> None:
    """Remove the folder top, if it is one, with the folders in it. An error, and none of them goes, when one holds a
    file or a link: the .git of a repository has empty folders that git needs."""
    folders = []
    for folder, dirs, names in os.walk(top):
        if names or any(_is_link(Path(folder, d)) for d in dirs):
            os.rmdir(folder)  # raises, since something is in it
        folders.append(folder)
    for folder in reversed(folders):
        os.rmdir(folder)


def _sandbox_notes(config: Config) -> list[str]:
    approver = config.approval.approver
    return [f"Approvals in this sandbox are simulated: {approver}."] if approver else []


# ---------------------------------------------------------------- default wiring
def _default_engine(config: Config):
    """Headless Claude Code on Microsoft Foundry (engine/claude.py), the factory's one engine, in the agent cell when
    [engine] cell is true, where the model gateway passes every model the config names, meters every call at
    [engine] usd_per_mtok and refuses past the day cap."""
    from ontofactory.engine.claude import ClaudeEngine

    return ClaudeEngine(command=config.engine.command, model=config.engine.model or None,
                        max_turns=config.engine.max_turns, cell=config.engine.cell,
                        day_cap_usd=config.engine.day_cap_usd, usd_per_mtok=config.engine.usd_per_mtok,
                        models=tuple(config.engine.models.values()), heldout_paths=config.tests.heldout_paths)


def _default_github(config: Config):
    from ontofactory.engine.github import GitHub

    if not config.project.github:
        raise ValueError("[project] github (owner/repo) must be set for the runner to use GitHub")
    if config.project.github_app:
        from ontofactory.engine.app import AppToken

        return GitHub(config.project.github, token=AppToken(config.project.github))
    return GitHub(config.project.github)


def _default_router(config: Config, client=None):
    """The router with config's [router] thresholds and backend, its [rules] modes for the lane policy, and the
    model trained in this process (policy.fresh_model): the router route lines are decided and replayed with. It is
    called as the runner calls an injected router, router_fn(work_item, ontology), and reads the work item alone:
    with backend md1 (or auto with an endpoint) Decision-1.1 decides from the issue text (state.routing_state), and
    ontology goes unread (the runner and route_at pass None). client stands in for Md1Client: replay passes one that
    hands back a route line's recorded reply. Backend rule trains no model."""
    from ontofactory.router.contract import Thresholds
    from ontofactory.router.policy import ROUTE_MODES, fresh_model, route

    thresholds = Thresholds(config.router.act_threshold, config.router.noul_yes, config.router.noul_no)
    modes = {rule: config.mode(rule) for rule in ROUTE_MODES}

    def router_fn(work_item: WorkItem, ontology) -> object:
        model = None if config.router.backend == "rule" else fresh_model()
        return route(work_item.to_dict(), backend=config.router.backend, thresholds=thresholds, model=model,
                     modes=modes, client=client)

    return router_fn


def _default_ontology(repo: Path, config: Config):
    from ontofactory.ontology import brief, impact_text
    from ontofactory.pdd.bend_manifest import proof_inventory

    built: list = []
    words = adapter_words(config)

    def ontology_fn(work_item: WorkItem) -> tuple:
        if built and (proof_inventory(repo, config.pdd)[1] or
                      any(n["prov"].get("source", "").startswith("bend.") for n in built[0].nodes.values())):
            built.clear()
        if not built:  # one build per runner until refresh(): declarations, code graph, source and every spec on disk
            built.append(repo_ontology(repo, config)[0])
        onto = built[0]
        return (onto, brief(onto, work_item.text, words=words),
                impact_text(onto, work_item.text, IMPACT_MAX_TOKENS, words=words))

    ontology_fn.refresh = built.clear  # the runner calls it after plan wrote a new spec
    return ontology_fn


def repo_ontology(repo: Path, config: Config, graph=None) -> tuple:
    """(ontology, code graph or None) of a configured repo: what the enabled adapters read, source,
    every spec under [pdd] specs_dir, and the code graph of [ontology] graph_paths, or `graph` in
    its place (replay --graph)."""
    from ontofactory.ontology import build_ontology
    from ontofactory.pdd.bend_manifest import proof_inventory

    if graph is None:
        graph = (repo_code_graph(repo, config, "pyast") if proof_inventory(repo, config.pdd)[1]
                 else repo_code_graph(repo, config))
    return build_ontology(config, root=repo, specs_dir=repo / config.pdd.specs_dir, code_graph=graph), graph


def repo_code_graph(repo: Path, config: Config, backend: str = "auto"):
    """The code graph of [ontology] graph_paths (None when there are none), saved to
    .ontofactory/cache/code-graph.json. graphify comes from [tools] graphify when set."""
    from ontofactory.ast_index import build_code_graph

    if not config.ontology.graph_paths:
        return None
    cache = repo / CACHE_DIR
    graph = build_code_graph([repo / p for p in config.ontology.graph_paths], backend, cache_dir=cache,
                             graphify_exe=config.tools.graphify or None)
    cache.mkdir(parents=True, exist_ok=True)
    graph.save(repo / CODE_GRAPH_FILE)
    return graph


class PddProver:
    """Default prover over the ontofactory.pdd package. Each proof runs in a fresh, isolated
    interpreter (python -I, working directory outside the repo), so code the fix prompt changed is
    imported again, a mutant that hangs can be timed out, and no file in the repo can stand in for
    ontofactory or the standard library at startup. With cell set ([engine] cell) that interpreter runs in
    the prove cell instead of on the host (_prove_in_cell). pass_env is [tests] pass_env, because prove runs [tests]
    trusted_command for the trusted tests. On the host that interpreter gets command_env(pass_env). In cell mode the
    trusted tests run on the host with it, and the prove cell's copy leaves out heldout_paths ([tests] heldout_paths),
    since agent-written code runs there and what it prints can reach the fix prompt."""

    def __init__(self, repo: str | Path, notes: Sequence[str] = (), timeout_s: float = 3600.0,
                 python: str = sys.executable, *, card_approvers: Sequence[str] = (),
                 trusted_command: Sequence[str] | None = None, cell: bool = False,
                 pass_env: Sequence[str] = (), heldout_paths: Sequence[str] = ()) -> None:
        self.repo, self.notes, self.timeout_s, self.python = Path(repo), list(notes), timeout_s, python
        self.card_approvers = [a.strip() for a in card_approvers if a.strip()]
        self.trusted_command = list(trusted_command) if trusted_command else None
        self.cell = cell
        self.pass_env = list(pass_env)
        self.heldout_paths = tuple(heldout_paths)

    def validate_cards(self, spec_dir: str | Path) -> list[str]:
        """Everything that keeps decide waiting. It fails closed: a card heading the parser cannot
        read, a repeated card number or an empty card file never counts as approved."""
        from ontofactory.pdd.intent import parse_cards, unreadable_cards, validate_cards

        path = Path(spec_dir) / CARDS_FILE
        if not path.is_file():
            return [f"{path.name} does not exist"]
        text = path.read_text(encoding="utf-8")
        cards = parse_cards(text)
        problems = [f"card {c.number} ({c.question}): {'no approver' if c.answered else 'no answer'}"
                    for c in validate_cards(cards)]
        problems += [f"a card heading the parser cannot read (write it as '## D<n>: <question>'): {line}"
                     for line in unreadable_cards(text)]
        numbers = [c.number for c in cards]
        problems += [f"card number D{n} is used more than once" for n in sorted({n for n in numbers
                                                                                if numbers.count(n) > 1})]
        if self.card_approvers:
            problems += [f"card {c.number}: {c.approved_by!r} is not one of the card approvers "
                         f"({', '.join(self.card_approvers)})" for c in cards
                         if c.answered and c.approved and not _approver_ok(c.approved_by, self.card_approvers)]
        if not cards and not problems:
            problems.append(f"{path.name} has no decision card: a proof-lane spec has at least the trust card of "
                            "each trusted entry, so replan, or have a person add and answer a card that says "
                            "nothing is open")
        return problems

    def prove(self, spec_dir: str | Path, method: str = "auto", run_trusted: bool = True) -> Proof:
        if self.cell:
            return self._prove_in_cell(Path(spec_dir), method, run_trusted)
        code = (f"import sys; sys.path.insert(0, {SRC_DIR!r}); "
                "from ontofactory.lifecycle.runner import prove_main; prove_main()")
        options = json.dumps({"notes": self.notes, "trusted_command": self.trusted_command, "method": method,
                              "run_trusted": run_trusted})
        argv = [self.python, "-I", "-c", code, str(Path(spec_dir).resolve()), str(self.repo.resolve()), options]
        try:
            proc = subprocess.run(argv, cwd=tempfile.gettempdir(), capture_output=True, encoding="utf-8",
                                  errors="replace", timeout=self.timeout_s, env=command_env(self.pass_env))
        except subprocess.TimeoutExpired as exc:
            raise StageError(f"prove timed out after {self.timeout_s:g} s") from exc
        if proc.returncode != 0:
            raise StageError(f"prove could not run: {_tail(proc.stderr, lines=8)}")
        return Proof(**json.loads(_last_line(proc.stdout)))

    def _prove_in_cell(self, spec_dir: Path, method: str, run_trusted: bool) -> Proof:
        """prove in the prove cell (claude.check_argv): a container with no network and no credential, on a read-only
        copy of the checkout with no .git, so contracts.py and the code it checks, both agent-written, never run on the
        host (2026-12-05 review). The trusted tests run through [tests] trusted_command on the host, where a protected
        path holds it and it may run them in a container of its own. The host reads which tests from contracts.py with
        ast (_trusted_tests), and refuses a cell whose own list differs, as when agent code that contracts.py imports
        adds an entry. The cell gets the host's results to render the receipt, and the host's results then replace
        what the cell printed about them, because agent code in the cell can print anything (2026-12-06 review).
        Without a trusted_command the cell runs them with its own pytest."""
        from ..engine import claude
        from ..pdd.verify import command_argv as test_argv

        docker = claude.docker_cli()
        if not docker:
            raise StageError("prove could not run: no docker CLI on PATH for the prove cell")
        try:
            spec = spec_dir.resolve().relative_to(self.repo.resolve()).as_posix()
        except ValueError as exc:
            raise StageError(f"prove could not run: {spec_dir} is outside the checkout") from exc
        work = Path(tempfile.mkdtemp(prefix="ontofactory-check-"))
        try:
            claude.copy_checkout(self.repo, work, self.heldout_paths)
            options, entries = {"notes": self.notes, "method": method, "run_trusted": run_trusted}, []
            if run_trusted and self.trusted_command:
                entries = _trusted_tests(spec_dir / "contracts.py")
                tests = [test for _, test in entries]
                if bad := [t for t in tests if not _test_id(t)]:
                    raise StageError(f"contracts.py names trusted tests that are not a path to a .py file and test "
                                     f"names: {bad!r:.300}")
                if (listed := self._in_cell(docker, work, spec, {"list_trusted": True})) != tests:
                    raise StageError(f"the prove cell listed other trusted tests than the frozen contracts.py names: "
                                     f"{listed!r:.300}")
                env = command_env(self.pass_env)  # [tests] pass_env, as for the other [tests] commands (#35)
                options["trusted_results"] = {t: _host_test(test_argv(self.trusted_command, t), self.repo, env)
                                              for t in tests}
            proof = Proof(**self._in_cell(docker, work, spec, options))
            if entries:
                results = options["trusted_results"]
                proof.failed_tests = [f"{tid} {test}: {' '.join(results[test])}".strip() for tid, test in entries
                                      if results[test][0] != "passed"]
                proof.evidence = {**(proof.evidence if isinstance(proof.evidence, dict) else {}),
                                  "trusted": [{"test": test, "status": results[test][0]} for _, test in entries]}
            return proof
        except OSError as exc:
            raise StageError(f"prove could not run: {exc}") from exc
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _in_cell(self, docker: str, work: Path, spec: str, options: dict) -> object:
        """One run of prove_main in the prove cell; what it printed on its last line, read as JSON. The container ends
        itself at the time limit, so one that outlives this process ends too."""
        from ..engine import claude

        code = ("import sys; sys.path.insert(0, '/factory'); "
                "from ontofactory.lifecycle.runner import prove_main; prove_main()")
        command = ["timeout", "-s", "KILL", str(int(self.timeout_s)), "python", "-I", "-c", code, f"/work/{spec}",
                   "/work", json.dumps(options)]
        try:  # from the docker CLI's own folder, with the host's KEEP variables only
            proc = subprocess.run([docker, *claude.check_argv(work, command)[1:]], cwd=os.path.dirname(docker),
                                  env=claude.host_env(), capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=self.timeout_s + 60)
        except subprocess.TimeoutExpired as exc:
            raise StageError(f"prove timed out after {self.timeout_s:g} s") from exc
        if proc.returncode != 0:
            raise StageError(f"prove could not run in the prove cell: {_tail(proc.stderr, lines=8)}")
        return json.loads(_last_line(proc.stdout))


def _host_test(argv: list[str], cwd: Path, env: Mapping[str, str]) -> list[str]:
    """[status, detail] of one trusted test that the prove cell's host runs, as pdd.verify._run_test reports it, with
    env for its environment. _run_test has no env argument, and tools/bend_eval_python.py pins the bytes of
    pdd/verify.py for its measurement, so the runner keeps this copy."""
    from ..pdd.verify import _err, outcome

    try:  # stdin=DEVNULL: a trusted test reads nothing
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace", timeout=600.0,
                              stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        return ["failed", "timed out after 600 s"]
    except OSError as exc:
        return ["not run", _err(exc)]
    output = (proc.stdout + "\n" + proc.stderr).strip()
    tail = (output.splitlines() or [f"exit code {proc.returncode}"])[-1]
    return [outcome(output, proc.returncode, pytest=False), tail]


_TEST_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./\\-]*\.py(::[A-Za-z_][A-Za-z0-9_]*)+")


def _test_id(test: object) -> bool:
    """A trusted test id that the host may hand to [tests] trusted_command: a relative path to a .py file inside the
    checkout, with / or \\ between folders, then one or more ::names."""
    return (isinstance(test, str) and bool(_TEST_ID.fullmatch(test))
            and ".." not in re.split(r"[/\\]", test.split("::")[0]))


def _trusted_tests(contracts: Path) -> list[tuple[str, str]]:
    """(id, test) of each spec.trusted call in contracts.py, in source order. ast reads them and nothing runs, so agent
    code cannot change the list. The id and the test must be string literals."""
    try:
        tree = ast.parse(contracts.read_text(encoding="utf-8"))
    except (SyntaxError, ValueError) as exc:
        raise StageError(f"prove could not run: {contracts.name} does not parse: {exc}") from exc
    calls = sorted((n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "trusted"), key=lambda n: (n.lineno, n.col_offset))
    out = []
    for call in calls:
        given = {**dict(zip(("id", "guards", "assumes", "test"), call.args)), **{k.arg: k.value for k in call.keywords}}
        tid, test = given.get("id"), given.get("test")
        if not all(isinstance(v, ast.Constant) and isinstance(v.value, str) for v in (tid, test)):
            raise StageError(f"{contracts.name} line {call.lineno}: write the id and the test of spec.trusted as "
                             "string literals, so the host can read them without running the spec")
        out.append((tid.value, test.value))
    return out


def _approver_ok(value: str, names: Sequence[str]) -> bool:
    given = value.strip().strip("*_`").strip().casefold()
    return any(given.startswith(name.casefold()) for name in names)


def prove_spec(spec_dir: str | Path, repo: str | Path, notes: Sequence[str] = (), method: str = "auto",
               crosshair: str | None = None, trusted_command: Sequence[str] | None = None,
               run_trusted: bool = True, trusted_results: Mapping[str, Sequence[str]] | None = None) -> Proof:
    """Verification, mutation check, trusted-boundary tests and receipt for one specs/<id>.
    method and crosshair go to pdd.verify (ontofactory prove --method); trusted_command is the
    [tests] trusted_command argv template (default: this interpreter's pytest). run_trusted=False
    only checks that each trusted test exists, for CI where another job runs the tests. trusted_results,
    when given, is (status, detail) by test id from a run elsewhere, as the prove cell gets the
    host's (PddProver); a test it does not name counts as not run. The receipt flags each requirement
    a decision card may have rewritten (pdd.intent.rewrites)."""
    from ontofactory.pdd.intent import parse_cards, parse_intent, rewrites, unread_requirements
    from ontofactory.pdd.landscape import build_landscape
    from ontofactory.pdd.mutate import mutation_check
    from ontofactory.pdd.receipt import render_receipt
    from ontofactory.pdd.spec import load_spec
    from ontofactory.pdd.verify import TrustedResult, list_trusted_tests, run_trusted_tests, verify

    spec_dir = Path(spec_dir)
    text = (spec_dir / "intent.md").read_text(encoding="utf-8")
    intent = parse_intent(text)
    spec = load_spec(spec_dir / "contracts.py", root=repo)
    result = verify(spec, method, crosshair=crosshair)
    mutation = mutation_check(spec, method)
    if trusted_results is not None:
        trusted = [TrustedResult(t.id, t.guards, t.assumes, t.test,
                                 *trusted_results.get(t.test, ("not run", "the host ran no such test")))
                   for t in spec.trusted_entries]
    else:
        trusted = (run_trusted_tests(spec, repo, command=trusted_command) if run_trusted
                   else list_trusted_tests(spec, repo))
    cards = spec_dir / CARDS_FILE
    rewritten = rewrites(parse_cards(cards.read_text(encoding="utf-8"))) if cards.is_file() else []
    markdown, counts = render_receipt(result, mutation, trusted, intent, notes=list(notes), rewritten=rewritten)
    rows = build_landscape(intent, result, trusted)
    unread = [f"a requirement line the parser cannot read (write it as '- R<n>: <text>'): {line}"
              for line in unread_requirements(text)]
    unstated = [f"requirement {row.requirement} is named by {', '.join(row.clauses) or 'the intent map'} but "
                "intent.md does not state it" for row in rows if row.requirement not in intent.requirements]
    return Proof(
        receipt=counts,
        receipt_md=markdown,
        refuted=[f"{r.clause} ({r.requirement}): {r.text}; inputs {r.counterexample}; {r.detail}".strip("; ")
                 for r in result.clause_results if r.status in ("refuted", "error")],
        uncovered=[row.requirement for row in rows if row.status == "uncovered" and row.requirement in intent.requirements],
        vacuous=list(mutation.vacuous_clauses),
        untested=list(mutation.untested_clauses),
        failed_tests=[f"{t.id} {t.test}: {t.status} {t.detail}".strip() for t in trusted if t.status not in ("passed", "listed")],
        survivors=[f"{m.id} {m.description}\n{m.diff}" for m in mutation.survivors],
        mutation_score=mutation.score,
        spec_problems=unread + unstated,
        evidence={"spec_hash": spec_hash(spec_dir),
                  "clauses": [{"clause": r.clause, "status": r.status, "method": r.method,
                               "inputs_checked": r.inputs_checked} for r in result.clause_results],
                  "trusted": [{"test": t.test, "status": t.status} for t in trusted]},
    )


def prove_main() -> None:
    """Child-process entry for PddProver: argv is spec_dir repo options-json; prints the Proof as JSON, or, with
    list_trusted in the options, the test ids of the spec's trusted entries."""
    spec_dir, repo, options = sys.argv[1:4]
    opts = json.loads(options)
    with contextlib.redirect_stdout(sys.stderr):  # target code and tools must not corrupt the JSON line
        if opts.get("list_trusted"):
            from ontofactory.pdd.spec import load_spec

            out = [t.test for t in load_spec(Path(spec_dir) / "contracts.py", root=repo).trusted_entries]
        else:
            out = asdict(prove_spec(spec_dir, repo, opts.get("notes") or [], method=opts.get("method") or "auto",
                                    trusted_command=opts.get("trusted_command"),
                                    run_trusted=opts.get("run_trusted", True),
                                    trusted_results=opts.get("trusted_results")))
    print(json.dumps(out))
