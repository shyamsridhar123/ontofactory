"""One operator-authorized Python-to-native upgrade of a private, offline Sales Order sandbox."""
from __future__ import annotations

from . import frappe_checkpoint as site
from .frappe_gate import _hash
from .qualification import package_record_key


def _reason(exc):
    # Runner retains the top-level message only. Never include arbitrary paths or cell output.
    return str(exc) if isinstance(exc, site.RestoreFailure) else "checkpoint validation or stack cleanup"


def _validate_generation(store, generation):
    pin, saved, files = generation
    for digest in set(files.values()):
        store._read(digest, 4 * 1024**2)
    for name in site._FILES:
        store._read(saved["archives"][name], site._LIMIT)
    store._read(store.context["binary"], site._MAX_BINARY)
    return pin, saved


def release_status(repo, destination, rid, expected_pin, witnesses):
    """Do not treat a past success as evidence of an intact current site."""
    with site._database(destination, repo) as store:
        row = store.delivery()
        if not row or row[0] != rid:
            return None
        if row[2] == "passed":
            pin, saved = _validate_generation(store, store.generation(rid))
            if store.active()[0] != pin or pin != expected_pin or saved["witnesses"] != witnesses:
                raise ValueError("active site differs from the confirmed generation")
        return row[2]


def abort_if_pending(repo, destination, rid):
    """No application execution after revocation. The baseline selector has never moved."""
    with site._database(destination, repo) as store:
        row = store.delivery()
        if row and row[0] == rid and row[2] == "pending":
            store.decide(rid, "aborted")


class ColdSite:
    def __init__(self, delivery, profile):
        self.d = delivery
        self.profile = profile
        self.baseline = delivery.p.site_baseline_sha256

    def _open(self):
        gate = self.d.gate
        pins = gate["approval_sha256"], gate["spec_sha256"]
        return site.journal(self.d.p.destination, self.profile, self.d.head, pins,
                            gate["binary_sha256"], create=False)

    def _require_baseline(self, store):
        pin, saved = _validate_generation(store, store.active())
        expected = dict(revision=self.profile.base_commit, runtime_sha256=self.profile.base_runtime_sha256,
                        binary_sha256=None)
        if (pin != self.baseline or saved.get("purpose") != "python-site-baseline/v1"
                or saved["package"] != expected):
            raise ValueError("operator-pinned verified Python baseline required")

    def _retained(self, ci):
        index = ci[package_record_key]
        if _hash(site._wire(index)) != self.profile.head_runtime_sha256:
            raise ValueError("site package differs from approved CI")
        read = self.d.lease.release_blob
        files = {path: read("release-file", pin) for path, (_, pin) in index.items()}
        binary = read("release-file", ci["gate"]["binary_sha256"])
        return files, binary

    def ready(self, ci=None):
        if ci is not None:
            self._retained(ci)
        with self._open() as store:
            if store.delivery() or store.owner():
                raise ValueError("site already used or interrupted; reconcile before merge")
            self._require_baseline(store)

    def _activation(self, merged):
        d = self.d
        rid = _hash(site._wire(dict(format="cold-site/v1", context=d.context, ci=d.journal["ci"], check=d.journal["check"],
                                    merge=merged, review=d.journal["review"], baseline=self.baseline)))
        return dict(id=rid, destination=str(d.p.destination), backend=d.gate["application_backend"])

    def _status(self, store, rid):
        row = store.delivery()
        if not row:
            self._require_baseline(store)
            return None
        if row[0] != rid or row[2] not in ("pending", "passed"):
            raise ValueError("site release already consumed or belongs to a different authorization")
        pin, saved = _validate_generation(store, store.generation(rid))
        expected = dict(revision=self.d.head, runtime_sha256=self.profile.head_runtime_sha256,
                        binary_sha256=self.d.gate["binary_sha256"])
        if (saved["baseline"] != self.baseline or saved["package"] != expected
                or self.d.journal.get("site_candidate", pin) != pin):
            raise ValueError("unexpected site release identity")
        if row[2] == "pending":
            self._require_baseline(store)
        elif store.active()[0] != pin:
            raise ValueError("confirmed site no longer selected")
        return row[2]

    def deploy(self, merged, ci):
        d = self.d
        activation = self._activation(merged)
        if d.journal.get("activation") not in (None, activation):
            raise ValueError("site activation differs from the reserved delivery")
        rid = activation["id"]
        files, binary = self._retained(ci)
        d.save(activation=activation)
        with self._open() as store:
            if self._status(store, rid) is None:
                if d.journal.get("site_candidate"):
                    raise ValueError("missing previously installed site generation")
                site.restore(store, self.profile, upgrade=(rid, files, binary))
                if self._status(store, rid) != "pending":
                    raise ValueError("missing pending site generation")
            d.recheck_site(merged)
            d.save(release=rid, site_candidate=store.delivery()[1])
        return "passed", f"installed retained CI package and migrated disposable site {rid}; smoke pending"

    def smoke(self, merged, ci):
        d = self.d
        activation = self._activation(merged)
        rid = activation["id"]
        if (d.journal.get("activation") != activation or d.journal.get("release") != rid
                or not d.journal.get("site_candidate")):
            raise ValueError("no matching cold-site activation to smoke")
        self._retained(ci)
        with self._open() as store:
            status = self._status(store, rid)
            if status is None:
                raise ValueError("missing cold-site activation")
            if status == "pending":
                try:
                    report = site.restore(store, self.profile, pending=rid)
                except Exception as exc:
                    store.decide(rid, "failed")
                    failure = f"site smoke failed at {_reason(exc)}"
                    # Recheck authority before starting a separate rollback stack.
                    try:
                        d.recheck_site(merged)
                    except Exception as revoked:
                        raise RuntimeError(f"{failure}; rollback authorization unconfirmed") from revoked
                    try:
                        self._require_baseline(store)
                        rollback = site.restore(store, self.profile)
                    except Exception as recovery:
                        raise RuntimeError(f"{failure}; recovery unverified at {_reason(recovery)}") from recovery
                    d.save(site_rollback=rollback["checkpoint_sha256"], rollback_witnesses=rollback["smoke"])
                    raise RuntimeError(f"{failure}; verified Python baseline restored") from exc
                d.recheck_site(merged)
                if report["checkpoint_sha256"] != store.delivery()[1]:
                    raise ValueError("smoke observation belongs to another generation")
                store.decide(rid, "passed")
            pin, saved, _ = store.active()
            d.save(smoked=rid, site_checkpoint=pin, site_witnesses=saved["witnesses"])
        return "passed", f"verified and selected cold site {rid}; order, item and both file hashes matched"
