---
description: Prove a work item's contracts with ontofactory and report each evidence label as printed
argument-hint: <item-id> [--method auto|exhaustive|property|sampled|symbolic] [--repo <path>]
allowed-tools: Bash(uv run ontofactory prove:*), Bash(ontofactory prove:*), Bash(uv run ontofactory receipt:*), Bash(ontofactory receipt:*), Read, Grep, Glob
---

Prove the contracts of work item $ARGUMENTS with ontofactory.

1. Run `uv run ontofactory prove $ARGUMENTS` from the ontofactory checkout, or `ontofactory prove $ARGUMENTS` where ontofactory is installed. Add `--repo <path>` when the target repository is not the current directory. The command checks `specs/<item-id>/contracts.py` against the implementation, mutates the target function, runs each trusted-boundary test, and exits 1 while any problem remains.
2. Report the counts line exactly as printed: clauses and trusted entries proved, checked, trusted and uncovered, then requirements proved, checked, trusted, uncovered and refuted, then the mutation score.
3. Use the labels as ontofactory defines them, and never describe a requirement with a stronger label than the one printed:
   - proved: every input of the declared finite domain was checked, on a deterministic pure target.
   - checked: a property-based, sampled or symbolic (CrossHair) search found no counterexample. This is not a proof, even when CrossHair explored every path.
   - trusted: an assumed contract at a framework boundary, backed only by its named test.
   - uncovered: no evidence. A clause whose tool is missing counts here.
4. For each `problem:` line, say what it means and where to look:
   - `refuted`: show the clause from contracts.py and the counterexample inputs.
   - `uncovered requirement`: the requirement maps to no clause or trusted entry, or one of them has no result (a missing tool, an unknown id).
   - `vacuous clause`: the clause killed no mutant, so it rules out too little to protect its requirement.
   - `untested`: no mutant changed the target's behaviour (no mutation site, or every mutant equivalent), so nothing shows the clause rules anything out.
   - `cannot read` or `not state it`: intent.md has a requirement line the parser skips, or a clause names a requirement intent.md does not state.
   - `failing test`: give the test id, its status and its last line of output. A skipped or xfailed test is not a pass, and `not run` means it could not run here (see `[tests] trusted_command`).
5. Change no file unless the user asks you to fix the implementation, and never edit anything under `specs/`. When a counterexample shows the contract itself is wrong, write up a proposed decision card in your reply (question, evidence, two to four options with one recommended) and stop.
6. When prove exits 0, run `uv run ontofactory receipt <item-id>` with the same `--repo`. It writes `specs/<item-id>/receipt.md`, the section the pull request body carries, and `receipt.json`, the evidence the ontology build reads. Show that receipt.
