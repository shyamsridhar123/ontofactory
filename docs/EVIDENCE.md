# Evidence

This page keeps the measurements behind ontofactory's design, taken out of the README and DESIGN.md. Each figure names its source. Paths such as `experiments/replay-1/` are in the workspace folder around this repository, `code-ontology/`, not in this repository.

These are dated records. A figure describes the code and data named with it, not necessarily the current build.

## Design constraints

DESIGN.md's design rules come from these findings. They are the user's own measurements (TokenMaster, ATV-FDE) and the research digest in `artifacts/ast-ontology-routing-research/`.

| Finding | Design rule it set |
| --- | --- |
| Graph context helped on multi-hop and impact questions and cost more on short lookups. On Express, grep answered 15 of 15 and the graphify arm cost 78.8% more. On Django multi-hop questions, input tokens fell 72%, confounded with a prompt nudge. | The router once decided per item whether to load the code graph. Phase 2 dropped that question: it was undecided on 4 of 4 real items. The impact text is now always attached, within 400 tokens. |
| A compact brief built from the code graph reached the prompt and cut tokens 15.3% (pre-registered, 96 sessions). | The ontology feeds a short brief into the plan, implement, review and fix prompts. |
| Stateless per-turn routing made changes nobody needed mid-session and failed certification. | Routing runs once per work item, at a stage boundary, and the decision is stored. |
| ATV-FDE v1 had 776 green tests while the ontology never reached the prompt and its actions never ran. | The ontology must feed prompts and impact analysis, and each use is measured against a no-ontology control. Routing was measured that way and dropped the ontology (see [Decision-1.1](#decision-11)). |
| In ATV-FDE v2, business concepts such as Approval Threshold and Credit Hold matched no table. | Requirements and decision cards enter the ontology, not only metadata. |
| graphify 0.9.17 found 51 of 56 Django callers; 0.9.91 found 56 of 56. | The factory pins graphify 0.9.91 or later in its own environment. |
| DarkFactory records no outcome metrics. | The factory records stage timings, routing confidence, verification coverage, mutation score, CI, deploy and smoke results, and incidents for every item. |
| A 2026 migration benchmark (FreshBrew) found agents passing builds by deleting tests or modules. | Verify refuses a branch that deletes tests, removes test functions or adds skip markers. |

## Routing hits and the facts state

From rule version 5 to 7, Decision-1.1's state held code-graph and ontology facts for the DocTypes an issue named, and from rule version 6 a DocType counted only when the issue said its whole name. Rule version 8 removed the facts and the matcher, and the router now reads the issue text alone ([Decision-1.1](#decision-11)). These figures describe the facts state as it was.

Source: measured at ontofactory 0618645 on the ontology built at larkspur-erp 7d9cb27, over the 60 held-out routing rows and the 4 Larkspur issues (64 texts), and recorded in DESIGN.md at that commit.

Why no fixed score can be the floor for a concept hit:

- The whole name Sales Order scores 0.1402 in LFS-2, 0.1176 in LFS-1, 0.0925 in LFS-3 and 0.0731 in INC-9. Those issues are 57, 87, 185 and 245 words long.
- A fixed floor that keeps Sales Order in all four issues (0.0731) lets through a median of 22 DocTypes per text over the 64 texts, and 71 at most. Most of them match on one word of a longer name.
- The whole-name rule lets through a median of 2 DocTypes per text, and 5 at most. It keeps Sales Order in LFS-1, LFS-3 and INC-9, the three issues that name it.

What the routing state holds on the 64 texts:

- DocTypes that hold no money and run no handler are 64 of the 112 DocTypes the hits name. The most frequent are Page, Report, File and Account, named by words meant another way ("product pages", "disabled accounts"). One of them keeps a fact: heldout-007's Account, through Accounts Manager.
- The 64 texts get 48 facts, and 34 texts get at least one. 41 of the 48 facts come from one-word names: Customer 13, Item 6, User 5.
- An alternative rule counted a one-word name only with a field or role hit on the same DocType. On rows labelled `touches_money_or_access` true, it would cut the facts from 27 (on 20 of 31 rows) to 7 (on 6). On rows labelled false, it would cut them from 16 (on 11 of 29) to 6 (on 5). It was not adopted.
- No state was trimmed. LFS-3's state is the longest, at 6,348 characters. LFS-1 with any log pasted under it keeps every fact; the body gives way.
- LFS-1's state names Sales Order alone. It lists check_discount_transition on five events with its nine calls, with measure_discount (which reads fields) and `larkspur.discount_policy.discount_decision` (which 20 contracts constrain) first. It holds 10 of those 20 contracts, 22 money fields (discount_amount and Sales Order Item.rate first, the seven `base_` mirrors last) and five roles with 11 permissions.

## The local model

- The local model reads the issue text alone. In replay-1, live ontology concepts did not beat placebo concepts for it: 2 to 0 discordant pairs, p 0.5. Source: `experiments/replay-1/replay-1.json`.
- On the 60-item held-out set the local model scores 0.73 accuracy and 0.71 macro-F1 on the lane question (`ontofactory metrics --router`).
- Treat those scores as an upper bound. Claude Opus 5.5 wrote both the training and the held-out data on 2026-11-26, as two agents of one build session. The agent that wrote the held-out file was told not to read the training file. Git records both files in one commit, fec0d42, and no later commit touches either.

## Decision-1.1

One live call on LFS-1, at larkspur-erp 7d9cb27 on 2026-12-01, named the model microsoft-decision-1.1. It answered lane proof at 0.993, touches money or access at 0.967 and work type feature at 0.973. That call showed that the integration works.

Two preregistered evaluations then tested whether code-graph and ontology facts improve the lanes Decision-1.1 picks. Both ran on 2026-12-02 UTC with ontofactory 0618645's state builder, and each compared three requests per item: the item with its own facts, the item with another item's facts, and the item text alone (`routing_state(item, None)`). Neither found a gain that can be credited to the facts. So rule version 8 drops the facts: for the same id, title, body and labels, Decision-1.1's state is byte for byte the text-only state both evaluations built. The code graph and the ontology serve the agents' briefs, the impact lists and the check rules. The factory's inputs are not always the ones the evaluations sent: see the second study's limits.

### Written Larkspur items

Source: `experiments/decision-eval/RESULTS.md`, with the ontology at larkspur-erp 388125e.

- The primary set is 208 model-written Larkspur items whose two labellers agreed on the lane and whose state had facts. Decision-1.1 acted on the agreed lane for 202 of them (97.1%) with the facts, and for 202 (97.1%) with the issue text alone. The difference is 0.0 points (95% interval -2.1 to +2.1), exact McNemar p = 1.0.
- With another item's facts it scored 95.7%. The item's own facts gained +1.4 points (interval -0.4 to +3.3), p = 0.25. The preregistered verdict is that no effect was detected.
- On the same rows the keyword rule picked the agreed lane for 45.2%, and the local router for 55.3% (acting at 0.70) or 57.2% (its policy lane). These comparisons were preregistered as descriptive.

Limits of that study:

- The items are clean. gpt-5.4 wrote all 250 items to slot descriptions written in the build's model family, and those descriptions echo the lane criteria.
- gpt-5.1 and Kimi-K2.6 labelled the items from the text alone, so a fact that should change the lane cannot show up as a gain.
- The test has a ceiling. From the text alone Decision-1.1 got 97.1% right, so at most 2.9 points were left to gain. The study was sized for a 10-point gain. On items like these, the interval bounds the effect of the facts at about 2 points either way.
- It covers one Decision-1.1 deployment on one night and one company's ontology.

### Real frappe/erpnext issues

Source: `experiments/decision-eval/real/RESULTS.md`, with the ERPNext and Frappe core v16.61.0 DocTypes, hooks and code graph (36,640 nodes).

- The issues are a seeded sample of 300 frappe/erpnext issues created from 2026-01-01 to 2026-10-31 and closed by a merged pull request into develop. gpt-5.1 and Kimi-K2.6 labelled each one proof or test from the issue, its pull request and a diff excerpt of up to 12,000 characters. The primary set is the 201 issues whose labels agree and whose state had facts: 105 proof and 96 test.
- With the facts Decision-1.1 acted on the right lane for 167 issues (83.1%), against 157 (78.1%) with the issue text alone. That is 15 issues right only with facts and 5 only without: +5.0 points (95% interval +0.6 to +9.3), exact McNemar p = 0.041.
- Another issue's facts scored the same 83.1% (7 to 7, p = 1.0). Under the preregistered rule, a gain over text that shuffled facts match cannot be credited to what the facts say.
- The facts changed Decision-1.1's confidence, not its judgment. With the text alone it abstained (top lane below 0.70) on 18.4% of the issues, against 11.4% with facts, and 14 of the 15 issues only the facts got right were abstentions with text. Taking the top lane with no threshold, the text scored 90.0% and the facts 87.6% (p = 0.30).
- The factory's lane policy sends an abstention to proof, or to human when that is the top lane. Through it, with larkspur-erp 388125e's `[rules]`, which put every router rule in block mode, the three arms put 84.6% (facts), 85.1% (text) and 85.6% (another issue's facts) of the issues in the right lane: p = 1.0 for facts against text, 0.79 against shuffled facts.
- Decision-1.1 stays ahead of the factory's other routers on these issues. From the text alone it scored 78.1%, against 65.2% for the keyword rule and 58.2% for the local router acting at 0.70.

Limits of that study:

- The labels are model judgments with moderate agreement: 74.0% on the lane, Cohen's kappa 0.51. Against either labeller's lanes alone, the effect of the facts changes sign.
- p = 0.041 rests on one pair: 14 to 6 would give p = 0.115.
- Only proof and test are scored. The labels have no human lane, and work_type is not scored.
- These public issues and their fixes may be in the models' training data.
- It covers one deployment, one day, and 2026 issues against a v16.61.0 ontology.
- The study removed image tags, markdown images and GitHub attachment links from each body before it built the states (`clean()` in `experiments/decision-eval/real/real.py`), and neither study sent labels. The factory sends the raw body and the issue's labels, less `lane:` and `type:`. So for an issue with screenshots (130 of the 300 sampled issues, and 87 of the 201 primary issues) or with labels, the factory's request is one that neither study measured.

### Cost of the facts

Over all 300 issues of the second study, the requests with facts used 787,777 input tokens and the text-only requests 344,658: 2.3 times as many. On the 250 written items the ratio was 2.6 (467,006 against 180,196). Source: the `usage` counts of the first answered reply per request in each study's `replies.jsonl`.

### Links in issue text

The second study routed each issue with its image tags, markdown images and GitHub attachment links removed. Its raw-text states held User facts for 200 of the 300 issues and Asset facts for 137 (`scratch/decision-eval/real/states-raw-text.jsonl`). With that markup removed, 113 and 12 remain (`experiments/decision-eval/real/states.jsonl`). So the markup added User to 87 issues and Asset to 125, because the concept matcher read "user" and "assets" in the attachment URLs (`github.com/user-attachments/assets/...`). The study's RESULTS.md ("What was run") credits all 200 and 137 to the URLs.

The matcher now strips links and image tags before it matches: an http or https URL up to a space, quote or angle bracket, the target of a markdown link or image, and a whole HTML `<img>` tag. At e74d614 the matcher stripped links but kept the rest of an `<img>` tag. For 15 of the 300 issues, the words of a tag (width, alt, image) then put a concept among the 12 matches the brief reads that the text without the markup does not give, such as Field:Report Column.width. With whole tags removed, the 12 matches the brief reads and the 3 the impact list reads are those of the text without the markup, on all 300 issues. Source: `concepts_for_text` over the v16.61.0 ontology in `scratch/decision-eval/real/build/`. So the agents' briefs and impact lists no longer name a concept from a link or a screenshot either.

## The typed-fact rule

The typed-fact rule said proof when a Role, or a Currency or Percent field, was among the concept hits. [HISTORY.md](HISTORY.md#the-typed-fact-rule) explains what it did and why it went. These are the figures behind both decisions.

It joined by the preregistered test in `gates/MISSION.md` (phase 2, "Lane policy"). The test: it joins if replay-1 shows it catching labelled-proof rows that the keyword rule misses, while it sends under half the labelled test rows to proof. Source: `experiments/replay-1/replay-1.json`, with the old matcher (the top 10 concept hits, no floor).

- On replay-1's 60 held-out rows the keyword rule misses 4 of the 21 labelled-proof rows: heldout-008 and heldout-024 go to test, heldout-002 and heldout-032 to human.
- The typed-fact rule sent 2 of those 4 to proof (heldout-002 and heldout-008), and 7 of the 23 labelled test rows, under half. So it joined.
- Its cost against the text-only lane: it raised heldout-012, 017, 021, 045 and 055 from test to proof. 3 of them are labelled test and 2 human. The hits included the Maintenance User, HR Manager and System Manager roles and the Currency field Shipping Rule.shipping_amount.
- Its gain: the text-only lane sent no labelled-proof row straight to test. But it kept heldout-008 and heldout-024 in proof only by abstention, where a no on card D0 would move them to test. The rule held heldout-008 in proof with no D0 card. That catch rested on two Role nodes whose only terms are plain words: Role:All ("all three teams") and Role:Employee ("An employee in Facilities").

With the whole-name routing hits (rule version 6), the rule said proof on 3 of the 60 rows, against 25 before. Those rows are heldout-027 and 054, labelled proof (Sales Manager), and heldout-007, labelled test (Accounts Manager, from "Account managers"). The keyword rule already says proof on all three, and the rule caught none of the 4 labelled-proof rows the keyword rule misses. Rule version 5, whose hits needed every word of a name anywhere in the text, also caught heldout-002, 014, 019, 040 and 051, each from words spread over the text. On the Larkspur items the rule said proof for LFS-1 (Sales Manager) and INC-9 (Sales User), and test for LFS-2 and LFS-3.

On all 64 texts (the 60 held-out rows plus LFS-1, LFS-2, LFS-3 and INC-9), each of the rule's 5 hits was already in Decision-1.1's state, so the rule never acted on a lane Decision-1.1 answered. Source: `scratch/gates/typed_fact_removal_gate.py` and the commit that retired the rule, measured at larkspur-erp 7d9cb27 after ontofactory 0618645.

## The ontology build

The phase 2 ontology changes added field flags, custom fields made in code, and field access through helpers and child rows. At larkspur-erp 7d9cb27, the build with those changes has:

- 7,022 nodes and 9,843 edges;
- no validation problems;
- 48 dropped edges, against 23 before.

The two edges the build used to drop for `Sales Order.custom_order_source` are now kept. 27 drops are new: accesses that helpers make to fields the loaded metadata lacks. 26 of them are in ERPNext's Italian e-invoicing and Contact or Lead code. One is a read of `Sales Order Item.batch_no` in Larkspur. Larkspur's four discount approval fields are created by computed `create_custom_fields` calls, so the build skips them with a warning. Source: `experiments/ontology-fields-1/ontology-fields-1.json`.

## Rework before the factory log

lifecycle.json keeps only the latest record of each stage, so it undercounts rework. Counted from git and GitHub:

| Branch | Fix-attempt commits | Receipt commits | Pushed heads | CI rounds (failed) | lifecycle.json records |
| --- | --- | --- | --- | --- | --- |
| factory/LFS-1 | 4 | 4 | 4 | 4 (3) | 1 fix attempt, one pr and one ci stage |
| factory/LFS-3 | 4 | 3 | 3 | 3 (2) | 0 fix attempts |

Source: `experiments/rework-1/rework-1.json`. This is why rework is now counted from the factory log.

## What LFS-1 showed about verification

LFS-1's receipts went green on tests its own implement agent wrote, and its smoke scenarios were rewritten after they failed. Its card D7 moved R13's effective date, and its receipt still called R13 trusted. These failures led to the three verify fixes: a test that fails on the base, checks frozen at plan, and flagged card rewrites (ontofactory 53fccfa). Source: the LFS-1 records in larkspur-erp (`specs/LFS-1/`) and the phase 2 plan in `gates/MISSION.md`.

## Other experiments

These experiments have their own records. This page does not summarize them.

- `experiments/shadow-1/`: `ontofactory check` run in shadow mode on Larkspur history, and on canaries that undo review fixes, against two simple baselines.
- `experiments/kill-1/`: the kill matrix, mutants of three Larkspur files run against the Larkspur test suite. Its README has the run's state.
- `experiments/pilot-1/`: tools for the pilot that compares the full factory with a lean factory.
