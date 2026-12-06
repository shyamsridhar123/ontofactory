# The agent cell's image (engine/claude.py, cell mode; docs/DESIGN.md, "The agent cell"): Debian's Python 3.12, the
# linux-x64 build of Claude Code 2.1.295 from Anthropic's release bucket, checked against the sha256 in the release's
# manifest, and pytest for the agents' Bash rules, with the console script that its metadata names.
# tools/cell_image.py builds it from a temporary folder that holds this file and, under site-packages/, pytest and its
# dependencies copied from the factory's own Python, each file checked against its RECORD:
#
#     python tools/cell_image.py
#
# The engine also checks the binary's sha256 before each call (claude.CLAUDE_LINUX_SHA256), so a rebuild with another
# build of Claude Code refuses to run. ponytail: no ruff, which the agents' rules also name, because PyPI's file host
# refuses this network. An agent's `python -m ruff` fails with "No module named ruff" until it is added here.
FROM python:3.12-slim@sha256:7a8b475003c4fe15a2cd4e55e5cfc2f3560bdc9333d624f24cdd6d4340fd7a17
ADD --checksum=sha256:4503bfe11a6c7fcc1e0b39b5e0d347c04248f750b03b0977b3ad6b531fe6f358 --chmod=755 \
    https://storage.googleapis.com/claude-code-dist-86c565f3-f756-42ad-8dfa-d59b1c096819/claude-code-releases/2.1.295/linux-x64/claude \
    /usr/local/bin/claude
COPY site-packages/ /usr/local/lib/python3.12/site-packages/
RUN printf '#!/usr/local/bin/python3\nimport sys\nfrom _pytest.config import _console_main\nsys.exit(_console_main())\n' \
        > /usr/local/bin/pytest \
    && chmod 755 /usr/local/bin/pytest \
    && useradd --uid 1000 --user-group --home-dir /tmp --no-create-home --shell /bin/bash agent
USER 1000:1000
WORKDIR /work
