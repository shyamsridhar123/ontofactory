"""The Auto Ontology steps of a harvest (SPEC.md section 3.3, step 4). It runs inside the `ao` container.

    python /tools/driver.py NAME

reads the database /data/NAME.sqlite through Auto Ontology's own connector, and writes /out/export.json. The steps
are those Auto Ontology's ingestion service and semantic scheduler run, called as functions:

1. alembic upgrade head, on the empty store;
2. ingest_catalog, then detect_and_tag_pii on the columns it returns, then the embedding step, as run_ingest orders
   them;
3. run_semantic_compilation, then the PII propagation that follows it;
4. export_model for this database.

Auto Ontology's store keeps a PII tag per column, and no category. A detector that records each decision keeps the
categories, and the export gets them under a top-level "pii" key with the counts of the tagging pass. Every
sample_values key goes. Each model call goes through the gateway, the one path out of the container's network.
"""

import dataclasses
import json
import logging
import subprocess
import sys
import threading
from pathlib import Path

OUT = Path("/out/export.json")


def strip(value):
    """value without any sample_values key, at any depth."""
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if k != "sample_values"}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


def main(name: str) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    subprocess.run(["alembic", "upgrade", "head"], cwd="/app", check=True)

    import yaml
    from sqlalchemy import select

    from auto_ontology.catalog import ingest_catalog
    from auto_ontology.connectors.registry import get_connectors
    from auto_ontology.dal import schema
    from auto_ontology.dal.session import store
    from auto_ontology.ingestion_service.pii import run_pii_propagation
    from auto_ontology.pii_detection.detector import LlmPiiClassifier, PiiDetector
    from auto_ontology.pii_detection.service import detect_and_tag_pii
    from auto_ontology.semantic.compile import run_semantic_compilation
    from auto_ontology.server.model_interchange.schemas import ExportRequest
    from auto_ontology.server.model_interchange.service import export_model
    from auto_ontology.utils import get_embed_params
    from auto_ontology.utils.embedding import batch_embed_chunks
    from auto_ontology.utils.embedding_rows import CatalogEmbeddingRowsOp
    from auto_ontology.vdb import get_data_vdb
    from auto_ontology.vdb.records import to_vdb_records

    class Recording(PiiDetector):
        """Auto Ontology's detector, rules first and then the model, keeping every decision."""

        def __init__(self) -> None:
            super().__init__(LlmPiiClassifier())
            self.decisions, self.lock = [], threading.Lock()

        def detect(self, column):
            decision = super().detect(column)
            with self.lock:
                self.decisions.append({"table_name": column.table_name, "column_name": column.column_name,
                                       "status": decision.status.value, "category": decision.category,
                                       "confidence": decision.confidence, "source": decision.source})
            return decision

    connector = next((c for c in get_connectors() if c.database_name == name), None)
    if connector is None:
        sys.exit(f"driver: no connector for the database {name!r}; CONNECTION_STRINGS names its file")
    tables_df, columns_df = ingest_catalog(connector)
    detector = Recording()
    counts = detect_and_tag_pii(columns_df, detector=detector)
    failed = sorted(f"{d['table_name']}.{d['column_name']}" for d in detector.decisions if d["source"] == "fallback")
    if failed:
        sys.exit(f"driver: the PII model gave no decision for {len(failed)} column(s), {failed}; see the log above")
    run_pii_propagation(name)

    written, vdb = 0, None
    rows = CatalogEmbeddingRowsOp(database_name=name)((tables_df, columns_df))
    for chunk in batch_embed_chunks(rows, get_embed_params(), label=name):
        if records := to_vdb_records(chunk):
            vdb = vdb or get_data_vdb(database_name=name, reset=True)
            written += vdb.run(records)
    if not written:
        sys.exit("driver: the embedding step wrote no rows; see the log above")

    run_semantic_compilation(name)
    run_pii_propagation(name)

    [row] = store().query_read(select(schema.catalog_database.c.id).where(schema.catalog_database.c.name == name))
    document = strip(yaml.safe_load(export_model(ExportRequest(databases=[row["id"]]))))
    decisions = sorted(detector.decisions, key=lambda d: (d["table_name"] or "", d["column_name"]))
    document["pii"] = dataclasses.asdict(counts) | {"decisions": decisions}
    OUT.write_text(json.dumps(document, indent=1, sort_keys=True, ensure_ascii=False, default=str) + "\n",
                   encoding="utf-8", newline="\n")
    print(f"driver: wrote {OUT}: {len(document['semantic_layer']['terms'])} terms, "
          f"{len(document['semantic_layer']['semantic_fks'])} semantic foreign keys, {len(decisions)} PII decisions",
          flush=True)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python driver.py NAME")
    sys.exit(main(sys.argv[1]))
