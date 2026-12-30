# Attribution and third-party sources

ontofactory's own code is under the [MIT License](LICENSE). The upstream projects below retain their own licenses and notices. This page records the sources used by the ontology integration, the Bend pilot and the local Gitea server; it is not a complete inventory of transitive container packages.

## Bend

The native proof path uses [Bend](https://github.com/bendlang/bend), copyright 2026 HigherOrderCO, under the [Apache License 2.0](https://github.com/bendlang/bend/blob/7ac3ae514b9b3f7caf9ba579e3a3fab012072554/LICENSE).

The reviewed source is commit `7ac3ae514b9b3f7caf9ba579e3a3fab012072554`, which reports Bend `2.0.40`. [The image builder](tools/bend_image.py) reads that commit's CLI, compiler, safety checker, Base library, effect sources and `bend2/bendtt.lean` into a private build context. These upstream sources are fetched into an ignored cache, not vendored into ontofactory's Python package. The resulting image retains Bend's license at `/opt/bend/LICENSE`.

Bend supplies the language, compiler and BendTT kernel. ontofactory supplies the manifest inspector, enrollment and approval workflow, isolated verification cells, Python application gate, protected evidence ledger and release controls. An agent's output is not the kernel verdict.

The [natural-number acceptance fixture](tests/fixtures/bend/native/natural/proofs/NAT/PROOF.bend) adapts the right-zero induction pattern in the pinned [Bend guide](https://github.com/bendlang/bend/blob/7ac3ae514b9b3f7caf9ba579e3a3fab012072554/guide/GUIDE.md). It proves a law about the fixture's named `add_right_zero` implementation. The [acceptance report](docs/evaluations/2026-12-08-bend-pdd-local-acceptance.md) records that provenance and the limits of the comparison.

## Bend toolchain

The [Dockerfile](src/ontofactory/engine/cell/bend.Dockerfile) uses these pinned build tools:

| Upstream | Pin | Use and notices |
| --- | --- | --- |
| [Lean 4](https://github.com/leanprover/lean4) | `4.34.0` | Builds Bend's `bendtt.lean` kernel. Lean is under [Apache License 2.0](https://github.com/leanprover/lean4/blob/v4.34.0/LICENSE). The release also supplies the Clang/LLVM tools used for CPU compilation. The image retains the release's `LICENSE` and `LICENSES` as `/opt/clang/LEAN-LICENSE` and `/opt/clang/LEAN-LICENSES`. |
| [Bun](https://github.com/oven-sh/bun) | `1.4.0` | Compiles the Bend CLI and ontofactory's inspector into executables. Bun's [license file](https://github.com/oven-sh/bun/blob/bun-v1.4.0/LICENSE.md) identifies its MIT license and separate terms for linked components, including JavaScriptCore. |

Archive hashes and container base-image digests live in `tools/bend_image.py`; the accepted release image IDs live in [the compiler binding](src/ontofactory/pdd/bend_build.py) and [the application test runner](src/ontofactory/pdd/bend_app_tests.py). Preserve upstream notices when changing or redistributing these inputs. Listing a tool here does not relicense its bundled components or establish that a rebuilt image is an approved release toolchain.

## Gitea

`tools/gitea_setup.py` starts the upstream container image `gitea/gitea`, release 28.5.0, by the digest in that file. ontofactory holds and redistributes no Gitea code. Gitea is under the MIT license.

## NVIDIA Auto Ontology

[`src/ontofactory/ontology/autoontology/`](src/ontofactory/ontology/autoontology/) contains `models.py` and `rules.py` from [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) at commit `d5217e0`, copyright 2026 NVIDIA CORPORATION & AFFILIATES, under the [Apache License 2.0](src/ontofactory/ontology/autoontology/LICENSE).

The files are unchanged except for one import line in `rules.py`. Keep their SPDX headers and license with them. [The harvest guide](tools/autoontology/README.md) describes the separate, optional upstream tool.
