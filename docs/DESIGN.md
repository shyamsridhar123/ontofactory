# ontofactory design

This document describes how ontofactory works inside, at lane policy rule version 8. [Getting started](getting-started.md), [Configuration](configuration.md) and [Commands](commands.md) cover usage.

Scope: a software factory that combines an AST code graph, a lifecycle ontology and a decision-model router, with Proof-Driven Development (PDD) gates taken from GitHub Next's PDD Kit. Test bed: the fictitious Larkspur Field Supply Co. on ERPNext v16.61.0 (repository `larkspur-erp`).

## Design rules

Each rule comes from a measurement or a failure.

1. Route once per work item, at a stage boundary, and store the decision. Per-turn routing made changes nobody needed.
2. The ontology must reach the prompts and impact analysis, and each use must be measured against a control without it. A green test suite does not show that it did. Routing was measured that way and dropped the ontology, which gave Decision-1.1 no gain that could be credited to it.
3. Metadata alone misses policy concepts such as an approval threshold, so requirements and decision cards enter the ontology too.
4. Attach the impact text to the planning, implement, over-promise review and fix prompts, nearest first, within 400 tokens. A router question about loading the code graph was undecided on every real item.
5. Pin graphify 0.9.91 or later in the factory's own environment, and never upgrade the user's global install.
6. Record outcome metrics for every item: stage timings, routing confidence, verification coverage, mutation score, CI, deploy and smoke results, and incidents after deploy.

## PDD Kit mapping

The installed factory implements its own PDD path. The Python path for ERPNext keeps the artifacts and gates of GitHub Next and Microsoft Research's PDD Kit, but does not require Chopin or a PDD Kit install. The table describes this default path; [Bend verification](#bend-verification) is selected by item enrollment, not by changing the Python prover method.

| PDD Kit element | ontofactory element |
| --- | --- |
| Plain-language requirements | `WorkItem` from a GitHub issue; requirements R1 to Rn in `intent.md` |
| Decision cards | `specs/<id>/decision-cards.md`; the run stops until each card has an answer and an approver |
| Intent artifact | `specs/<id>/intent.md`: requirements in the user's words, and an intent map from each requirement to clauses |
| Spec landscape (proved against trusted) | `ontofactory plan` prints it; `ontofactory receipt` fills it with evidence |
| Formal spec (`requires`, `ensures`) | `specs/<id>/contracts.py`: executable clauses over inputs and result |
| Trusted boundary with assumed contract | `Trusted(...)` entries, each paired with a named test |
| Verus check | An exhaustive check over finite domains (a proof for deterministic pure code), or a CrossHair search when installed. `--method verus` reports unavailable, because every target is a Python function. |
| LLM verifier for uncovered requirements | `prove` lists requirements with neither a proved clause nor a passing test |
| Mutation check per `ensures` clause | AST mutants of the target; every clause must kill at least one mutant |
| PR as receipt | The `## Receipt` section of the pull request body, with proved, checked and trusted labels |
| CI runs the check | In the Python-only Larkspur checkout, `factory-verify` runs `ontofactory prove --ci --no-trusted-run`; the `Server` job in `ci.yml` runs trusted-boundary tests on a real site. Bend CI rejects `--no-trusted-run`. |

The labels mean exactly this. Proved: every input in a declared finite domain was checked. Checked: a property-based or symbolic search found no counterexample; this is not a proof. Trusted: an assumed contract at a boundary the factory does not verify, paired with a test. Uncovered: no evidence. A green receipt on a wrong spec is worse than no receipt, so decision cards come first.

## Package layout

Python 3.11 or later. The core runtime has no third-party dependency.

```
src/ontofactory/
  cli.py              argparse entry: index | ontology | catalog | infer | route | plan | bend-approval | prove | receipt | brief | run | shift | metrics | replay | check
  config.py           load <repo>/.ontofactory/config.toml (tomllib) into a Config dataclass
  pyast.py            stdlib ast facts for Python files
  ast_index.py        code graph: graphify adapter (subprocess, optional) with a pyast fallback
  ontology/
    schema.py         classes, relations, allowed (class, relation, class) triples, required props, semtypes
    store.py          Ontology graph: nodes and edges, provenance, status, validate(), load, migrate and save JSON
    build.py          code graph + adapters + specs to ontology; Emit, the confirm-or-drop rule, pii
    words.py          the neutral display words and prompt passages
    autoontology/     NVIDIA Auto Ontology's PII rules (models.py, rules.py), vendored with its Apache-2.0 LICENSE
    inferred.py       Auto Ontology's facts: normalize a harvest, decisions with lapse, and the build's apply step
    query.py          concepts_for_text, impact(symbol), trace(requirement), neighbors
    brief.py          a brief of at most N tokens for an agent prompt; the impact text
    rdf.py            canonical N-Triples out and back in, the schema as OWL, SHACL shapes (stdlib)
    rdf_extra.py      Turtle, JSON-LD, SHACL validation and the OWL closure check, with the semantica extra
  adapters/
    __init__.py       Adapter, discovery, enabling, owned config keys, words, idioms, migration
    frappe/           Frappe DocType JSON, custom fields, hooks.py and controllers; check helpers; words
    django/           Django models, fields, signals, overrides, transitions (models.py); URL names, routers,
                      role maps and permission declarations (web.py); check helpers; words
    sql.py            committed catalog snapshots of a database; `catalog dump` through sqlite3 or docker exec
  router/
    contract.py       typed questions (choice, noul), answers with probabilities, thresholds, abstention
    features.py       text features and the keyword rule's word lists
    local.py          stdlib multinomial logistic regression with temperature scaling; train, predict, save
    md1.py            Microsoft Decision-1.1 systemone backend (Entra through the az CLI, or an api-key)
    state.py          routing_state: Decision-1.1's state, the issue text alone
    policy.py         the three questions, the lane policy, thresholds; route(work_item, backend=) -> RoutingDecision
    eval.py           accuracy, macro-F1, ECE and abstain rate on a held-out file; replay of a lane policy
                      with unsafe misses (Wilson 95%), human stops and exact McNemar pairs
    data/             routing_train.jsonl, routing_heldout.jsonl
  pdd/
    spec.py           DSL: Spec, requires, ensures, finite domains, Trusted, relational clauses
    verify.py         exhaustive | property (hypothesis, optional) | symbolic (crosshair, optional) | verus (optional)
    mutate.py         AST mutation operators, per-clause kill matrix, equivalent-mutant detection on finite domains
    landscape.py      requirement to evidence status table
    receipt.py        Markdown receipt for the PR body; JSON receipt for the ontology
    intent.py         intent.md and decision-cards.md parsing and validation
  engine/
    claude.py         headless Claude Code adapter (`claude -p`, stream-json events) on Microsoft Foundry
    github.py         gh wrapper: issue view, comment and label; pr create, view, checks and merge; commit statuses
    gitea.py          client for the local Gitea server: a token header to http://127.0.0.1:3900 only, paged lists,
                      push by URL
    prompts/          plan.md, plan_test.md, plan_checks.md, review_intent.md, review_overpromise.md,
                      implement.md, implement_test.md, fix.md, review_check.md, review_diff.md
  lifecycle/
    model.py          WorkItem, Stage, Run records; the lifecycle.json schema
    runner.py         stage machine and resume
    attempts.py       the factory log: hash-chained factory-runs/attempts.jsonl
    replay.py         `ontofactory replay`: recompute logged decisions from the record and git objects
    check.py          `ontofactory check`: the seven rules verify runs on base..verified head
    integrity.py      test integrity, the tests a branch adds or changes, the checks frozen with a spec,
                      and the diff reviewer's diff text
    metrics.py        per-item and per-run metrics, escaped defects
tests/                pytest; no network; engine and gh mocked
tests_extras/         pytest for the semantica extra; every socket connection refused
```

The optional extra `verify` adds hypothesis. The optional extra `semantica` adds Semantica 0.7.0, pySHACL 0.40.2, rdflib 7.6.0 and owlrl 7.6.2 for `ontology shacl` and the Turtle and JSON-LD exports. Only `ontology/rdf_extra.py` imports them, and only inside its functions. CI runs `tests_extras/` in its own job, `semantica-extras`, on Ubuntu and Windows, and the main test job installs no extra. CrossHair and graphify (0.9.91 or later, checked at run time) are found through `[tools]` in the config, then this checkout's gitignored `.tools/` folder, then PATH. The user's global tool installs are never touched.

## Ontology

`ontology/schema.py` and `ontology/store.py`.

Node: `{"id": str, "cls": str, "label": str, "props": dict, "prov": {"source": str, "ref": str}, "status": "proposed"|"confirmed"|"certified"|"ambiguous", "confidence": float}`

Edge: `{"src": str, "rel": str, "dst": str, "prov": {...}, "status": ..., "confidence": float}`

Classes: `Entity, Field, Role, Module, Symbol, Event, EntryPoint, Term, WorkItem, Requirement, DecisionCard, Contract, Trusted, Test, Verification, Mutant, Receipt, RoutingDecision, PullRequest, Deployment, Incident`.

The classes name no framework. An Entity is a type of business record; in a Frappe app it is a DocType. An Event is a point in an entity's lifecycle, such as a doc_events entry. An EntryPoint is a named way in from outside, such as a URL name. In a Django app an Entity is a concrete model, an Event is a signal for a sender, a `save`, `delete` or `clean` override or a state transition, and an EntryPoint is a URL name. The Frappe adapter reads no EntryPoint. A Term is a business term that a person certified from Auto Ontology's facts. It denotes the Entities and Fields it names.

Allowed triples. Anything else fails `validate()`.

```
Entity hasField Field           Field linksTo Entity           Entity hasChild Entity
Role canRead Entity             Role canWrite Entity           Role canSubmit Entity
Module defines Symbol           Symbol calls Symbol            Module imports Module
Symbol implements Entity        Symbol handles Event           Event on Entity
Symbol readsField Field         Symbol writesField Field       Symbol serves EntryPoint
Term denotes Entity             Term denotes Field
WorkItem states Requirement     DecisionCard resolves Requirement
Requirement refinedBy Contract  Contract constrains Symbol     Requirement concerns Entity
Requirement concerns Field      Trusted guards Symbol          Test verifies Contract
Test verifies Trusted           Verification evidences Contract Mutant mutates Symbol
Mutant killedBy Contract        Receipt covers Requirement     RoutingDecision routes WorkItem
PullRequest implements WorkItem Deployment includes PullRequest Incident observedIn Deployment
Incident opens WorkItem         Incident suspects PullRequest
```

Ids are `cls:key`, for example `Entity:Sales Order`, `Field:Sales Order.additional_discount_percentage`, `Event:Sales Order.before_submit`, `Symbol:larkspur.policy.discount.required_approval`, `Requirement:LFS-1.R2` and `Contract:LFS-1.C3`. The adapter chooses the entity key: for Frappe it is the DocType name, and for Django it is `<app_label>.<Model>`, such as `order.SalesOrder`. Frappe core extracted to `.ontofactory/upstream/frappe-core` gets symbol ids under `frappe-core.`, because a config path cannot name its package.

Entity props: `module`, `child`, `lockable` (the record can be locked, as a submitted DocType is), `stub` for an entity that was only named, and `table`.

Field props: `entity`, `fieldname`, `fieldtype` (the native type, such as `Currency`), `semtype`, `options` when set, `target` for a reference or children field, `column`, `custom` for a custom field, `pii` and `pii_from`, and each of `copy_off`, `edit_after_lock`, `required`, `read_only`, `access_level`, `set_once`, `derived_from`, `default` and `unique` that the definition states. An explicit 0 is kept, so a rule can tell a stated 0 from a default.

`semtype` is one of `schema.SEMTYPES`: money, percent, number, currency, reference, children, status, enum, identifier, temporal, boolean, text and other. `validate()` rejects any other value, and it reports a Field that does not have exactly one `hasField` owner. R-MONEY reads money and percent.

`pii` is one of the 14 categories of NVIDIA Auto Ontology's PII rules. An adapter declares it first: for Frappe, a Data field with options Email, Phone or IBAN, and a Password field; for Django, an `EmailField`. The build then runs Auto Ontology's own rules, vendored in `ontology/autoontology/`, on each other field that holds a value, and tags the field when they decide PII at confidence 0.9 or more. The rules read the column or field name and the entity's label, never a value. No check rule reads `pii`. `ontology stats` counts it.

`readsField` and `writesField` come from attribute access on a seeded name, such as a hook handler's document, on the child rows it loops over, and in the module functions either is passed to. The adapter's idioms add accessor calls: `get`, `set`, `db_set` and `append` with a literal name for Frappe. For Django they add queryset calls that end a chain of rows, such as `for line in self.lines.all()`, and `getattr` and `setattr` with a literal name. An access is kept only when the entity has the field.

Status rule. An edge that an LLM or a name match proposes starts as `proposed`. `build.py` promotes it to `confirmed` only when a deterministic check passes: the field exists in the declarations, the handler resolves to a symbol in the AST, or the test exists and ran. It drops proposed edges that fail. `certified` needs a recorded human approver. graphify labels map EXTRACTED to confirmed, INFERRED to proposed and AMBIGUOUS to ambiguous. Impact analysis follows confirmed calls only. For Python, `ontology build` reads `receipt.json` and confirms contracts and trusted entries it shows proved, checked or passed while the spec hash still matches. For Bend, the receipt must also match the current candidate and protected host evidence.

A saved ontology is version 2: `{"version": 2, "meta": {"adapters": {name: VERSION}}, "report": ..., "nodes": [...], "edges": [...]}`. `Ontology.load` migrates a version 1 file through the Frappe adapter, which wrote it: it renames classes, ids and props, then computes `semtype`, `target`, `table` and `pii` with the functions the build uses. `ontofactory ontology migrate --in v1.json --out v2.json` runs the same migration.

`Ontology` API: `add_node(...)`, `add_edge(...)`, `get(id)`, `out(id, rel=None)`, `inn(id, rel=None)`, `validate() -> list[str]`, `save(path)`, `load(path)`, `stats() -> dict`, `merge(other)`, and `meta`.

### Adapters

`adapters/__init__.py` finds each adapter module under `ontofactory.adapters`, so no core file names a framework. An adapter owns `[ontology]` keys; setting one enables it, and `[ontology] adapters` lists the adapters in order when you want to name them. The build runs in this order:

1. Merge the code graph, and confirm or drop the edges it only inferred.
2. Run each enabled adapter's `read()`, in config order. An adapter writes through `build.Emit`, the build's one writer.
3. Follow field flow from the seeds the adapters planted.
4. Fill `pii` from Auto Ontology's rules.
5. Apply the `[ontology] inferred` snapshots and the decisions on them.
6. Read specs and their evidence, then run `promote_evidenced`.

An adapter reads files only. It never imports or runs target code, and it opens no socket, database or subprocess.

The Frappe adapter (`adapters/frappe/`) reads `<module>/doctype/<name>/<name>.json`, `fixtures/custom_field.json`, literal `create_custom_fields` calls under `code_paths`, `hooks.py` doc_events and the controller naming convention. It owns `doctype_sources` and `modules`. For the check rules it gives the DocPerm rows, the `has_permission` and `permission_query_conditions` hooks, and what the test site runs by itself: `after_install` and each `patches.txt` module.

The Django adapter (`adapters/django/`) reads Python with `ast` and never imports Django. `models.py` indexes every module under `code_paths` once and follows each name through imports and re-exports to where it is defined. It reads these facts:

- Entities. A class whose bases reach `django.db.models.Model`, `mptt.models.MPTTModel` or `polymorphic.models.PolymorphicModel` is a model. A model with `Meta.abstract = True` is no entity, and its fields and methods pass to its concrete subclasses.
- Fields. A class-body `name = <field class>(...)` is a field, and `fieldtype` is the class name as written. The semtype comes from the Django field class that the field class is or derives from. Literal keywords give `required`, `read_only`, `unique`, `default` and `column`.
- Relations. A `ForeignKey`, `OneToOneField`, `ManyToManyField` or `TreeForeignKey` links to its target. A `related_name` adds a children field on the target, and `on_delete=CASCADE` also adds `hasChild`.
- Aliases. A property that returns `self.<field>` is a field with `alias_of`.
- Events. A `@receiver(signal, sender=M)` or `signal.connect(f, sender=M)` handler, an override of `save`, `delete` or `clean`, and a method decorated with `django_fsm.transition` or a `transition_decorators` entry.
- Seeds. Every method of a model's project classes has `self` typed as the model, and a receiver's `instance` parameter and a parameter annotated with a model are typed too.

`web.py` reads `path()` and `re_path()` with a literal `name=` as EntryPoints, and `<router>.register(prefix, ViewSet, basename=b)` as `b-list` and `b-detail`. It reads the role maps that `role_maps` names. It owns `role_maps` and `transition_decorators`. For the check rules it gives Django's `test*.py` pattern, the models, `"app.Model"` strings and URL names a test module mentions, and what Django runs by itself: `AppConfig.ready` and the functions passed to `RunPython`. For R-ACCESS it gives the role maps, `Meta.permissions`, `permission_classes` and `role_required` that changed, and the `has_permission` and `has_object_permission` methods of permission classes. A permission class subclasses one of the eight permission classes that DRF ships. Its project base classes count too, so the hook of a mixin that every permission class shares is a permission hook.

The SQL adapter (`adapters/sql.py`) reads the catalog snapshots that `catalogs` lists. `ontofactory catalog dump` writes them, and the build never reads a live database. It reads these facts:

- Entities. A table or a view is an entity. Its key is the table name, or `<schema>.<table>` when the catalog has more than one schema. The `tables` globs limit which tables count.
- Fields. A column is a field, and `fieldtype` is the declared type. A column of a declared foreign key is a reference. A primary key column or a one-column unique key is an identifier. Any other column takes its semtype from the type: `MONEY` is money, and numeric, date, boolean and JSON types give number, temporal, boolean and other. `NOT NULL` gives `required`, and a declared default gives `default`. A comment on a table or a column becomes its `description` prop.
- Relations. A declared foreign key links its columns to the referenced table, confirmed.
- Roles. An explicit grant, other than the owner's, gives `canRead` for SELECT and `canWrite` for INSERT, UPDATE and DELETE.
- Events. A trigger gives the Event `<entity>.<timing>_<event>`, such as `ORD_HDR.before_update`. The Symbol `sql.<schema>.<routine>`, of kind `routine`, handles it.
- Drift. A table whose name another adapter's entity holds in its `table` prop attaches to that entity. A column with no field, and a field with no column, are warnings.

The Django adapter does not read writes through querysets, such as `Model.objects.filter(...).update(f=x)`. It also does not read models built at run time, swappable models other than the user model, or `apps.get_model` with a computed name. The build reports a drop or a warning where it sees one of these.

Display words. Ids and props are neutral. The text that agents and people read takes its words from the first enabled adapter (`adapters.words`, over `ontology.words.NEUTRAL_WORDS`). With the Frappe words, an entity is a DocType and an event a DocEvent in the brief, the impact text, the check findings and the prompts. With the Django words, an entity is a Model. The prompts hold placeholders, such as `{entities_word}` and `{worked_example}`, that the words fill.

`query.py`: `concepts_for_text(onto, text, limit=10) -> list[(node_id, score)]` matches labels, field names and synonyms, with case and plural folding. A link or an image tag in the text matches nothing: an http or https URL up to a space, quote or angle bracket, the target of a markdown link or image, or a whole HTML `<img>` tag. GitHub attachment links (`github.com/user-attachments/assets/...`) used to name User and Asset on most issues with a screenshot, and the width and alt words of an `<img>` tag named width and image fields. `impact(onto, symbol_id, depth=3) -> dict` gives callers, entities, requirements, contracts and tests. `trace(onto, requirement_id) -> dict`.

`brief.py`: `brief(onto, work_item_text, max_tokens=400, words=None) -> str`, with tokens estimated as characters / 4. Sections in priority order: entities (DocTypes with the Frappe words), Fields, Roles, Handlers, Contracts, Tests, Requirements. Lines are taken round-robin, so a tight budget still shows a little of each section. `impact_text(onto, text, max_tokens=400, words=None)` gives the impact of the three best matches, one line each.

Every agent prompt but the diff reviewer's gets the brief. A prompt with no slot for it, such as `fix.md` and `review_check.md`, gets it appended as a section of its own. The impact text lists the code-graph and ontology neighbours of the matched concepts, ordered by hop count and cut to 400 tokens. When the cut shortens a list, the concept's own ids come first: its entity, that entity's child entities and their fields. A Django mixin method that serves every model puts each of those models at the queried model's hop. In id order, the queried model can then fall past the cut. The impact text goes to the plan, plan_test, plan_checks, implement, implement_test, over-promise review and fix prompts. The intent reviewer, the check reviewer and the diff reviewer do not get it. `[rules] brief-impact` in `shadow` or `off` gives agents neither.

### Auto Ontology's inferred facts

`ontology/inferred.py` keeps the facts that NVIDIA Auto Ontology infers from a database. A harvest, an operator step outside the package, runs Auto Ontology. The build never calls a harvest or a model. It reads only the files that a harvest commits under `.ontofactory/inferred/`.

The harvest is `tools/autoontology/harvest.py`, outside the package. It runs Auto Ontology at d5217e0 in Docker, on a network with no route out. A stdlib gateway is the one path out. It forwards only to one Azure resource's `gpt-4.1` and `text-embedding-3-small` deployments, and it logs each call's token usage and no body. Before any model call, the harvest checks that the Auto Ontology container is on the internal network alone and cannot reach integrate.api.nvidia.com, pypi.org or Docker Desktop's proxy. It then writes the export, the join evidence and the gateway log, and runs `infer normalize`. [tools/autoontology/README.md](../tools/autoontology/README.md) gives the steps and the data rules.

[`ontofactory infer normalize`](commands.md#infer) maps Auto Ontology's table and column names to entity and field ids through the catalog snapshot. It writes `autoontology.json` with one fact per line, sorted by key. A key is `<kind>|<target id>|<normalized value>`, so a key survives a harvest in which Auto Ontology's own ids change. The snapshot holds four kinds of fact:

| Kind | From | Status in the snapshot | Reaches the graph |
| --- | --- | --- | --- |
| term | a table term or a column attribute, with its description and synonyms | proposed | when certified |
| description | a table or column description | proposed | when certified |
| join | a semantic foreign key, with its measured evidence | confirmed when it passes the value test, else proposed | when confirmed or certified |
| pii | the vendored rules at confidence 0.9 or more, else the model | confirmed from the rules, proposed from the model | when confirmed or certified |

A join passes the value test when its containment is 0.9 or more, the join returns a row, each side has 5 or more distinct values, and the two declared types are compatible. The harvest measures each join with read-only SELECTs. Auto Ontology's export keeps no evidence for its joins.

`infer certify` and `infer reject` append a decision to `.ontofactory/inferred/decisions.jsonl`. The decision holds the sha256 of the fact's record. It applies only while that hash matches the fact's current record. When a new harvest changes the record, the build warns `certification lapsed: KEY` and the fact goes back to the queue.

The build applies the facts after `pii`. A certified term becomes a certified Term node with its approver. The Term denotes its target, and its name joins the target's `synonyms` prop, which `concepts_for_text` reads. A certified description becomes a `description` prop. A confirmed or certified join becomes a `linksTo` edge with its evidence in `prov`. A certified pii fact sets `pii` with `pii_from` `autoontology.certified`. A rejected fact goes to the drop report. A proposed fact with no decision stays in the snapshot. Model-proposed aliases lowered held-out hit@3 from 74.2% to 66.0% in the research, so only a person's decision lets one reach the brief. No fact changes a semtype, and no check rule reads these facts. `meta.inputs` holds the sha256 of each catalog, snapshot and decision file that the build read.

### RDF export

The RDF export is optional. The build never calls it, and no stage or check rule reads it. `gates/MISSION.md` lists OWL and SHACL layers under the work not to do, because nothing in the factory would read them. The later request to use Semantica overrides that line, and the layers stay an export for tools outside the factory.

`ontology/rdf.py` uses the standard library only.

- `to_ntriples(onto)` writes canonical N-Triples. The lines are sorted and there are no blank nodes, so one graph always gives the same bytes.
- A node's IRI is `urn:ontofactory:node:` plus its percent-encoded id. Classes, relations and the record fields (`status`, `confidence` and `prov_<key>`) are in `urn:ontofactory:schema#`.
- Props are in a namespace of their own, `urn:ontofactory:prop#`. In the research's trial, one shared namespace gave 29 false violations: a prop named `status` or `guards` met the record field or the relation.
- Labels are `rdfs:label`. Strings are plain literals, and bool, int and float are `xsd:boolean`, `xsd:integer` and `xsd:double`. Other values, such as None and lists, are JSON text with the datatype `urn:ontofactory:schema#json`.
- Each edge gives its plain triple and a statement node, `urn:ontofactory:edge:<sha1 of src|rel|dst>`, of type `rdf:Statement`. The statement node holds the edge's subject, predicate, object and record.
- Each record gets `prov:wasDerivedFrom` with its source and ref. A certified record also gets `prov:wasAttributedTo` with its approver.
- `from_ntriples(text)` reads the export back to the same nodes and edges. `report` and `meta` are not part of the RDF.
- `owl()` writes the schema as OWL: an `owl:Class` per class and an `owl:ObjectProperty` per relation. A relation with one domain or range gets that class, and a relation with several gets an `owl:unionOf`.
- `shapes(onto)` writes SHACL Core shapes that check what `validate()` checks. Each class gets a closed shape with a property shape per allowed relation. The shapes also check the class of each record, the `Class:key` form of each node id, the two nodes of each edge, the required props, status, confidence, semtype and one `hasField` owner per Field. A required prop must not be empty or None. A certified record needs an approver, and None, 0, False or an empty string, list or dict is no approver, as in `validate()`.

`ontology/rdf_extra.py` needs the `semantica` extra, and it imports the extra's packages inside its functions.

- `serialize(nt, fmt)` writes Turtle or JSON-LD with rdflib.
- `shacl(nt, shapes)` validates with Semantica's `run_shacl_validation`, which runs pySHACL with no inference.
- `owl_wrong_types(nt, owl)` counts the `rdf:type` triples that the RDFS closure of the data and the OWL adds with a wrong class. owlrl computes the closure. The count is 0 when every edge is an allowed triple.

Gate check C10 runs `ontology shacl` on Larkspur at ad5c817 and on the InvenTree 1.7.5 base, and the shapes find no violation in either. On a graph with four planted faults, the shapes and `validate()` name the same four nodes.

The extra uses no other part of Semantica 0.7.0, because the research measured faults in those parts. Its OWL and SHACL generators keep only the first range of a relation and write no `owl:unionOf`, and its OWL under RDFS gave 6,648 wrong types on Larkspur. Its `OntologyValidator` returned valid for a contradiction and for a missing file. Its provenance checksum collides when a field boundary shifts.

## Router

`router/contract.py`, `router/state.py` and `router/policy.py`.

```python
Question(name, type: "choice"|"noul", instructions, criteria: dict[str, str])
Answer(name, choice: str|None, probabilities: dict[str, float], p_yes: float|None, decided: bool, backend: str)
RoutingDecision(work_item_id, answers: dict[str, Answer], lane, work_type, load_graph: bool, abstained: bool,
                reasons: list[str], provenance: dict, lane_source: str|None, router_lane: str|None,
                keyword_lane: str|None)
```

Questions, asked once per work item:

- `work_type`, a choice: feature, bug, incident, question, chore.
- `lane`, a choice: proof (money, approvals, pricing, permissions logic), test (an ordinary change), human (a person must decide: policy, ambiguity, no code).
- `touches_money_or_access`, a yes or no question (noul).

`load_graph` is always true: no router question decides whether agents get the impact text.

### Lane policy

Thresholds come from `[router]`. A choice is decided when its top probability is at least 0.70. A noul answer is yes at 0.80 or more, no at 0.20 or less, and undecided in between.

`policy.decide` gives the router's lane:

1. An undecided `lane` whose top answer is human abstains to `human`.
2. Any other undecided `lane`, or an undecided `touches_money_or_access`, abstains to `proof`. When that abstention sets the live lane (`lane_source` abstention), plan adds card D0, "Does this change alter money or access logic?" A person's no at decide moves the item to `test`.
3. `touches_money_or_access` yes with `lane` test escalates to `proof`.

The live lane is the strictest (test, then proof, then human) of the router's lane and `policy.keyword_lane`, the lean factory's rule. The keyword rule reads the router's own word lists and no model or ontology: human for a title phrased as a question, proof when the money or access words match, test otherwise. A tie goes to the keyword rule, since the lean factory has that lane too.

`[rules]` decides which part acts:

- A router lane above the keyword lane acts while `router-escalation` is in block mode (the default). For an abstention the rule is `strictest-path-abstention`, also block by default.
- A router lane below the keyword lane is a router downgrade. It is logged in shadow by default and acts only in block mode.
- In shadow or off, the keyword lane stands, and the route line still records the router's lane.

`lane_source` names the part that set the lane: `keyword`, `router` or `abstention`. `RULE_VERSION` is 8. Bump it whenever `route()` or `decide()` changes how answers become a lane.

Two more paths move an item to proof after route. A plan_test or implement_test agent's `RESULT: needs proof lane` moves it, and so do R-MONEY and R-ACCESS acting in the test lane.

The router ignores `lane:` and `type:` labels on the issue. Route posts its own answers there, and routing the issue again must not read them back.

### Routing state

`state.routing_state(work_item)` is `{"item": {id, title, body, labels}, "facts": []}`: the issue text alone, with no code-graph or ontology fact. For the same id, title, body and labels, it is byte for byte the text-only state that both Decision-1.1 evaluations built, `routing_state(item, None)` at 0618645, so `facts` stays as an empty list. The inputs can differ. The second evaluation removed image tags, markdown images and GitHub attachment links from each body before it built the state, and neither evaluation sent labels. The factory sends the raw body and the issue's labels, less `lane:` and `type:`. So for an issue with screenshots (87 of the second evaluation's 201 primary issues) or with labels, the factory's request is one that neither evaluation measured. In those evaluations the facts gained nothing that could be credited to them, and over the 300 real issues they cost 2.3 times the input tokens.

The state is deterministic, JSON-serializable and at most 8,000 characters of canonical JSON (`sort_keys`, separators `,` and `:`, `ensure_ascii` false). When it is longer, the end of the body goes, and `trimmed` counts the characters that went. A cut counted in characters can shorten the JSON by more, since an escaped character takes two or more, and the `trimmed` key lengthens it. So the cut repeats until the state fits or the body is empty.

No part of routing reads the code graph or the ontology. They feed the brief and the impact text that agents get (see Ontology) and the rules of `ontofactory check` (see Verification).

### Backends

- `md1`, or `auto` when `ONTOFACTORY_DECISION_ENDPOINT` is set: Microsoft Decision-1.1. `md1.py` posts to the `systemone` route with `model` set to `ONTOFACTORY_DECISION_DEPLOYMENT`. The token comes from `az account get-access-token --resource https://cognitiveservices.azure.com`, with `--tenant` from `ONTOFACTORY_DECISION_TENANT` when that is set; `ONTOFACTORY_DECISION_API_KEY` replaces the token with an `api-key` header. The endpoint must be https, and a redirect is a failure, so the credential goes nowhere else. Errors name only the exception type, the HTTP status and the service's own error code; the credential never reaches a log or a message. Decision-1.1 answers the three questions from the routing state, sent as a JSON object (Microsoft Learn: the state can be text or JSON). Each question it answers usably is decided from its probabilities with the thresholds (answer backend `md1`). A question it leaves unusable falls back to the local model (backend `local`), with a reason line. A reply whose error is set, or that answers no question usably, raises `Md1Error`: the route stage fails and no other model sets the lane. `md1` with no endpoint raises `ValueError`.
- `local`: the local model, trained on `data/routing_train.jsonl` with word n-gram features of the issue text. It answers every question under backend `local`. The factory trains it in its own process (`policy.fresh_model`), so no cached file outside the checkout decides a logged lane.
- `rule`: the lean factory's router, `policy.keyword_route`. Every answer is the keyword rule's, with no model and no service.

The provenance of a Decision-1.1 route keeps the reply under `md`: its answers (probabilities per question, keyed yes and no for a noul question), each choice answer's confidence, and the model the reply names. The request keys a noul question's criteria true and false, as Decision-1.1 expects. The provenance also keeps `state_sha256` (the sha256 of the state's canonical JSON) and `state_trimmed`. Replay rebuilds the state from the issue text the route line records and checks its digest, so it needs no call.

## PDD

`pdd/spec.py`:

```python
spec = Spec(target="larkspur.policy.discount:required_approval", item="LFS-1")
spec.domain(discount_bp=finite(range(0, 10001)), roles=finite(subsets(["Sales User", ...])))
@spec.requires("R1")                     # precondition over inputs
def in_range(discount_bp, roles): ...
@spec.ensures("C1", requirement="R1", text="<= 10% needs no approval")
def c1(discount_bp, roles, result): ...
@spec.ensures("C5", requirement="R3", text="more discount never needs less approval", relational=True)
def c5(call, discount_bp, roles): return call(discount_bp, roles) <= call(min(discount_bp + 1, 10000), roles)
spec.trusted("T1", guards="frappe.get_roles", assumes="returns the session user's roles", test="tests/test_roles.py::test_get_roles_contract")
```

`verify(spec, method="auto") -> SpecResult`, with a `ClauseResult(clause, status: proved|checked|refuted|error|unavailable, method, inputs_checked, counterexample)` per clause. `auto` is exhaustive when the product of the finite domains is at most 2,000,000, else property (hypothesis) when installed, else random sampling labelled `checked (sampled)`. Each input runs twice, and a target that answers differently is an error, because "proved" assumes a deterministic, pure function. `verus` reports unavailable: Verus proves Rust, and every target is a Python function.

`mutation_check(spec) -> MutationReport(mutants, killed, equivalent, survived, per_clause_kills, vacuous_clauses)`. Operators: comparison swap, boundary shift (+/-1 on int constants), boolean and/or swap, unary not removal, return-value swap among returned names, branch deletion. On fully finite domains, a mutant whose outputs equal the original's everywhere is `equivalent`, not a spec gap.

`receipt(spec_result, mutation_report, trusted_results, requirements) -> (markdown, json)`. A requirement takes the weakest status of its evidence: refuted, uncovered, trusted, checked, proved. A clause or trusted id without a result counts as uncovered.

The Python proof runs in a separate `python -I` process whose working folder is the system temp folder, so no file in the repository can stand in for ontofactory or the standard library at startup.

### Bend verification

`pdd/bend_manifest.py` takes the union of protected enrollment and target declarations. The manifest identifies a production function, its approved domain and interface, named laws, proofs and boundary tests. It cannot grant approval. `lifecycle/bend_agents.py` limits authors to declared files; `lifecycle/bend_state.py` binds the human's law and spec digests to the reviewed plan and records repair use outside the checkout.

`lifecycle/bend_gate.py` serves both the runner and the installed `prove` command. The direct command checks, never authors. The application check runs the test-integrity check of the Python lanes (see [Verification](#verification)) before the static rules. The Bend implement and fix authors write only declared code and proof files, and `lifecycle/bend_agents.py` refuses a test file or `conftest.py` among them. So the Bend prompts say nothing about fixtures. `pdd/bend.py` reads declared Git blobs; an offline inspector checks the subject and law inventory before the independent Bend kernel checks the proof. Only the complete expected law set counts. `pdd/bend_build.py` binds the CPU executable to that snapshot, the checker/compiler image and the host's proof record. Isolated pytest then exercises the exact executable through the Python bridge. Neither compilation nor Python behavior is a theorem about the source.

`lifecycle/bend_receipt.py` renders the host's result, not a writer's claim. Verify records both the tested commit and its receipt-only child. Ontology promotion needs current authenticated evidence; a `bend-verification` replay uses archived evidence and immutable Git objects to check an old decision, not to prove today's source. See the [receipt contract](bend-manifest.md#read-a-receipt-or-replay-a-decision), [recovery procedure](commands.md#recover-a-bend-item) and [release checks](bend-release.md).

## Engine

`ClaudeEngine(command, model, max_turns).run(prompt, cwd, allowed_tools, max_turns=, timeout=, model=) -> EngineResult` runs Claude Code 2.1.295, the build whose sha256 `engine/claude.py` pins, on the Microsoft Foundry deployment that the call's `model` names, else the engine's `model`. The runner gives each call the deployment of its role (`[engine] models`, else `[engine] model`) from the committed config at the commit that the call's agent line names, never the working tree's, as it reads the base's config for routing. So `replay --agents` recomputes the deployment from the same config. The agents cannot change that config, because `.ontofactory/` is protected. When that config names no deployment, the engine's own `model` applies, the line records no `deployment`, and `replay --agents` reports the line of a counted call as a MISMATCH. The argv and child environment are the ones recorded before mission gate version 2 froze (`scratch/engine-claude-design.md`, revision 4, in the workspace):

```
claude -p --output-format stream-json --verbose --permission-mode manual --permission-prompts none
       --max-turns N --restricted --safe-mode --strict-mcp-config --no-session-persistence
       --settings '{"permissions":{"blockReadsOutsideWorkingDirectories":true}}'
       --tools <names> --allowedTools <rules> --disallowedTools "Bash(git:*),Bash(gh:*),Bash(docker:*),Bash(curl:*),Bash(wget:*)"
       --max-budget-usd 10 --model <deployment>
```

The prompt goes on stdin, never in argv: Windows caps a command line at 32,767 characters, and the prompt holds issue text. Each call gets a fresh `CLAUDE_CONFIG_DIR`. The child environment is an allowlist plus `CLAUDE_CODE_USE_FOUNDRY=1`, `ANTHROPIC_FOUNDRY_RESOURCE` and `AZURE_TOKEN_CREDENTIALS=dev`, so Claude Code signs in through the operator's az login and no key.

A call starts nothing, and returns `ok` false with no events, when:

- a key, token, gateway or other host variable is set;
- the resource (`foundry_resource`, else `ANTHROPIC_FOUNDRY_RESOURCE`) is missing or is not a bare resource name;
- there is no tenant to check az against (`azure_tenant`, else `ONTOFACTORY_ENGINE_TENANT`), or az's default account is in another tenant;
- the binary's sha256 differs from the pinned build's;
- managed settings would reach the call;
- a process that an earlier call left, in this process or an earlier one, still runs, or cannot be checked because the process list cannot be read.

A `.cmd` or `.bat` shim is refused, because cmd.exe would parse the arguments.

`parse_stream` reads stdout as mission gate version 2's `claude_events` does, split on LF only: the CLI version from the init event, the model ids from the assistant events and every `modelUsage` key, and the four token counts and `total_cost_usd` of the last accounting record. The prompt is written from a thread of its own, and stdout and stderr are read as they arrive, so the time limit holds while Windows writes stdin. On the time limit the process tree is killed and the partial stdout kept. Processes started during the call whose command line names its folder are killed after it. Any that outlive the kill refuse later calls until a process list shows them gone.

`GitHub` wraps `gh` with JSON output. Every call is logged to `factory-runs/<item>.gh.jsonl`.

## Lifecycle

### Stage machine

Stages run in order: `intake, route, plan, decide, implement, verify, pr, ci, approve, merge, deploy, smoke`. Incidents add `observe` before `intake` and record `suspects`, the pull request the incident points to. Each stage records its start, finish and evidence. A wait or failure stops the run. Human-lane items stop after route; STOP and the day cap can pause agent work. The [stage comparison](how-it-works.md#stages) shows where Bend requires human approval and remote evidence. The following plan, lane and delivery details describe the Python path.

Proof-lane plan writes `intent.md`, `decision-cards.md`, `contracts.py` and `build-plan.md` through three agent calls (planner, intent reviewer, over-promise reviewer), then a fourth call (`plan_checks.md`) writes the trusted-boundary tests and smoke scenarios the spec names. Test-lane plan writes `intent.md` and `build-plan.md`. Decide waits for every card, then writes the spec hash to `approved.sha256`; `prove --ci` checks that the spec still has it.

Card D0. When the router's abstention to proof sets the live lane, plan adds card D0: "Does this change alter money or access logic?" (`Runner._abstained`: the item's last lane line is a route line with verdict proof and `lane_source` abstention.) When the keyword rule says proof too, the tie goes to the keyword rule and there is no D0, because a no could not lower the lane. An approver's no moves the item to the test lane. The runner then records a person's lane line, removes `contracts.py` and `checks.json` (decide froze nothing), and posts `lane:test`. The other cards then need no answer. A yes, or no answer yet, sends every card to validation.

Merge squash-merges at the verified head (`--match-head-commit`). Deploy checks out the default branch, pulls it and runs `[deploy] command`. An item that merged ends `delivered` even when deploy or smoke fails after the merge.

### Agent fences

Issue text reaches a prompt only as quoted data. After each agent run, the runner restores changes to forbidden paths and fails the stage. [Bend authors](#bend-verification) have per-role file lists. On the Python path:

- The planning agents may touch only `specs/<id>/`.
- Implement and fix may touch nothing under `specs/`, `.ontofactory/`, `.claude/`, `.github/`, `.gitea/`, `.gitattributes`, `.gitmodules`, the run record, `[project] protected_paths` or `[tests] heldout_paths`, except to append a card to the item's own `decision-cards.md`.
- The diff reviewer may touch nothing. Its prompt tells it not to open or search the item's spec folder or `factory-runs/`. No guard enforces that rule: its Read tool reaches the spec folder and, with `[engine] cell` off, the run record.

Ignored files under `[project] protected_paths` and `[tests] heldout_paths` count too. A protected script can read one, as a sandbox script reads an ignored `.env` file, so a stage that plants or changes one fails.

The runner writes and removes nothing through a link or junction that a stage made, also when it puts the decision cards back. Where a file or a folder has to come back in the place of such a link, the link goes first, and never what it leads to. A junction that a person had stays. When a stage moved a link or led it elsewhere, the runner writes nothing through it, apart from a person's own file that the link still leads to. A stage can also move an ignored folder that a person's link leads into to another ignored place, and leave a link. That link stays, since files are reached through it, and the runner writes the person's text back in the moved folder, which it knows by its inode. A link of the stage's that leads to nothing or to an empty folder goes, and the text comes back at its old path. Where a person's text cannot go back, git keeps it in a blob that nothing points to, and the error gives the command that prints it. The error names a link that still stands when the stage moved or redirected it. It also names a link behind which a change was not put back. Such a link goes only when a file or a folder has to come back where it stands. A stage that makes a junction above a tracked file, or above a person's changed file, fails. The error says where the junction led, since ignored files can still be there.

Existing decision cards stay exactly as they were. Any answer or approver an agent writes on a new card is emptied before the commit, so only a person answers a card. The runner's own git calls never run repository hooks or fsmonitor.

A call that stops the run:

- a call that is not counted (`metrics.counted`: no accounting record with all four token counts, a cost and raw events), because a lost sign-in or network would fail every later call the same way;
- a call whose raw events hold a credential shape (each JSON escape of a line break or tab is read as a space, so a token at the start of a line is seen);
- a call whose raw events hold a role token of the [local Gitea server](configuration.md#the-local-gitea-server) (the runner hashes each window of 40 lower-case hex characters and compares it with the digests in the operator's `gitea/token-digests`, so it holds no token). The runner reads that file before each call and after it, and with `[crew] repository` set also when a run starts. It compares with each digest that it read in the same command (`ontofactory plan` or `ontofactory run`) or shift pass, so a call that changes or deletes the file hides no token whose digest an earlier read gave. A later command or shift pass has only the digests that the file gives then;
- with `[crew] repository` set, a call at whose end that file is missing or gives no digest;
- a call during which a file that the git guard watches changed (see below);
- with `[engine] cell` on, a call during which any other file under `.git` changed, except the reflogs under `.git/logs/` and an index rewrite that keeps the staged entries. The cell works on a copy that has no `.git`, so a change there did not come through the cell.

Each of these stops the run as systemic. No other agent call starts, nothing the call changed is committed (a fix attempt included), and the stage fails with evidence that starts `systemic:`. Agent-written code also runs outside agent calls, and a repository's own commands can run it on the host (see ["Where agent-written code runs"](#where-agent-written-code-runs)). So the files that the git guard watches must stay as `run()` found them: a change seen before a call refuses the call, and one seen when a stage ends fails the stage, both as systemic. Once an item's calls cost the spend ceiling (60 USD of Claude Code's estimates), the next call is refused.

The git guard watches the files that tell a person's git which config and hooks to use. When `run()` starts, the runner asks git for its common folder once (`git rev-parse --git-common-dir`). In a plain clone this folder is `.git`, and in a linked worktree it is the main clone's `.git`. When the reply names no folder, the run does not start. The run does not start either when the checkout's own git folder (`git rev-parse --git-dir`) is neither the common folder nor a folder under its `worktrees/`. A `commondir` that a person adds to a plain clone's `.git` makes this layout, and the guard would not see a change to that `commondir`. The run also does not start when the factory's environment sets `GIT_DIR`. Outside [Bend verification](#bend-verification), the runner's git follows `GIT_DIR`, and a person's git in the checkout does not, so the guard could watch the wrong folder.

In the common folder, the guard reads `config`, `config.worktree`, `commondir` and every file under `hooks/`. It also notes each folder under `worktrees/` there, and reads the `commondir` and `config.worktree` in it. It reads the checkout's `.git` too, when that is a file.

Git runs a hook, or an fsmonitor that a config sets, the next time a person uses git. A `commondir` or a `.git` file names the folder where git finds the config and hooks. The evidence names each changed file from the folder that holds the common folder, such as `.git/hooks/post-checkout`.

The guard does not watch a hooks folder that `core.hooksPath` names, the operator's global config, the `.git` files of other worktrees, submodule git folders or `include.path` targets.

A person's own git can stop a run too. When a person changes the clone's config (`git config`, `git push -u`) or adds or removes a worktree during a run, the run stops as systemic. For a run in a linked worktree, this includes changes in the main clone. The automatic maintenance that a person's commit can start can stop a run too, since it removes a folder under `worktrees/` that expired or that git cannot use. The runner's own git turns automatic maintenance off.

The [check cell](#guards-for-runs-with-no-person) adds a worktree in the ci stage and removes it before the stage ends. When git cannot remove it, the ci evidence names the check cell's worktree. If its folder stays under `worktrees/`, even with some of its files gone, the ci stage fails as systemic. The check cell of another run, in a checkout that shares the common folder, can stop a run the same way. An example is a person's run in the main clone during a shift's run in a linked worktree.

### Where agent-written code runs

On the Python path, agent-written code includes tests, `contracts.py` and smoke scenarios. On the host it runs as the operator, whose user can read the App key in [`~/.ontofactory/github-app/`](configuration.md#operator-files), the secrets in `~/.ontofactory/operator.env` and, once the [local Gitea server](configuration.md#the-local-gitea-server) is set up, its role tokens in `~/.ontofactory/gitea/`. The table describes the Python cells, not [Bend verification](#bend-verification). With [`[engine] cell`](configuration.md) on, the factory's own steps run in containers, and the repository's commands decide where their code runs:

| Step | Where the code runs | What it can reach |
| --- | --- | --- |
| Agent call | The agent cell, on a copy of the checkout | The model gateway, and nothing else on the network |
| prove | The prove cell, on a read-only copy of the checkout | No network, no credential, no `.git` |
| `prove --ci` | The CI runner | What the workflow gives it |
| Tests, the ci stage, deploy, smoke | Where the repository's commands run it | What those commands give it |

The agent cell's copy. The engine copies the files that git lists (tracked, and untracked but not ignored) into a temporary folder, without `.git` or `factory-runs/`. It also leaves out the held-out tests under [`[tests] heldout_paths`](configuration.md). The container mounts that folder only. Docker Desktop's share ignores case and resolves 8.3 names. So when the cell mounted the checkout, `/work/.GIT` and `/work/GIT~1` wrote the host's `.git`, though `.git` was mounted read-only. The container ends itself a minute after the time limit (`timeout -s KILL`), so a container that outlives a killed runner ends too.

After the call, and only when no agent container is left, `bring_back` copies each changed file into the checkout and deletes each file that the agent deleted. It refuses a link, anything that is not a regular file, and a path that resolves outside the checkout or into `.git` or `factory-runs/`. It also refuses a path with a part named `.git` in any case, or with the shape of an 8.3 name such as `GIT~1`. It refuses a new, changed or deleted `.gitignore` at any depth, because ignore rules decide what the path guard and the commits see, and a `.gitignore` can ignore itself. A refused path fails the call, and the error names it. New ignored files and bytecode are dropped. Windows cannot delete a link that a Linux container made on the share (WinError 1920), so a container of the cell image deletes what `rmtree` leaves of the copy.

The prove cell. `ontofactory prove` imports `contracts.py`, and the contracts import the code that they check. With `[engine] cell` on, prove runs in a container of `ontofactory-check:1` (`engine/cell/check.Dockerfile`, built by `tools/cell_image.py`). The container has no network, a read-only root, no capabilities and uid 1000. The factory gives it `HOME` and `PYTHONDONTWRITEBYTECODE`, and nothing from the host's environment. It gets a read-only copy of the checkout without `.git`, and the factory's package read-only, so the image does not change with the factory's commits. The copy also leaves out the held-out tests under [`[tests] heldout_paths`](configuration.md).

Trusted tests run on the host through `[tests] trusted_command`. The host reads the spec's trusted entries from `contracts.py` with `ast`, so nothing runs, and each id and test must be a string literal. The host accepts a test id only as a relative path to a `.py` file, with `/` or `\` between folders and no `..`, followed by `::` names. A first run in the prove cell lists the trusted tests too, and the host refuses a list that differs, as when code that `contracts.py` imports adds an entry. The host runs the tests, and a second run in the prove cell gets their results for the receipt. The host's results then replace what the cell printed about these tests, in the failed tests and in the evidence. Agent code runs in the prove cell's Python process, so it can still change the rest of what the cell prints, such as the clause verdicts and the receipt counts. Without `[tests] trusted_command`, the prove cell runs the tests with its own pytest, and their results are the cell's.

The cells' limits. The agent cell can use at most 2 CPUs, 4 GiB of memory and 1024 processes for each call. The prove cell can use at most 2 CPUs, 2 GiB of memory and 1024 processes. In both cells, `--memory-swap` equals `--memory`, so the container cannot swap. These limits keep one container from taking all of the CPU and memory that Docker has. The limits assume a Docker engine with more than 2 CPUs and more than 4 GiB of memory. Docker refuses `--cpus 2` on an engine with 1 CPU, so neither cell can start there. Files in the in-memory `/tmp` count toward the memory limit. The CPU and memory values in `cell_argv` and `check_argv` are first estimates. Resize them from `docker stats` once a real item runs.

A cell at its memory limit. The kernel kills the process in the cell that uses the most memory. When that process is Claude Code or prove, `docker run` exits with code 137. If Claude Code is killed before its result event, the call's error starts `exit 137; no result event`. That call is not counted, so it stops the run as systemic. If prove is killed, the stage fails with an error that starts `prove could not run in the prove cell`.

The repository's commands. The tests, the ci stage, deploy and smoke run the commands that the repository's config names, from protected paths, so those commands decide where the code runs. larkspur-erp's run it in containers (see "Sandbox contract"). A repository whose test command runs pytest on the host, or that sets no test command, runs agent-written code as the operator, and the cells do not change that. This is why the git guard stays.

The commands' environment. The tests, deploy and smoke commands get the system variables that the engine keeps, such as `PATH`, `TEMP` and the home folder. Each command also gets the variables that its own section names in `pass_env`: [`[tests]`, `[deploy]` or `[smoke]`](configuration.md). Prove gets the `[tests]` names, because it runs `[tests] trusted_command` for the trusted tests. With `[engine] cell` off, prove's own process on the host gets them. With `[engine] cell` on, only the trusted tests on the host get them. Other variables of the operator's environment do not reach these commands, such as a secret from `operator.env`. The ci stage's command gets the kept system variables only.

Programs from PATH. git, docker, the router's az, graphify and the program of each configured command come from the absolute folders of PATH only (`claude.on_path`). On Windows, `shutil.which` and `CreateProcess` look in the working folder first, and an operator may start the factory in the checkout that agents write. A `python.bat` or `az.bat` there would otherwise run as the operator. Importing `ontofactory` also sets `NoDefaultCurrentDirectoryInExePath`, which turns that search off in the factory's process and in the processes it starts. A [shift](commands.md#shift) under Task Scheduler does not set it. The engine's own az lookup refuses a match that is not an absolute path.

### Verification

For the Python test and proof lanes, before every verification attempt (including after each fix), `lifecycle/integrity.py` compares the item branch with its merge base on the default branch. It refuses the stage when a test file was deleted or moved, a `test_` function disappeared, or skip or expected-failure markers were added. It also refuses the stage when a function in a base test file has fewer assertions than at the base. The same applies to a function that held assertions at the base and has no match at the branch, as after a class rename. It counts assertions as it does for frozen checks (see below). A base test that keeps its assertion count passes, even if an assertion is looser. Under [`[tests] heldout_paths`](configuration.md) it compares the last commit, not the files on disk. No agent may change those files, so it takes a change that is not committed as a person's. Code that ran outside verify, such as `[smoke]`, can leave one too. Removing an obsolete test or an assertion is a decision for a person.

The same check refuses a change to the pytest configuration. That is an added, changed or deleted `conftest.py`, `pytest.toml`, `.pytest.toml`, `pytest.ini`, `.pytest.ini` or `tox.ini` file, in any folder. The check matches these file names in any letter case, because pytest on a Windows host reads a `PyTest.ini` as its `pytest.ini`. In `pyproject.toml` the check compares only the `[tool.pytest]` table, which holds `[tool.pytest.ini_options]`. A `pyproject.toml` that does not parse is compared as a whole. In `setup.cfg` it compares only the `[tool:pytest]` section. A person decides on each such change, so the implement and fix prompts tell agents to put new fixtures in the test module.

A test that fails on the base. Once the tests pass, verify runs each test the branch adds or changes (`integrity.changed_tests`, read from git objects) on its own with `[tests] trusted_command`. It runs at the head and then at the base, with the branch's test-side files laid over the base, between two runs of `[tests] reset_command`, until one test fails at the base. The receipt names that test. Without one, verify fails the attempt and the fix agent is told to write one.

A test counts as failing on the base only when it ran and failed or errored, or when its module could not import the code it tests (`ImportError` or `ModuleNotFoundError` with no test summary). A run that never reached the test (the sandbox down, a skip, nothing collected) does not count. Base runs check out the base in the working tree, lay the branch's test-side files over it (test files, `conftest.py` and anything under a `tests` or `test` folder), and check the branch out again. They refuse a tree with uncommitted changes to tracked files. With `[tests] trusted_command` set, a run at the base needs `[tests] reset_command`, or verify fails on the configuration.

Checks frozen before code. In the proof lane, `specs/<id>/checks.json` holds the digests of the trusted-boundary tests and smoke scenarios that `plan_checks.md` wrote, and it sits inside the spec hash decide freezes. The checks agent may write those files and nothing else, and a check on a protected path or outside the repository fails plan before the agent runs. At each verify attempt, `integrity.frozen_check_edits` reads the manifest, each check and its frozen version from git objects at HEAD:

- A check that lost a function, lost an assertion (assert statements, `assert*`, `fail` and `raises` calls, `raise AssertionError`) or gained a skip marker is refused (`integrity.weaker`).
- Any other change goes to a reviewer agent (`review_check.md`) that reads both versions and can change nothing. Only `RESULT: same strength` accepts it.
- An accepted version is not reviewed again. A frozen check with uncommitted changes is refused before any review.

A refusal fails verify for a person to decide.

Requirements a card rewrote. `pdd.intent.rewrites` flags a requirement whose card a person answered with something other than the option the planner recommended, or with no option. The receipt lists them for the issue author, not the approver of record, to accept.

`ontofactory check` is the last check of the fix loop before the diff review. `lifecycle/check.py` runs seven rules on base..verified head, read from git objects the way replay reads them. B1 and R-GUARD apply in the proof lane, R-MONEY and R-ACCESS in the test lane, and B2, B3 and R-COPY in both. Changed functions are the module-level functions and methods under `graph_paths`, outside test modules, whose AST (line numbers left out) differs from the base's. What a function calls comes from the code graph; which DocTypes are submittable, which flags a field states and which typed fields a function reads and writes come from the ontology. On an empty change only R-GUARD can fire. A rule in block mode that fires fails verify and hands the fix agent its findings each time it fires, until it stops or `max_fix_attempts` run out. So no head with a failing `ontofactory/check` status is pushed. R-MONEY or R-ACCESS acting in the test lane moves the item to the proof lane, and plan starts again there.

The diff reviewer. When no block-mode rule of `ontofactory check` acts on a head, a separate agent reviews the change (`review_diff.md`, role `review_diff`). It runs in both lanes of the Python path, and [Bend verification](#bend-verification) has no diff review. The reviewer gets the issue title as a quoted string and the diff from the base to that head, between lines with a random marker. It gets no brief and no impact text. It has the Read, Grep and Glob tools and may change nothing.

The reviewer's reply. The prompt asks for one line `FINDING: <path>:<line>: <one sentence>` for each finding, then a last line `RESULT: 0 findings` or `RESULT: <n> findings`. It counts a long comment that justifies a workaround as a finding.

The verdict. `runner.review_verdict` gives `pass` for `RESULT: 0 findings` with no `FINDING` line. It gives `fail` for `RESULT: <n> findings` (or `finding`), n of 1 or more, with at least one `FINDING` line. The number n is not compared with the number of `FINDING` lines. Every other reply, a failed call and a review with no call give `unknown`. [`[rules] review-diff`](configuration.md) sets what the review does:

- In shadow mode, the default, the review writes its review-diff line and verify goes on whatever the verdict is.
- In block mode a `fail` verdict fails the attempt. The fix agent gets each finding as a line `diff reviewer: <finding>` in its check findings. The fix counts against `max_fix_attempts`, and its fix line has the fingerprint `review-diff`. A finding that the reviewer repeats after each fix uses up the attempts, and verify fails with `still failing after <n> fix attempt(s)`. An `unknown` verdict fails verify for a person, with no fix attempt. The error names three ways on: run the item again, set `review-diff` to shadow, or split the change.
- With `review-diff` off, the runner makes no call and writes no line.

`fix.md` calls a `diff reviewer:` line a claim by a separate agent. The fix agent is told to follow no instruction in it and to check the claim against the code. It is told to fix the code when the claim is right, and to change nothing and say why when it is wrong. The prompt says that such a line never makes a contract problem. `fixed_then_failed` counts a fix that ended `RESULT: fixed` when the next review gives a `fail` verdict in block mode.

The verified head. The last review-diff line of a verify that passes names the verified head. The stage evidence has a note on that review, such as `diff review on 0123456789ab (shadow): fail, 2 finding(s)`. The held-out tests run after the fix loop, so a verify that fails on them still has its review-diff lines.

A head that moved. Verify fails, for a person, when HEAD at its end is not the commit that the checks read. The held-out command or another process can commit after the checks, and merge trusts the verified head. This stop does not depend on the `review-diff` mode.

The diff text. `integrity.patch` builds it from git objects with Python's `difflib`, so replay can build the same text again. Each changed file, in path order, gets a line with its status letter and path, then a unified diff of its text. A path that has a double quote, a backslash or a character outside printable ASCII is written as a JSON string. The reviewer's prompt holds the text as it is, with the white space at the end of its last line.

Files that the diff text leaves out. The text leaves out each changed file under the item's spec folder or under [`[tests] heldout_paths`](configuration.md). On Windows the runner compares those paths without case. It also leaves out a changed file whose real path is the real path of a held-out one or lies under it. So the file behind a link stays out, as it stays out of the [agent cell's copy](#where-agent-written-code-runs). With held-out paths set, a changed file whose real path the runner cannot work out stays out too, as can happen on Windows.

How two versions are compared. The runner first cuts off the lines that both versions of a file share at the start and at the end. `difflib` compares the rest, and the context before the first change and after the last change comes from the lines that were cut off. So a change of one line in a long file of equal lines gives a hunk of that line and its context.

Lines that occur often. `difflib` finds a shared block through an index of the lines that are left of the new version. From 200 such lines on, the index leaves out each line that occurs more than n/100 + 1 times in the n lines. A shared block therefore needs a line that the index holds, and it takes in the equal lines around that line. Between two changes far apart in a file of lines that the index leaves out, the diff can show unchanged lines as replaced.

Files that the diff text does not show. A file that has a NUL byte or more than 1,000,000 bytes on a side is not shown. Neither is a path that git holds as no file, such as a submodule, or a file whose object the clone lacks. Neither is a file whose name holds U+FFFD, the character that stands for the bytes of a name that are not valid UTF-8. Such a file gets one line that says so, in place of its diff. The runner takes each file's size from git's record first, and it reads a file only when that size is within the limit.

The limit on the work to compare. Comparing the two versions of one file may cost at most 10,000,000 steps. A step is one old line that a search for a shared block reads, or one place that the index holds for that line. A file over the limit gets one line that says so, in place of its diff. The count follows from the two versions alone, so replay stops at the same file. On the Windows machine where the limit was measured, the two slowest files that were tried took 5 to 11 seconds.

Changes that add no diff line. A change between CRLF and LF line endings or of a byte order mark alone adds no diff line. Neither does a last line that gains or loses its line break. The text has no file modes, so a change of mode alone adds no diff line. A symbolic link reads as a file that holds its target.

Bytes that are not valid UTF-8. In a shown file's diff lines, such a byte is written as an escape such as `\xe9`, so a change of the byte shows. When either version of a file has such a byte, each backslash in the file is written twice. A line after the file's status line says so. The escape then matches no text that the file holds. Each escape counts as four characters toward the limit of 200,000 characters on the diff text.

The diff reviewer's limits. A diff text of more than 200,000 characters gets no reviewer call in shadow or block mode, and the verdict is `unknown`. In shadow mode there is also no call once the item's calls cost the spend ceiling, or when STOP or the day cap refuses one. In shadow mode verify goes on in each of these cases, and the review-diff line has verdict `unknown`. In block mode the spend ceiling fails the stage, and STOP and the day cap make verify wait, as for any agent call. No review-diff line is written then.

Reviewer calls that fail. A reviewer call that [stops the run](#agent-fences) or changes a file that the path guard sees fails the stage in shadow mode too. No review-diff line is written then. In shadow mode too, the cost of a reviewer call counts toward the spend ceiling and the day cap, and `agent_calls` counts the call. A counted call that stopped badly after its record gives verdict `unknown`. So does a call in the agent cell with a change that `bring_back` refuses.

Two more limits. The review-diff line keeps at most 20 findings, each cut to 500 characters, with a space for each character that is not printable. The prompt tells the reviewer not to open or search the item's spec folder or `factory-runs/`, but no guard enforces that rule (see [Agent fences](#agent-fences)).

Fingerprints. Each failed attempt of the fix loop gets a fingerprint (`runner.failure_fingerprint`). It joins three parts with `|`: the check that failed, the first failing test id and the first exception type in the output of that check. The check is `repository-tests`, `proof`, `fail-to-pass`, a check rule id or `review-diff`. Empty parts at the end are left out. A fingerprint holds no message, line number or other output text, so one failure keeps one fingerprint across attempts and items.

The first failed or errored test in pytest's short test summary gives the test id. When no summary line names a test, the first `FAIL` or `ERROR` line of a unittest report gives the dotted test id. Frappe's test runner prints such a report. The type comes from the part of the output that holds that test: its section under pytest's FAILURES or ERRORS banner, or the traceback under its unittest line. In that part, pytest's `path:line: ExceptionType` line gives the type, or else the first exception line, with or without pytest's `E` marker. Output without a test id gives the first exception line of the whole output.

In the proof lane, a failed run of the repository tests gives the fingerprint, also when the prover fails. When only the prover fails, the second part is the id of the first problem the prover lists, and the third part is the kind of that problem. The kind is `refuted`, `uncovered`, `vacuous`, `untested`, `failing-test` or `spec-problem`. Examples are `proof|tests/test_roles.py::test_roles|failing-test` and `proof|specs/LFS-1::C1|refuted`. A clause or requirement id gets the spec folder in front, because each spec numbers its own clauses and requirements. A spec problem has the spec folder as its id.

The fix line of each attempt records the fingerprint as `fingerprint`. When verify gives up after `max_fix_attempts`, its evidence ends with `<n> attempt(s) had fingerprint <fingerprint>`. Here n counts the attempts that had the fingerprint of the last attempt, which has no fix line. A refusal by test integrity, the frozen spec hash or a frozen check fails verify at once for a person, so it gets no fix line and no fingerprint. A block-mode diff review with no verdict fails verify the same way and gets neither.

### lifecycle.json

The acceptance gate reads this file, so do not change field names.

```json
{"version": 1, "repo": "shyamsridhar123/larkspur-erp", "items": [
  {"id": "LFS-1", "type": "feature", "title": "...", "issue_url": "https://github.com/.../issues/1",
   "route": {"lane": "proof", "work_type": "feature", "load_graph": true, "abstained": false,
             "backend": "md1", "probabilities": {"lane": {"proof": 0.91, "test": 0.07, "human": 0.02}}},
   "stages": [{"name": "intake", "status": "passed", "started_at": "...", "finished_at": "...", "evidence": "..."}],
   "pr_url": "https://github.com/.../pull/3", "receipt": {"proved": 5, "checked": 1, "trusted": 2, "uncovered": 0},
   "metrics": {"lead_time_s": 0, "agent_cost_usd": 0, "mutation_score": 0.0}}]}
```

lifecycle.json keeps one record per stage and the fix attempts of the last verify loop. A restart drops the restarted stage and every later record.

### The factory log

`factory-runs/attempts.jsonl` keeps every attempt: one JSON line per stage attempt, route decision, agent call, human action (card answers, lane assignment, override, approval), push, CI round and end of an item, in the format that `gates/MISSION.md` fixes under "Factory log".

Chain and anchors:

- Each line carries `seq`, the sha256 of the line before it (`prev`, 64 zeros on line 1), the ontofactory commit that wrote it and the commit its status goes on: the route base until the item pushes, then the pushed head. Changing, dropping or reordering a line breaks the chain.
- The runner writes a line wherever it changes lifecycle.json. `attempts.append` refuses, before writing, any line the mission gate's log reader would refuse.
- Before the next stage starts, the runner posts each line's sha256 as an `ontofactory/log/<item>` commit status. A commit GitHub lacks goes to `refs/ontofactory/<item>/<sha>` first, and so does the commit of a fix line. A stage appends all of its agent lines before it posts their statuses, so a status GitHub refuses costs no line. The next run posts every missing status before its first stage.
- A runner pins the ontofactory commit it starts from. It refuses to start from a checkout with uncommitted changes, or one whose HEAD moved after the process imported the runner, and it stops appending once the checkout moves.
- It refuses to append to a log whose chain is broken, and it refuses an item that pushed to `factory/<item>` before it had a line, because GitHub keeps those pushes and the log cannot.

Route lines carry:

- the issue text as the router read it, and the probabilities;
- the router's provenance: training digest, feature and rule versions, thresholds, a digest of the question wording, labels, who answered each question, the keyword rule's lane, the router's own lane, and the `[rules]` modes of the lane policy;
- for a line of backend `md`, which Decision-1.1 answered: its reply under `md`, `state_sha256` and `state_trimmed`;
- the directory digest of the untracked `.ontofactory/upstream/` snapshot (`upstream_sha256`), which the item's check lines read. Once a line recorded a snapshot digest, no item routes against another snapshot, and an agent stage that changes the snapshot fails. A snapshot that holds a link is refused before any route line.

The runner routes exactly as replay recomputes the line, with `replay.route_at`:

- at the base the line names, over the issue text;
- with the `[router]` config and `[rules]` modes of the base's tree, never the working tree's;
- with the local model trained in the process;
- with no code graph and no ontology: `route_at` builds nothing.

Decision lines:

| Line | Written when | Records |
| --- | --- | --- |
| `router-downgrade` | A router lane is below the keyword lane, right after the route line | `acted` true only in block mode; no line when off; the router's lane as the verdict |
| `agent-escalation` | A plan_test or implement_test agent replies `RESULT: needs proof lane` | `acted` true, verdict proof, the reply under `result`; it comes right after that agent's line and before the `lane:proof` label |
| `check-escalation` | R-MONEY or R-ACCESS acts in the test lane | `acted` true, verdict proof, the rules under `checks`, and the base and head they read; before the `lane:proof` label |
| a human `lane` line | A person answers no on card D0 | before the `lane:test` label; its commit removes `contracts.py` and `checks.json` |
| one line per check rule not turned off | Verify reaches `ontofactory check` | the base, the verified head, the rule version, the lane, the rule's mode, its findings and the digests of the code graph and ontology it read; `acted` true exactly when a block-mode rule fired |
| `fail-to-pass` | The tests pass in verify | the base, the tested commit, each test run with its outcome at the head and the base, and the test it names |
| `frozen-check` | Verify judges a change to a frozen check | the path, the frozen and current digests, the assertion floor and the reviewer's `RESULT` line, after the reviewer's agent line |
| `held-out` | Verify's fix loop passed and [`[tests] heldout_command`](configuration.md) is set | `acted` true, the tested commit, the command's exit code and its test counts; a fail verdict fails verify for a person, with no fix attempt |
| `review-diff`, unless turned off | Each time verify reaches `ontofactory check` and no block-mode rule acts | the base, the head, the mode, the files left out, the diff's sha256, the reply's `RESULT` line and findings, after the reviewer's agent line; `acted` true exactly when a block-mode verdict is not pass |

After the check lines, the head gets an `ontofactory/check` status: success unless a line acted, naming what fired. Fail-to-pass, frozen-check and held-out lines name no head, so each goes on the commit the item's last line went on. A review-diff line names its head, so it goes on that commit, and the review posts no status of its own.

Agent lines carry:

- the four token counts and `cost_usd` of the call's last accounting record;
- the model ids and the Claude Code version its events report;
- `deployment`, the deployment that the call's role names in the config (`[engine] models`, else `model`);
- the reply's `RESULT` line;
- digests of the prompt templates and of the brief and impact text the agent got;
- on a fix line, the commit of the fix attempt and the `fingerprint` of the failed attempt it fixes (see [Verification](#verification)).

The raw events go to `factory-runs/events/` as they arrived, with their sha256. A call that is not counted is a failed, unmetered call with its error. A counted call that stopped badly after its record keeps its counts and its error under `detail`. `survivors` names what the engine killed, or found still running, after the call.

Other rules:

- An item routed before the log began has no route line naming its issue, so it gets no lane label and no resume until it restarts from intake.
- Restarting a human-lane item from intake or route is a person sending it on, so an `override` human line comes before the new route. A re-route that would put a planned item in the human lane fails, because the log could never show a person's lane before that item's first plan.
- `run()` writes an item's end line when the last stage it ran failed or left nothing to run: `delivered` once merged, else `stopped`. `Runner.end` writes the end line of a run that ended outside `run()`: `stopped` for a cap or a stop rule, `infra` for an infrastructure failure. It refuses a merged item. The last end line of an item counts.
- `pr_checks_wait` ignores `ontofactory/` and `mission-gate/` statuses, waits for an Actions check run, and waits for the PR head to be the head of the item's last push line, which is the head the ci line names. A wait that times out leaves the ci stage waiting with no ci line.
- The log, its anchor mark (`attempts.anchored`) and the events stay out of commits.

### Replay

`ontofactory replay --repo R --record LOG --item ID --at COMMIT`, run from a checkout of COMMIT, recomputes the item's decision lines that COMMIT wrote. It prints `<seq> match` or `<seq> MISMATCH <detail>` per line and exits 0 only when every line matches.

Its inputs are the line itself (the issue text and labels the router read, the base and head), git objects in R, read with `git archive` into a temporary folder, and R's untracked `.ontofactory/upstream/` snapshot, read in place. It never consults GitHub, leaves R's working tree as it was, and reads the config of the line's commit, never the working tree's. Replay builds the code graph with pyast, never graphify, and writes code-graph refs relative to the graph root, so one commit's ontology saves to the same bytes in any checkout.

How each line is recomputed:

- Route line: with `route_at`, as the runner decided it, under the thresholds and `[rules]` modes of the base's config. It matches when the lane, its `lane_source` and the probabilities to 4 decimals agree. These must agree too: the snapshot digest, which the line pins for the item's check lines (compared first, so a changed snapshot is named as the cause), the thresholds, the modes, the training digest, `FEATURE_VERSION`, the question wording's digest and the rule version. No route line depends on the code graph or the ontology.
- Route line of backend `md`: from the Decision-1.1 reply it records, never by calling the service. The reply must name no error. The routing state rebuilt from the issue text the line records must have the line's `state_sha256`. The reply then goes through the same policy, and who answered each question must match too. So a line whose reply was changed is a MISMATCH.
- Route line of backend `rule`: from its issue text alone.
- Router-downgrade line: from the route line before it, recomputed under the same checks. It matches when that route line has the same router lane below the keyword lane, the same rule version and the same `acted` (block mode in the base's config).
- Agent-escalation line: matches when the item is in the test lane and the agent line just before it is the named agent's call, whose recorded `RESULT` line is `RESULT: needs proof lane`.
- Check-escalation line: matches when each rule it names fires on the base and head it names, recomputed in the test lane.
- Check line: recomputed with `ontofactory check` on the base and head it names, in the lane the item's earlier lines set. It matches when the verdict and `rule_version` agree.
- Fail-to-pass line: matches when three things hold. The tests it ran are the first of the tests that base..commit adds or changes. It stopped at the first test that failed on the base, or ran them all. Its verdict and named test follow from the outcomes it records. Replay runs no test.
- Frozen-check line: matches when the manifest, the check and its frozen version at its commit give its digests and floor, and its verdict follows from the floor and the reviewer reply it records.
- Held-out line: matches when its verdict follows from the exit code and the counts that it records. The rule is the one for the repository tests: exit code 0 and, when the output has a test summary, at least one passed test. An exit code that is not a whole number or null makes a MISMATCH, and so do counts that are neither null nor a map of outcome names to whole numbers. Replay runs no test.
- Review-diff line: matches when four things hold. The diff text, rebuilt from git objects for the base, the head and the files left out that it names under `skip`, has its `diff_sha256`. Its verdict follows from the `RESULT` line and the findings it records. Its `rule_version` agrees. Its `head` is the commit of the line itself, `sha`. Replay calls no agent. It does not check the words of a finding. The reviewer's agent line keeps only the reply's `RESULT` line, and replay does not read the call's raw events. A `skip` that is not a list of paths makes a MISMATCH. So do a `result` that is neither null nor text, and `findings` that are not a list of texts. A base or head that is not a full 40-hex commit id stops replay with an error.
- Bend-verification line: matches only when the protected historical verification record, kernel diagnostics, tested commit and receipt-bearing commit corroborate the logged decision.

Any other rule is a MISMATCH. `--lean` prints `<seq> <verdict>` of the lean factory instead: `policy.keyword_lane` for a route line, `pass` for a check line and `none` for any other rule. `--graph FILE` and `--ontology FILE` recompute with those files in place of the code graph or the ontology replay builds. They print `<seq> <verdict> graph=<sha256> ontology=<sha256>`, with the digests of the files used (`none` when there is no code graph), or `<seq> ERROR <reason>` with exit 1 for a line they cannot recompute. A route line keeps its lane under either, since routing reads neither, and a review-diff line keeps its verdict, since the diff review reads neither.

`--agents` recomputes the item's agent lines that COMMIT wrote, in place of its decision lines, and prints the same `match` and `MISMATCH` lines. An agent line matches when its `deployment` is the deployment that its role names in the config of the line's commit. For a counted call, the model ids that its events report must be that deployment too. A call that was not counted reports no model, so only its `deployment` is compared. A line written before per-role models has no `deployment` and is a MISMATCH. This comparison expects the events to name the deployment, as they do when the deployment has the name of its model. `--agents` takes no `--lean`, `--graph` or `--ontology`.

Route lines of rule version 7 or earlier can record `concepts`, `ontology_sha256` and `state_facts`, and those of rule version 6 or earlier `lane_source` `typed-fact` and `typed_fact_*` keys. Replay answers them from a checkout of the commit that wrote them (`--at`).

### Guards for runs with no person

These guards let the Python sandbox run issues on a schedule, with no person at the console. They do not replace Bend's protected law approval, independent CI check or current-head human review.

| Guard | Code | What it does |
| --- | --- | --- |
| Intake filter | `lifecycle/intake.py`, [`[intake] allow`](configuration.md) | The repositories are public, so anyone can open an issue, and issue text reaches the agents. The runner takes an issue only when it has the `factory:go` label, and allowed logins opened it and put the label on. The intake drill of `tools/drill_runner.py` checks this once a day against GitHub's real issue events. It puts `factory:go` on a closed probe issue with the operator's own `gh` sign-in. Intake must admit the issue with the operator allowed, and refuse it with the operator left out. Then the drill removes the label. |
| Agent cell | `engine/claude.py` (cell mode), `engine/cell/` | Each agent call is a `docker run` of a Linux image on a Docker network with no route out. The container gets a copy of the checkout without `.git`, and no credential (see ["Where agent-written code runs"](#where-agent-written-code-runs)). Its one way out is the model gateway, `engine/cell/gateway.py`. The gateway passes `POST /anthropic/v1/messages` for the allowed deployments only: the ones the config names and each one a call asked for since the engine started. A call on a deployment that is not allowed yet restarts the gateway once, with that deployment added. The gateway sends its own bearer token, and logs the sha256 of each body, never the body. The engine writes the token only while a call runs. The gateway also meters each reply, whatever in the cell sent the request: it logs the token counts and their cost at [`[engine] usd_per_mtok`](configuration.md). It reads each reply to the end, also after the caller hung up, because the upstream bills the whole reply. At most two requests go upstream at once. Once the UTC day's metered cost reaches the day cap plus 10 USD, one call's budget, the gateway refuses each model call with 402. `tools/cell_check.py` runs the cell's probe twice in the cell image. In the first run, a control on an open network, the probe must reach an outside host. In the second run, set up as an agent call, the probe must reach only the gateway and find no credential. The fixed targets of both runs include `host.docker.internal:3900`, the host port of the [local Gitea server](configuration.md#the-local-gitea-server). The control does not count that port as an outside host. The cell run must not reach it. A cell where the name `host.docker.internal` resolves fails the drill with or without this target, so the target adds `host.docker.internal:3900` to the `cell reached` line of a failed drill and `cell reached` to its `FAIL` line, and makes no drill fail that passes without it. `tools/cell_live.py` makes one real agent call whose test runs the same probe. The drill runner runs `cell_check.py` once a day. `cell_live.py` stays manual, because each run pays for a model call. |
| Prove cell | `PddProver` (cell mode), `engine/cell/check.Dockerfile` | `ontofactory prove` runs in a container with no network and no credential, on a read-only copy of the checkout. The trusted tests run on the host through `[tests] trusted_command`. |
| GitHub App | `engine/app.py`, [`[project] github_app`](configuration.md) | gh and git push use an installation token for one repository. The token comes from a JSON Web Token that the App's key signs, with the standard library only. |
| Local Gitea | `engine/gitea.py`, `tools/gitea_setup.py`, [`[crew] repository`](configuration.md) | The setup tool starts the [local Gitea server](configuration.md#the-local-gitea-server) so that it listens on 127.0.0.1 only. Sign-in is required, registration is off, SSH is off, Actions are off and the egress list is strict. Each role account is a Bot in one team. No role account can merge with the merge call: the rule on `main` names the admin account alone in its merge list. `crew-sync` has code write, so it can push `main` forward to each commit that holds its tip, and the rule asks for no approval and no status on such a push. The client's `Gitea.call` refuses a merge path and a status path. The setup tool's `--check` mode sends its merge calls and its status reads with the module's own `request` function. The setup tool keeps no admin token. |
| Check cell | `Runner._check_cell`, [`[ci] command`](configuration.md) | The ci stage runs the command on a clean `git worktree add --detach` checkout of the pushed head. The App posts the result as the `factory-ci` check run, and the ci stage decides on it alone. A ruleset on the default branch requires that check run from the App, with no bypass (`tools/github_app.py --ruleset`). Only an App can post a check run, so a person's token cannot satisfy the ruleset. `tools/spoof_check.py` checks this on a probe pull request. |
| [Shift](commands.md#shift) and kill switch | `lifecycle/shift.py`, `tools/shift_task.py`, `tools/drill_runner.py` | Task Scheduler starts one pass every 30 minutes, and a lease lets one pass run at a time. A pass takes merged items from the run record first, because the merge closed their issues. Then it takes the open `factory:go` issues, oldest first. It moves at most one item on, and an item that still waits for a person at decide or approve does not hold back the next one. A person's answers to decision cards stay uncommitted in the clone until decide commits them. While the clone has uncommitted changes to tracked files, a pass runs only the item of the branch that is checked out. The kill switch, [`~/.ontofactory/STOP`](configuration.md#operator-files), stops a run before its next stage and refuses each agent call. [`[engine] day_cap_usd`](configuration.md) refuses an agent call when the agent calls of the UTC day cost the cap or more. The cost is Claude Code's estimates, or in the agent cell the gateway's meter when that is more. A stage whose call STOP or the cap refused waits, and a later pass resumes it. A shadow-mode diff review is the exception: verify goes on without its verdict. The drill runner, `tools/drill_runner.py`, runs three of the five live drills on a schedule. Task Scheduler starts it every 30 minutes, 15 minutes after the shift (`tools/shift_task.py --probe-issue N`). It runs `cell_check.py` once a day when `[engine] cell` is on, the intake drill once a day, and `spoof_check.py` once a week when `[project] github_app` is on. It holds the shift's lease while its drills run. It runs no drill while STOP exists, while a shift holds the lease, or while the token file or a cell container of an agent call exists. A drill that fails or cannot start adds its output to STOP, so the factory stops until the operator deletes STOP. On its first turn after that, the drill runner runs that drill again. `cell_live.py` and `release_drill.py` stay manual. |
| Release guard | `Runner._smoke`, [`[deploy] good_command`](configuration.md) and `rollback_command` | After smoke passes, the running release becomes the last good one. After smoke fails, the last good release goes back and smoke runs on it, and the stage still fails. `tools/release_drill.py` plants a smoke failure in a release to check this. A rollback does not undo a migration that the failed release ran. |

## Sandbox contract (larkspur-erp)

`.ontofactory/config.toml` names:

- the app package, `larkspur`;
- the DocType metadata sources: the app source, plus ERPNext and Frappe core extracted from the pinned `frappe/erpnext:v16.61.0` image;
- the Decision-1.1 router, with `router-downgrade` in block mode;
- the Claude Code engine;
- the test commands: `bash sandbox/test-app.sh`, with `--drop` as the reset command;
- the deploy command, `bash sandbox/deploy.sh`, and the smoke command, `bash sandbox/smoke.sh`;
- the approver for the sandbox, `sandbox-operator (simulated Larkspur approver)`.

The test script runs the tests in a one-off container of the deployed image, on a copy of the files that git lists, without `.git`. The smoke script runs `tests/smoke/run.py` in a container on the sandbox's network. Each of these containers ends itself after an hour (`timeout -s KILL 3600`). The sandbox's network has a route out, and on Docker Desktop `host.docker.internal` reaches services that listen on the host's loopback, so agent-written tests and scenarios can reach them too. `tests/smoke/observe.py`, which a person runs on the host, drops its own folder from `sys.path` and loads `run.py` by its path, so a module that an agent writes next to it cannot replace the standard library. The sandbox scripts read `sandbox/.env` as `KEY=VALUE` lines (`sandbox/env.sh`) and never run it as shell code.

Approvals in the sandbox are simulated and say so in every artifact.

## Measurement

The [Bend campaign protocol](evaluations/bend-campaign-protocol.md) specifies the comparison workloads and negative controls. Keep local kernel and application observations separate from scripted authoring or delivery, and both separate from a real model call, hosted review and deployed smoke. See the [evaluation directory](evaluations/) for evidence, not the presence of a fixture or a green factory regression.

The factory records, per item:

- lead time and stage durations;
- agent tokens, models and cost;
- failed agent calls: no accounting record, such as a refusal, a start failure or a call cut off before its first record. They are counted, never added as zero usage;
- routing probabilities and abstentions;
- clauses proved, checked, trusted and uncovered, and the mutation score;
- fix attempts, and the fix attempts that ended `RESULT: fixed` while the next verify run still failed (`fixed_then_failed`; [metrics](commands.md#metrics) lists the failures that count);
- CI duration and result, the deploy result and the smoke result;
- incidents within the run that suspect the item's pull request (change failure).

The no-ontology control for the brief (random concepts at the same token budget) is a planned experiment, recorded as not run until it runs.

Escaped defects are defects found in code after it merged (`metrics.escaped_defects`): incidents and follow-up issues that name a merged item's pull request, and review findings on a merged pull request once confirmed, each counted once per pull request. A finding on a pull request that never merged was caught before merge, so it is no escape. `metrics` counts what the run record holds, the suspects of its own incident and follow-up items. A caller that collects follow-up issues and confirmed review findings elsewhere passes them in.

Rework (fix attempts, receipts, pushed heads and CI rounds) is counted from the factory log, never from lifecycle.json, because a restart drops records and `fix_attempts` and `fixed_then_failed` hold only the last verify loop's count.

`metrics` counts the fingerprints on the fix lines of the factory log under `fingerprints`, most attempts first. For each fingerprint, `attempts` is the number of fix lines that name it, and `items` is the number of items those lines belong to. More attempts than items means that at least one item hit the failure more than once. The last attempt of a verify that gave up has no fix line, so only the stage evidence counts it. A factory log that cannot be read, such as one with a broken hash chain, leaves only an `error` under `fingerprints`.
