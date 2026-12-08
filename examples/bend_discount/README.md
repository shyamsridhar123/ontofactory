# Discount approval in a Python application

The business decision is in `app/policy.bend`. The Python adapter in `bridge.py` calls a compiled Linux executable; it does not calculate the discount rule. The application accepts **whole basis points** from 0 to 10,000 and a Boolean flag indicating manager approval. Exactly 1,000 basis points (10%) is allowed without approval; 1,001 requires approval.

| Input (basis points, approved) | Application decision |
| --- | --- |
| `999, false` | Allow |
| `1000, false` | Allow |
| `1001, false` | Deny |
| `1001, true` | Allow |

## What is proved and what is tested

`specs/SALE/LAWS.bend` states the requirements for `permit`. `proofs/SALE/PROOF.bend` supplies the proof. The independent kernel gate verifies the declared laws for the Bend source at one Git commit. The sample laws are reference fixtures, not a record of a real person's approval of a customer policy.

The CPU builder requires host-pinned accepted proof evidence, checks out the same declared inputs from Git objects, and compiles the separate `app/main.bend` IO entry. That entry must match the factory's reviewed adapter, which delegates to the proved policy rather than making a second business decision. Other IO implementations are rejected before compilation, even if the pure proof passes. The resulting binding identifies the commit, input digest, compiler image, proof record and SHA256 of the actual ELF bytes. Compilation is a trusted step, not a mathematical theorem about the binary.

The Python adapter checks its input types, hashes the artifact against the supplied trusted digest and executes that same open descriptor inside Linux. Treat `True` as permission to proceed and `False` as a refusal. Invalid input, a mismatched executable, a bad output, timeout or execution failure must not grant permission.

## Run the integration tests

The component test uses two pinned local Linux/amd64 images. Docker must already have both; the test never pulls images or reads a tag:

- Bend checker and compiler: `sha256:b7b61702f045c81e8b9bea8614fd737c7371e9eb95d20e939c1abbb7878bb738`
- Python, pytest, Hypothesis and the compatible C runtime: `sha256:b04758b8a2b35a5b293844628385120c34f0c936858880e439e785c9c950ea22`

The second ID is the tested local fixture image, not a publicly distributed image. On another host, set `ONTOFACTORY_TEST_PYTHON_IMAGE` to the immutable ID of an operator-supplied Linux/amd64 test image with Python, pytest and Hypothesis. Do not select this image from candidate files. The Bend checker/compiler can be built with `tools/bend_image.py` as described in `tests_bend/README.md` in the factory repository.

From the factory root, run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests_bend/test_discount_component.py
```

The test verifies and builds the example in a temporary Git repository. It stages the adapter and all declared tests from the exact commit in the build record. A credential-free container with no network runs those tests against the read-only mounted ELF. The fast host test only reads the Python source to check discovery; it never imports the adapter. Separate negative controls check a changed threshold, an altered binary, a reversed Python decision and an IO entry disconnected from its accepted proof. This does not call a model, approve a release or deploy the application.
