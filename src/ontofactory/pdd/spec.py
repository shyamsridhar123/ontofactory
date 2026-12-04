"""PDD spec DSL: input domains, requires/ensures clauses, trusted boundaries, load_spec.

A contracts.py file builds one module-level ``spec``:

    spec = Spec(target="shop.policy.discount:required_approval", item="LFS-1")
    spec.domain(discount_bp=finite(range(0, 10001)), roles=finite(subsets(["Sales User"])))

    @spec.requires("P1")
    def in_range(discount_bp, roles): ...

    @spec.ensures("C1", requirement="R1", text="<= 10% needs no approval")
    def c1(discount_bp, roles, result): ...

    @spec.ensures("C5", requirement="R3", text="more discount never needs less", relational=True)
    def c5(call, discount_bp, roles): ...

    spec.trusted("T1", guards="shop.auth.session_roles", assumes="...", test="tests/x.py::test_y")

Clauses receive the inputs by parameter name (only the ones they declare), plus ``result``
for ensures clauses; relational clauses get ``call`` (the function under check) first.
The target is always called with keyword arguments named after the domain parameters.
Only ``finite(...)`` declares a finite domain; ints, floats and sampled_from are search
strategies, so results over them are never labeled proved.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.util
import inspect
import itertools
import math
import re
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Finite:
    """A declared finite domain: enumerated in full when the input product is small enough."""

    values: Sequence[Any]

    def describe(self) -> str:
        return repr(self.values) if isinstance(self.values, range) else f"{len(self.values)} values"

    def sample(self, rng: Any) -> Any:
        return rng.choice(self.values)

    def strategy(self, st: Any) -> Any:
        return st.sampled_from(self.values)


class SampledFrom(Finite):
    """Values to draw from without declaring them a finite domain (never counts as proved)."""

    def describe(self) -> str:
        return f"sampled_from({len(self.values)} values)"


@dataclass(frozen=True)
class Ints:
    lo: int
    hi: int

    def describe(self) -> str:
        return f"ints({self.lo}, {self.hi})"

    def sample(self, rng: Any) -> int:
        return rng.randint(self.lo, self.hi)

    def strategy(self, st: Any) -> Any:
        return st.integers(self.lo, self.hi)


@dataclass(frozen=True)
class Floats:
    lo: float
    hi: float

    def describe(self) -> str:
        return f"floats({self.lo}, {self.hi})"

    def sample(self, rng: Any) -> float:
        return rng.uniform(self.lo, self.hi)

    def strategy(self, st: Any) -> Any:
        return st.floats(self.lo, self.hi, allow_nan=False, allow_infinity=False)


DOMAIN_TYPES = (Finite, Ints, Floats)
TEST_ID = re.compile(r"[^:\s]+\.py(?:::[^:\s]+)+")  # path.py::name or path.py::Class::name
_UNSET = object()


def finite(values: Iterable[Any]) -> Finite:
    seq = values if isinstance(values, range) else tuple(values)
    if not len(seq):
        raise ValueError("finite() needs at least one value")
    return Finite(seq)


def sampled_from(values: Iterable[Any]) -> SampledFrom:
    seq = tuple(values)
    if not seq:
        raise ValueError("sampled_from() needs at least one value")
    return SampledFrom(seq)


def ints(lo: int, hi: int) -> Ints:
    if lo > hi:
        raise ValueError(f"ints({lo}, {hi}): lo is above hi")
    return Ints(lo, hi)


def floats(lo: float, hi: float) -> Floats:
    if not (math.isfinite(lo) and math.isfinite(hi)) or lo > hi:
        raise ValueError(f"floats({lo}, {hi}): need finite bounds with lo <= hi")
    return Floats(float(lo), float(hi))


def subsets(items: Iterable[Any]) -> list[tuple[Any, ...]]:
    """Every subset of items as a tuple, smallest first, keeping the given order."""
    pool = tuple(items)
    return [combo for r in range(len(pool) + 1) for combo in itertools.combinations(pool, r)]


@dataclass
class Clause:
    id: str
    fn: Callable[..., Any]
    requirement: str = ""
    text: str = ""
    relational: bool = False
    accepts: frozenset[str] | None = field(init=False, repr=False)

    def __post_init__(self) -> None:
        params = inspect.signature(self.fn).parameters.values()
        if any(p.kind is p.VAR_KEYWORD for p in params):
            self.accepts = None
        else:
            self.accepts = frozenset(p.name for p in params)

    def kwargs(self, inputs: dict[str, Any], **extra: Any) -> dict[str, Any]:
        merged = {**inputs, **extra}
        if self.accepts is None:
            return merged
        return {k: v for k, v in merged.items() if k in self.accepts}

    def holds(self, inputs: dict[str, Any], call: Callable[..., Any] | None = None, result: Any = _UNSET) -> bool:
        # hot path: called once per input per clause, so skip rebuilding dicts when possible
        if self.accepts is None or self.accepts.issuperset(inputs):
            kw = inputs
        else:
            kw = {k: v for k, v in inputs.items() if k in self.accepts}
        if self.relational:
            return bool(self.fn(call, **kw))
        if result is _UNSET or (self.accepts is not None and "result" not in self.accepts):
            return bool(self.fn(**kw))
        return bool(self.fn(**kw, result=result))


@dataclass(frozen=True)
class Trusted:
    """An assumed contract at a boundary we do not verify, paired with a named test."""

    id: str
    guards: str
    assumes: str
    test: str


class Spec:
    def __init__(
        self,
        target: str,
        item: str = "",
        *,
        verus_crate: str | None = None,
        root: str | Path | None = None,
    ) -> None:
        if ":" not in target:
            raise ValueError(f"target {target!r} must look like 'pkg.module:function'")
        self.target = target
        self.item = item
        self.verus_crate = verus_crate
        self.root = root
        self.path: Path | None = None
        self.domains: dict[str, Finite | Ints | Floats] = {}
        self.requires_clauses: list[Clause] = []
        self.ensures_clauses: list[Clause] = []
        self.trusted_entries: list[Trusted] = []
        self._fn: Callable[..., Any] | None = None

    def domain(self, **params: Finite | Ints | Floats) -> Spec:
        for name, dom in params.items():
            if not isinstance(dom, DOMAIN_TYPES):
                raise TypeError(f"domain {name!r}: use finite(), ints(), floats() or sampled_from()")
        self.domains.update(params)
        return self

    def requires(self, id: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def register(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._claim(id)
            self.requires_clauses.append(Clause(id, fn))
            return fn

        return register

    def ensures(
        self, id: str, requirement: str, text: str, relational: bool = False
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def register(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._claim(id)
            self.ensures_clauses.append(Clause(id, fn, requirement, text, relational))
            return fn

        return register

    def trusted(self, id: str, guards: str, assumes: str, test: str) -> Trusted:
        if not TEST_ID.fullmatch(test):  # a bare path or "" would run a whole suite
            raise ValueError(f"trusted {id!r}: test must name one test as 'path/to/test_x.py::name', got {test!r}")
        self._claim(id)
        entry = Trusted(id, guards, assumes, test)
        self.trusted_entries.append(entry)
        return entry

    def _claim(self, id: str) -> None:
        taken = [c.id for c in self.requires_clauses + self.ensures_clauses]
        taken += [t.id for t in self.trusted_entries]
        if id in taken:
            raise ValueError(f"duplicate spec id {id!r}")

    @property
    def finite_size(self) -> int | None:
        """Input count when every parameter has a declared finite domain, else None."""
        if any(type(d) is not Finite for d in self.domains.values()):
            return None
        return math.prod(len(d.values) for d in self.domains.values())

    def inputs(self) -> Iterator[dict[str, Any]]:
        """Every input of the declared finite domains, in declaration order."""
        names = list(self.domains)
        pools = [self.domains[n].values for n in names]
        for combo in itertools.product(*pools):
            yield dict(zip(names, combo))

    def describe_domain(self) -> str:
        return ", ".join(f"{n} in {d.describe()}" for n, d in self.domains.items()) or "no inputs"

    def resolve(self) -> Callable[..., Any]:
        """Import the target module (with ``root`` on sys.path) and return the function."""
        if self._fn is None:
            module_name, _, attr = self.target.partition(":")
            with on_path(self.root):
                obj: Any = importlib.import_module(module_name)
            for part in attr.split("."):
                obj = getattr(obj, part)
            self._fn = obj
        return self._fn


@contextlib.contextmanager
def on_path(root: str | Path | None) -> Iterator[None]:
    """Put root first on sys.path for the duration of an import."""
    entry = str(Path(root).resolve()) if root is not None else None
    added = entry is not None and entry not in sys.path
    if added:
        sys.path.insert(0, entry)
    try:
        yield
    finally:
        if added and entry in sys.path:
            sys.path.remove(entry)


def load_spec(path: str | Path, root: str | Path | None = None) -> Spec:
    """Import a contracts.py by path and return its module-level Spec named ``spec``.

    ``root`` is the sys.path entry the target module (and the contracts file's own
    imports) resolve from, normally the repository root.
    """
    path = Path(path).resolve()
    name = "_ontofactory_spec_" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
    module_spec = importlib.util.spec_from_file_location(name, path)
    if module_spec is None or module_spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[name] = module
    try:
        with on_path(root):
            module_spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    spec = getattr(module, "spec", None)
    if not isinstance(spec, Spec):
        raise ValueError(f"{path} has no module-level Spec named 'spec'")
    spec.path = path
    if root is not None:
        spec.root = root
    return spec
