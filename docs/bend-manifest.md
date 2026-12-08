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

For enrolled work, `plan` and `run` require an isolated agent cell. Planning drafts the manifest and laws; a separate role writes the declared checks. After answering the decision cards, run `ontofactory bend-approval ITEM --repo TARGET` to display the two digests without writing an approval. Review the laws, assumptions, cards, and check inventory. To approve, a person runs the same command with `--native-sha256` and `--spec-sha256` set to the exact reviewed values. Do not copy these values blindly or give this command to the writer. Authorship in the worktree is not operator approval.

The local operator state under `~/.ontofactory/bend-state/` belongs outside every agent/candidate workspace. The runner holds a per-item lease, persists the repair allowance before each repair call, and rechecks the approved candidate using the independent kernel. Invalid proofs may receive bounded diagnostic feedback; unavailable tooling does not spend the proof-repair allowance. The sample application is in `examples/bend_discount/`.

## Run the application gate

From the trusted factory installation, use `ontofactory prove SALE --repo TARGET` to check the current committed application. Use `ontofactory prove --ci --repo TARGET` to discover the items that need checking. Naming one item in CI does not waive other operator enrollments. Neither command can approve laws, call a repair agent, or pass on the strength of an existing receipt.

The factory asks two different questions. First, does the independent Bend kernel accept all the laws for this component? Second, when Python calls the compiled program, do the frozen boundary tests and the repository tests actually pass? At least one new or changed test must fail against the previous product and pass against the candidate. A reversed Python result can therefore fail verification even with an accepted Bend proof.

Run on a clean candidate branch with the approved specification, pinned Linux checker/compiler image, and pinned Python test image already available locally. Normally the previous product is the merge base with the local default branch. For detached CI checkouts, provision `ONTOFACTORY_BEND_BASE` with the full, distinct ancestor commit from the trusted CI event. The pilot supports an offline pytest application, not project-supplied test or reset commands. It refuses to run legacy host-side verification in a checkout containing Bend work; ordinary Python-only projects keep the legacy behavior.

A native `receipt` request also runs the gate and prints its results. A kernel-only result, a prior result for different inputs, or an unsuccessful repeat cannot authorize the next stage. Passing verification is **not** release approval. The delivery stages remain on hold until independent CI and release identity are integrated.
