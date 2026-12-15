# Bend work-item contract (v1)

The manifest describes what to verify; it is not a proof or approval. The operator keeps a JSON object in `~/.ontofactory/bend-enrollment.json`, mapping absolute checkout directories to arrays of enrolled item IDs. For example, on Linux: `{"/work/store": ["SALE-1"]}`. Keep the registry outside the checkout and inaccessible to candidate code. Provision it for each checkout, including the CI checkout, from operator-owned state; do not generate it from the candidate under test. `[pdd] bend_items` can add obligations for local development but cannot remove the operator's enrollment. A manifest without enrollment, or an enrolled item without its manifest, is an error.

For item `SALE-1`, save `bend.json`, `intent.md`, and `LAWS.bend` under the configured `specs_dir/SALE-1/`. Example manifest:

```json
{
  "version": 1,
  "item": "SALE-1",
  "subject": "policy/discount.bend",
  "entrypoint": "approval",
  "domain": "Discounts in whole basis points between 0 and 10000.",
  "interface": "Input: discount in basis points. Output: whether approval is required.",
  "proof": "proofs/SALE-1/PROOF.bend",
  "sources": ["policy/io.bend"],
  "law_helpers": [],
  "proof_helpers": [],
  "glue": ["store/discount.py"],
  "laws": {"R1": ["threshold"]},
  "boundary_tests": {"R2": ["tests/test_store.py::test_calls_policy"]}
}
```

`R1` and `R2` must be written in `intent.md`. Every stated requirement must map to at least one law or boundary test; a requirement can map to both. Law names belong to this item's `LAWS.bend`. The subject and `sources` identify the implementation files, not a second model. `law_helpers` live under the item's frozen spec directory; `proof_helpers` live under its proof directory. Paths are explicit, case-exact and repository-relative; no globs, parent traversal, filesystem links, or command strings. Planning can precede creation of the editable files; taking a candidate digest requires every declared file to exist. Only declared snapshot files and the pinned Base library may be used for native verification.

The byte-exact native approval digest covers the manifest, intent, laws and law helpers. It supplements rather than replaces the existing decision-card and frozen-check approval hash. The candidate digest also covers editable sources, proofs, glue and named boundary-test files. `BendIdentity` additionally binds the checker toolchain. A v1 `BendEvidence` record carries this identity, a diagnostic digest, an outcome, and the set of laws accepted. Only a kernel-accepted outcome may carry the complete expected set. Consumers need an independent host-owned record digest; matching JSON is not authentication.

For Bend work, the separate spec/review pins also bind each boundary test's bytes, normalizing only CRLF to LF. Trailing spaces inside Python literals remain significant, even though legacy `checks.json` digests normalize them. The `bend-freeze/v2` pin requires existing native boundary-test approvals to be reviewed and granted again, then reverified. Preserve the old ledger and receipts, but do not treat them as current acceptance; replay of pre-upgrade native records under this factory has not been revalidated. Legacy Python hashing and the native law/toolchain pins are unchanged.

For enrolled work, `plan` and `run` require an isolated agent cell. Planning drafts the manifest and laws; a separate role writes the declared checks. After answering the decision cards, run `ontofactory bend-approval ITEM --repo TARGET` to display the two digests without writing an approval. Review the laws, assumptions, cards, and check inventory. To approve, a person runs the same command with `--native-sha256` and `--spec-sha256` set to the exact reviewed values. Do not copy these values blindly or give this command to the writer. Authorship in the worktree is not operator approval.

The local operator state under `~/.ontofactory/bend-state/` belongs outside every agent/candidate workspace. The runner holds a per-item lease, persists the repair allowance before each repair call, and rechecks the approved candidate using the independent kernel. Invalid proofs may receive bounded diagnostic feedback; unavailable tooling does not spend the proof-repair allowance. The sample application is in `examples/bend_discount/`.

See [Frappe qualification](bend-frappe.md) for the operator-pinned Bench service backend. This is separate from target-controlled test commands.

## Run the application gate

From the trusted factory installation, use `ontofactory prove SALE --repo TARGET` to check the current committed application. Use `ontofactory prove --ci --repo TARGET` to discover the items that need checking. Naming one item in CI does not waive other operator enrollments. Neither command can approve laws, call a repair agent, or pass on the strength of an existing receipt.

The factory asks two different questions. First, does the independent Bend kernel accept all the laws for this component? Second, when Python calls the compiled program, do the frozen boundary tests and the application tests pass? A reversed Python result can fail verification even with an accepted Bend proof. The reference pilot requires a test that fails before the change and passes afterward. [Frappe qualification](bend-frappe.md) compares the base and candidate app packages using the same frozen witness and candidate executable. It does not test the original base executable.

The v1 application builder accepts only the reviewed discount IO adapter in `examples/bend_discount/app/main.bend`, with its import path and function name adjusted to the declared subject and entrypoint. It compares committed adapter bytes before compilation (LF and CRLF are equivalent). The adapter validates the supported input domain and delegates the decision to the proved function. An alternative IO implementation is rejected even when its proof and sampled runtime tests pass; supporting a new interface requires a reviewed factory adapter, not a candidate-authored second policy.

Run on a clean candidate branch with the approved specification, pinned Linux checker/compiler image, and pinned Python test image already available locally. Normally the base revision is the merge base with the local default branch. For detached CI checkouts, provision `ONTOFACTORY_BEND_BASE` with the full, distinct ancestor commit from the trusted CI event. The default path supports an offline pytest application; the separate Frappe profile uses fixed Bench commands. Neither runs project-supplied test or reset commands. It refuses to run legacy host-side verification in a checkout containing Bend work; ordinary Python-only projects keep the legacy behavior.

Native host Git reads and the enrolled runner use a client outside candidate inputs, ignore ambient Git overrides, and disable hooks and filesystem monitors. Native cleanliness and runner operations reject configured clean/smudge/process filters instead of executing them, so a filter-dependent checkout is not supported by this pilot. Configure the target's commit identity in its local Git configuration; the enrolled runner does not load global Git configuration, signing commands or credential helpers. Remote log pushes use the factory App's explicit authentication header. Windows helpers use captured, windowless children.

Passing verification is **not** release approval. Without an explicit operator release policy the item waits at PR. With one, [the release path](bend-release.md) checks the pushed commit independently, waits for a real review, and deploys only the executable retained by CI.

## Read a receipt or replay a decision

1. Run `ontofactory prove SALE --repo TARGET` to perform a **fresh** kernel and application check.
2. Run `ontofactory receipt SALE --repo TARGET`. This reads the protected result, prints JSON, and writes `receipt.md` and `receipt.json` under the item's spec directory. It does **not** run the checker, approve anything, or fetch a missing result. A copied receipt is not a pass. If the factory reports an unverified application, fix the underlying issue and rerun `prove`.
3. Use `ontofactory ontology build --repo TARGET` for a current graph. Only verified native evidence can confirm a native claim. A lost operator ledger, a changed program, a missing diagnostic record, or an edited receipt leaves the claim unconfirmed. An explicit `ontology export --in FILE` exports a saved snapshot, not a new verification.
4. For a factory run, `verify` commits the two receipts after the tested commit. Use `ontofactory replay --item SALE --record TARGET/factory-runs/attempts.jsonl --at FACTORY_COMMIT --repo TARGET` to check the recorded decision. Supply the factory revision recorded in the log, not the application revision. Replay checks the host's archived result, diagnostic digest, Git inputs and receipt commit. It never runs the kernel, a model or the application. An old decision can still match after the product changes without being evidence for the new product.

The JSON schema is `ontofactory.bend-receipt/v1`. The **subject** is the actual Bend file and function, for example `bend:app/policy.bend#permit`. A `bend-proved` requirement has all its mapped laws accepted by the kernel. A `runtime-tested` requirement relies on at least one test, even when some of its laws are also proved. The receipt gives the approved domain and interface, the exact executable's SHA256, the suite result and the test that failed before the change. It references the protected raw checker diagnostics by digest rather than publishing their contents. To inspect the exact log locally, use `ontofactory receipt SALE --diagnostics DIGEST --repo TARGET` with the `kernel.diagnostics_sha256` value. An unsuccessful proof attempt does not establish that the theorem is false.

`gate.revision` identifies the **tested** commit. The surrounding factory decision records a separate **receipt-bearing** commit. Receipt files do not hash themselves into the tested product. An independent recheck of the receipt commit may corroborate its existing receipt without rewriting it, but only when the verified product, executable, tools, policy and test results agree. Failed rechecks do not qualify. Protect and retain the operator ledger and original Git commits for as long as replay is required.

**Compatibility.** Legacy Python receipts and logs retain their formats. The public Larkspur ERP test bed at `c46c6f7149e4cb2e9ee738c6f43bb26d318b69a0` has a `factory-verify.yml` workflow calling `ontofactory prove` and a `specs/LFS-1/receipt.json` with `spec_hash`, `clauses`, and `trusted`. Native receipts do not reuse those fields for formal claims. The factory's metrics, ontology/RDF exports and replay can distinguish both formats. The external mission-gate reader referenced in the log source was not present in the inspected factory or Larkspur trees. Independently deployed readers have not been tested.
