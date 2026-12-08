"""Runs inside the measurement cell only. One fresh interpreter, one named spec, one verify call."""
import json
import os
import resource
import sys
import time
from dataclasses import asdict
from inspect import signature
from pathlib import Path

sys.path.insert(0, "/measure/src")
from ontofactory.pdd.spec import load_spec
from ontofactory.pdd.verify import verify


def measure(name, variant, method, exec_ns):
    if sys.platform != "linux" or (os.getuid(), os.getgid()) != (65534, 65534):
        raise RuntimeError("expected the nonroot Linux cell")
    case = Path(__file__).parent / name
    spec = load_spec(case / "contracts.py", root=case / "mutant" if variant == "mutant" else case)
    cap = signature(verify).parameters["max_exhaustive"].default
    sampling = {"examples": 2000, "seed": 0} if method == "sampled" else {}
    error = result = None
    cpu_start = time.process_time_ns()
    start = time.monotonic_ns()
    try:
        # No callable override, cap override, alternative verifier or host-side target import.
        result = verify(spec, method=method, **sampling)
    except ValueError as exc:
        error = exc
    wall_s = (time.monotonic_ns() - start) / 1e9
    cpu_s = (time.process_time_ns() - cpu_start) / 1e9
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    data = dict(target=spec.target, domain=spec.describe_domain(), domain_size=spec.finite_size,
                max_exhaustive=cap, examples=sampling.get("examples"), seed=sampling.get("seed"),
                wall_s=wall_s, cpu_s=cpu_s, peak_rss_kib=peak, startup_wall_s=(start - exec_ns) / 1e9,
                python_version=sys.version.split()[0])
    if error is not None:
        if not (name == "natural" and variant == "valid" and method == "exhaustive" and cap == 2_000_000
                and str(error) == "exhaustive needs declared finite domains of <= 2000000 inputs, got 2000001 inputs"):
            raise error
        return dict(data, status="refused", method=method, inputs_checked=0, inputs_skipped=0,
                    clauses=[], counterexample=None, detail=str(error))

    clauses = result.clause_results
    statuses = {c.status for c in clauses}
    positive = "proved" if result.method_used == "exhaustive" else "checked"
    if (not statuses or not statuses <= {positive, "refuted"}
            or [c.clause for c in clauses] != [c.id for c in spec.ensures_clauses]):
        raise RuntimeError(f"incomplete verifier evidence: {clauses!r}")
    refuted = next((c for c in clauses if c.status == "refuted"), None)
    return dict(data, status=refuted.status if refuted else positive, method=result.method_used,
                inputs_checked=result.inputs_checked, inputs_skipped=result.inputs_skipped,
                clauses=[asdict(c) for c in clauses], counterexample=refuted.counterexample if refuted else None,
                detail="")


if __name__ == "__main__":
    print(json.dumps(measure(*sys.argv[1:4], int(sys.argv[4])), allow_nan=False))
