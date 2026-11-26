---
description: Plan a work item with ontofactory, then show its spec landscape and open decision cards
argument-hint: <item-id> [--issue <number or URL>] [--replan] [--repo <path>]
allowed-tools: Bash(uv run ontofactory plan:*), Bash(ontofactory plan:*), Read, Grep, Glob
---

Plan work item $ARGUMENTS with ontofactory.

1. Run `uv run ontofactory plan $ARGUMENTS` from the ontofactory checkout, or `ontofactory plan $ARGUMENTS` where ontofactory is installed. A new item needs `--issue`. Add `--repo <path>` when the target repository is not the current directory. The command runs the intake, route and plan stages and then stops. The plan stage starts three headless Claude Code runs (planner, intent reviewer, over-promise reviewer), so it takes minutes and costs agent time.
2. Report each stage line the command printed: name, status and evidence. If a stage failed, quote its evidence and stop.
3. If route put the item in the human lane, say so and stop. The factory writes no spec for a human-lane item; a person picks it up from the routing comment on the issue.
4. Otherwise read `specs/<item-id>/intent.md` and `specs/<item-id>/decision-cards.md` in the target repository. Show the spec landscape the command printed: each requirement with the clause (C) and trusted (T) ids that carry it. Point out any requirement mapped to nothing, because prove will count it as uncovered.
5. List every open decision card with its id, its question, its options and the option marked recommended.
6. Do not answer or approve any card, and do not edit anything under `specs/`. A person fills in each `Answer:` and `Approved by:` line. In the Larkspur sandbox the approver is simulated, and the card has to say so.
7. Finish with the next command. If the answers change the contract, that is `ontofactory plan <item-id> --replan`, which rewrites intent.md and contracts.py to follow them. Otherwise it is `ontofactory run <item-id>`, which continues at decide.
