"""Frappe's trusted Bend qualification backend; registering commands does not start any services."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from contextlib import nullcontext
from pathlib import Path

from . import frappe_profile

backend_id = "frappe-bench-v1"
profile_env = "ONTOFACTORY_FRAPPE_PROFILE"
profile_type = frappe_profile.FrappeProfile
package_record_key = "frappe_runtime"
display_name = "Frappe"
witness_scope = ("Red: the witness failed on the base app package with the frozen candidate witness file overlaid "
                 "and the candidate executable mounted. Green: the same witness passed on the candidate app package "
                 "with the same executable. No base executable was tested.")


def load_profile(path, checkout):
    return frappe_profile.load_profile(path, checkout)


def service_images():
    from .frappe_bench_cell import service_images as pins
    return pins()


def site_delivery():
    from . import frappe_delivery
    return frappe_delivery


def validate_checkout(checkout, profile):
    frappe_profile._require_bound_checkout(checkout, profile.checkout)


def validate_io(source, manifest, entry, profile):
    if (entry != profile.entry or manifest.item != profile.item or manifest.subject != profile.subject
            or manifest.entrypoint != profile.entrypoint
            or hashlib.sha256((source / entry).read_bytes()).hexdigest() != profile.io_sha256):
        raise ValueError("committed IO does not match the operator-reviewed Frappe profile")


def validate_glue(manifest, profile, glue):
    if ((manifest.item, manifest.subject, manifest.entrypoint) != (profile.item, profile.subject, profile.entrypoint)
            or not glue or not all(path.startswith(profile.app + "/") for path in glue)):
        raise ValueError("Frappe delivery requires the reviewed subject, entrypoint and in-package glue")


def run_tests(*args, **kwargs):
    from .frappe_gate import run_frappe_tests
    return run_frappe_tests(*args, **kwargs)


# Receipt v2 fixes the repository for each service, not the digest observed by a particular run.
_FRAPPE_SERVICE_REPOS = {"erpnext": "frappe/erpnext", "mariadb": "mariadb", "redis": "redis"}


def validate_service_images(images):
    if type(images) is not dict or images.keys() != _FRAPPE_SERVICE_REPOS.keys():
        raise ValueError("unverified: expected exactly erpnext, mariadb and redis service images")
    for service, repo in _FRAPPE_SERVICE_REPOS.items():
        ref = images[service]
        if not isinstance(ref, str) or not re.fullmatch(re.escape(repo) + r"@sha256:[0-9a-f]{64}", ref):
            raise ValueError(f"unverified: expected a digest-qualified {repo} image for {service}")


def register_commands(command):
    p = command("qualify-frappe", cmd_qualify_frappe,
                "qualify pinned Frappe application tests locally; never enroll, write approval, or release")
    restore = command("restore-frappe", cmd_qualify_frappe,
                      "restore and smoke a retained synthetic checkpoint locally; never qualify or release")
    for parser in (p, restore):
        parser.add_argument("item")
        parser.add_argument("--profile", type=Path, required=True, help="private operator-reviewed profile outside Git")
        parser.add_argument("--native-sha256", required=True, help="independently reviewed native contract SHA256")
        parser.add_argument("--spec-sha256", required=True, help="independently reviewed full specification SHA256")
    restore.add_argument("--checkpoint-dir", type=Path, required=True, help="private cold-site journal directory")
    restore.add_argument("--binary-sha256", required=True, help="expected candidate executable SHA256")
    p.add_argument("--checkpoint-dir", type=Path, help="retain rehearsal state in an empty private directory outside Git")
    drill = p.add_mutually_exclusive_group()
    drill.add_argument("--rehearse-recovery", action="store_true",
                       help="after qualification, rehearse cold restore of a synthetic ERPNext Sales Order site")
    drill.add_argument("--rehearse-python-upgrade", action="store_true",
                       help="also rehearse the first switch from a reviewed Python-only base and rollback")
    drill.add_argument("--prepare-python-baseline", action="store_true",
                       help="prepare a verified disposable Python site for separate operator review")


def cmd_qualify_frappe(args, repo: Path, config) -> int:
    from ...lifecycle import bend_gate as gates, bend_state
    from ...lifecycle.checkout_lease import checkout_lease
    from ...pdd.bend import check_bend
    from ...pdd.bend_build import build_bend
    from ...pdd.bend_evidence import BendOutcome
    from ...pdd.bend_manifest import load_manifest
    from .frappe_gate import run_frappe_tests
    from .frappe_profile import load_profile

    # Qualification pins are supplied out of band. Do not initialize an approval epoch or issue a receipt.
    profile = load_profile(args.profile, repo)
    restoring = args.command == "restore-frappe"
    preparing = not restoring and args.prepare_python_baseline
    if preparing and not args.checkpoint_dir:
        raise ValueError("--prepare-python-baseline requires --checkpoint-dir")
    if not restoring and args.checkpoint_dir and not (args.rehearse_recovery or args.rehearse_python_upgrade or preparing):
        raise ValueError("--checkpoint-dir requires a recovery rehearsal")
    if (
        profile.item != args.item
        or config.project.app_package != profile.app
        or Path(tempfile.gettempdir()).resolve().is_relative_to(repo)
    ):
        raise ValueError("profile does not match the selected item, package, or staging location")
    with checkout_lease(repo):
        manifest = load_manifest(repo, config.pdd.specs_dir, args.item)
        gates.require_clean(repo, manifest.spec)
        if bend_state.contract_pins(repo, args.item, config.pdd.specs_dir) != (
            args.native_sha256,
            args.spec_sha256,
        ):
            raise ValueError("Frappe qualification requires both independently reviewed specification digests")
        revision = gates.head_commit(repo)
        base = gates.base_commit(repo, config, revision)
        if base != profile.base_commit:
            raise ValueError("profile base differs from the selected checkout base")

        def check_inputs():
            if (
                load_profile(args.profile, repo) != profile
                or gates.head_commit(repo) != revision
                or gates.base_commit(repo, config, revision) != base
                or bend_state.contract_pins(repo, args.item, config.pdd.specs_dir)
                != (args.native_sha256, args.spec_sha256)
            ):
                raise ValueError("Frappe qualification inputs changed during execution")
            gates.require_clean(repo, manifest.spec)

        def checkpoint(digest):
            from .frappe_checkpoint import journal
            return journal(args.checkpoint_dir, profile, revision, (args.native_sha256, args.spec_sha256),
                           digest, create=not restoring)

        check = check_bend(
            repo, manifest, revision=revision, expected_approval=args.native_sha256, image=gates.CPU_IMAGE
        )
        if check.evidence.outcome != BendOutcome.KERNEL_ACCEPTED:
            raise ValueError(f"kernel did not accept the Frappe candidate: {check.evidence.outcome.value}")
        if restoring:
            from .frappe_checkpoint import restore
            try:
                with checkpoint(args.binary_sha256) as store:
                    report = restore(store, profile)
                    check_inputs()
            except (RuntimeError, OSError) as exc:
                raise ValueError(str(exc)) from exc
            print(json.dumps(report, sort_keys=True))
            return 0
        kernel = check.evidence.to_bytes()
        built = build_bend(
            repo,
            manifest,
            revision=revision,
            evidence=kernel,
            host_record_sha256=hashlib.sha256(kernel).hexdigest(),
            expected_approval=args.native_sha256,
            image=gates.CPU_IMAGE,
            entry=profile.entry,
            reviewed_profile=profile,
        )
        try:
            results = run_frappe_tests(
                repo,
                manifest,
                revision=revision,
                base=base,
                artifact=built,
                python_image=gates.test_image(),
                profile=profile,
            )
            extra = {}
            if args.rehearse_recovery or args.rehearse_python_upgrade or preparing:
                from .frappe_recovery import rehearse
                check_inputs()
                with checkpoint(built.binding.binary_sha256) if args.checkpoint_dir else nullcontext() as store:
                    extra["recovery"] = rehearse(repo, revision, profile, built, store=store,
                                                 python_upgrade=args.rehearse_python_upgrade or preparing,
                                                 baseline_only=preparing)
        except (RuntimeError, OSError) as exc:
            raise ValueError(str(exc)) from exc
        check_inputs()
        print(
            json.dumps(
                dict(
                    scope="local Frappe qualification only; not approval or a release receipt",
                    base=base,
                    revision=revision,
                    profile_sha256=profile.sha256,
                    accepted_laws=list(check.evidence.accepted_laws),
                    binary_sha256=built.binding.binary_sha256,
                    suite=results.suite,
                    fail_to_pass=results.fail_to_pass,
                    fail_to_pass_scope=witness_scope,
                    boundary=results.boundary,
                    **extra,
                ),
                sort_keys=True,
            )
        )
    return 0


def recheck_package(git, tree, profile, glue, binary, binary_sha256):
    """Rehearse the reviewed witness on the CI package. Return the exact files and their mode/hash index.

    This runs before CI attestation, not against an activated release. Nothing here updates a destination.
    """
    from ...pdd.bend_app_tests import _program
    from ...pdd.bend_build import _elf, _MAX_BINARY
    from .frappe_bench_cell import run_site
    from .frappe_gate import _dotted, _stage, copy_reporter, runtime_files
    from .frappe_observations import passing_suite

    runtime = runtime_files(git, tree, profile.app, profile.runtime_tests)
    if not {profile.app + "/hooks.py", profile.witness.split("::")[0], profile.runtime_tests, *glue} <= runtime.keys():
        raise ValueError("missing reviewed Frappe hook, glue or test in CI package")
    if type(binary) is not bytes or len(binary) > _MAX_BINARY or hashlib.sha256(binary).hexdigest() != binary_sha256:
        raise ValueError("Frappe CI executable does not match the application gate")
    _elf(binary)
    # Stage beside the CI checkout, never in the app, the original checkout or the reporter.
    if any(git.private.is_relative_to(path) for path in (git.repo, profile.checkout, profile.reporter)):
        raise ValueError("Frappe CI staging overlaps protected inputs")
    with tempfile.TemporaryDirectory(prefix="rehearsal-", dir=git.private) as tmp:
        work = Path(tmp)
        package, reporter = work / "app", work / "reporter"
        _stage(git, runtime, package)  # Applies the same path, mode and materialized-size checks as the gate.
        files = {path: git.blob(runtime, path) for path in runtime}
        index = {path: [meta[0].decode("ascii"), hashlib.sha256(files[path]).hexdigest()]
                 for path, meta in runtime.items()}
        encoded = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
        if hashlib.sha256(encoded).hexdigest() != profile.head_runtime_sha256:
            raise ValueError("Frappe CI package differs from the operator-reviewed runtime")
        copy_reporter(profile.reporter, reporter, profile.reporter_sha256)
        witness = _dotted(profile.witness)
        module, class_name, method = witness.rsplit(".", 2)
        rc, xml = run_site(package, _program(work, "policy", binary), app=profile.app, reporter=reporter,
                           executable_sha256=binary_sha256, executable_path=profile.executable_path,
                           pin_env=profile.pin_env, checkout_roots=(git.repo, profile.checkout),
                           selection=(module, class_name, method))
        passing_suite(xml, rc, {witness})
    return files, index
