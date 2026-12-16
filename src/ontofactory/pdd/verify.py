"""Check a spec's ensures clauses and label the evidence honestly.

Methods:
  exhaustive  every input of the declared finite domains; a clause that holds is "proved".
              Each input is run twice: a target that answers differently is an error, since
              "proved" assumes a deterministic, pure function
  property    hypothesis-generated inputs (when hypothesis is importable); "checked"
  sampled     stdlib random inputs, always available; "checked"
  symbolic    CrossHair on a generated wrapper module; "checked" even when CrossHair reports
              every path explored (docs/DESIGN.md: symbolic search is not a proof)
  verus       "unavailable": Verus proves Rust code, and a spec target is a Python function
  auto        exhaustive when the finite product is <= max_exhaustive, else property
              when hypothesis is importable, else sampled

Inputs that violate a requires() clause are skipped and counted. A clause that raises is
"error" with the input; so is a clause whose input made the target raise. A missing tool
gives "unavailable", never a fabricated result.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .spec import Clause, Finite, Floats, Ints, Spec

METHODS = ("auto", "exhaustive", "property", "sampled", "symbolic", "verus")
SRC_DIR = str(Path(__file__).resolve().parents[2])  # the directory that holds ontofactory/
NOT_FOUND = "not found (set its path in config or put it on PATH)"
# one test per run, outcome read from the summary line; an xfail that passes counts as a failure
PYTEST_FLAGS = ("-q", "-p", "no:cacheprovider", "--color=no", "-o", "xfail_strict=true")
PYTEST_SHADOWS = ("pytest.py", "pytest/__init__.py", "_pytest.py", "_pytest/__init__.py")
_OUTCOME_WORDS = r"(?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?|rerun)"
_PYTEST_SUMMARY = re.compile(rf"^=*\s*((?:\d+ {_OUTCOME_WORDS}(?:, )?)+|no tests ran) in [\d.]+s\b.*$", re.M)
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)
_UNITTEST_END = re.compile(r"^(OK|FAILED)(?: \((.*)\))?\s*$", re.M)
_UNITTEST_KEYS = {"failures": "failed", "errors": "failed", "skipped": "skipped",
                  "expected failures": "xfailed", "unexpected successes": "xpassed"}


@dataclass
class ClauseResult:
    clause: str
    status: str  # proved | checked | refuted | error | unavailable
    method: str
    inputs_checked: int = 0
    counterexample: dict[str, Any] | None = None
    requirement: str = ""
    text: str = ""
    detail: str = ""
    target_raised: bool = False  # the error came from the function under check


@dataclass
class SpecResult:
    clause_results: list[ClauseResult]
    method_used: str
    inputs_checked: int
    duration_s: float = 0.0
    inputs_skipped: int = 0
    domain: str = ""


@dataclass
class TrustedResult:
    id: str
    guards: str
    assumes: str
    test: str
    status: str  # passed | failed | missing | not run | listed (exists, run elsewhere)
    detail: str = ""


def verify(
    spec: Spec,
    method: str = "auto",
    max_exhaustive: int = 2_000_000,
    examples: int = 2000,
    seed: int = 0,
    *,
    crosshair: str | None = None,
    timeout: float = 60.0,
    fn: Callable[..., Any] | None = None,
) -> SpecResult:
    """Check every ensures clause of spec. ``crosshair`` is the tool path from config (PATH is
    searched when None). ``fn`` replaces the resolved target for the in-process methods
    (exhaustive, property, sampled)."""
    start = time.perf_counter()
    if method == "symbolic":
        result = _symbolic(spec, crosshair, timeout)
    elif method == "verus":
        why = "Verus proves Rust code; the target " + spec.target + " is a Python function, so no Verus proof covers it"
        result = _uniform(spec, "verus", "unavailable", why)
    else:
        method = resolve_method(spec, method, max_exhaustive)
        inputs = make_inputs(spec, method, examples, seed)
        if inputs is None:
            result = _uniform(spec, method, "unavailable", "hypothesis is not installed")
        else:
            result = check(spec, fn or spec.resolve(), inputs, method, repeat=method == "exhaustive")
    result.duration_s = time.perf_counter() - start
    result.domain = spec.describe_domain()
    return result


def resolve_method(spec: Spec, method: str, max_exhaustive: int) -> str:
    if method not in METHODS:
        raise ValueError(f"unknown method {method!r}; use one of {', '.join(METHODS)}")
    size = spec.finite_size
    small = size is not None and size <= max_exhaustive
    if method == "auto":
        return "exhaustive" if small else ("property" if has_hypothesis() else "sampled")
    if method == "exhaustive" and not small:
        found = "a non-finite domain" if size is None else f"{size} inputs"
        raise ValueError(f"exhaustive needs declared finite domains of <= {max_exhaustive} inputs, got {found}")
    return method


def has_hypothesis() -> bool:
    return importlib.util.find_spec("hypothesis") is not None


class _Exhaustive:
    """Re-iterable view of every domain input, so mutants reuse it without materializing."""

    def __init__(self, spec: Spec) -> None:
        self.spec = spec

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return self.spec.inputs()


def make_inputs(spec: Spec, method: str, examples: int, seed: int) -> Iterable[dict[str, Any]] | None:
    """Inputs for exhaustive/property/sampled; None when hypothesis is needed but missing."""
    if method == "exhaustive":
        return _Exhaustive(spec)
    if method == "property":
        return _hypothesis_inputs(spec, examples, seed) if has_hypothesis() else None
    rng = random.Random(seed)
    return [{n: d.sample(rng) for n, d in spec.domains.items()} for _ in range(examples)]


def _hypothesis_inputs(spec: Spec, examples: int, seed: int) -> list[dict[str, Any]]:
    from hypothesis import HealthCheck, Phase, given, settings, strategies as st
    from hypothesis import seed as fix_seed

    found: list[dict[str, Any]] = []
    strategy = st.fixed_dictionaries({n: d.strategy(st) for n, d in spec.domains.items()})

    @fix_seed(seed)
    @settings(
        max_examples=examples,
        database=None,
        deadline=None,
        phases=[Phase.generate],
        suppress_health_check=list(HealthCheck),
    )
    @given(strategy)
    def collect(inputs: dict[str, Any]) -> None:
        found.append(inputs)

    collect()
    return found


class _Call:
    """The function under check; remembers what it raised so clause errors stay separate."""

    def __init__(self, fn: Callable[..., Any]) -> None:
        self.fn = fn
        self.raised: BaseException | None = None

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return self.fn(*args, **kwargs)
        except Exception as e:
            self.raised = e
            raise


def _err(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"


def check(
    spec: Spec,
    fn: Callable[..., Any],
    inputs: Iterable[dict[str, Any]],
    method: str,
    clauses: Sequence[Clause] | None = None,
    repeat: bool = False,
) -> SpecResult:
    """Evaluate ensures clauses of spec against fn over inputs (shared by verify and mutate).
    With repeat, fn runs twice per input and two different answers are an error for every clause."""
    clauses = list(spec.ensures_clauses if clauses is None else clauses)
    final = "proved" if method == "exhaustive" else "checked"
    results = {c.id: ClauseResult(c.id, final, method, requirement=c.requirement, text=c.text) for c in clauses}
    raised_at: dict[str, tuple[dict[str, Any], str]] = {}
    open_ = list(clauses)
    call = _Call(fn)
    checked = skipped = 0
    for inp in inputs:
        if not open_:
            break
        try:
            valid = all(r.holds(inp) for r in spec.requires_clauses)
        except Exception as e:
            for c in open_:
                _close(results[c.id], "error", inp, f"requires() raised {_err(e)}")
            open_ = []
            break
        if not valid:
            skipped += 1
            continue
        checked += 1
        crash: BaseException | None = None
        result = None
        try:
            result = call(**inp)
        except Exception as e:
            crash = e
        if repeat and crash is None and not _same(result, again := _outcome_of(fn, inp)):
            for c in open_:
                _close(results[c.id], "error", inp, "the target is not deterministic: two calls with the same "
                                                    f"input gave {result!r}, then {again!r}")
            open_ = []
            break
        for c in list(open_):
            res = results[c.id]
            res.inputs_checked += 1
            try:
                if crash is not None and not c.relational:
                    raise crash
                ok = c.holds(inp, call=call, result=result)
            except Exception as e:
                if e is crash or e is call.raised:
                    raised_at.setdefault(c.id, (inp, _err(e)))
                    continue
                _close(res, "error", inp, _err(e))
                open_.remove(c)
                continue
            if not ok:
                _close(res, "refuted", inp)
                open_.remove(c)
    for c in open_:
        if c.id in raised_at:
            inp, msg = raised_at[c.id]
            _close(results[c.id], "error", inp, f"target raised {msg}")
            results[c.id].target_raised = True
        elif checked == 0:
            _close(results[c.id], "error", None, "no input satisfied requires()")
    return SpecResult(list(results.values()), method, checked, inputs_skipped=skipped)


def _close(res: ClauseResult, status: str, inp: dict[str, Any] | None, detail: str = "") -> None:
    res.status = status
    res.counterexample = dict(inp) if inp is not None else None
    res.detail = detail


def _outcome_of(fn: Callable[..., Any], inp: dict[str, Any]) -> Any:
    try:
        return fn(**inp)
    except Exception as e:  # a target that raises only sometimes is not deterministic either
        return e


def _same(a: Any, b: Any) -> bool:
    try:
        return bool(a == b) or (a != a and b != b)  # NaN equals NaN here
    except Exception:
        return False


def _uniform(spec: Spec, method: str, status: str, detail: str) -> SpecResult:
    """The same status for every clause: a missing tool or a run that produced no report."""
    results = [
        ClauseResult(c.id, status, method, requirement=c.requirement, text=c.text, detail=detail)
        for c in spec.ensures_clauses
    ]
    return SpecResult(results, method, 0)


def find_tool(explicit: str | None, name: str) -> str | None:
    """Absolute path of a tool: the config value (file path or command name), else PATH.
    Absolute because the tools run with a temporary working directory."""
    found = str(explicit) if explicit and Path(explicit).is_file() else shutil.which(str(explicit or name))
    return str(Path(found).resolve()) if found else None


# ---------------------------------------------------------------- symbolic (CrossHair)

_CH_LINE = re.compile(r"^(?P<file>.*?):(?P<line>\d+): (?P<level>error|info|warning): (?P<msg>.*)$")
_CH_CALL = re.compile(r"when calling (pdd_check_(\d+))\(")


def crosshair_module(spec: Spec) -> tuple[str, dict[int, str], list[str]]:
    """Source of a module wrapping the target with each ensures clause as a PEP 316
    postcondition. Returns (source, post-line -> clause id, wrapper parameter names)."""
    if spec.path is None:
        raise ValueError("symbolic verification needs a spec loaded with load_spec()")
    root = str(Path(spec.root).resolve()) if spec.root is not None else None
    lines = [
        "# Generated by ontofactory.pdd.verify for one CrossHair run. Do not edit.",
        "from ontofactory.pdd.spec import load_spec",
        "",
        f"_spec = load_spec({str(spec.path)!r}, root={root!r})",
        "_fn = _spec.resolve()",
        "_V = {n: d.values for n, d in _spec.domains.items() if hasattr(d, 'values')}",
        "_R = {c.id: c.fn for c in _spec.requires_clauses}",
        "_E = {c.id: c.fn for c in _spec.ensures_clauses}",
    ]
    params, exprs, conds = [], {}, []
    for name, dom in spec.domains.items():
        bounds = _bounds(dom)
        if bounds is None:
            params.append(f"{name}__i")
            exprs[name] = f"_V[{name!r}][{name}__i]"
            conds.append(f"0 <= {name}__i < {len(dom.values)}")  # type: ignore[union-attr]
        else:
            params.append(name)
            exprs[name] = name
            conds.append(f"{bounds[0]!r} <= {name} <= {bounds[1]!r}")
    annotations = [f"{p}: float" if isinstance(spec.domains.get(p), Floats) else f"{p}: int" for p in params]
    conds += [f"_R[{c.id!r}]({_kw(c, exprs)})" for c in spec.requires_clauses]
    target_call = "_fn(" + ", ".join(f"{n}={e}" for n, e in exprs.items()) + ")"
    post_lines: dict[int, str] = {}
    for i, c in enumerate(spec.ensures_clauses):
        if c.relational:
            body = f"_E[{c.id!r}](_fn, {_kw(c, exprs)})"
        else:
            body = f"_E[{c.id!r}]({_kw(c, exprs, result=target_call)})"
        lines += ["", "", f"def pdd_check_{i}({', '.join(annotations)}) -> bool:", '    """']
        if conds:
            lines.append(f"    pre: {' and '.join(conds)}")
        lines.append("    post: __return__")
        post_lines[len(lines)] = c.id
        lines += ['    """', f"    return bool({body})"]
    return "\n".join(lines) + "\n", post_lines, params


def _bounds(dom: Finite | Ints | Floats) -> tuple[Any, Any] | None:
    if isinstance(dom, (Ints, Floats)):
        return dom.lo, dom.hi
    if type(dom) is Finite and isinstance(dom.values, range) and dom.values.step == 1:
        return dom.values.start, dom.values.stop - 1
    return None


def _kw(c: Clause, exprs: dict[str, str], **extra: str) -> str:
    return ", ".join(f"{k}={v}" for k, v in c.kwargs(exprs, **extra).items())


def _symbolic(spec: Spec, crosshair: str | None, timeout: float) -> SpecResult:
    exe = find_tool(crosshair, "crosshair")
    if exe is None:
        return _uniform(spec, "symbolic", "unavailable", f"crosshair {NOT_FOUND}")
    source, post_lines, params = crosshair_module(spec)
    with tempfile.TemporaryDirectory(prefix="pdd-crosshair-") as tmp:
        module = Path(tmp) / "pdd_crosshair_check.py"
        module.write_text(source, encoding="utf-8")
        paths = [SRC_DIR, os.environ.get("PYTHONPATH", "")]
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in paths if p)}
        argv = [exe, "check", "--analysis_kind", "PEP316", "--report_all"]
        argv += ["--per_condition_timeout", str(timeout), str(module)]
        try:
            proc = subprocess.run(
                argv,
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout * (len(spec.ensures_clauses) + 1) + 60,
            )
        except subprocess.TimeoutExpired:
            return _uniform(spec, "symbolic", "error", "crosshair timed out")
    return parse_crosshair(spec, proc.stdout, proc.stderr, post_lines, params)


def parse_crosshair(
    spec: Spec, stdout: str, stderr: str, post_lines: dict[int, str], params: list[str]
) -> SpecResult:
    """Map CrossHair check output back to clause results."""
    by_id = {c.id: c for c in spec.ensures_clauses}
    found: dict[str, ClauseResult] = {}
    for raw in stdout.splitlines():
        m = _CH_LINE.match(raw.strip())
        if not m:
            continue
        msg = m["msg"]
        call = _CH_CALL.search(msg)
        cid = spec.ensures_clauses[int(call[2])].id if call else post_lines.get(int(m["line"]))
        if cid is None or cid in found:
            continue
        clause = by_id[cid]
        res = ClauseResult(cid, "checked", "symbolic", requirement=clause.requirement, text=clause.text)
        if m["level"] == "info" and msg.startswith("Confirmed over all paths"):
            res.detail = "all paths explored"  # still checked: DESIGN.md counts symbolic search as no proof
        elif m["level"] == "info":
            res.detail = "paths not exhausted"
        elif m["level"] == "error":
            res.status = "refuted" if msg.startswith("false when calling") else "error"
            res.detail = msg
            res.counterexample = _crosshair_input(spec, msg, call.end() - 1, params) if call else None
        else:
            continue
        found[cid] = res
    tail = (stderr.strip().splitlines() or ["no report"])[-1]
    missing = f"crosshair reported nothing for this clause ({tail})"
    results = [
        found.get(c.id)
        or ClauseResult(c.id, "error", "symbolic", requirement=c.requirement, text=c.text, detail=missing)
        for c in spec.ensures_clauses
    ]
    return SpecResult(results, "symbolic", 0)


def _crosshair_input(spec: Spec, msg: str, start: int, params: list[str]) -> dict[str, Any] | None:
    """Parse the argument list after 'when calling pdd_check_N' back into domain values."""
    for end in range(start, len(msg)):
        if msg[end] != ")":
            continue
        try:
            node = ast.parse("f" + msg[start : end + 1], mode="eval").body
            assert isinstance(node, ast.Call)
            args = [ast.literal_eval(a) for a in node.args]
            kwargs = {k.arg: ast.literal_eval(k.value) for k in node.keywords if k.arg}
        except (SyntaxError, ValueError, AssertionError):
            continue
        given = {**dict(zip(params, args)), **kwargs}
        out: dict[str, Any] = {}
        for p, v in given.items():
            name = p.removesuffix("__i")
            out[name] = spec.domains[name].values[v] if p.endswith("__i") else v  # type: ignore[union-attr]
        return out
    return None


# ---------------------------------------------------------------- trusted boundaries

def run_trusted_tests(
    spec: Spec, cwd: str | Path, command: Sequence[str] | None = None, timeout: float = 600.0
) -> list[TrustedResult]:
    """Run the named test of every trusted boundary, one run per test.

    ``command`` is an argv template: {test} becomes the test id, {module} the dotted module of
    its file and {name} its last ::part; with none of them the id is appended. The default is
    this interpreter's pytest. A boundary counts as passed only when its run reports at least one
    test, every one passed, and the command exited 0: a skip, an xfail, an error before the test
    ran or an empty collection is not a pass. Output that names no count (a custom command) falls
    back to the exit code.
    """
    template = list(command) if command else [sys.executable, "-m", "pytest", *PYTEST_FLAGS]
    shadow = None if command else next((n for n in PYTEST_SHADOWS if (Path(cwd) / n).is_file()), None)
    out = []
    for t in spec.trusted_entries:
        if shadow:
            status, detail = "not run", f"{shadow} at the repository root would replace pytest"
        else:
            status, detail = _run_test(command_argv(template, t.test), cwd, timeout, pytest=not command)
        out.append(TrustedResult(t.id, t.guards, t.assumes, t.test, status, detail))
    return out


def list_trusted_tests(spec: Spec, cwd: str | Path) -> list[TrustedResult]:
    """Check that the named test of every trusted boundary exists, without running it: for CI where
    another job runs the repository's tests (ontofactory prove --no-trusted-run). A boundary is
    "listed" when its file parses and defines a function or method with the id's last ::part as its
    name, else "missing". Ids written with backslashes resolve on any OS."""
    out = []
    for t in spec.trusted_entries:
        path, _, rest = t.test.replace("\\", "/").partition("::")
        name = rest.rsplit("::", 1)[-1]
        try:
            tree = ast.parse((Path(cwd) / path).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError) as e:
            out.append(TrustedResult(t.id, t.guards, t.assumes, t.test, "missing", f"{path}: {_err(e)}"))
            continue
        found = any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name for n in ast.walk(tree))
        status, detail = (("listed", "exists; not run here: the repository's test job runs it") if found
                          else ("missing", f"no test {name} in {path}"))
        out.append(TrustedResult(t.id, t.guards, t.assumes, t.test, status, detail))
    return out


def command_argv(template: Sequence[str], test: str) -> list[str]:
    """The argv for one test id from a command template (see run_trusted_tests)."""
    path = test.split("::", 1)[0]
    values = {"{test}": test, "{module}": path.removesuffix(".py").replace("\\", "/").replace("/", "."),
              "{name}": test.rsplit("::", 1)[-1]}
    if not any(key in part for part in template for key in values):
        return [*template, test]
    argv = []
    for part in template:
        for key, value in values.items():
            part = part.replace(key, value)
        argv.append(part)
    return argv



def _run_test(argv: list[str], cwd: str | Path, timeout: float, pytest: bool,
              env: Mapping[str, str] | None = None) -> tuple[str, str]:
    try:
        # stdin=DEVNULL: a trusted test reads nothing, and must not inherit a caller's pipe that may close.
        # env None: this process's environment. The prove cell's host gives command_env (lifecycle/runner.py).
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        return "failed", f"timed out after {timeout:g} s"
    except OSError as e:
        return "not run", _err(e)
    output = (proc.stdout + "\n" + proc.stderr).strip()
    tail = (output.splitlines() or [f"exit code {proc.returncode}"])[-1]
    return outcome(output, proc.returncode, pytest), tail


def outcome(output: str, returncode: int, pytest: bool = True) -> str:
    """passed | failed | missing | not run, from a pytest or unittest summary and the exit code."""
    counts = summary_counts(output)
    if counts is None:  # no summary: pytest did not run at all, or a custom command's own output
        if pytest:
            return "missing" if returncode in (4, 5) else "not run"
        return "passed" if returncode == 0 else "failed"
    if counts.get("failed") or counts.get("xfailed") or counts.get("xpassed"):
        return "failed"
    if counts.get("error"):
        return "not run"  # pytest: setup or collection error, so the test never ran
    if not counts.get("passed") and not counts.get("skipped"):
        return "missing"
    return "passed" if counts.get("passed") and not counts.get("skipped") and returncode == 0 else "not run"



def summary_counts(output: str) -> dict[str, int] | None:
    pytest_lines = _PYTEST_SUMMARY.findall(output)
    if pytest_lines:
        words = re.findall(r"(\d+) ([a-z]+)", pytest_lines[-1])
        return {{"errors": "error", "warnings": "warning"}.get(w, w): int(n) for n, w in words}
    ran = _UNITTEST_RAN.findall(output)
    ends = _UNITTEST_END.findall(output)
    if not ran or not ends:
        return None
    total, (verdict, extra) = int(ran[-1]), ends[-1]
    counts = {"passed": total}
    for item in filter(None, (x.strip() for x in extra.split(","))):
        key, _, n = item.partition("=")
        if key.strip() in _UNITTEST_KEYS and n.strip().isdigit():
            name = _UNITTEST_KEYS[key.strip()]
            counts[name] = counts.get(name, 0) + int(n)
            counts["passed"] -= int(n)
    if verdict == "FAILED" and not counts.get("failed"):
        counts["failed"] = 1
    return counts


