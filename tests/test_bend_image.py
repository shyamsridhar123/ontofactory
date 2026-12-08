"""Packaging trust boundaries; the real Docker checks run via tools/bend_image.py."""

import hashlib
import importlib.util
import subprocess
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("bend_image", Path(__file__).resolve().parents[1] / "tools/bend_image.py")
image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(image)


def test_only_pinned_blobs_are_staged(tmp_path, monkeypatch):
    repo = tmp_path / "source with spaces"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).decode().strip()

    git("init", "--quiet")
    (repo / "bend2/effs").mkdir(parents=True)
    paths = ["LICENSE", "bend2/main.ts", "bend2/bend.ts", "bend2/comp.ts", "bend2/safe.ts",
             "bend2/bendtt.lean", "bend2/base.bend", "bend2/effs/print.c", "bend2/effs/print.js"]
    for path in paths + ["unrelated"]:
        (repo / path).write_bytes(b"exact\r\nbytes\n")
    git("-c", "core.autocrlf=false", "add", ".")
    monkeypatch.setattr(image, "UPSTREAM", git("write-tree"))
    (repo / ".git/info/attributes").write_text("*.ts export-ignore\n")
    (repo / "bend2/main.ts").write_text("dirty source")
    (repo / "bend2/effs/.env").write_text("never copy me")
    dest = tmp_path / "stage"
    image.stage_sources(repo, dest)
    assert {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()} == set(paths)
    assert all((dest / p).read_bytes() == b"exact\r\nbytes\n" for p in paths)


def test_download_digest_is_checked_on_the_staged_bytes(tmp_path):
    src, dest = tmp_path / "download", tmp_path / "context" / "download"
    dest.parent.mkdir()
    src.write_bytes(b"pinned")
    digest = hashlib.sha256(b"pinned").hexdigest()
    image.copy_checked(src, dest, digest)
    assert dest.read_bytes() == b"pinned"
    src.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA256"):
        image.copy_checked(src, dest, digest)


@pytest.mark.parametrize("ref", ["latest", "some:tag", "sha256:abc", "sha256:" + "A" * 64])
def test_verify_rejects_non_image_ids_before_running_docker(ref):
    with pytest.raises(ValueError, match="image ID"):
        image.verify("not-a-docker-executable", ref)


def test_documented_base_pins_match_dockerfile():
    bases = [ln.split()[1] for ln in (image.CELL / "bend.Dockerfile").read_text().splitlines()
             if ln.startswith("FROM ") and ln.split()[1] != "base"]
    assert bases == list(image.BASES)
    assert all(image.IMAGE_ID.fullmatch(ref.split("@")[1]) for ref in bases)


def test_host_client_cannot_come_from_checkout(monkeypatch):
    monkeypatch.setattr(image.shutil, "which", lambda _: str(image.ROOT / "docker.exe"))
    with pytest.raises(ValueError, match="outside the checkout"):
        image.executable("docker")


def test_probes_use_image_id_without_host_mounts_or_inherited_proxy_values(monkeypatch):
    calls = []

    def record(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=b"linux/amd64\n")

    monkeypatch.setattr(image, "run", record)
    ref = "sha256:" + "1" * 64
    image.verify("docker", ref)
    checks = [args for args in calls if args[1] == "run"]
    assert checks
    for args in checks:
        assert ref in args and {"--pull=never", "--network=none", "--read-only",
                                "--cap-drop=ALL", "--security-opt=no-new-privileges"} <= set(args)
        assert not any(arg.startswith(("--volume", "--mount", "--env-file", "--privileged", "-v")) for arg in args)
        assert all(args[i+1].endswith("=") for i, arg in enumerate(args) if arg == "--env")
