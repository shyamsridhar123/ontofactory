# Deliver a verified Bend component

The factory stays in Python. For an enrolled item, passing `prove` only answers whether this candidate met its laws and application tests. Shipping it requires a second check of the actual pushed branch, a human's current GitHub review, a matching merge, and a successful smoke test.

[Frappe package CI](bend-frappe.md) stops at CI by default. For a separately authorized [first upgrade of a private cold site](bend-frappe.md#first-upgrade-of-a-private-cold-site), use its site journal and operator-published receipt PR, not the two-file reference deployment described below.

## Before enabling a sandbox

Use a dedicated operator-approved target repository and **disposable local deployment destination**. Do not use the upstream factory or its author's test bed as a writable acceptance target. Review the target's existing workflows and permissions: untrusted application code must not receive repository secrets, deployment credentials, a Docker socket, or access to the operator's state. Do not use a privileged shared runner for untrusted PR workflows.

The reference pilot supports the discount app's `permit` interface, root `bridge.py`, pinned Linux/amd64 compiler and Python image. Its release destination is an operator-owned directory containing the exact executable, adapter and active release pointer. It does not publish to a registry, start a web service, or deploy arbitrary workloads to a cloud.

Delivery is limited to one enrolled item per checkout. Additional operator or candidate enrollments block release, including a missing second manifest; `prove --ci` can still check multiple items. Do not remove enrollment to work around this restriction. Aggregate multi-item delivery requires a separate complete verification design. The compiled IO entry must also match the factory's reviewed delegation-only discount adapter, so an unused proved policy cannot stand in for the code making the runtime decision.

1. Install the trusted factory and its pinned toolchain on the operator host. Enroll the target checkout and follow the [law approval and proof instructions](bend-manifest.md). Set the target repository and default branch in `[project]`, with `github_app = true`. Provision the factory App for that repository; never store the App key in the checkout.
2. Choose the [branch policy](#branch-policy). The default requires server-side protection. A private pilot on a dedicated non-default branch can instead rely on the factory's checks. In either mode, the App must be able to read repository metadata, PRs and reviews, publish checks, push its feature branch where supported and request a normal squash merge. Do not grant a ruleset bypass.
3. Before any release, create the destination as a private directory outside all checkouts. Under the operator's own `~/.ontofactory/`, provision `bend-release.json` as a private regular file, not a symlink. Neither the file nor its directories may be writable by the application. This is separate from target TOML and from law approval. A policy binds **one exact checkout**. Example only; replace every example value with explicitly authorized values:

   ```json
   {
     "checkout": "/work/approved-discount-sandbox",
     "repository": "example-owner/approved-discount-sandbox",
     "base_branch": "main",
     "reviewers": [123456],
     "app_id": 789012,
     "destination": "/srv/ontofactory-private/discount-sandbox"
   }
   ```

   `reviewers` contains numeric GitHub **user IDs**, not names, App IDs or organization membership claims. `app_id` is the GitHub App ID, not its installation ID. On Windows use valid absolute Windows paths in JSON and an operator-owned, private ACL. An absent policy cannot release an item. Replacing the policy changes its evidence pin.

**Moving to another host:** The factory regression image and the target release image are not interchangeable. An uncached build can have a different OCI image ID even when it produces the same discount executable. Provision the exact reviewed compiler and Python images through an approved internal channel. Verify the archive digest separately, inspect the loaded image's immutable ID, and run `python tools/bend_image.py verify sha256:<expected-compiler-image-id>`. Do not change the pinned release compiler ID just to accept a rebuild. A different toolchain requires a reviewed pin and a fresh acceptance campaign.

## Branch policy

**GitHub-protected (default).** Without an exception in the operator file, GitHub must require the `ontofactory-bend-ci` check from the named App, an up-to-date branch, approval of the last push and dismissal of stale reviews. No bypass, force push or branch deletion is accepted. The App must be able to read either a complete classic policy enforced on admins, or an active repository ruleset targeting that exact branch with a visible empty bypass list. A wildcard, inherited or split policy is not assumed to be equivalent. An unreadable policy, including HTTP 403, never selects pilot mode.

**Private pilot.** For a disposable sandbox only, set `base_branch` and the checkout's `[project] default_branch` to the same dedicated pilot branch, **not** the repository's GitHub default branch. Add `"private_pilot_repository_id": 123456789` to the operator JSON above, substituting the actual numeric ID from `gh api repos/OWNER/REPO --jq .id`. This is not an App or reviewer ID. Never put this option in the application checkout. The factory verifies that the exact repository name and ID still identify an active private repository and the selected branch is still non-default. Changing the policy invalidates the previous delivery binding.

In both modes the factory requires the approved laws, exact-head App check, independent human review, head-pinned squash, matching parent and tree, and the tested artifact. **The pilot exception applies only to the factory's own decisions.** Without GitHub enforcement, another writer can push or merge outside the factory, or the base can move between a check and a merge. A mismatched merge stops delivery but cannot undo a remote write. Use an isolated branch without other writers or automatic deployments. No GitHub setting is changed. The pilot option alone authorizes neither spending nor site deployment. Only a private pilot may add `site_baseline_sha256`, the explicit, one-use [cold-site grant](bend-frappe.md#first-upgrade-of-a-private-cold-site).

## What each stage checks

The table describes the reference app. A cold site shares the same approval, CI and squash checks but uses the operator's existing PR, a pending migration and a separate backup restore for smoke.

| Stage | What must be true |
|---|---|
| PR | The host has issued a receipt for this branch. The configured App, repository and default branch match the operator's policy. The candidate hasn't changed delivery controls. The factory pushes the exact receipt commit and checks the PR's repository, branches and head. |
| CI | A new temporary checkout fetches the PR and base refs from the policy's GitHub repository. The trusted host checks the same approved laws with Bend, compiles the program, and repeats isolated application, regression and before/after tests. The executable, snapshot, tools and results must agree with the receipt. The host retains the CI bytes and posts an App check bound to the exact commit and evidence digest. A check name, status comment or green check from another App is not enough. |
| Approve | A currently eligible, nonsuperseded GitHub review from an allowlisted human must approve this exact head. Neither a comment nor `[approval] approver` counts. Without a review, the item waits. Submit the real review, then resume with `ontofactory run ITEM --repo TARGET`. |
| Merge | Recheck the App check, selected branch policy and review. Request a squash merge with the expected head. The resulting commit may have a different SHA, but its single parent must be the approved base and its entire Git tree must equal CI's tree, including receipts. |
| Deploy | Read back the remote default branch. It must still be that merge, not a later commit with similar code. Activate only the retained CI executable and adapter bytes. No checkout-configured CI, deployment or smoke command is executed on the host. |
| Smoke | An offline, nonroot cell invokes the deployed Python adapter and real executable. It checks ordinary, boundary, denied, approved and invalid inputs. If smoke fails, the destination attempts to restore and re-test the last good bundle, including one released by another item. With no valid baseline it leaves nothing active and records the failure. |

`ontofactory metrics --repo TARGET` shows the item's release evidence under `bend_delivery`, including the selected `branch_policy` (`github-protected` or `private-pilot`). The protected operator ledger and deployment journal are authoritative, not the metrics file. Retain them and the checked Git commits. Each CI attempt starts its own pending App check. Only the current, successfully completed run can authorize merge; a rejection is reported as a failing check. The original review ID is checked again after merge before the artifact is activated.

If enrollment changes before a merge is requested, resume withdraws the old App check before checking out the candidate or reading the issue. If GitHub is unreachable, the ledger retains the original check ID for retry. Restoring enrollment does not cancel that withdrawal or make an edited issue current. Once withdrawal is confirmed and the candidate is eligible again, ordinary resume returns to CI, or to PR publication if the original PR was closed unmerged. A CI retry also withdraws the previous check before starting a new one.

If GitHub might have accepted a merge, neither a manual restart nor an automatic verification rewind discards the reserved CI result or review. If the PR merged, resume with the original verified candidate and policy so the factory can confirm the review and exact squash tree without sending a second merge request. If the request is still unresolved, wait or close the PR unmerged. A definite rejection also permits a rewind once the host confirms the PR is unmerged.

If a new receipt reuses the same PR after check withdrawal, the journal retains the old head and the proposed head until publication is confirmed. On that open PR, resume retries a fast-forward only from the recorded old head. If GitHub already has the proposed head, resume confirms it without pushing again. If the PR closes during this transition, resume stops with both heads intact; it will not recreate the branch. A different head, a different PR, or an unknown outcome is not permission to push.

The factory can also reconcile a lost PR creation response. A lost activation acknowledgment does not authorize a second bundle. Never reset a pending release by editing JSON or SQLite.

If enrollment disappears after activation but before smoke, resume rolls back only this item's still-pending activation. It preserves the merge record and does not undo a confirmed or superseding release.

Removing the local policy does not retract evidence that already exists on GitHub. When withdrawing a sandbox authorization, close its open delivery PRs or revoke their App checks before removing the credentials needed to do so.

The `bend-regression` job in **this factory's** CI tests Bend integration. It is not approval for another repository's release. Local simulated GitHub reviews and merges test factory behavior; they do not prove a real hosted workflow, real human review, live branch protection or deployment has succeeded.
