# Running the real Bend checker tests

## Factory CI regression

The `bend-regression` job builds its own Linux/amd64 image on Ubuntu. From a **trusted factory checkout** with Python 3.11+, Git, curl and a local Docker Engine with the BuildKit `docker` driver:

```sh
# Online, on a fresh runner only. Refuses to overwrite an existing cache.
python3 -I -B tools/bend_ci.py acquire
# Offline acceptance. Run just this command if .tools/bend-eval is already populated.
python3 -I -B tools/bend_ci.py verify
```

On Windows, substitute `.\.venv\Scripts\python.exe` for `python3`, with Docker in Linux-container mode. Do not run checkout-supplied CI scripts from an unreviewed branch on a developer machine.

`acquire` fetches the exact upstream Bend commit into a bare Git repository, verifies the Bun and Lean release archives by SHA-256, and pulls the two digest-pinned base images. `tools/bend_image.py` owns the build pins. `verify` reads pinned Git blobs, rehashes the archives as staged, builds with networking disabled for Dockerfile commands, then runs the image's checker and native compiler probes. It uses the immutable ID of **that build**, not a registry copy of a developer's image. Missing inputs or a failed check fail the job. The runner needs disk space for the compressed inputs, extracted Lean toolchain and Docker build layers; the build is not a host-wide egress firewall.

The reference check runs on the committed `examples/bend_discount` component. It compares the manifest, intent and laws to the native spec digest from factory commit `39092cd`, rather than treating a digest calculated from the candidate as approval. To change the pin, review all three files and the expected boundary decisions together. The regression requires:

- The inspector finds both `approved_allowed` and `unapproved_limit` on `app/policy.bend:permit`, and `bend --verdict` accepts the proof with the packaged Lean kernel.
- With the *same* laws and proof, changing the threshold from `<= 1000` to `< 1000` still passes inspection but fails the verdict at `unapproved_limit`. A timeout, missing image or unrelated error is not this negative control.
- The pinned compiler builds `app/main.bend` with the original policy, not the mutant. Fresh offline, non-root cells execute the read-only ELF for six cases: 999/0 and 1000/0 allow; 1001/0 denies; 1001/1 and 10000/1 allow; 10001/1 is invalid. The host checks exit code, stdout and stderr. The final log identifies the checkout commit, local image and ELF digest. Nothing is published.

This tests the factory, **not a target release**. A PR can change its factory workflow or fixtures. A green result cannot approve a candidate, replace the protected runner's independent check of the target's remote PR head, or authorize merge or deployment. The six cases exercise the compiled interface, not the Python bridge or general compiler correctness. A local pass does not establish a hosted Actions run, public asset availability, or bit-identical output on other Docker versions.

## Additional verifier fixtures

These are Linux container integration tests, not the fast tests of the Python verdict protocol. They need a running local Docker engine with Linux/amd64 support and a trusted image built with `tools/bend_image.py`. The preparation inputs are listed by that tool's `--help`. Do not point the suite at an image produced by the candidate project.

On Windows, from the factory checkout with its Python virtual environment already installed:

```powershell
.\.venv\Scripts\python.exe tools/bend_image.py build
# Set the full immutable ID printed after the build and smoke checks, including "sha256:".
$env:ONTOFACTORY_TEST_BEND_IMAGE = 'sha256:<64 lowercase hex characters>'
.\.venv\Scripts\python.exe -m pytest -q tests_bend/test_verifier_integration.py
```

The integration suite fails rather than skips when explicitly run without its required image. Its positive control is a Boolean law about a real Bend function. Negative controls include a changed implementation, an unfinished proof, an undeclared import and a law about a different subject. A successful check is evidence about the formal Bend component only, not about arbitrary Python, the application wrapper, AI authorship, CI or deployment.
