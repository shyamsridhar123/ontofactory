# The prove cell (lifecycle/runner.py, PddProver in cell mode; docs/DESIGN.md, "Where agent-written code runs"):
# Debian's Python 3.12 with pytest, hypothesis and the packages they need, and no Claude Code. tools/cell_image.py
# builds it from a temporary folder that holds this file and, under site-packages/, those packages copied from the
# factory's own Python, each file checked against its RECORD:
#
#     python tools/cell_image.py
#
# Each run mounts the factory's ontofactory package read-only at /factory/ontofactory, so the image does not change
# with the factory's commits. prove needs the standard library only, and hypothesis when a domain is too large to
# enumerate.
FROM python:3.12-slim@sha256:7a8b475003c4fe15a2cd4e55e5cfc2f3560bdc9333d624f24cdd6d4340fd7a17
COPY site-packages/ /usr/local/lib/python3.12/site-packages/
RUN useradd --uid 1000 --user-group --home-dir /tmp --no-create-home --shell /bin/bash checker
USER 1000:1000
WORKDIR /tmp
