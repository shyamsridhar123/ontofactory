"""Adapters: one per framework, each reading that framework's declarations into the neutral ontology.

The core (ontology/, lifecycle/check.py) names no framework. An adapter is a module or package under
ontofactory.adapters that holds ADAPTER, an Adapter. It owns [ontology] config keys, writes facts through
ontology.build.Emit, and gives the check rules and the text agents read what only its framework knows. Discovery reads
the modules in this package, so no core file names an adapter.

Ontology readers only read files. They never import or run target code, open a socket, database or subprocess;
they iterate in sorted order and give the same bytes under any hash seed. Optional qualification backends are
separate host operations. Discovering adapters or registering commands must not start those operations.
"""

from __future__ import annotations

import functools
import importlib
import pkgutil
from collections.abc import Iterable, Mapping
from pathlib import Path

from .. import pyast
from ..ontology.words import NEUTRAL_WORDS


class Adapter:
    """What one framework adds to the core. The defaults read nothing and add nothing."""

    name = ""  # the module name under ontofactory.adapters
    VERSION = 1  # bump when output changes for the same tree
    owns: dict[str, list[str]] = {}  # [ontology] keys it owns, with defaults; setting one enables it
    path_keys: tuple[str, ...] = ()  # owned keys that hold repo paths: replay maps .ontofactory/upstream/ in them,
    #                                  and a directory among them is a code root of the build
    words: dict[str, str] = {}  # display words and prompt passages, over NEUTRAL_WORDS
    idioms = pyast.Idioms()  # field-access idioms of the framework's records
    ignored_attrs: frozenset[str] = frozenset()  # attribute names that are never fields
    framework: tuple[str, ...] = ()  # top-level packages of the framework (B1, R-ACCESS)
    ignored_calls: frozenset[str] = frozenset()  # framework calls B1 leaves out
    access_calls: frozenset[str] = frozenset()  # last names of framework callees that check access
    access_methods: frozenset[str] = frozenset()  # method names that check access on any receiver

    def qualification_backend(self):
        """Optional trusted application verifier. Discovery alone must not execute a test or read a profile."""
        return None

    def read(self, emit, settings: dict[str, list[str]], root: Path) -> None:
        """Write this framework's facts through emit. settings: the owned keys, defaults filled; paths are relative
        to root."""

    def test_module(self, stem: str) -> bool:
        """Whether a module with this file stem is a test module: pytest's test_*.py unless the framework says
        otherwise."""
        return stem.startswith("test_")

    def mentions(self, path: Path, onto) -> set[str]:
        """Entity and EntryPoint ids a test module names."""
        return set()

    def reach_roots(self, change) -> set[str]:
        """Functions the test environment runs by itself (code graph ids)."""
        return set()

    def changed_fields(self, change) -> set[tuple[str, str]]:
        """(entity key, fieldname) of each field the change adds or alters."""
        return set()

    def access_changes(self, change) -> tuple[list[str], list[str], set[str]]:
        """(declaration findings, hook findings, hook functions) of R-ACCESS."""
        return [], [], set()

    def migrate(self, data: dict) -> dict | None:
        """An older saved ontology this adapter wrote, as the current version; None when it did not write it."""
        return None


@functools.cache
def available() -> dict[str, Adapter]:
    """Every adapter in this package by name, sorted by name."""
    found = {}
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        adapter = getattr(importlib.import_module(f"{__name__}.{info.name}"), "ADAPTER", None)
        if isinstance(adapter, Adapter):
            found[adapter.name] = adapter
    return found


def qualification_backends():
    """Only installed adapters can provide host code, never a backend name or module from a receipt."""
    return tuple(b for a in available().values() if (b := a.qualification_backend()) is not None)


def backend_for_profile(profile):
    matches = [b for b in qualification_backends() if type(profile) is b.profile_type]
    if len(matches) != 1:
        raise ValueError("expected one installed backend for the operator-reviewed application profile")
    return matches[0]


def backend_for_id(identifier):
    matches = [b for b in qualification_backends() if b.backend_id == identifier]
    if len(matches) != 1:
        raise ValueError("unverified: unknown or ambiguous application backend")
    return matches[0]


def owned_keys() -> dict[str, tuple[str, list[str]]]:
    """[ontology] key -> (adapter name, default) for every key an adapter owns."""
    return {key: (adapter.name, list(default)) for adapter in available().values()
            for key, default in adapter.owns.items()}


def settings(config: object) -> dict[str, list[str]]:
    """The owned keys config sets: config.ontology.settings of a Config, else the keys a dict or an object holds at
    its top level or in its ontology section."""
    ontology = _get(config, "ontology")
    found = dict(_get(ontology, "settings") or {})
    for key in owned_keys():
        for scope in (config, ontology):
            value = _get(scope, key)
            if value is not None and key not in found:
                found[key] = list(value)
    return found


def enabled(config: object, given: Mapping[str, Iterable[str]] | None = None) -> list[Adapter]:
    """[ontology] adapters, in its order, else each adapter (by name) whose owned keys config or given set."""
    names = list(_get(_get(config, "ontology"), "adapters") or _get(config, "adapters") or [])
    found = available()
    if names:
        return [found[name] for name in names]
    keys = set(settings(config)) | set(given or {})
    return [adapter for adapter in found.values() if keys & set(adapter.owns)]


def settings_for(adapter: Adapter, config: object,
                 given: Mapping[str, Iterable[str]] | None = None) -> dict[str, list[str]]:
    """The keys adapter owns, from given, then config, then its defaults."""
    have = settings(config) | {key: list(value) for key, value in (given or {}).items()}
    return {key: list(have.get(key, default)) for key, default in adapter.owns.items()}


def words(config: object) -> dict[str, str]:
    """NEUTRAL_WORDS overlaid with the words of the first enabled adapter."""
    first = enabled(config)[:1]
    return {**NEUTRAL_WORDS, **(first[0].words if first else {})}


def idioms(adapters: Iterable[Adapter]) -> pyast.Idioms:
    """The union of the adapters' idioms."""
    found = [a.idioms for a in adapters]
    return pyast.Idioms(read_calls=frozenset().union(*(i.read_calls for i in found)),
                        write_calls=frozenset().union(*(i.write_calls for i in found)),
                        row_calls=frozenset().union(*(i.row_calls for i in found)),
                        builtin_access=any(i.builtin_access for i in found))


def migrate(data: dict) -> dict:
    """A saved ontology of an older version through the adapter that claims it, then pii as the build fills it."""
    from ..ontology.build import fill_pii

    for adapter in available().values():
        out = adapter.migrate(data)
        if out is not None:
            fill_pii(out["nodes"])
            return out
    raise ValueError(f"no adapter claims an ontology of version {data.get('version', 1)!r}")


def _get(obj: object, name: str) -> object:
    if obj is None:
        return None
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)
