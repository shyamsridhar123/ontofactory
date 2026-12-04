# The ao image of the Auto Ontology harvest (SPEC.md section 3.3): Auto Ontology at d5217e0 on python:3.12-slim.
# harvest.py builds it from a temporary folder with this file, Auto Ontology's files from `git archive` and
# requirements.txt from `uv export --frozen --no-dev` of its lock. Auto Ontology's own Dockerfile is not used: it pulls
# an nvcr.io base image and installs uv from astral.sh.
FROM python:3.12-slim

ARG INDEX=https://packagefeedproxy.microsoft.io/pypi/simple/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONPATH=/app

# The locked packages, each checked against its hash in the lock. The export leaves out two: twofish, a C extension
# that only the Kyuubi connector's Java keystore reads, and the ossie-converters git dependency, installed next.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --no-deps --index-url "$INDEX" -r /tmp/requirements.txt

# The one fetch outside the mirror: ossie-converters at the commit Auto Ontology's lock names.
RUN pip install --no-cache-dir --no-deps --index-url "$INDEX" \
    "https://github.com/apache/ossie-converters/archive/b38fe4b1961ce21184436de35db795d2e6fd1297.tar.gz#subdirectory=nvidia"

WORKDIR /app
COPY auto_ontology/ auto_ontology/
COPY alembic/ alembic/
COPY alembic.ini ./
RUN useradd --system --uid 1000 --home-dir /app ao
USER ao
