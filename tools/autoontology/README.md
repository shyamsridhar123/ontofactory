# Auto Ontology harvest

These tools run NVIDIA Auto Ontology on a database and write what it found under `.ontofactory/inferred/`. A person then reviews [the facts](../../docs/DESIGN.md#auto-ontologys-inferred-facts) with [`ontofactory infer certify`](../../docs/commands.md#infer) and `infer reject`. The ontology build never runs these tools and never calls a model. It reads only the files that a harvest writes.

| File | What it is |
| --- | --- |
| `harvest.py` | The operator's command. It runs on the host and calls git, uv, docker and az. |
| `Dockerfile` | The `ao` image: Auto Ontology at d5217e0 on python:3.12-slim. |
| `compose.yaml` | The project `ontofactory-ao`: the services `ao-store`, `ao` and `gateway`. |
| `driver.py` | Auto Ontology's steps, run in the `ao` container. |
| `gateway.py` | The model gateway, stdlib only. It is the one path out of the harvest's network. |

## Data rules

- Run a harvest only on fictitious or masked data. Auto Ontology sends schema text and up to 5 sample values per column to the model.
- The `ao` container is on the network `ao-internal`, which has no route out. The gateway also joins `ao-egress`. Before any model call, `harvest.py` checks that the `ao` container cannot reach integrate.api.nvidia.com, pypi.org or Docker Desktop's proxy. If it can, the harvest stops.
- The gateway forwards only to the chat deployment `gpt-4.1` and the embedding deployment `text-embedding-3-small` of one Azure resource. It refuses every other path and model. It answers Auto Ontology's rerank calls itself, so no rerank goes to an NVIDIA endpoint.
- The gateway logs one line per request, with the token usage and the sha256 of each body. It logs no body.
- The Azure token is in a temporary folder outside the repository. Only the gateway reads it. The harvest deletes the folder at the end.
- The committed files hold no row values. The driver removes every `sample_values` key. `harvest.py` replaces each row value of 4 or more characters that the model wrote into the export with `[value]`.

## Run a harvest

You need Docker Desktop, the Azure CLI signed in to the resource's tenant, git, uv, and a clone of github.com/NVIDIA/auto-ontology that has commit d5217e0.

1. Write the [catalog](../../docs/commands.md#catalog) of the database:

   ```
   ontofactory catalog dump --repo R --name N --dsn sqlite:PATH
   ```

2. Run the harvest from the ontofactory folder:

   ```
   python tools/autoontology/harvest.py --repo R --name N --db PATH --data fictitious --ao AO_CLONE --resource RESOURCE
   ```

   `--data` states what the database holds: `fictitious` or `masked`. `--resource` is the name of the Azure AI resource with the two deployments. `--budget-usd` sets the spend at which the gateway refuses further calls. The default is 0.80.

3. Read the summary line. It gives the calls, the tokens and the estimated cost at list prices.
4. Review the facts with [`ontofactory infer certify KEY --by NAME`](../../docs/commands.md#infer) and `ontofactory infer reject KEY --by NAME --reason TEXT`.
5. Commit the catalog, the four files under `.ontofactory/inferred/` and `decisions.jsonl`.

## What a harvest writes

| File | Contents |
| --- | --- |
| `autoontology.export.json` | Auto Ontology's model document as JSON, without sample values. A top-level `pii` object holds each column's PII decision and the counts of the tagging pass. |
| `autoontology.evidence.json` | The provenance of the harvest, and the measurements of each join Auto Ontology proposed: containment, joined rows, distinct counts and the sha256 of each side's distinct values. |
| `autoontology.gateway.jsonl` | The gateway's log, one line per request. |
| `autoontology.json` | The [snapshot](../../docs/DESIGN.md#auto-ontologys-inferred-facts) that [`ontofactory infer normalize`](../../docs/commands.md#infer) writes from the three files above and the catalog. |

`harvest.py` measures each join with read-only SELECTs on the database. Auto Ontology's export keeps no evidence for its joins.

## Notes on the image

- The packages come from `uv export --frozen --no-dev` of Auto Ontology's lock. They install from the Microsoft PyPI mirror with `--require-hashes`.
- The export leaves out twofish. It is a C extension that only the Kyuubi connector's Java keystore reads, and python:3.12-slim has no compiler.
- ossie-converters comes from GitHub at the commit that Auto Ontology's lock names. It is the one fetch outside the mirror.
- Auto Ontology's own Dockerfile is not used. It pulls an nvcr.io base image and installs uv from astral.sh.

## Known limits

- The harvest reads SQLite databases only. Auto Ontology mounts the file read-only.
- Auto Ontology's output changes from run to run. Each harvest gives a new snapshot, and a changed fact loses its decision.
- The cost estimate uses Azure's list prices for global standard deployments, which the gateway assumes. The gateway's log has the true token counts.
