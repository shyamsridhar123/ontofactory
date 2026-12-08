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

At this contract-only stage, the existing CLI and runner refuse a legacy Python-only result for enrolled work. A successful Bend check, compiled runtime, and release integration are separate implementation steps.
