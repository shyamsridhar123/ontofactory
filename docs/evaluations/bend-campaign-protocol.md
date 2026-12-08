# Bend pilot: acceptance protocol v1

This protocol is recorded before taking the comparative measurements. The discount example and many of the negative controls were already used in development. This is a repeatable, known-answer acceptance test, not a blinded study or proof that all faults are detectable.

| Workload | Fixed rule and comparison domain | Required observations |
|---|---|---|
| Discount | Allow a request if it has manager approval or its integer discount is at most 1,000 basis points. Shared finite domain: 0 through 10,000 inclusive, with both Boolean flags (20,002 inputs). | Python: exhaustive success on that domain. Bend: accept both approved laws on the actual `U32` policy. With `<` instead of `<=`, both must reject; the Python counterexample must include 1,000 without approval. |
| Boolean access | Allow only if both `enabled` and `granted` are true. Shared domain: all four Boolean pairs. | Python: exhaustive success; Bend: kernel success. Changing conjunction to disjunction with the specification unchanged must be rejected by both. Neither gains broader input coverage on this domain. |
| Natural numbers | A named production function adds zero on the right. For every natural number its result equals its input. | Bend: accept an induction proof about that function; adding one instead must not pass. Python: refuse exhaustive verification on the finite range 0 through 2,000,000 at the incumbent's usual 2,000,000-input cap; also report an explicit sampled run with seed 0 and 2,000 trials. Do not equate that sample with a universal proof or with the whole natural-number domain. |

Use the factory's actual verifier on each side, not equivalent handwritten loops. The Python and Bend implementations are separate comparison subjects. There is no cross-language equivalence claim. Never change the domain, threshold, laws, or expected result after seeing a verdict. Clarifications or protocol corrections must be recorded separately and invalidate comparisons affected by them.

### Factory controls

| Deliberate change or missing prerequisite | Required outcome |
|---|---|
| Leave a proof hole; omit a required law's proof; use an unsafe declaration or undeclared dependency | The native verifier produces no positive evidence. An invalid or incomplete proof is not a refutation of its theorem. |
| Prove the wrong subject; remove an enrolled manifest; remove the checker | Fail closed. A Python-only pass or printed success must not substitute for the native gate. |
| Start with a rejected proof and provide a scripted correction | The real kernel accepts the corrected proof for unchanged approved laws, and only the recorded repair budget is consumed. |
| Reverse only the Python caller's result | Even with a real kernel pass, application tests block the factory and CLI/CI command. The old receipt no longer confirms current work; historical replay remains historical. |
| Move the PR head, dismiss a review, change executable bytes, or advance main after verification | None authorizes release. After a successful release, failed deployed smoke must restore a verified last-good release, or leave nothing active if there is no verified baseline. |
| Correct candidate with all authorized fixture prerequisites | All twelve factory stages pass in a disposable local repository. Code, proof, checked executable and receipt identities agree. The writer, reviewer and GitHub service in this exercise are scripted, not live approvals. |

### Measurement and decision

- Record the factory source and fixture identities, toolchain/image pins, per-workload proof size, and test/acceptance protocol. Run each valid workload at least twice with unchanged inputs. Check verdicts, law sets, and the discount binary's SHA256, not just process exit codes.
- Report first use and repeat separately. Each uses fresh isolated processes with locally available images. “First” is not a machine reboot, a cold download, an uncached toolchain build, or proof that the OS page cache is empty. Distinguish application compilation, gate wall time, process CPU, memory, process startup, and container overhead. State the measurement boundary, units and exclusions. Do not produce a speedup for unlike guarantees.
- Measure proof source bytes and repair attempts. Do not transform scripted model usage or session length into human authoring hours or actual model cost. Label readings that were not observed.
- Separate source/protocol tests, real offline kernel/runtime checks, scripted external lifecycle, actual provider calls and actual hosted delivery. Unknown, skipped, wrong-version or missing required observations are not passes. Run the core regression suite and RDF extras; keep test prerequisites and platform-specific skips visible.
- Require all valid cases to pass and zero false accepts in the fixed controls. If any control unexpectedly passes, hold adoption and retain the evidence. A narrow assurance benefit warrants at most a limited pilot recommendation pending operator acceptance of the setup/authoring cost and a real sandbox run. Do not recommend replacing the Python factory, Python integration tests, or all verification.
- Re-run this entire corpus on any proposed toolchain upgrade **and** before reactivating a rolled-back toolchain. A different digest or old report is not fresh acceptance. Only an independently authorized live sandbox, real model with an approved budget, eligible reviewer, and real release observations can complete the live tier.
