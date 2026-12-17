# Qualifying Frappe application checks

Use this path when an enrolled Bend component is called from a Frappe application that needs database and Redis services. It is an alternative to the offline pytest **application test** backend, not an alternative to the Bend kernel or the human approval gate. Default behavior for other checkouts is unchanged. The factory never executes a test, reset, deployment or smoke command taken from target configuration on the host.

## Local qualification (does not grant approval)

1. Start with a trusted factory installation, clean target checkout, explicit item, exact base commit and reviewed head. Preload the fixed Linux/amd64 compiler, adapter-test, ERPNext, MariaDB and Redis images named in `pdd/bend_build.py`, `pdd/bend_app_tests.py` and `adapters/frappe/frappe_bench_cell.py` from a trusted source. The run never pulls images.
2. Review the **exact IO source** and its import of the subject function, the Python caller/adapter, the package (including all tests), witness selector, and reporter sources. This review of IO behavior is essential: a hash identifies the bytes, but does not establish that the IO delegates to the proved function. Provide a private directory containing just the approved `xmlrunner/` Python sources, outside every Git tree. Never mount a whole Python environment, credentials, Docker socket or an operator home into a test cell.
3. Prepare one private, operator-owned UTF-8 JSON profile outside Git. Each profile is bound to the exact checkout; it does not persist enrollment. Relative paths, links, unknown keys and duplicate keys are rejected. The following field descriptions are an inventory rather than an executable example:

| Profile field | Meaning |
| --- | --- |
| `version`, `checkout`, `item`, `app` | Version `1`, absolute checkout root, Bend item ID, and Python app package name. |
| `subject`, `entrypoint`, `entry`, `io_sha256` | Exact manifest subject source, symbol, declared IO source, and SHA256 of the committed IO file bytes. |
| `base_commit` | Full 40-hex ancestor commit that supplies the red site's app package. It does not supply the executable. |
| `runtime_tests`, `witness` | One adapter test file, and a frozen `app/path/test_module.py::Class::test_method` in the actual Frappe app. |
| `head_runtime_sha256`, `base_runtime_sha256` | Hash each side independently. The staged set is the complete app package, `pyproject.toml`, and the designated adapter test file if present. For each file map its exact path to `[Git mode, SHA256 of committed bytes]`; hash compact, sorted-key, UTF-8 JSON of the map. Only known empty hidden source markers are accepted. Unexpected Python tests outside that set are not silently dropped. This opt-in profile covers the Bench and named Python adapter suites, not arbitrary browser or JS suites. |
| `reporter`, `reporter_sha256` | Absolute private reporter directory, and SHA256 of compact, sorted-key JSON mapping every relative source filename to its byte SHA256. The runner copies and rehashes the input, rather than mounting the operator directory. |

4. Run `ontofactory qualify-frappe ITEM --repo TARGET --profile PRIVATE_PROFILE --native-sha256 NATIVE --spec-sha256 FROZEN`. The required inputs are the native and full frozen spec digests independently recomputed with the trusted factory revision. On a history with changing approval semantics, do not reuse an old digest merely because it was printed by a previous version. The command performs a new kernel verdict, compiles the pinned IO and subject, runs the application checks, then rereads the pins. It does **not** make an approval entry, issue a release receipt, contact GitHub, or start a model.

The host builds the **candidate executable once** and mounts it read-only at `/opt/<app>/discount` in each fresh site. The `<APP>_BEND_SHA256` environment variable identifies those bytes.

| Site | App and test inputs | Required observation |
| --- | --- | --- |
| Red | Base app package with only the frozen candidate witness file overlaid; candidate executable | The selected witness fails its own assertion. Setup, collection and import errors do not count. |
| Green | Candidate app package, including the same witness; same candidate executable | The selected witness passes alone. |
| Full suite | Candidate app package; same candidate executable | The complete expected candidate Bench inventory passes without skips or errors. |

The frozen Python adapter tests then run with the same executable in a separate offline cell. This comparison tests the app packages with a fixed executable. It does **not** show whether the original base product would fail with its own executable. JUnit reports test outcomes; it cannot attest that arbitrary test code is honest. Check the source, approve the exact pinned runtime, and do not enroll a secret-bearing application.

## Rehearse a cold restore with a synthetic Sales Order

For the ERPNext discount pilot, add **one** of these flags to `qualify-frappe`. Both require the normal qualification to pass first. The application cannot enable a drill from TOML or supply a site, destination, backup path or script.

| Flag | Additional sites | What it checks |
| --- | --- | --- |
| `--rehearse-recovery` | Five | Recover a site using the same reviewed candidate package and executable throughout. |
| `--rehearse-python-upgrade` | Eight | Switch from a reviewed Python-only base to the Bend candidate, roll back to Python after failed smoke, then switch again and recover the native version after a writer exits. |

Select the first-upgrade drill only for a base that has no native component. It rejects identical runtime pins and bases containing the candidate's subject or IO source. It stages the **unmodified** pinned base package, without a witness overlay, executable or pin variable. This is different from the red qualification site above. A failed Bend check never selects a Python fallback.

1. **Seed.** Commit a synthetic draft Sales Order with one item and a 5% discount. Write distinct public and private file markers. In another process submit the order through the app hook, check its database status, then roll back the submission. Hash the stored order, item and both files.
2. **Checkpoint.** Keep the site offline. There are no published ports, workers, scheduler or web process. Refuse a checkpoint if another application process remains. Run Bench backup with files, recheck the witnesses and tear down the source. Restore each new backup on a fresh stack with the same package and repeat submission. Only after the three `backup_smoke` hashes match, teardown succeeds and archive hashes still match can the new generation replace the last good one. These validation restores count toward `restores`. If validation fails the previous checkpoint remains selected, or none if this was the first.
3. **Refuse a bad pin.** Restore the database and both archives onto a new stack with the candidate package. Migrate, verify the mounted package, check the witnesses and repeat submission. Present a wrong executable fingerprint for one submission. Require a pin rejection with no persisted change. Do not update the checkpoint.
4. **First upgrade only.** Restore the exact Python package and its original site checkpoint together, with no candidate executable, and recheck submission. Repeat the upgrade with the correct pin. Require the original witnesses and successful native smoke before making a separate native checkpoint.
5. **Interrupt and recover.** Restore the last-good native package and site. Interrupt a writer after it commits a database change and modifies both files. Verify the new values and all three changed hashes. Discard the interrupted stack, cold restore once more and require the original witnesses and successful smoke.

The `recovery` section records service images and observations only after all restores and cleanup succeed. Each row identifies the package, executable, restored checkpoint (`restored_from`) and any new last-good pointer (`published`). Compare the `smoke` hashes in order: the order with its line item, the public file, the private file. The factory reads at most 32 MiB per archive, never unpacks them on the host, and mounts only those three backup files read-only for restore. No site configuration is transferred. By default temporary backups disappear at the end of the invocation. A failure or cancellation is not a recovery result.

**Do not use this procedure on a writable site.** Only the fault injector writes after the checkpoint, and its changes are deliberately discarded. This does not test durable recovery after loss of the host, encryption-key restoration, incompatible schema changes or concurrent user writes. Neither rehearsal prepares a release destination.

## Recover after a runner restart

For a rehearsal that must survive process exit, provision an **empty, private, operator-owned local directory** outside Git, the reporter, temporary storage and `~/.ontofactory`. Give its absolute path to `qualify-frappe` as `--checkpoint-dir PRIVATE_DIR` together with one of the rehearsal flags. Use a fresh directory per run. Do not use a live site directory or a shared or network volume.

The journal contains private app code, the candidate executable and synthetic database and file backups. Keep it off Git and out of support logs. The application never mounts the journal. After successful smoke, witness checks and teardown, one SQLite transaction saves the package bytes, archive hashes and data, and the last-good selector. `durable_sha256` identifies that generation. An interruption before commit leaves the previous generation selected. An interruption before the **first** commit leaves nothing to recover.

From a trusted installation in a new process, use the same checkout, revision, profile, law and frozen-spec pins. Supply the independently recorded candidate executable SHA256, even if the last successful generation was the Python baseline. Do not infer it from a damaged journal.

```sh
ontofactory restore-frappe ITEM --repo TARGET --profile PROFILE --native-sha256 NATIVE --spec-sha256 FROZEN --checkpoint-dir PRIVATE_DIR --binary-sha256 EXPECTED_ELF
```

The command reruns the kernel and verifies the saved inputs. It restores the selected generation to a new isolated site, checks the mounted package and submits the order in a rolled-back transaction. A Python baseline gets no executable mount. The three smoke hashes must match the original witnesses. Compare `checkpoint_sha256` with the last successful `durable_sha256` where available. This command does not recompile, update the last-good selector, run the full qualification suite, issue a receipt or contact GitHub.

One process holds the directory lease at a time. After an interruption, the factory checks the recorded Docker owner before starting another site. If a labeled resource remains, reconcile that specific stack on the original daemon first. Do not delete unrelated resources or edit the journal. Changed pins, corrupted data or a missing checkpoint require investigation, not fallback to a different release. This is process recovery on the same operator host, not disaster recovery or live deployment.

## Connecting the approved factory commands

The lifecycle does not push an unpublished qualification commit just to post a log status. The log stays local, in order, until GitHub confirms the commit is already on the selected repository's default or item branch. Removing the profile does not turn a pending log entry into permission to push. For connected CI, the operator publishes the exact receipt head and opens its PR.

New v2 gates record their item and revision in the operator's checkout-specific index, including gates produced by a direct `prove` with no lifecycle log. **If you tried an earlier experimental build:** before resuming connected logging, register any previously qualified item that is no longer enrolled and has no log row. The factory cannot infer that item's identity without looking into other checkouts' private ledgers. From the trusted installation, use `register_existing_log_owner(Path(TARGET), ITEM)` from `ontofactory.lifecycle.bend_state`, with the original checkout and item ID. This registers existing evidence; it does not approve any publication. Other checkouts and ordinary v1 ledgers need no migration.

For an already enrolled and independently approved item, the operator can set `ONTOFACTORY_FRAPPE_PROFILE` in the trusted factory process to the private profile path. Nothing in application TOML can turn on a service network. A fresh qualification is not sufficient to authorize this step. The ordinary `prove`, lifecycle and independent CI code paths require the original approval, source identity and all committed checks. A v2 gate binds the profile SHA256 and all three digest-qualified service images into the protected evidence; changing or withdrawing the profile makes it unusable as current acceptance. Existing v1 gates retain their exact contract. A new pushed or changed app tree requires a new profile review; do not generate approval from the PR under test.

In receipt JSON, `gate.version: 2` with `application_backend: "frappe-bench-v1"` gives `fail_to_pass` the red/green meaning above. `base` identifies the package source, `revision` identifies the candidate, and `binary_sha256` identifies the executable used on both sides. The qualification command also prints this scope in `fail_to_pass_scope`. The v1 pytest gate instead uses a separately compiled base executable, or no executable if there are no base Bend sources.

Rechecking a receipt commit under a different gate version or profile reports the new check, not the previously published one. Historical replay can still recognize the exact original v2 Markdown. That older wording represents the same package comparison, not a test of a base executable.

Frappe CI rechecks and retains the approved package and executable and replays the selected witness in a new disposable site. **The default path stops at CI.** A profile does not authorize a merge or deployment. Do not point the two-file reference release journal at an application or its database.

## First upgrade of a private cold site

This option is for **one** synthetic, offline Sales Order sandbox. The destination is a private journal with a selected package, database and file backups, not a running service. It has no users, web process or background writers. Never use an existing business site. A production upgrade would need its own write barrier or replay plan and disaster recovery.

1. Obtain operator authorization for the pilot and its disposable destination. With no release policy for this checkout, complete enrollment, law review and verification. Keep the local `factory/ITEM` branch at the exact factory-issued **receipt commit**. Pin the original reviewed base with `ONTOFACTORY_BEND_BASE`. Use the same profile and installed factory throughout.
2. Prepare a new, empty directory meeting the [private checkpoint requirements](#recover-after-a-runner-restart). On the receipt commit, run:

   ```sh
   ontofactory qualify-frappe ITEM --repo TARGET --profile PROFILE --native-sha256 NATIVE --spec-sha256 FROZEN --prepare-python-baseline --checkpoint-dir PRIVATE_DIR
   ```

   This runs qualification, seeds the original Python package without the candidate executable, then validates its backup on another stack. Review `revision`, `base`, `profile_sha256`, `binary_sha256`, the three witness hashes and `recovery.site_baseline_sha256`. The command grants no permissions. A previous rehearsal or a baseline from the pre-receipt commit cannot substitute.
3. Only after that review, configure the [private pilot policy](bend-release.md#branch-policy) with `destination` set to that directory and `site_baseline_sha256` set to the reviewed 64-character lowercase digest. This is an explicit release grant for that checkout, App, repository, branch and baseline. Do not put it in application TOML. Publish the exact receipt branch and open its same-repository PR as the operator. The factory will not publish this application for you.
4. Resume with `ontofactory run ITEM --repo TARGET`. Wait for the independent App check and an allowlisted human's approval on the current PR head. Resume again. The factory checks the review and exact squash. Deploy uses the retained CI bytes, migrates the synthetic site, verifies the order and file hashes and saves a **pending** backup. The Python baseline remains selected.
5. Smoke restores the pending backup in a fresh stack. It checks submission, rejects a wrong executable pin and compares the order, item and both file markers. Only after teardown and fresh authorization checks does the journal select the native generation. Compare `bend_delivery.site_checkpoint` and `site_witnesses` with an independent `restore-frappe` run on the same pins.

If smoke fails, the item fails. The journal keeps the original Python generation selected. While still authorized, the runner restores it on a fresh stack and records `site_rollback` and `rollback_witnesses` only if that succeeds. A selected baseline alone is **not** verified recovery. Revocation cancels a pending switch without running the app. After a process exit, resume the same item with the original pins; do not edit the journal. A failed or canceled destination cannot be reused for another upgrade.
