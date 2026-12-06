"""Build the agent cell's image (src/ontofactory/engine/cell/Dockerfile) and the prove cell's image
(check.Dockerfile beside it), each from a temporary folder.

    python tools/cell_image.py

Each folder holds the Dockerfile and, under site-packages/, the packages the image needs, copied from the Python that
runs this script with each file checked against the sha256 in its RECORD: pytest and its dependencies for the agent
cell, and hypothesis besides for the prove cell. PyPI's file host refuses this network's TLS handshakes, so the images
take these from the factory's own installation. DISTS and CHECK_DISTS pin the versions.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ontofactory.engine import claude  # noqa: E402

DISTS = {"pytest": "9.2.0", "pluggy": "1.7.0", "iniconfig": "2.3.1", "packaging": "26.3", "pygments": "2.21.0"}
CHECK_DISTS = {**DISTS, "hypothesis": "6.170.15", "sortedcontainers": "2.4.0"}


def stage(name: str, version: str, out: Path) -> int:
    """Copy the installed files of one distribution into out, each checked against its RECORD; returns how many."""
    dist = importlib.metadata.distribution(name)
    if dist.version != version:
        raise SystemExit(f"cell_image: {name} is {dist.version} here, not the pinned {version}")
    copied = 0
    for file in dist.files or ():
        unhashed_metadata = file.hash is None and file.parts[0].endswith(".dist-info")  # RECORD, INSTALLER
        if ".." in file.parts or file.suffix == ".pyc" or (file.hash is None and not unhashed_metadata):
            continue  # a script outside site-packages, or a compiled file
        data = file.locate().read_bytes()
        if file.hash is not None:
            digest = base64.urlsafe_b64encode(hashlib.new(file.hash.mode, data).digest()).rstrip(b"=").decode()
            if digest != file.hash.value:
                raise SystemExit(f"cell_image: {file} of {name} {version} does not match its RECORD")
        target = out / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        copied += 1
    return copied


def build(docker: str, dockerfile: str, dists: dict[str, str], tag: str) -> int:
    with tempfile.TemporaryDirectory(prefix="ontofactory-cell-image-") as tmp:
        context = Path(tmp)
        shutil.copy(claude.CELL / dockerfile, context / "Dockerfile")
        for name, version in dists.items():
            print(f"cell_image: {name} {version}: {stage(name, version, context / 'site-packages')} files checked")
        return subprocess.run([docker, "build", "--tag", tag, str(context)]).returncode


def main() -> int:
    docker = claude.docker_cli()
    if not docker:
        raise SystemExit("cell_image: no docker CLI at an absolute path on PATH")
    return (build(docker, "Dockerfile", DISTS, claude.CELL_IMAGE)
            or build(docker, "check.Dockerfile", CHECK_DISTS, claude.CHECK_IMAGE))


if __name__ == "__main__":
    sys.exit(main())
