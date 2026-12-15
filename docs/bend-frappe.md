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

Add `--rehearse-recovery` to the `qualify-frappe` command above for the ERPNext discount pilot only. Allow time for four more disposable sites. The flag cannot be set in project TOML. It takes no site name, destination, backup path or script from the application. The normal qualification must pass first.

The rehearsal keeps the same reviewed candidate package and executable throughout. It tests the following recovery procedure, not a switch between product versions:

1. Create a synthetic draft Sales Order with one item and a 5% discount. Commit it and write distinct public and private file markers. In another process submit the order through the app hook, check the database status, then roll back the submission. Hash the stored order, item and both files.
2. Keep the site offline. There are no published ports, workers, scheduler or web process. Refuse the checkpoint if another application process remains. Run Bench backup with files, check the witnesses again and remove the whole stack before starting its replacement.
3. Restore the database and both file archives into a new isolated stack. Migrate, check the witnesses and repeat submission. Present a wrong executable fingerprint for one submission and require a pin rejection with no persisted change.
4. Discard that stack and restore again. Interrupt a writer after it commits a database change and modifies both files. Confirm all three witnesses changed. Discard the interrupted stack, cold restore once more and require the original witnesses and successful smoke.

The `recovery` section records hashes, service images and the observed outcomes only after all restores and cleanup succeed. Each observation lists SHA256 values in order: the order with its line item, the public file, the private file. The factory reads at most 32 MiB per archive, never unpacks them on the host, and mounts only those three backup files read-only for restore. No site configuration is transferred. Temporary backups are for this run alone. A failure or cancellation is not a recovery result.

**Do not use this procedure on a writable site.** Only the fault injector writes after the checkpoint, and its changes are deliberately discarded. This does not test durable recovery after loss of the host, encryption-key restoration, incompatible schema changes or concurrent user writes. A live release still needs a reviewed write barrier or replay mechanism, a durable last-good package and site checkpoint, a restartable activation journal, and separately authorized smoke and rollback. The normal Frappe release path remains stopped at CI.

## Connecting the approved factory commands

The lifecycle does not push an unpublished qualification commit just to post a log status. The log stays local, in order, until GitHub confirms the commit is already on the selected repository's default or item branch. Removing the profile does not turn a pending log entry into permission to push. For connected CI, the operator publishes the exact receipt head and opens its PR.

New v2 gates record their item and revision in the operator's checkout-specific index, including gates produced by a direct `prove` with no lifecycle log. **If you tried an earlier experimental build:** before resuming connected logging, register any previously qualified item that is no longer enrolled and has no log row. The factory cannot infer that item's identity without looking into other checkouts' private ledgers. From the trusted installation, use `register_existing_log_owner(Path(TARGET), ITEM)` from `ontofactory.lifecycle.bend_state`, with the original checkout and item ID. This registers existing evidence; it does not approve any publication. Other checkouts and ordinary v1 ledgers need no migration.

For an already enrolled and independently approved item, the operator can set `ONTOFACTORY_FRAPPE_PROFILE` in the trusted factory process to the private profile path. Nothing in application TOML can turn on a service network. A fresh qualification is not sufficient to authorize this step. The ordinary `prove`, lifecycle and independent CI code paths require the original approval, source identity and all committed checks. A v2 gate binds the profile SHA256 and all three digest-qualified service images into the protected evidence; changing or withdrawing the profile makes it unusable as current acceptance. Existing v1 gates retain their exact contract. A new pushed or changed app tree requires a new profile review; do not generate approval from the PR under test.

In receipt JSON, `gate.version: 2` with `application_backend: "frappe-bench-v1"` gives `fail_to_pass` the red/green meaning above. `base` identifies the package source, `revision` identifies the candidate, and `binary_sha256` identifies the executable used on both sides. The qualification command also prints this scope in `fail_to_pass_scope`. The v1 pytest gate instead uses a separately compiled base executable, or no executable if there are no base Bend sources.

Rechecking a receipt commit under a different gate version or profile reports the new check, not the previously published one. Historical replay can still recognize the exact original v2 Markdown. That older wording represents the same package comparison, not a test of a base executable.

Frappe CI can recheck and retain the exact approved package and executable and replay the selected witness in a new disposable site. **This is CI qualification, not site deployment.** The reference release journal manages one two-file `bridge.py` / `permit` bundle. It cannot safely switch a live Frappe application, reverse schema changes, preserve a database, or recover an interrupted site upgrade. The Frappe path therefore stops rather than using reference smoke or rollback as a substitute. A separate destination/activation/recovery protocol is required before Frappe release can pass.
