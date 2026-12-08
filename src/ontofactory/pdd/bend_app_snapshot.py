"""Bounded, literal Git-object reads for the application cell. Never a checkout or archive."""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from . import bend_cell as cell
from .bend_manifest import _validate_file_set


_MIB = 1024 * 1024


class GitInputs:
    def __init__(self, repo: Path, private: Path, deadline: float):
        self.repo, self.private, self.deadline = repo, private, deadline
        dirs = (Path(s).resolve() for s in os.get_exec_path() if Path(s).is_absolute())
        path = os.pathsep.join(str(p) for p in dirs if cell._outside_inputs(p, repo))
        git = shutil.which("git.exe" if os.name == "nt" else "git", path=path)
        if not git or not cell._outside_inputs(Path(git).resolve(strict=True), repo):
            raise ValueError("trusted Git executable required outside the checkout")
        self.exe = git
        self.env = {**cell.host_env(), "PATH": path, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1",
                    "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.cache: dict[str, bytes] = {}
        self.total = 0

    def git(self, *args, limit=256) -> bytes:
        if time.monotonic() >= self.deadline:
            raise RuntimeError("application snapshot timeout")
        result = cell._capture([self.exe, "--no-pager", "--no-replace-objects", "--literal-pathspecs",
                                "-C", str(self.repo), *args], self.private, self.env, self.deadline, limit)
        if result.error or result.returncode or result.stderr:
            raise ValueError(f"cannot read Git application inputs: {args[0]}: {result.error or result.returncode}")
        return result.stdout

    def head(self, revision):
        if self.git("rev-parse", "--verify", "HEAD^{commit}").decode().strip() != revision:
            raise ValueError("application revision is not current HEAD")

    def tree(self, revision):
        raw = self.git("ls-tree", "--full-tree", "-rlz", revision, limit=2 * _MIB)
        result = {}
        for line in raw.split(b"\0"):
            if line:
                meta, name = line.split(b"\t", 1)
                mode, kind, oid, size = meta.split()
                result[name.decode()] = (mode, kind, oid.decode("ascii"), size)
        return result

    def blob(self, tree, name):
        if name not in tree:
            raise ValueError(f"missing regular Git blob: {name}")
        mode, kind, oid, size = tree[name]
        if mode not in (b"100644", b"100755") or kind != b"blob" or not re.fullmatch(r"[a-f0-9]{40}", oid):
            raise ValueError(f"not a regular Git blob: {name}")
        if oid not in self.cache:
            length = int(size)
            self.total += length
            if not 0 <= length <= 4 * _MIB or self.total > 64 * _MIB:
                raise ValueError("application Git blob size budget exceeded")
            data = self.git("cat-file", "blob", oid, limit=length + 1)
            if len(data) != length:
                raise ValueError(f"wrong Git blob size: {name}")
            self.cache[oid] = data
        return self.cache[oid]

    def stage(self, tree, names, dest):
        names = tuple(names)
        _validate_file_set(names)
        # Bound materialized bytes, too: many paths can name the same large Git blob.
        if len(names) > 2048 or sum(len(self.blob(tree, name)) for name in names) > 64 * _MIB:
            raise ValueError("application snapshot budget exceeded")
        dest.mkdir(mode=0o755)
        for name in names:
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as f:
                f.write(self.blob(tree, name))
            if os.name != "nt":
                target.chmod(0o755 if tree[name][0] == b"100755" else 0o644)
        if os.name != "nt":
            dest.chmod(0o755)
            for folder in dest.rglob("*"):
                if folder.is_dir():
                    folder.chmod(0o755)
