"""Pure small-sample navigation timing diagnostic for the synthetic QA harness."""
import math


_NAVIGATION_DIAGNOSTIC_SECONDS = 0.1


def _navigation_diagnostic(records):
    """Small-sample nearest-rank p95, a diagnostic rather than a release gate."""
    result = {}
    for method in ("pointer", "keyboard"):
        values = sorted(action["click_to_usable_editor_seconds"]
                        for record in records
                        for action in record["interactions"]["navigation_pairs"][method])
        if not values:
            result[method] = {"samples": 0, "p95_seconds": None, "within_target": None}
            continue
        percentile = values[math.ceil(.95 * len(values)) - 1]
        result[method] = {"samples": len(values), "p95_seconds": percentile,
                          "within_target": percentile <= _NAVIGATION_DIAGNOSTIC_SECONDS}
    return {"target_seconds": _NAVIGATION_DIAGNOSTIC_SECONDS,
            "qualification": "diagnostic only; a small synthetic sample does not establish hosted performance",
            "methods": result}

