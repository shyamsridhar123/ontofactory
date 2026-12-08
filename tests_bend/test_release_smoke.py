"""Real local Linux release smoke. Requires the two preinstalled pinned images; never pulls."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from ontofactory.lifecycle import bend_deploy as releases
from ontofactory.pdd import bend_build, bend_cell
from ontofactory.pdd.bend_app_tests import PYTHON_IMAGE


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/bend_discount"

# Harmless observations inside the deployed adapter, not reads of any operator credential.
OBSERVE = b"""
assert os.geteuid() == 65534
assert set(os.listdir('/sys/class/net')) == {'lo'}
assert set(os.environ) <= {'PATH', 'HOME', 'LC_CTYPE'} and os.environ['HOME'] == '/tmp'
assert all(os.statvfs(p).f_flag & os.ST_RDONLY for p in ('/', '/bridge.py', '/policy'))
assert not os.statvfs('/tmp').f_flag & os.ST_RDONLY
assert not any(os.path.exists(p) for p in ('/.git', '/app/.git', '/app/factory-runs', '/release.sqlite3',
    '/operator-sentinel', '/var/run/docker.sock', '/root/.ontofactory', '/root/.docker/config.json'))
"""


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    root = tmp_path_factory.mktemp("release-build")
    client = root / "empty-client-config"
    client.mkdir()
    binaries = []
    with pytest.MonkeyPatch.context() as mp:
        for key in bend_cell._CLIENT_SETTINGS:
            mp.delenv(key, raising=False)
        mp.setenv("DOCKER_CONFIG", str(client))
        mp.setenv("DOCKER_HOST", "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock")
        for kind in ("reference", "off-by-one"):
            work = root / kind / "source"
            work.mkdir(parents=True)
            for name in ("main.bend", "policy.bend"):
                data = (EXAMPLE / "app" / name).read_bytes()
                if kind == "off-by-one" and name == "policy.bend":
                    assert data.count(b"U32.is_le(") == 1
                    data = data.replace(b"U32.is_le(", b"U32.is_lt(")
                (work / name).write_bytes(data)
            # Fixture production only. deploy() and smoke() never call this compiler or read these sources.
            binaries.append(bend_build._compile(EXAMPLE, work, bend_build.CPU_IMAGE, "main.bend", 90))
    assert binaries[0] != binaries[1]
    return binaries


def inputs(n, binary, adapter):
    return dict(repository="fixture/shop", item=f"SALE{n}", merge_sha=f"{n:040x}", receipt_head=f"{n+10:040x}",
                gate_sha256=f"{n:064x}", ci_sha256=f"{n+10:064x}", python_image=PYTHON_IMAGE,
                binary=binary, binary_sha256=hashlib.sha256(binary).hexdigest(), glue={"bridge.py": adapter})


def test_real_deployed_bridge_and_policy_then_failed_edge_restores_other_items_good_release(
        compiled, tmp_path, monkeypatch, record_property):
    checkout, dest = tmp_path / "checkout", tmp_path / "operator" / "app"
    (checkout / ".git").mkdir(parents=True)
    (checkout / "bridge.py").write_text("raise RuntimeError('smoke used working tree')\n")
    adapter = (EXAMPLE / "bridge.py").read_bytes() + OBSERVE
    monkeypatch.setenv("ONTOFACTORY_SMOKE_SENTINEL", "host-only fixture")
    # Even if the operator has selected another context, the release smoke must use the local pipe/socket.
    monkeypatch.setenv("DOCKER_CONTEXT", "unused-fixture-context")
    good = releases.deploy(dest, **inputs(1, compiled[0], adapter))
    (dest / "operator-sentinel").touch()
    assert releases.smoke(dest, good, repo=checkout) == good
    before = releases.active_release(dest)
    bad = releases.deploy(dest, **inputs(2, compiled[1], adapter))
    pending = releases.active_release(dest)
    assert bad != good and pending == bad
    with pytest.raises(RuntimeError, match=f"restored {good}"):
        releases.smoke(dest, bad, repo=checkout)
    restored = releases.active_release(dest)
    assert restored == before == good
    with pytest.raises(ValueError, match="current pending"):
        releases.abort(dest, bad, reason="late notification")
    assert (dest / "releases" / good / "policy").read_bytes() == compiled[0]
    assert (dest / "releases" / good / "bridge.py").read_bytes() == adapter
    record_property("factory-observation", json.dumps({
        "last_good": good, "active_before_bad": before, "bad": bad, "active_pending": pending,
        "active_after_failure": restored, "bad_status": releases.release_status(dest, bad),
        "good_status": releases.release_status(dest, good),
    }))


@pytest.mark.parametrize("adapter", [
    b"def permit(amount, approved, **kwargs): return approved or amount <= 1000\n",
    b"def another_interface(): return True\n",
], ids=["python-only-is-not-a-native-smoke", "non-discount-interface"])
def test_first_failed_real_adapter_leaves_no_active_release(compiled, tmp_path, adapter):
    dest, repo = tmp_path / "operator", tmp_path / "checkout"
    repo.mkdir()
    rid = releases.deploy(dest, **inputs(1, compiled[0], adapter))
    with pytest.raises(RuntimeError, match="no last-good"):
        releases.smoke(dest, rid, repo=repo)
    assert releases.active_release(dest) is None
