# ontofactory docs

Start with [Getting started](getting-started.md). The other pages are references: read the one that answers your question.

| Page | Read it to |
| --- | --- |
| [Getting started](getting-started.md) | Install ontofactory, try it with no service, and run it on the Larkspur sandbox |
| [Architecture in plain words](architecture.md) | See the whole system on one page: a sketch, the stages, the parts, the guards for runs with no person, and where each part runs |
| [How it works](how-it-works.md) | Follow an issue through the stages, the routing policy, the lanes, verify, the factory log and the engine |
| [Configuration](configuration.md) | Set up `.ontofactory/config.toml`, the adapters, the rule modes, the environment variables and the operator files, such as STOP |
| [Commands](commands.md) | Look up each command's options, with an example, including the scheduled `shift` |
| [Auto Ontology harvest](../tools/autoontology/README.md) | Run NVIDIA Auto Ontology on a database, then review what it found |
| [Design](DESIGN.md) | Change ontofactory itself: package layout, ontology schema, router, PDD engine, agent cell, guards, factory log and replay |

The SVG images in `assets/` come in a light and a dark variant. The two files of a pair differ only in their `<style>` block. The hero is a rubber hose cartoon, animated with CSS in that block. A reader who turns off motion sees its last frame. The architecture sketch is one PNG, exported from `architecture-sketch.html`.
