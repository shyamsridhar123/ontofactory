"""Mutation check: first-order AST mutants of the spec's target function, a kill matrix
mutant x clause, and equivalent-mutant detection on fully finite domains.

Operators: comparison swap, boundary shift (+/-1 on int constants), and/or swap, not
removal, return swap (among the names/constants the function returns), branch deletion
(if-body replaced by its else branch, or by ``pass`` when there is none).

Each mutant is compiled into a copy of the target module's globals, so the module itself
is never touched. A mutant that raises on a valid input is killed, but no clause gets
credit for it. Every ensures clause that holds on the original must kill at least one
mutant; one that kills none is vacuous. When no mutant changes the target's behaviour (no
mutation site, or every mutant equivalent) the check cannot tell, and every such clause is
"untested" instead: neither vacuous nor shown to rule anything out.
"""

from __future__ import annotations

import ast
import copy
import difflib
import inspect
import textwrap
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from .spec import Clause, Spec
from .verify import check, make_inputs, resolve_method

_CMP_SWAPS: dict[type, tuple[type, ...]] = {
    ast.Lt: (ast.LtE, ast.GtE),
    ast.LtE: (ast.Lt, ast.Gt),
    ast.Gt: (ast.GtE, ast.LtE),
    ast.GtE: (ast.Gt, ast.Lt),
    ast.Eq: (ast.NotEq,),
    ast.NotEq: (ast.Eq,),
    ast.In: (ast.NotIn,),
    ast.NotIn: (ast.In,),
    ast.Is: (ast.IsNot,),
    ast.IsNot: (ast.Is,),
}
_SYMBOL = {
    ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!=",
    ast.In: "in", ast.NotIn: "not in", ast.Is: "is", ast.IsNot: "is not",
}


@dataclass
class Mutant:
    id: str
    operator: str
    line: int
    description: str
    diff: str
    status: str = "survived"  # killed | survived | equivalent
    killed_by: list[str] = field(default_factory=list)
    crashed: bool = False  # raised on a valid input


@dataclass
class MutationReport:
    target: str
    method: str
    mutants: list[Mutant]
    killed: int
    equivalent: int
    survived: int
    per_clause_kills: dict[str, int]
    vacuous_clauses: list[str]
    baseline_failures: list[str] = field(default_factory=list)
    note: str = ""
    untested_clauses: list[str] = field(default_factory=list)  # no behaviour-changing mutant to test them

    @property
    def score(self) -> float | None:
        """killed / (total - equivalent); None when there is nothing to score."""
        scored = len(self.mutants) - self.equivalent
        return self.killed / scored if scored else None

    @property
    def survivors(self) -> list[Mutant]:
        return [m for m in self.mutants if m.status == "survived"]


class _Mutator(ast.NodeTransformer):
    """Applies mutation number ``target``; with target -1 it only counts the sites."""

    def __init__(self, target: int, returned: list[ast.expr]) -> None:
        self.target = target
        self.returned = returned
        self.count = 0
        self.applied: tuple[str, int, str] | None = None

    def _hit(self, operator: str, node: ast.AST, description: str) -> bool:
        hit = self.count == self.target
        self.count += 1
        if hit:
            self.applied = (operator, getattr(node, "lineno", 0), description)
        return hit

    def visit_Compare(self, node: ast.Compare) -> ast.AST:
        self.generic_visit(node)
        for i, op in enumerate(list(node.ops)):
            for new in _CMP_SWAPS.get(type(op), ()):
                if self._hit("comparison swap", node, f"`{_SYMBOL[type(op)]}` -> `{_SYMBOL[new]}`"):
                    node.ops[i] = new()
        return node

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        if type(node.value) is int:
            for delta in (1, -1):
                if self._hit("boundary shift", node, f"`{node.value}` -> `{node.value + delta}`"):
                    return ast.copy_location(ast.Constant(node.value + delta), node)
        return node

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:
        self.generic_visit(node)
        old, new = ("and", ast.Or) if isinstance(node.op, ast.And) else ("or", ast.And)
        if self._hit("and/or swap", node, f"`{old}` -> `{'or' if old == 'and' else 'and'}`"):
            node.op = new()
        return node

    def visit_UnaryOp(self, node: ast.UnaryOp) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.Not) and self._hit("not removal", node, "drop `not`"):
            return node.operand
        return node

    def visit_Return(self, node: ast.Return) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.value, (ast.Name, ast.Constant)):
            current = ast.dump(node.value)
            for alt in self.returned:
                if ast.dump(alt) == current:
                    continue
                desc = f"return `{ast.unparse(node.value)}` -> `{ast.unparse(alt)}`"
                if self._hit("return swap", node, desc):
                    node.value = copy.deepcopy(alt)
                    break
        return node

    def visit_If(self, node: ast.If) -> ast.AST:
        self.generic_visit(node)
        desc = "if-body replaced by its else branch" if node.orelse else "if-body deleted (pass)"
        if self._hit("branch deletion", node, desc):
            node.body = copy.deepcopy(node.orelse) if node.orelse else [ast.Pass()]
        return node


def _returned_values(fdef: ast.AST) -> list[ast.expr]:
    seen: set[str] = set()
    out: list[ast.expr] = []
    for node in ast.walk(fdef):
        if isinstance(node, ast.Return) and isinstance(node.value, (ast.Name, ast.Constant)):
            key = ast.dump(node.value)
            if key not in seen:
                seen.add(key)
                out.append(node.value)
    return out


def generate_mutants(
    fdef: ast.FunctionDef | ast.AsyncFunctionDef,
) -> Iterator[tuple[tuple[str, int, str], ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Yield ((operator, line, description), mutated copy) for each site in the body."""
    returned = _returned_values(fdef)
    counter = _Mutator(-1, returned)
    for stmt in copy.deepcopy(fdef.body):
        counter.visit(stmt)
    for k in range(counter.count):
        clone = copy.deepcopy(fdef)
        mutator = _Mutator(k, returned)
        clone.body = [mutator.visit(stmt) for stmt in clone.body]
        if mutator.applied is not None:
            yield mutator.applied, clone


def function_ast(fn: Callable[..., Any]) -> tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]:
    """The target's FunctionDef (decorators dropped, file line numbers) and its file name."""
    fn = inspect.unwrap(fn)
    if fn.__qualname__ != fn.__name__:
        raise ValueError(f"{fn.__qualname__}: mutation needs a module-level function")
    lines, first = inspect.getsourcelines(fn)
    tree = ast.parse(textwrap.dedent("".join(lines)))
    fdef = tree.body[0]
    if not isinstance(fdef, (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise ValueError(f"{fn.__qualname__}: source is not a function definition")
    ast.increment_lineno(tree, first - 1)
    fdef.decorator_list = []
    return fdef, inspect.getsourcefile(fn) or "<mutant>"


def _compile(fdef: ast.FunctionDef | ast.AsyncFunctionDef, fn: Callable[..., Any], filename: str) -> Any:
    module = ast.fix_missing_locations(ast.Module(body=[fdef], type_ignores=[]))
    namespace = dict(inspect.unwrap(fn).__globals__)
    exec(compile(module, filename, "exec"), namespace)
    return namespace[fdef.name]


def _outcome(fn: Callable[..., Any], inputs: dict[str, Any]) -> tuple[Any, ...]:
    try:
        value = fn(**inputs)
    except Exception as e:
        return ("raised", type(e))
    return ("returned", type(value), value)


def _same_outputs(spec: Spec, original: Callable[..., Any], mutant: Callable[..., Any]) -> bool:
    """True when the mutant matches the original on every domain input requires() admits."""
    for inp in spec.inputs():
        if all(r.holds(inp) for r in spec.requires_clauses):
            if _outcome(original, inp) != _outcome(mutant, inp):
                return False
    return True


def _diff(before: str, after: str) -> str:
    lines = difflib.unified_diff(
        before.splitlines(), after.splitlines(), "original", "mutant", n=1, lineterm=""
    )
    return "\n".join(lines)


def mutation_check(
    spec: Spec,
    method: str = "auto",
    max_exhaustive: int = 2_000_000,
    examples: int = 2000,
    seed: int = 0,
) -> MutationReport:
    """Mutate the target, check every mutant with the same inputs as the original.

    symbolic and verus are too slow or not applicable per mutant, so they fall back to
    auto (exhaustive when the declared finite domain is small enough).
    """
    note = ""
    if method in ("symbolic", "verus"):
        note, method = f"{method} does not run per mutant; mutants used auto", "auto"
    method = resolve_method(spec, method, max_exhaustive)
    inputs: Iterable[dict[str, Any]] | None = make_inputs(spec, method, examples, seed)
    if inputs is None:
        note, method = "hypothesis is not installed; mutants used sampled inputs", "sampled"
        inputs = make_inputs(spec, method, examples, seed)
    assert inputs is not None
    fn = spec.resolve()
    baseline = check(spec, fn, inputs, method)
    holds = {r.clause for r in baseline.clause_results if r.status in ("proved", "checked")}
    good: list[Clause] = [c for c in spec.ensures_clauses if c.id in holds]
    failures = [c.id for c in spec.ensures_clauses if c.id not in holds]
    fdef, filename = function_ast(fn)
    original = ast.unparse(fdef)
    seen = {original}
    size = spec.finite_size
    can_compare = bool(good) and size is not None and size <= max_exhaustive
    mutants: list[Mutant] = []
    for (operator, line, description), mutated in generate_mutants(fdef):
        source = ast.unparse(mutated)
        if source in seen:
            continue
        seen.add(source)
        mutant_fn = _compile(mutated, fn, filename)
        # ponytail: no per-mutant time budget, so a mutant that loops forever hangs the run;
        # add a subprocess or trace budget once targets with loops show up.
        res = check(spec, mutant_fn, inputs, method, clauses=good)
        killed_by = [
            r.clause
            for r in res.clause_results
            if r.status == "refuted" or (r.status == "error" and not r.target_raised)
        ]
        crashed = any(r.target_raised for r in res.clause_results)
        status = "killed" if killed_by or crashed else "survived"
        if status == "survived" and can_compare and _same_outputs(spec, fn, mutant_fn):
            status = "equivalent"
        mutants.append(
            Mutant(
                f"M{len(mutants) + 1}", operator, line, description,
                _diff(original, source), status, killed_by, crashed,
            )
        )
    per_clause = {c.id: sum(c.id in m.killed_by for m in mutants) for c in good}
    testable = any(m.status != "equivalent" for m in mutants)
    if not mutants:
        note = "; ".join(filter(None, [note, "no mutation sites in the target"]))
    elif not testable:
        note = "; ".join(filter(None, [note, "every mutant is equivalent to the target"]))
    return MutationReport(
        target=spec.target,
        method=method,
        mutants=mutants,
        killed=sum(m.status == "killed" for m in mutants),
        equivalent=sum(m.status == "equivalent" for m in mutants),
        survived=sum(m.status == "survived" for m in mutants),
        per_clause_kills=per_clause,
        vacuous_clauses=[cid for cid, n in per_clause.items() if n == 0] if testable else [],
        baseline_failures=failures,
        note=note,
        untested_clauses=[] if testable else list(per_clause),
    )
