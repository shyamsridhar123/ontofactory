"""Reconcile one item's Bend authoring attempts with an isolated gateway export. Read-only, no provider calls."""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ontofactory.config import _outside_git
from ontofactory.engine import claude
from ontofactory.engine.cell import gateway
from ontofactory.lifecycle import attempts
from ontofactory.lifecycle.bend_agents import ROLES
from ontofactory.lifecycle.bend_state import _directory, _inspect
from ontofactory.pdd.bend_manifest import _checked_path, _unique_pairs, validate_items

_KINDS = dict(zip(("input", "cache_write", "cache_read", "output"), gateway.KINDS, strict=True))


def _amount(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _rows(data):
    if data and not data.endswith(b"\n"):
        raise ValueError("incomplete JSONL file")
    for raw in data.split(b"\n")[:-1]:
        row = json.loads(raw, object_pairs_hook=_unique_pairs)
        if type(row) is not dict:
            raise ValueError("expected a JSON object")
        yield row


def _gateway(path):
    records = defaultdict(list)
    if path is None:
        return records, None
    path = Path(path).absolute()
    _outside_git(_directory(path.parent))
    _inspect(path, directory=False)
    raw = path.read_bytes()
    for row in _rows(raw):
        pin = row.get("message_id_sha256")
        records[pin if attempts.hex64(pin) else None].append(row)
    return records, attempts.sha256(raw)


def _event_bytes(repo, rec):
    """Only open the fixed runner-generated name, never a path chosen by the log."""
    if rec["events"] is None:
        return b""
    validate_items([rec["item"]])
    digest = rec["events_sha256"]
    name = f"factory-runs/events/{rec['item']}/{digest[:16]}.jsonl"
    if rec["events"] != name:
        raise ValueError("unexpected event path")
    data = _checked_path(repo, name).read_bytes()
    if attempts.sha256(data) != digest:
        raise ValueError("changed event file")
    return data


def _message_ids(data):
    """Count a reply once per call, including known IDs in otherwise unpriceable streams."""
    ids = set()
    complete = True
    for event in _rows(data):
        if event.get("type") != "assistant":
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            complete = False
            continue
        pin = gateway.message_digest(message.get("id"))
        if pin:
            ids.add(pin)
        if not pin or message.get("model") == claude.SYNTHETIC:
            complete = False
    return ids, complete


def _other_owners(repo, lines, item, selected_ids, owners):
    """The export is item-specific, but ownership is global across the attempt chain."""
    for rec, _ in lines:
        if rec.get("kind") != "agent" or rec.get("item") == item:
            continue
        if attempts.problems(rec):
            return False
        try:
            ids, _ = _message_ids(_event_bytes(repo, rec))
        except (OSError, ValueError):
            return False  # Missing or partial evidence cannot establish exclusive ownership.
        owners.update(ids & selected_ids)
    return True


def _meter(pins, owners, records, tokens):
    if not pins:
        return None
    counts, costs = Counter(), []
    for pin in pins:
        if owners[pin] != 1 or len(records.get(pin, ())) != 1:
            return None
        row, = records[pin]
        usage = row.get("usage")
        if (row.get("status") != 200 or row.get("method") != "POST" or row.get("path") != gateway.PATH
                or "error" in row or not attempts.hex64(row.get("request_sha256"))
                or not attempts.hex64(row.get("response_sha256")) or not _amount(row.get("cost_usd"))
                or not isinstance(usage, dict)
                or any(type(usage.get(k)) is not int or usage[k] < 0 for k in gateway.KINDS)):
            return None
        counts.update({key: usage[kind] for key, kind in _KINDS.items()})
        costs.append(row["cost_usd"])
    if dict(counts) != tokens:
        return None
    return round(math.fsum(costs), 6)


def _total(rows, field):
    if not rows or any(row[field] is None for row in rows):
        return None
    return round(math.fsum(row[field] for row in rows), 6)


def report(repo, item, source, gateway_log=None):
    """The source is an operator declaration, not proof that billing, review or delivery happened."""
    validate_items([item])
    if source not in ("scripted", "operator-run"):
        raise ValueError("declare the source of the run")
    repo = _directory(repo)
    log = _checked_path(repo, "factory-runs/attempts.jsonl")
    lines = attempts.read(log)
    records, export = _gateway(gateway_log)
    calls, approvals, owners = [], [], Counter()
    ownership_known = bool(records)
    for rec, _ in lines:
        if rec.get("item") != item:
            continue
        if attempts.problems(rec):
            raise ValueError("invalid attempt record")
        if rec["kind"] == "human" and rec["action"] == "approval":
            ref = rec.get("review_id")
            approvals.append(dict(seq=rec["seq"], recorded_kind=rec["approver_kind"],
                                  review_reference=type(ref) is int and ref > 0 and attempts.hex40(rec.get("head"))))
        if rec["kind"] != "agent":
            continue
        if rec["role"] not in ROLES:
            raise ValueError("unrecognized or mixed authoring history for Bend item")
        data = _event_bytes(repo, rec)
        ids = set()
        if rec.get("error"):
            # Failed calls can still share upstream replies with a counted attempt.
            try:
                owners.update(_message_ids(data)[0])
            except ValueError:
                ownership_known = False
        else:
            parsed = claude.parse_stream(data, 0, "")
            if (rec["tokens"] != parsed.usage or rec["cost_usd"] != parsed.cost_usd
                    or rec["model"] != parsed.model or not _amount(rec["cost_usd"])
                    or any(n < 0 for n in parsed.usage.values())):
                raise ValueError("agent accounting differs from its event stream")
            seen, complete = _message_ids(data)
            owners.update(seen)
            if complete:
                ids = seen
        duration = rec.get("duration_s")
        calls.append(dict(seq=rec["seq"], role=rec["role"], ids=ids, tokens=rec["tokens"],
                          events_sha256=rec["events_sha256"],
                          duration_s=duration if _amount(duration) and duration > 0 else None,
                          cli_estimate_usd=rec["cost_usd"], uncounted=bool(rec.get("error"))))
    if not calls:
        raise ValueError("no Bend authoring calls for this item")
    selected_ids = set().union(*(call["ids"] for call in calls))
    if ownership_known:
        ownership_known = _other_owners(repo, lines, item, selected_ids, owners)
    for call in calls:
        ids = call.pop("ids")
        call["messages"] = len(ids)
        call["matched_meter_usd"] = _meter(ids, owners, records, call["tokens"]) if ownership_known else None
    extra = sum(len(rows) for pin, rows in records.items() if pin not in selected_ids)
    total = None if extra else _total(calls, "matched_meter_usd")
    if attempts.read(log) != lines:
        raise ValueError("factory log changed during the report")
    if gateway_log is not None and attempts.sha256(Path(gateway_log).read_bytes()) != export:
        raise ValueError("gateway export changed during the report")
    repairs = [c for c in calls if c["role"] == "fix_bend"]
    return dict(schema="ontofactory.bend-authoring/v1", item=item, declared_source=source,
                scope="Recorded calls only. No independent provider, human approval, billing or release attestation.",
                tail_sha256=lines[-1][1], gateway_export_sha256=export, calls=calls, approval_events=approvals,
                repair_calls=len(repairs), repair_elapsed_s=_total(repairs, "duration_s"),
                repair_meter_usd=_total(repairs, "matched_meter_usd") if total is not None else None,
                engine_elapsed_s=_total(calls, "duration_s"), cli_estimate_usd=_total(calls, "cli_estimate_usd"),
                unattributed_gateway_rows=extra, matched_meter_usd=total, billed_usd=None,
                live_acceptance=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--item", required=True)
    parser.add_argument("--source", choices=("scripted", "operator-run"), required=True)
    parser.add_argument("--gateway-log", type=Path, help="private JSONL export for this item only, outside Git")
    args = parser.parse_args(argv)
    try:
        result = report(args.repo, args.item, args.source, args.gateway_log)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        # Do not quote raw events, response text, private paths or names from an invalid log.
        parser.exit(2, "Cannot reconcile this item. Check the source, attempt chain, event hashes and meter export.\n")


if __name__ == "__main__":
    main()
