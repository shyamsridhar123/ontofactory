"""Load <repo>/.ontofactory/config.toml into a Config dataclass.

Every key has a default, so a repo without the file still loads. An unknown section or key,
a wrong type, or an out-of-range threshold raises ConfigError naming the file and the
allowed keys: a typo must never fall back to a default without a word.

load_operator_env reads the operator's variables from OPERATOR_ENV, outside every repository.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

CONFIG_FILE = Path(".ontofactory") / "config.toml"
OPERATOR_ENV = Path.home() / ".ontofactory" / "operator.env"
BEND_RELEASE_POLICY = Path.home() / ".ontofactory" / "bend-release.json"
GITEA_DIR = Path.home() / ".ontofactory" / "gitea"  # tools/gitea_setup.py saves the role token files here
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
# auto: Microsoft-Decision-1.1 decides when its endpoint is set; rule: the lean factory's keyword lane, no model
ROUTER_BACKENDS = ("auto", "local", "md1", "rule")
CHECK_RULES = ("B1", "B2", "B3", "R-COPY", "R-MONEY", "R-ACCESS", "R-GUARD")  # `ontofactory check` (lifecycle/check.py)
# The protocol's 11 rule ids (gates/MISSION.md, "Protocol block"), each with a [rules] mode. block acts on the rule,
# shadow only logs it, off drops it. A check rule in block mode fails verify while it fires (the fix agent gets its
# findings); off writes no line. router-escalation and strictest-path-abstention: block lets the router's lane, or its
# abstention to proof, raise the live lane above the keyword rule's; shadow and off leave the keyword rule's lane (the
# route line still records the router's). router-downgrade: block acts on a router lane below the keyword rule's,
# shadow logs it on a line of its own, off writes no line. brief-impact: block gives agents other than the diff
# reviewer the ontology brief, and the impact text where the prompt has its slot; shadow and off give them neither.
RULES = ("router-escalation", "router-downgrade", "strictest-path-abstention", *CHECK_RULES, "brief-impact")
RULE_MODES = ("block", "shadow", "off")
# The diff reviewer after verify's checks (#59). It has a [rules] mode and is no protocol rule: shadow makes the call
# and only logs its verdict, block sends its findings to the fix agent, off makes no call and writes no line.
REVIEW_DIFF = "review-diff"
# a rule [rules] does not list: the lane policy and the brief act as phase 2 built them, the rest only log
DEFAULT_MODES = {**dict.fromkeys(RULES, "shadow"), "router-escalation": "block", "strictest-path-abstention": "block",
                 "brief-impact": "block", REVIEW_DIFF: "shadow"}


class ConfigError(ValueError):
    """config.toml has an unknown key, a wrong type, or an out-of-range value."""


@dataclass(frozen=True)
class ReleasePolicy:
    repository: str
    base_branch: str
    reviewers: frozenset[int]
    app_id: int
    destination: Path
    sha256: str
    private_pilot_repository_id: int | None = None
    site_baseline_sha256: str | None = None


def _outside_git(path: Path) -> None:
    def present(marker):
        try:
            marker.lstat()
        except FileNotFoundError:
            return False
        return True  # Never follow a gitfile or treat a permission error as absence.

    for parent in (path, *path.parents):
        if present(parent / ".git") or all(present(parent / name) for name in ("HEAD", "objects", "refs")):
            raise ConfigError("release policy and destination must be outside all Git trees")


def _operator_owned(path: Path, info) -> None:
    if os.name != "nt":
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ConfigError("release policy and destination must be private and operator-owned")
        return
    # The shared ACL validator also trusts Administrators and SYSTEM as owners
    # of ancestors. The two release endpoints must belong to the operator itself.
    import ctypes as c

    api, ptr = c.windll.advapi32, c.c_void_p
    owner, sd = ptr(), ptr()
    err = api.GetNamedSecurityInfoW(str(path), 1, 1, c.byref(owner), None, None, None, c.byref(sd))
    if err:
        raise c.WinError(err)
    try:
        token = c.create_string_buffer(256)
        if not api.GetTokenInformation(ptr(-6), 1, token, len(token), c.byref(c.c_ulong())):
            raise c.WinError()
        if not owner or not api.EqualSid(owner, ptr.from_buffer(token)):
            raise ConfigError("release policy and destination must be owned by the operator")
    finally:
        c.windll.kernel32.LocalFree(sd)


def _release_path(value) -> Path:
    if not isinstance(value, str) or not (path := Path(value)).is_absolute() or ".." in path.parts:
        raise ConfigError("release policy needs literal absolute checkout and destination paths")
    if os.name == "nt" and (path.drive.startswith("\\\\") or any(
            ":" in p or p.endswith((" ", ".")) or Path(p).is_reserved() for p in path.parts[1:])):
        raise ConfigError("release policy requires local, non-device paths")
    return path


def bend_release_policy(repo: str | Path) -> ReleasePolicy | None:
    """Read ~/.ontofactory/bend-release.json, never project TOML or a path supplied by a caller.

    One JSON object: checkout, repository, base_branch, reviewers (positive integer IDs),
    app_id and destination (an existing private directory). The optional private_pilot_repository_id
    selects factory-only enforcement on a dedicated private branch. Only there may site_baseline_sha256
    authorize an upgrade of the specified cold site. sha256 pins the exact file bytes.
    No file or another bound checkout means no grant; malformed/unsafe policy fails closed.
    """
    from .engine.github import _positive_id, _release_branch, _release_repo
    from .lifecycle.bend_state import _directory, _inspect, _windows_acl
    from .pdd.bend_manifest import _unique_pairs

    path = _release_path(str(BEND_RELEASE_POLICY))
    try:
        _directory(path.parent)
        initial = _inspect(path, directory=False)
    except FileNotFoundError:
        return None
    parent = _directory(path.parent, private=True)
    checkout = _directory(repo)
    if parent.is_relative_to(checkout):
        raise ConfigError("release policy cannot come from the selected checkout")
    _outside_git(parent)
    if os.name == "nt":
        _windows_acl(path, private=True)
    _operator_owned(path, initial)
    with path.open("rb") as stream:
        if not os.path.samestat(initial, os.fstat(stream.fileno())):
            raise ConfigError("release policy changed during lookup")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ConfigError("release policy exceeds 64 KiB")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    if not isinstance(data, dict) or set(data) - {"private_pilot_repository_id", "site_baseline_sha256"} != {
            "checkout", "repository", "base_branch", "reviewers", "app_id", "destination"}:
        raise ConfigError("unexpected or missing Bend release policy fields")
    pilot = data.get("private_pilot_repository_id")
    if "private_pilot_repository_id" in data and not _positive_id(pilot):
        raise ConfigError("private_pilot_repository_id requires a positive numeric GitHub repository ID")
    baseline = data.get("site_baseline_sha256")
    if "site_baseline_sha256" in data and (
            pilot is None or not isinstance(baseline, str) or not re.fullmatch(r"[a-f0-9]{64}", baseline)):
        raise ConfigError("site_baseline_sha256 requires a private pilot and a lowercase SHA256")
    bound = _release_path(data["checkout"])
    if bound != checkout or not bound.samefile(checkout):
        return None
    marker = checkout / ".git"
    _inspect(marker, directory=stat.S_ISDIR(marker.lstat().st_mode))  # includes regular worktree gitfiles
    reviewers = data["reviewers"]
    if (not isinstance(reviewers, list) or not reviewers or not all(_positive_id(r) for r in reviewers)
            or len(set(reviewers)) != len(reviewers) or not _positive_id(data["app_id"])):
        raise ConfigError("release policy requires distinct numeric reviewer IDs and a numeric App ID")
    dest = _directory(_release_path(data["destination"]), private=True)
    _outside_git(dest)
    if checkout.is_relative_to(dest):
        raise ConfigError("release destination cannot contain the checkout")
    _operator_owned(dest, dest.stat())
    return ReleasePolicy(_release_repo(data["repository"]), _release_branch(data["base_branch"]),
                         frozenset(reviewers), data["app_id"], dest, hashlib.sha256(raw).hexdigest(), pilot, baseline)


@dataclass
class ProjectConfig:
    name: str = ""  # empty: the repo directory name
    github: str = ""  # owner/repo
    app_package: str = ""  # the app under change, e.g. "shop"
    default_branch: str = "main"
    # paths the implement and fix agents may not change, on top of specs/, .ontofactory/, .claude/,
    # .github/, .gitea/, .gitattributes, .gitmodules and the run record (a trailing / names a directory)
    protected_paths: list[str] = field(default_factory=list)
    # true: every GitHub write of the runner (gh calls and pushes) goes as the factory's GitHub App, saved under
    # ~/.ontofactory/github-app by tools/github_app.py and installed on this repository (engine/app.py)
    github_app: bool = False


@dataclass
class OntologyConfig:
    # the adapters (ontofactory.adapters) to use, in order; empty: each adapter whose own keys are set
    adapters: list[str] = field(default_factory=list)
    code_paths: list[str] = field(default_factory=list)  # source dirs the ontology build reads with pyast
    graph_paths: list[str] = field(default_factory=list)  # source dirs for the code graph (ontofactory index)
    # "Entity.fieldname" of fields that hold money though their semtype is neither money nor percent (R-MONEY)
    money_fields: list[str] = field(default_factory=list)
    framework_packages: list[str] = field(default_factory=list)  # top-level packages B1 counts as the framework too
    access_calls: list[str] = field(default_factory=list)  # dotted functions that check access (R-ACCESS)
    # repo-relative inferred snapshots (`ontofactory infer normalize`) the build applies with their decisions
    inferred: list[str] = field(default_factory=list)
    # the keys an adapter owns (adapters.owned_keys), as the file sets them; not a key of the file itself
    settings: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class RouterConfig:
    backend: str = "auto"
    act_threshold: float = 0.70  # a choice question is decided when its top p reaches this
    noul_yes: float = 0.80
    noul_no: float = 0.20


@dataclass
class PddConfig:
    specs_dir: str = "specs"
    max_fix_attempts: int = 3
    bend_items: list[str] = field(default_factory=list)  # explicit enrollment, not inferred from candidate files


@dataclass
class RepoTestsConfig:
    """Commands run with the repo as working directory, without a shell. Empty: this interpreter's pytest."""

    command: str = ""  # the repository tests; the test lane's verify stage runs it
    # one trusted-boundary test; {test} is its id (path.py::name), {module} the dotted module of
    # path.py and {name} the last ::part. With none of them, the id is appended. Verify also runs each
    # test the branch adds or changes with it, at the head and at the base.
    trusted_command: str = ""
    # run before verify runs tests at the base and again after, so the base gets a fresh test environment and the
    # head does not inherit it (for example bash sandbox/test-app.sh --drop); empty: nothing is reset
    reset_command: str = ""
    # names of variables from the factory's environment that these commands get on top of host_env() when the runner
    # starts them, as does prove with [engine] cell off (lifecycle/runner.py command_env)
    pass_env: list[str] = field(default_factory=list)
    # held-out tests, cell mode only: paths no agent sees (the agent cell's copy leaves them out, and the default
    # repository tests ignore them) and implement and fix may not change (a trailing / names a directory)
    heldout_paths: list[str] = field(default_factory=list)
    # run once in verify after the fix loop passes; a failure fails verify for a person, and its output goes to the
    # stage evidence, never into a prompt. Empty: none runs
    heldout_command: str = ""


@dataclass
class EngineConfig:
    command: str = "claude"
    # the model of every agent role that models leaves out; empty: none, and the engine refuses a call with no model
    model: str = ""
    # agent role -> model, for a role that runs on another model. A role is the name of the prompt template its calls
    # render (engine/prompts), such as plan, implement, fix or review_intent. In cell mode the gateway passes them all.
    # The runner reads both from the config of the commit each agent line names, as replay does (runner._deployment).
    models: dict[str, str] = field(default_factory=dict)
    max_turns: int = 60
    cell: bool = False  # true: each call in the agent cell (engine/claude.py, cell mode), where command is not used
    # the most the repository's agent calls may cost in a UTC day by Claude Code's estimates, and in cell mode by the
    # model gateway's meter when that is more: a call starts only while the day's spend is below it
    # (lifecycle/runner.py). 0: no day cap; the shift refuses to start without one.
    day_cap_usd: float = 0.0
    # cell mode: US dollars per million tokens of input, cache write, cache read and output, the deployment's prices,
    # at which the model gateway meters each reply (engine/cell/gateway.py). Empty: the gateway meters nothing.
    usd_per_mtok: tuple = ()

    def model_for(self, role: str) -> str | None:
        """The model an agent call in this role asks for: its models entry, else model; None when neither is set."""
        return self.models.get(role) or self.model or None


@dataclass
class CiConfig:
    # the check cell: run on a clean checkout of the head the item pushed; its result is the App's factory-ci check
    # run, which the ruleset on main requires, and the ci stage decides on it alone. Empty: the ci stage waits for
    # the repository's own checks (Actions).
    command: str = ""


@dataclass
class DeployConfig:
    command: str = ""  # empty: the deploy stage is skipped
    # The release guard, in the smoke stage: after smoke passes, good_command marks the running release as the last
    # good one; after smoke fails, rollback_command deploys that release again and smoke runs on it. Empty: no guard.
    good_command: str = ""
    rollback_command: str = ""
    pass_env: list[str] = field(default_factory=list)  # as [tests] pass_env, for the three commands above


@dataclass
class SmokeConfig:
    command: str = ""  # empty: the smoke stage is skipped
    pass_env: list[str] = field(default_factory=list)  # as [tests] pass_env, for the smoke command


@dataclass
class IntakeConfig:
    # GitHub logins whose issues the runner takes: the issue needs the factory:go label, one of them as its author,
    # and one of them as who put the label on (lifecycle/intake.py). Empty: no filter, for a person running items
    # by hand; the shift refuses to start without it.
    allow: list[str] = field(default_factory=list)


@dataclass
class ApprovalConfig:
    approver: str = ""  # empty: the approve stage waits for a person
    # names a decision card's "Approved by" line must start with; empty: any non-blank name
    card_approvers: list[str] = field(default_factory=list)


@dataclass
class ToolsConfig:
    """Optional tool paths. Empty: the factory's own .tools install when present, else PATH."""

    graphify: str = ""  # needs graphify >= 0.9.91
    crosshair: str = ""


@dataclass
class CrewConfig:
    repository: str = ""  # the name of this repository on the local Gitea server; empty: off


@dataclass
class Config:
    project: ProjectConfig = field(default_factory=ProjectConfig)
    ontology: OntologyConfig = field(default_factory=OntologyConfig)
    router: RouterConfig = field(default_factory=RouterConfig)
    pdd: PddConfig = field(default_factory=PddConfig)
    tests: RepoTestsConfig = field(default_factory=RepoTestsConfig)
    engine: EngineConfig = field(default_factory=EngineConfig)
    ci: CiConfig = field(default_factory=CiConfig)
    deploy: DeployConfig = field(default_factory=DeployConfig)
    smoke: SmokeConfig = field(default_factory=SmokeConfig)
    approval: ApprovalConfig = field(default_factory=ApprovalConfig)
    intake: IntakeConfig = field(default_factory=IntakeConfig)
    tools: ToolsConfig = field(default_factory=ToolsConfig)
    crew: CrewConfig = field(default_factory=CrewConfig)
    rules: dict[str, str] = field(default_factory=dict)  # id (DEFAULT_MODES) -> RULE_MODES; unlisted: its default

    def mode(self, rule: str) -> str:
        """The [rules] mode of a protocol rule or of the diff reviewer, or its default."""
        return self.rules.get(rule, DEFAULT_MODES[rule])


def gitea_digests() -> Path:
    """The file with the sha256 of each Gitea role token. tools/gitea_setup.py writes it and the runner reads it."""
    return GITEA_DIR / "token-digests"


def gitea_digest_set() -> set[str]:
    """The sha256 of each Gitea role token: the lines of gitea_digests(), which tools/gitea_setup.py writes,
    that are 64 lower-case hex characters. Empty when the file is missing, cannot be read or has no such line."""
    try:
        lines = gitea_digests().read_bytes().splitlines()
    except OSError:
        return set()
    return {line.decode() for line in lines if re.fullmatch(rb"[0-9a-f]{64}", line)}


def load_operator_env(path: Path | None = None) -> list[str]:
    """Set each NAME=value line of path (OPERATOR_ENV when None) whose name the environment does not set already;
    returns the names it set. Variables such as the Foundry resource and the engine's tenant then reach a process that
    did not start from the operator's shell, such as the shift that Task Scheduler starts. A variable that is set wins
    over the file, a line that is not NAME=value (a # comment) is skipped, and no file sets nothing."""
    try:
        lines = (OPERATOR_ENV if path is None else path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    names = []
    for line in lines:
        name, sep, value = (part.strip() for part in line.partition("="))
        if sep and ENV_NAME.fullmatch(name) and name not in os.environ:
            os.environ[name] = value
            names.append(name)
    return names


def load_config(repo: str | Path) -> Config:
    """Config for a repo; defaults when .ontofactory/config.toml does not exist."""
    path = Path(repo) / CONFIG_FILE
    data: dict = {}
    if path.exists():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
    config = from_dict(data, where=str(path))
    if not config.project.name:
        config.project.name = Path(repo).resolve().name
    for name in ("graphify", "crosshair"):  # a relative tool path is repo-relative, like every other path
        value = getattr(config.tools, name)
        if ("/" in value or "\\" in value) and not Path(value).is_absolute():
            setattr(config.tools, name, str(Path(repo).resolve() / value))
    return config


load = load_config


def from_dict(data: dict, where: str = "config") -> Config:
    config = Config()
    sections = sorted(f.name for f in fields(Config))
    for name, table in data.items():
        if name not in sections:
            raise ConfigError(f"{where}: unknown section [{name}]; expected one of {', '.join(sections)}")
        if not isinstance(table, dict):
            raise ConfigError(f"{where}: [{name}] must be a table")
        if name == "rules":  # keys are rule ids such as R-COPY, which no dataclass field can be named
            config.rules = _rules(table, f"{where} [rules]")
        elif name == "ontology":
            _ontology(config.ontology, table, f"{where} [ontology]")
        else:
            _fill(getattr(config, name), table, f"{where} [{name}]")
    _check(config, where)
    return config


def _rules(table: dict, where: str) -> dict[str, str]:
    for rule, mode in table.items():
        if rule not in DEFAULT_MODES:
            raise ConfigError(f"{where}: unknown rule {rule!r}; expected one of {', '.join(DEFAULT_MODES)}")
        if mode not in RULE_MODES:
            raise ConfigError(f"{where} {rule}: expected one of {', '.join(RULE_MODES)}, got {mode!r}")
    return dict(table)


def _ontology(section: OntologyConfig, table: dict, where: str) -> None:
    """[ontology]: its own keys, then the keys an adapter owns, which go into settings."""
    from .adapters import available, owned_keys

    owned = owned_keys()
    own = sorted(f.name for f in fields(section) if f.name != "settings")
    for key, value in table.items():
        if key in own:
            _fill(section, {key: value}, where)
        elif key in owned:
            section.settings[key] = _coerce(owned[key][1], value, f"{where} {key}")
        else:
            raise ConfigError(f"{where}: unknown key {key!r}; expected one of {', '.join(sorted([*own, *owned]))}")
    if unknown := [name for name in section.adapters if name not in available()]:
        raise ConfigError(f"{where} adapters: no adapter {unknown[0]!r}; expected one of {', '.join(available())}")


def _fill(section: object, table: dict, where: str) -> None:
    known = sorted(f.name for f in fields(section))
    for key, value in table.items():
        if key not in known:
            raise ConfigError(f"{where}: unknown key {key!r}; expected one of {', '.join(known)}")
        setattr(section, key, _coerce(getattr(section, key), value, f"{where} {key}"))


def _coerce(default: object, value: object, where: str) -> object:
    """Check value against the type of the field's default."""
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, bool):  # before int: a bool is an int
        if isinstance(value, bool):
            return value
        raise ConfigError(f"{where}: expected true or false, got {value!r}")
    if isinstance(default, float) and number:
        return float(value)
    if isinstance(default, int) and number and isinstance(value, int):
        return value
    if isinstance(default, str) and isinstance(value, str):
        return value
    if isinstance(default, list) and isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    if isinstance(default, tuple) and isinstance(value, list) and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return tuple(float(v) for v in value)
    if isinstance(default, dict) and isinstance(value, dict) and all(isinstance(v, str) for v in value.values()):
        return dict(value)
    kind = {float: "a number", int: "an integer", str: "a string", list: "a list of strings",
            tuple: "a list of numbers", dict: "a table of strings"}[type(default)]
    raise ConfigError(f"{where}: expected {kind}, got {value!r}")


def _check(config: Config, where: str) -> None:
    router = config.router
    problems = []
    if router.backend not in ROUTER_BACKENDS:
        problems.append(f"[router] backend must be one of {', '.join(ROUTER_BACKENDS)}, got {router.backend!r}")
    if not 0.0 < router.act_threshold <= 1.0:
        problems.append(f"[router] act_threshold must be in (0, 1], got {router.act_threshold}")
    if not 0.0 <= router.noul_no < router.noul_yes <= 1.0:
        problems.append(f"[router] needs 0 <= noul_no < noul_yes <= 1, got {router.noul_no} and {router.noul_yes}")
    if config.pdd.max_fix_attempts < 0:
        problems.append(f"[pdd] max_fix_attempts must be >= 0, got {config.pdd.max_fix_attempts}")
    if config.pdd.bend_items:
        from .pdd.bend_manifest import validate_items

        try:
            validate_items(config.pdd.bend_items)
        except ValueError as exc:
            problems.append(f"[pdd] bend_items: {exc}")
    if not 0 <= config.engine.day_cap_usd < math.inf:  # nan or inf would never be reached
        problems.append(f"[engine] day_cap_usd must be a finite number >= 0, got {config.engine.day_cap_usd}")
    if (prices := config.engine.usd_per_mtok) and (len(prices) != 4 or not all(0 <= p < math.inf for p in prices)):
        problems.append("[engine] usd_per_mtok must be four finite numbers >= 0 (input, cache write, cache read, "
                        f"output), got {list(prices)}")
    if config.engine.max_turns < 1:
        problems.append(f"[engine] max_turns must be >= 1, got {config.engine.max_turns}")
    if models := config.engine.models:
        from .engine.claude import PROMPTS

        roles = sorted(path.stem for path in PROMPTS.glob("*.md"))
        if unknown := sorted(models.keys() - set(roles)):
            problems.append(f"[engine] models: unknown role {unknown[0]!r}; expected one of {', '.join(roles)}")
        if blank := sorted(role for role, model in models.items() if not model.strip()):
            problems.append(f"[engine] models: {blank[0]} names no model; leave it out to use [engine] model")
        if not config.engine.model and (left := [role for role in roles if role not in models]):
            problems.append(f"[engine] models leaves out {', '.join(left)}, and [engine] model is empty, so their "
                            "calls would have no model: set [engine] model")
    if config.ci.command and not config.project.github_app:
        problems.append("[ci] command needs [project] github_app = true: GitHub takes check runs from an App only")
    if (config.tests.heldout_paths or config.tests.heldout_command) and not config.engine.cell:
        problems.append("[tests] heldout_paths and heldout_command need [engine] cell = true: outside the agent cell "
                        "an agent reads the checkout itself, held-out tests included")
    if config.crew.repository and not config.engine.cell:
        problems.append("[crew] repository needs [engine] cell = true: outside the agent cell an agent runs on the "
                        "host, where the Gitea token files are")
    if (name := config.crew.repository) and (
            len(name) > 100 or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", name)):
        problems.append("[crew] repository must be a repository name of at most 100 letters, digits, '.', '_' and "
                        "'-' that starts with no '.' and no '-': it goes into a URL path")
    if bad := [p for p in config.tests.heldout_paths if not p.isascii() or any(c in p for c in ":\\*?[\0")
               or any(not part or part.endswith((".", " ")) for part in p.removesuffix("/").split("/"))]:
        problems.append("[tests] heldout_paths must be ASCII paths from the repository root, with / between parts and "
                        "no :, \\, *, ?, [ or NUL, so that git, the path guard and the cell copies match them alike. "
                        f"No part may be empty or end in . or a space, which Windows drops. Got {bad}")
    if not config.project.default_branch:
        problems.append("[project] default_branch must not be empty")
    if problems:
        raise ConfigError(f"{where}: " + "; ".join(problems))
