"""Host build protocol tests. The Docker stand-in does not attest a compiler or prove a law."""
import csv
import hashlib
import io
import json
import os
import struct
import sys
import tarfile
import time
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from ontofactory.pdd import bend_build, bend_cell
from ontofactory.pdd.bend_evidence import BendEvidence, BendIdentity, BendOutcome
from test_bend_manifest import ITEM, LAW, M, PROOF, SUBJECT, TEST, load, snapshot
from test_pdd_bend import git


IMAGE = "sha256:b7b61702f045c81e8b9bea8614fd737c7371e9eb95d20e939c1abbb7878bb738"
ENTRY = "policy/io.bend"
CID = "42" * 32
IO = ((Path(__file__).resolve().parents[1] / "examples/bend_discount/app/main.bend")
      .read_bytes().replace(b"./policy.bend", b"./discount.bend").replace(b"Policy.permit", b"Policy.approval")
      .replace(b"\n", b"\r\n"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def elf():
    # One ELF64 x86-64 executable segment containing the entry byte.
    ident = b"\x7fELF\x02\x01\x01".ljust(16, b"\0")
    return (struct.pack("<16sHHIQQQIHHHHHH", ident, 3, 62, 1, 120, 64, 0, 0, 64, 56, 1, 0, 0, 0)
            + struct.pack("<II6Q", 1, 5, 0, 0, 0, 121, 121, 4096) + b"\xc3")


@pytest.fixture
def case(snapshot):
    root, _ = snapshot
    (root / ".gitattributes").write_bytes(b"*.bend export-ignore\n")
    (root / ENTRY).write_bytes(IO)
    (root / "unlisted.bend").write_bytes(b"not in the closure\n")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Build fixture")
    revision = git(root, "rev-parse", "HEAD").decode().strip()
    m = load(root)
    ident = BendIdentity(backend="bend", item=ITEM, subject=SUBJECT, entrypoint=m.entrypoint,
                         approval_sha256=m.approval_digest(root), snapshot_sha256=m.candidate_digest(root),
                         toolchain_sha256=IMAGE[7:], required_laws=m.required_laws)
    proof = BendEvidence(version=1, producer="host-verifier", identity=ident, outcome=BendOutcome.KERNEL_ACCEPTED,
                         accepted_laws=m.required_laws, diagnostics_sha256="0" * 64).to_bytes() + b"\n"
    return root, m, dict(revision=revision, image=IMAGE, expected_approval=ident.approval_sha256,
                         evidence=proof, host_record_sha256=digest(proof), entry=ENTRY)


def archive(*, data=None, name="bend-runtime", kind=tarfile.REGTYPE, count=1):
    data = elf() if data is None else data
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for _ in range(count):
            member = tarfile.TarInfo(name)
            member.type = kind
            member.mode = 0o755
            if member.isreg():
                member.size = len(data)
            else:
                member.linkname = "/outside"
            tar.addfile(member, io.BytesIO(data))
    return buf.getvalue()


class Docker:
    def __init__(self, monkeypatch):
        self.calls = []
        self.artifact = archive()
        self.inspect = (IMAGE + " linux/amd64\n").encode()
        self.run = lambda argv: bend_cell.CellResult(0, b"", b"", None)
        monkeypatch.setattr(bend_cell, "_docker_cli", lambda *_: Path(sys.executable))
        monkeypatch.setattr(bend_cell, "_capture", self.capture)

    def capture(self, argv, cwd, env, deadline, limit):
        self.calls.append(argv)
        assert self.secret not in env and self.secret not in argv
        command = argv[1]
        if command == "run":
            Path(argv[argv.index("--cidfile") + 1]).write_text(CID, encoding="ascii")
            return self.run(argv)
        if command == "image":
            data = self.inspect
        elif command == "cp":
            assert argv[2:] == [CID + ":/var/tmp/bend-runtime", "-"]
            data = self.artifact
        else:
            assert argv[1:] == ["rm", "--force", "--volumes", CID]
            data = (CID + "\n").encode()
        return bend_cell.CellResult(0, data, b"", None)

    secret = "BUILD_TEST_SECRET"


@pytest.fixture
def docker(monkeypatch):
    monkeypatch.setenv(Docker.secret, "private")
    return Docker(monkeypatch)


def test_build_binds_raw_committed_bytes_and_validates_actual_binary(case, docker):
    root, m, args = case
    snapshot_digest = m.candidate_digest(root)
    for path in (ENTRY, LAW, PROOF, TEST, M):
        (root / path).unlink()  # Building must not even open these working files.

    def compile(argv):
        assert argv[argv.index("--entrypoint"):] == [
            "--entrypoint", "/opt/bend/bin/bend", IMAGE, "/work/" + ENTRY, "-o", "/var/tmp/bend-runtime"]
        mounts = [next(csv.reader([argv[i+1]])) for i, flag in enumerate(argv) if flag == "--mount"]
        host, = [mount for mount in mounts if "type=bind" in mount]
        assert {"readonly", "bind-recursive=disabled", "target=/work"} <= set(host)
        source = Path(next(f[7:] for f in host if f.startswith("source=")))
        assert not source.is_relative_to(root)
        assert {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()} == {ENTRY, SUBJECT}
        assert (source / ENTRY).read_bytes() == IO
        assert "--read-only" in argv and not {"--privileged", "--volume", "-v", "--volumes-from", "--rm"} & set(argv)
        for k, v in (("--network", "none"), ("--platform", "linux/amd64"), ("--user", "65534:65534"),
                     ("--cap-drop", "ALL"), ("--security-opt", "no-new-privileges"), ("--pull", "never")):
            assert argv[argv.index(k) + 1] == v
        assert [x for x in mounts if "type=volume" in x] == [["type=volume", "target=/var/tmp"]]
        assert not any("docker.sock" in x for x in argv)
        for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY"):
            assert proxy + "=" in argv and proxy.lower() + "=" in argv
        return bend_cell.CellResult(0, b"", b"", None)

    docker.run = compile
    artifact = bend_build.build_bend(root, m, **args)
    assert artifact.binary == elf()
    assert asdict(artifact.binding) == dict(snapshot_sha256=snapshot_digest, revision=args["revision"],
        evidence_sha256=digest(args["evidence"]), compiler_image=IMAGE, entry=ENTRY, binary_sha256=digest(elf()))
    assert [a[1] for a in docker.calls] == ["image", "run", "cp", "rm"]
    assert not Path(docker.calls[1][docker.calls[1].index("--cidfile") + 1]).parent.exists()


@pytest.mark.parametrize("outcome", [v.value for v in BendOutcome if v != BendOutcome.KERNEL_ACCEPTED] + ["success"])
def test_nonacceptance_rejected_even_with_its_own_host_pin(case, docker, outcome):
    root, m, args = case
    data = json.dumps({**json.loads(args["evidence"]), "outcome": outcome, "accepted_laws": []}).encode()
    with pytest.raises(ValueError):
        bend_build.build_bend(root, m, **{**args, "evidence": data, "host_record_sha256": digest(data)})
    assert not docker.calls


@pytest.mark.parametrize(("field", "value"), [("entrypoint", "other"), ("item", "OTHER"), ("subject", ENTRY),
    ("approval_sha256", "a" * 64), ("snapshot_sha256", "a" * 64), ("toolchain_sha256", "a" * 64),
    ("required_laws", ["other"])])
def test_pinned_acceptance_for_another_identity_is_not_build_authority(case, docker, field, value):
    root, m, args = case
    obj = json.loads(args["evidence"])
    obj["identity"][field] = value
    if field == "required_laws":
        obj["accepted_laws"] = value
    data = json.dumps(obj).encode()
    with pytest.raises(ValueError):
        bend_build.build_bend(root, m, **{**args, "evidence": data, "host_record_sha256": digest(data)})
    assert not docker.calls


@pytest.mark.parametrize(("key", "value"), [
    ("host_record_sha256", None), ("host_record_sha256", "1" * 64), ("expected_approval", "a" * 64),
    ("revision", "HEAD"), ("image", "latest"), ("image", "sha256:" + "1" * 64),
    ("entry", SUBJECT), ("entry", PROOF), ("entry", LAW), ("entry", TEST), ("entry", "unlisted.bend"),
    ("entry", "../policy/io.bend"), ("entry", "/work/" + ENTRY), ("entry", ENTRY.upper()),
    ("timeout_s", 0), ("timeout_s", float("nan")), ("timeout_s", float("inf")),
])
def test_wrong_build_input_never_starts_docker(case, docker, key, value):
    root, m, args = case
    with pytest.raises(ValueError):
        bend_build.build_bend(root, m, **{**args, key: value})
    assert not docker.calls


def test_independent_pin_is_for_presented_bytes_not_normalized_json(case, docker):
    root, m, args = case
    with pytest.raises(ValueError):
        bend_build.build_bend(root, m, **{**args, "evidence": args["evidence"].strip()})
    assert not docker.calls


@pytest.mark.parametrize("detached", [
    b"Policy.approval(basis_points, approved)",
    b"Bool.or(approved, U32.is_le(basis_points, 1000))",
])
def test_reviewed_entry_cannot_hide_a_second_decision(case, docker, detached):
    root, m, args = case
    # Even keeping the policy call cannot authorize an additional decision afterward.
    changed = IO.replace(b"Policy.approval(basis_points, approved)",
                         b"Bool.or(" + detached + b", True{})")
    (root / ENTRY).write_bytes(changed)
    git(root, "add", ENTRY)
    git(root, "commit", "-qm", "Alternate IO decision")
    args["revision"] = git(root, "rev-parse", "HEAD").decode().strip()
    obj = json.loads(args["evidence"])
    obj["identity"]["snapshot_sha256"] = m.candidate_digest(root)
    args["evidence"] = json.dumps(obj).encode()
    args["host_record_sha256"] = digest(args["evidence"])
    with pytest.raises(ValueError, match="reviewed delegation"):
        bend_build.build_bend(root, m, **args)
    assert not docker.calls


def test_committed_manifest_must_agree_with_the_supplied_manifest(case, docker):
    root, m, args = case
    with pytest.raises(ValueError):
        bend_build.build_bend(root, replace(m, interface="different"), **args)
    assert not docker.calls


@pytest.mark.parametrize("path", [SUBJECT, ENTRY, PROOF, TEST])
def test_old_proof_is_not_authority_for_changed_committed_bytes(case, docker, path):
    root, m, args = case
    (root / path).write_bytes(b"changed")
    git(root, "add", path)
    git(root, "commit", "-qm", "Changed closure")
    with pytest.raises(ValueError):
        bend_build.build_bend(root, m, **{**args, "revision": git(root, "rev-parse", "HEAD").decode().strip()})
    assert not docker.calls


@pytest.mark.parametrize("already", [False, True])
def test_superseded_head_never_returns_an_artifact(case, docker, already):
    root, m, args = case
    def advance(_):
        git(root, "commit", "--allow-empty", "-qm", "A different commit with the same tree")
        return bend_cell.CellResult(0, b"", b"", None)
    if already:
        advance(None)
    else:
        docker.run = advance
    with pytest.raises(ValueError, match="HEAD"):
        bend_build.build_bend(root, m, **args)
    if already:
        assert not docker.calls
    else:
        assert docker.calls[-1][1] == "rm"


@pytest.mark.parametrize("member", [dict(name="../bend-runtime"), dict(kind=tarfile.SYMTYPE),
    dict(kind=tarfile.LNKTYPE), dict(kind=tarfile.DIRTYPE), dict(count=2)])
def test_only_one_regular_output_is_read_without_extracting_a_tar(member):
    with pytest.raises(ValueError):
        bend_build._copied_binary(archive(**member))


def test_oversized_tar_header_is_rejected_without_allocating_its_payload():
    member = tarfile.TarInfo("bend-runtime")
    member.mode, member.size = 0o755, 1 << 40
    with pytest.raises(ValueError, match="regular compiler output"):
        bend_build._copied_binary(member.tobuf())


@pytest.mark.parametrize(("off", "replacement"), [(0, b"PE!!"), (4, b"\x01"), (5, b"\x02"), (6, b"\0"),
    (16, b"\x01\0"), (18, b"\xb7\0"), (24, b"\0" * 8), (32, b"\xff" * 8), (68, b"\x04")])
def test_rejects_non_native_or_non_executable_elf(off, replacement):
    data = bytearray(elf())
    data[off:off + len(replacement)] = replacement
    with pytest.raises(ValueError, match="ELF"):
        bend_build._copied_binary(archive(data=bytes(data)))


def test_truncated_elf_is_not_bound(case, docker):
    root, m, args = case
    docker.artifact = archive(data=elf()[:-1])
    with pytest.raises(ValueError, match="ELF"):
        bend_build.build_bend(root, m, **args)
    assert docker.calls[-1][1] == "rm"


def test_nonzero_compiler_exit_is_not_a_build(case, docker):
    root, m, args = case
    docker.run = lambda _: bend_cell.CellResult(1, b"", b"compile error", None)
    with pytest.raises(RuntimeError, match="compile"):
        bend_build.build_bend(root, m, **args)
    assert [a[1] for a in docker.calls] == ["image", "run", "rm"]


@pytest.mark.parametrize("stage", ["cp", "rm"])
def test_copy_or_cleanup_failure_never_issues_a_binding(tmp_path, docker, monkeypatch, stage):
    source = tmp_path / "source"
    source.mkdir()
    def fail_once(argv, *args):
        response = docker.capture(argv, *args)
        if argv[1] == stage:
            monkeypatch.setattr(bend_cell, "_capture", docker.capture)
            return bend_cell.CellResult(None, b"", b"", "timeout")
        return response
    monkeypatch.setattr(bend_cell, "_capture", fail_once)
    with pytest.raises(RuntimeError, match="timeout"):
        bend_build._compile(tmp_path / "repo", source, IMAGE, ENTRY, 5)
    assert [a[1:] for a in docker.calls][-1] == ["rm", "--force", "--volumes", CID]
    assert [a[1] for a in docker.calls].count("rm") == (2 if stage == "rm" else 1)


def test_wrong_local_image_metadata_never_runs(case, docker):
    root, m, args = case
    docker.inspect = (IMAGE + " linux/arm64\n").encode()
    with pytest.raises(RuntimeError):
        bend_build.build_bend(root, m, **args)
    assert [a[1] for a in docker.calls] == ["image"]


def test_client_timeout_cleans_up_its_own_container_without_copying(case, monkeypatch):
    capture = bend_cell._capture
    docker = Docker(monkeypatch)
    root, m, args = case
    def stall(_):
        return capture([sys.executable, "-I", "-S", "-c", "import time; time.sleep(20)"],
                       root, dict(os.environ), time.monotonic() + 0.1, 128)
    docker.run = stall
    with pytest.raises(RuntimeError, match="timeout"):
        bend_build.build_bend(root, m, **args)
    assert [a[1] for a in docker.calls] == ["image", "run", "rm"]
