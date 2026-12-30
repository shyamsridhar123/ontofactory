# ontofactory docs

Start with [Getting started](getting-started.md). The other pages are references: read the one that answers your question.

| Page | Read it to |
| --- | --- |
| [Getting started](getting-started.md) | Install ontofactory, try routing with no service, and choose a Bend pilot or the Larkspur Python sandbox |
| [Architecture in plain words](architecture.md) | Compare the Python and Bend paths, their approval and evidence boundaries, and where each part runs |
| [How it works](how-it-works.md) | Follow an issue through the stages, the routing policy, the lanes, verify, the factory log and the engine |
| [Bend work-item contract](bend-manifest.md) | Define the subject, laws and boundary tests; approve an item; read its protected receipt |
| [Bend release runbook](bend-release.md) | Authorize a disposable destination and follow CI, human review, merge, smoke and recovery |
| [Bend acceptance results](evaluations/2026-12-08-bend-pdd-local-acceptance.md) | Read the measured Python comparison, negative controls and limits of local scripted acceptance |
| [Configuration](configuration.md) | Set up `.ontofactory/config.toml`, the adapters, the rule modes, the environment variables, the operator files, such as STOP, and the local Gitea server |
| [Commands](commands.md) | Look up each command's options, with an example, including the scheduled `shift` |
| [Auto Ontology harvest](../tools/autoontology/README.md) | Run NVIDIA Auto Ontology on a database, then review what it found |
| [Design](DESIGN.md) | Change ontofactory itself: package layout, ontology schema, router, PDD engine, agent cell, guards, factory log and replay |
| [Attribution](../ATTRIBUTION.md) | Find the upstream sources, pinned Bend toolchain and third-party notices |

The SVG images in `assets/` come in a light and a dark variant. The two files of a pair differ only in their `<style>` block. The hero is a rubber hose cartoon, animated with CSS in that block. A reader who turns off motion sees its last frame. The architecture sketch is one PNG, exported from `architecture-sketch.html`.
