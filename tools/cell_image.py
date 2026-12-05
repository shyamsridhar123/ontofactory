"""Build the agent cell's image (src/ontofactory/engine/cell/Dockerfile) from a temporary folder.

    python tools/cell_image.py

The folder holds the Dockerfile and, under site-packages/, pytest and the packages it needs, copied from the Python
that runs this script with each file checked against the sha256 in its RECORD. PyPI's file host refuses this network's
TLS handshakes, so the image takes these from the factory's own installation. DISTS pins the versions.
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


def main() -> int:
    docker = claude.docker_cli()
    if not docker:
        raise SystemExit("cell_image: no docker CLI at an absolute path on PATH")
    with tempfile.TemporaryDirectory(prefix="ontofactory-cell-image-") as tmp:
        context = Path(tmp)
        shutil.copy(claude.CELL / "Dockerfile", context / "Dockerfile")
        for name, version in DISTS.items():
            print(f"cell_image: {name} {version}: {stage(name, version, context / 'site-packages')} files checked")
        return subprocess.run([docker, "build", "--tag", claude.CELL_IMAGE, str(context)]).returncode


if __name__ == "__main__":
    sys.exit(main())
