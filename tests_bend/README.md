# Running the real Bend checker tests

These are Linux container integration tests, not the fast tests of the Python verdict protocol. They need a running local Docker engine with Linux/amd64 support and a trusted image built with `tools/bend_image.py`. The preparation inputs are listed by that tool's `--help`. Do not point the suite at an image produced by the candidate project.

On Windows, from the factory checkout with its Python virtual environment already installed:

```powershell
.\.venv\Scripts\python.exe tools/bend_image.py build
# Set the full immutable ID printed after the build and smoke checks, including "sha256:".
$env:ONTOFACTORY_TEST_BEND_IMAGE = 'sha256:<64 lowercase hex characters>'
.\.venv\Scripts\python.exe -m pytest -q tests_bend/test_verifier_integration.py
```

The integration suite fails rather than skips when explicitly run without its required image. Its positive control is a Boolean law about a real Bend function. Negative controls include a changed implementation, an unfinished proof, an undeclared import and a law about a different subject. A successful check is evidence about the formal Bend component only, not about arbitrary Python, the application wrapper, AI authorship, CI or deployment.
