# Bend PDD: local acceptance and adoption decision

**Measured 2026-12-08 UTC. Engineering recommendation: limited pilot, not a replacement for Python verification.** Keep the factory in Python. Use Bend for pure components that actually run the code named in their proofs, when a guarantee over many or infinitely many inputs justifies the extra work. Keep exhaustive Python checks for manageable finite domains and keep runtime tests on both paths. Hold broad rollout and live sign-off.

## What did Bend establish that Python did not?

| Requirement | Existing Python verifier | Bend kernel | What broke under the same change |
|---|---|---|---|
| Discount: discounts above 1,000 basis points (10%) need manager approval | Proved the contract over all 20,002 declared input pairs (0..10,000, both flags). | Accepted two laws for the named policy over all `U32` inputs and both flags. The broader input range is a source theorem, not an expansion of the application interface. | Both rejected `<` in place of `<=`. Python returned the witness `1000, false`. |
| Access: require both `enabled` and `granted` | Proved it on all four Boolean pairs. | Proved it over the same four possibilities. No additional input coverage here. | Both rejected `or` instead of `and`; Python returned `false, true`. |
| Natural numbers: adding zero on the right returns the input | Exhaustive mode refused a **finite** 2,000,001-value range at its normal 2,000,000-input cap. Seed 0 passed 2,000 sampled trials on that range. | Accepted a structural induction proof about `add_right_zero` **for every natural number**, with no finite upper bound. | Both rejected adding one. Python's first sampled counterexample was `n=1770880`. |

There were no unexpected accepts or rejections in these known-answer workloads. Python returned concrete counterexamples. A rejected Bend proof supplies no positive evidence; rejection alone does not establish that the theorem is false. These are separate Python and Bend implementations, not a proof that one language implements the other. The comparison used the incumbent exhaustive and seeded-sampling methods, not CrossHair, Verus or other provers. The compiler, Python adapter, IO and deployment are outside the source theorem.

## What did it cost on this host?

Final run, first / repeat. Both used fresh processes and preinstalled local images. Python verification time is inside `verify()` after contract loading; Python cell time includes Docker startup and the process. Bend gate time includes Git staging, an isolated inspection and an isolated kernel verdict, but not application compilation.

| Workload | Python verification (ms) | Python whole cell (s) | Bend whole gate (s) |
|---|---:|---:|---:|
| Discount | 141.2 / 253.3 | 1.86 / 1.89 | 5.98 / 6.57 |
| Access | 63.9 / 63.3 | 3.92 / 1.52 | 5.59 / 4.54 |
| Natural numbers | 70.1 / 95.3 | 1.53 / 1.70 | 5.97 / 5.23 |

Compiling the accepted discount app and transferring its executable took **4.53 s / 4.29 s**. All four builds across both campaigns, and both local deliveries, used ELF SHA256 `592341c14f121f417ce97f34380f078fd99355b5523b2dca4d750d1b52071300`. A first call is not a cache-cleared machine, an image download, or a toolchain rebuild. With only two measurements per run and different assurance scopes, these timings are not a general speed ranking.

| Workload | Python first CPU s / peak KiB | Bend verdict CPU s / peak KiB | Python contract bytes / lines | Bend laws bytes / lines | Bend proof bytes / lines |
|---|---:|---:|---:|---:|---:|
| Discount | 0.088 / 21,868 | 0.745 / 77,952 | 618 / 14 | 293 / 10 | 352 / 14 |
| Access | 0.006 / 21,808 | 0.761 / 76,252 | 386 / 9 | 200 / 7 | 161 / 7 |
| Natural numbers | 0.015 / 21,572 | 0.885 / 77,708 | 275 / 9 | 121 / 6 | 250 / 11 |

Python CPU is the process CPU delta during verification; RSS is process-lifetime peak through verification, including interpreter and imports. Bend CPU/RSS came from a separate diagnostic invocation of the same accepted `--verdict` input, not the two-cell gate or the compiler. CPU includes waited children; RSS is the largest individual process peak, not their sum. The cells were limited to one CPU, with 256 MiB for Python and 512 MiB for the production Bend checker. Source counts are raw bytes / physical lines including imports and blanks. They exclude the manifest, bridge, toolchain installation, human law review and time spent writing. The Bend path also requires reviewed compiler/runtime images, offline checker setup and private operator evidence. Those setup costs were not timed. Do not infer labor or dollar savings.

## Did the software factory use the result correctly?

Both campaigns passed the 37 explicitly collected integration and enrollment test cases with zero skips, including all [twelve factory stages](../how-it-works.md#stages). There were 34 named controls and observations; they are not 34 independent fault injections. Git, the kernel, compilation, the Python adapter, receipt storage, smoke and local rollback were real. The author, GitHub service and external review were **scripted**. One repair attempt was charged against the fixture's retry limit: the real checker rejected the first proof, the scripted writer corrected it, and the checker accepted both required laws under unchanged approval and law digests. A mathematical proof, a review record and a passing runtime check each establish a different part of the task.

| Control | Observed outcome |
|---|---|
| Proof hole, omitted proof, missing law import, unsafe declaration, undeclared/foreign dependency, or wrong subject | The native verification path did not issue positive law evidence. A missing checker was unavailable, not a pass. Deleting a protected item manifest did not select a passing Python fallback. |
| Change only the Python caller; introduce a regression outside the manifest | A valid kernel result was insufficient. Application verification stopped; the direct and CI-mode proof commands rejected the broken caller. A stale receipt did not confirm current work, though replay still matched the historical decision. |
| Change the remote head, withdraw or replace the review, substitute executable bytes, or advance `main` | The factory waited or failed instead of authorizing the wrong artifact. It reconciled lost responses and resumed after an interrupted activation without creating a second PR or merge in the fixture. The tested source, receipt-bearing commit and squash commit were distinct. |
| Exercise rollback at the deployment destination | In a separate smoke test, an intentionally bad test bundle was activated directly. The real adapter and executable failed smoke; the destination restored the previous item's verified last-good release. With no good baseline it left nothing active. This tests recovery, not a claim that the normal proof gate shipped an invalid proof. |

Final regression tier: **1,772 core tests passed** in the network-isolated Linux image with the ERPNext v16.61.0 fixture. The three Windows-specific cases were skipped there and passed natively on Windows. The native process probe preserved its arguments, working directory and exit code 23 without observing a visible console. All **7 pinned RDF extra tests passed**. No scheduled task or browser was changed.

## Reproduce and qualify an upgrade or rollback

The [protocol](bend-campaign-protocol.md) was committed at `e976158a0f99f4d5e6588ca51b8dfc6a7c3c5d0b` before comparative measurements. The first complete run used factory `152e837c90bca84fe78a176cdd66d9babec8cf24`. The final run used `a92eb7659b78e4b90e638c0feb09438fc8a5fcaa`. Between runs we fixed retention of bounded stdout/stderr and earlier observations when a later Python cell fails. We did not change the fixtures, thresholds, proof obligations, or timing boundaries. Both full runs started in new private directories. Valid kernel records, fixture snapshots, mutant outcomes, Python witnesses, and the executable digest reproduced. Fresh run-specific Git histories and release IDs are not expected to match.

See the [machine-readable comparison](2026-12-08-bend-pdd-results.json) for exact identities, both runs' timings, scoped resource readings, clause evidence, controls, regression counts and raw-report digests. The measured host was Windows/AMD64 with Linux/amd64 Docker. The pinned upstream [Bend guide](https://github.com/bendlang/bend/blob/7ac3ae514b9b3f7caf9ba579e3a3fab012072554/guide/GUIDE.md) documents the right-zero induction pattern. This pilot adapts it to a law about a named implementation. These reviewed fixtures were previously known; this is not a blinded study or an estimate of defect rates in other software.

From a clean checkout of the measured revision, provision the reviewed images and [factory test prerequisites](../getting-started.md). Run from the factory root:

```sh
python -I -B tools/bend_evaluate.py --output-dir ../new-private-campaign --extras-python /absolute/path/to/rdf-python
```

The output directory must be new and outside Git; its parent must exist. Omit `--extras-python` if the main interpreter has the pinned RDF extra and pytest. `campaign.json` records each local phase and hash. Verify those hashes against `native/result.json`, `python/result.json`, `lifecycle/result.json` and `regressions/result.json`. Raw captures and JUnit stay private by default. An old campaign cannot count as a new one. Before an operator accepts a changed toolchain or restores an older one, rerun the full corpus for the reviewed pin and review the results. Requalification at the same pin was observed; no different release toolchain was authorized here.

## What remains unverified

No live factory model invocation, actual authoring time, model charge, hosted Actions run, human approval or live sandbox delivery was observed. The controlled exercise made no paid model calls. The cost of **live** generation is unknown, not zero. Neither a test writer nor a local review fixture represents customer acceptance. The operator has not accepted an operational cost threshold.

For live acceptance, use a separately authorized disposable repository and branch, an installed factory App, an eligible human reviewer, an approved private deployment directory, and an identified model/provider with a spending cap. Retain the actual law approval, model/gateway usage and cost record, PR head and App check, independent human review, merged-tree/ELF binding, and smoke/rollback outcome. Do not send tokens in chat or publish secret-bearing logs. Until then [#23](https://github.com/shyamsridhar123/ontofactory/issues/23) and [#24](https://github.com/shyamsridhar123/ontofactory/issues/24) stay open. See the [release runbook](../bend-release.md).
