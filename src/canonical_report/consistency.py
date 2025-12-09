"""Deterministic consistency checks across extracted section payloads."""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional

from .models import CanonicalRecord, ConsistencyDiff, ConsistencyResult


def _as_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _hashable(value):
    """Convert unhashable (list/dict) to a stable, comparable form."""
    if isinstance(value, list):
        return tuple(_hashable(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _hashable(v)) for k, v in value.items()))
    return value


def _is_effective_value(value) -> bool:
    """Return False for None/empty or structures that only contain None."""
    if value is None:
        return False
    if isinstance(value, list):
        if not value:
            return False
        return any(_is_effective_value(v) for v in value)
    if isinstance(value, dict):
        if not value:
            return False
        return any(_is_effective_value(v) for v in value.values())
    return True


def compare_records(
    records: Dict[str, Dict[str, object]],
    tolerance: Optional[Dict[str, float]] = None,
    priority: Optional[Iterable[str]] = None,
) -> ConsistencyResult:
    tolerance = tolerance or {}
    priority_list = list(priority) if priority else []
    diffs: List[ConsistencyDiff] = []
    fields = set()
    for rec in records.values():
        fields.update(rec.keys())

    for field in sorted(fields):
        per_source = {source: rec.get(field) for source, rec in records.items()}
        values = [v for v in per_source.values() if _is_effective_value(v)]
        if len(values) < 2:
            continue

        mismatch = _values_mismatch(field, values, tolerance)

        if mismatch:
            filtered_values = _diff_only(per_source)
            suggested = _resolve_suggested_value(filtered_values, priority_list)
            diffs.append(
                ConsistencyDiff(
                    field=field,
                    values=filtered_values,
                    unit_mismatch=False,
                    suggested_value=suggested,
                    rationale=_rationale(per_source, suggested, priority_list),
                )
            )

    status = "CONSISTENT" if not diffs else "INCONSISTENT"
    return ConsistencyResult(status=status, diffs=diffs)


def _values_mismatch(field: str, values: List[object], tolerance: Dict[str, float]) -> bool:
    numeric_values = [_as_number(v) for v in values]
    numeric_values = [v for v in numeric_values if v is not None]
    if numeric_values and len(numeric_values) == len(values):
        base = numeric_values[0]
        tol = tolerance.get(field, 0.0)
        return any(abs(v - base) > tol for v in numeric_values[1:])

    # dict -> compare key-by-key recursively
    if all(isinstance(v, dict) for v in values):
        keys = set().union(*[v.keys() for v in values])
        for k in keys:
            sub_vals = [v.get(k) for v in values]
            # if any mismatch at this sub-key, flag
            if _values_mismatch(f"{field}.{k}", sub_vals, tolerance):
                return True
        return False

    # list-of-dict -> compare as multiset of rows (order/ids agnostic)
    if all(isinstance(v, list) for v in values) and all(isinstance(x, dict) for v in values for x in v):
        import collections

        def row_counter(lst):
            c = collections.Counter()
            for item in lst:
                c[_hashable(item)] += 1
            return c

        counters = [row_counter(v) for v in values]
        base = counters[0]
        for other in counters[1:]:
            if other != base:
                return True
        return False

    # fallback: hash equality
    hashed = [_hashable(v) for v in values]
    return any(h != hashed[0] for h in hashed[1:])


def _resolve_suggested_value(per_source: Dict[str, object], priority: List[str]):
    for src in priority:
        if per_source.get(src) is not None:
            return per_source[src]
    counts: Dict[object, List[object]] = {}
    for v in per_source.values():
        if v is None:
            continue
        hv = _hashable(v)
        if hv not in counts:
            counts[hv] = [v, 0]  # [original_value, count]
        counts[hv][1] += 1
    if counts:
        # pick the hash with max count; retain original value
        hv, (orig, _) = max(counts.items(), key=lambda item: item[1][1])
        return orig
    return None


def _resolve_numeric_value(per_source_numeric: Dict[str, float], priority: List[str]):
    for src in priority:
        if src in per_source_numeric:
            return per_source_numeric[src]
    if per_source_numeric:
        # 다수결 (동일 값이 가장 많은 수)
        counts: Dict[float, int] = {}
        for v in per_source_numeric.values():
            counts[v] = counts.get(v, 0) + 1
        return max(counts.items(), key=lambda x: x[1])[0]
    return None


def _rationale(per_source: Dict[str, object], suggested, priority: List[str]) -> str:
    if suggested is None:
        return "No suggested value; all sources missing."
    for src in priority:
        if per_source.get(src) == suggested:
            return f"Chose value from priority source '{src}'."
    return "Chose majority/most frequent value across sources."


def canonicalize(
    records: Dict[str, Dict[str, object]],
    schema_version: str,
    priority: Optional[Iterable[str]] = None,
    tolerance: Optional[Dict[str, float]] = None,
    provenance_map: Optional[Dict[str, Dict[str, List[str]]]] = None,
) -> CanonicalRecord:
    priority_list = list(priority) if priority else []
    tolerance = tolerance or {}
    provenance_map = provenance_map or {}
    canonical_fields: Dict[str, object] = {}
    provenance: Dict[str, List[str]] = {}
    resolution_policy = "single_or_consensus"
    for field in set().union(*records.values()):
        per_source = {src: rec.get(field) for src, rec in records.items()}
        values = [v for v in per_source.values() if v is not None]
        canonical_value = None
        prov_list: List[str] = []
        if values:
            numeric_values = [_as_number(v) for v in values]
            numeric_values = [v for v in numeric_values if v is not None]
            consistent = True
            if len(values) == 1:
                # 단일 소스 값은 정합성 비교 없이 채택
                canonical_value = values[0]
            else:
                if numeric_values and len(numeric_values) == len(values):
                    base = numeric_values[0]
                    tol = tolerance.get(field, 0.0)
                    for v in numeric_values[1:]:
                        if abs(v - base) > tol:
                            consistent = False
                            break
                    if consistent:
                        canonical_value = base
                else:
                    hashed = [_hashable(v) for v in values]
                    first = hashed[0]
                    if any(h != first for h in hashed[1:]):
                        consistent = False
                    else:
                        canonical_value = values[0]
            if consistent:
                prov_list = [
                    prov
                    for src, value in per_source.items()
                    if value is not None and _hashable(value) == _hashable(canonical_value)
                    for prov in (
                        provenance_map.get(src, {}).get(field, []) or [f"{src}:{field}"]
                    )
                ]
            else:
                # best-effort: choose suggested value (priority -> majority) even if inconsistent
                suggested = _resolve_suggested_value(per_source, priority_list)
                if suggested is not None:
                    canonical_value = suggested
                    resolution_policy = "best_effort"
                    prov_list = [
                        prov
                        for src, value in per_source.items()
                        if value is not None and _hashable(value) == _hashable(canonical_value)
                        for prov in (
                            provenance_map.get(src, {}).get(field, []) or [f"{src}:{field}"]
                        )
                    ]
        canonical_fields[field] = canonical_value
        provenance[field] = prov_list
    return CanonicalRecord(
        schema_version=schema_version,
        fields=canonical_fields,
        provenance=provenance,
        resolution_policy=resolution_policy,
    )


def _diff_only(per_source: Dict[str, object]) -> Dict[str, object]:
    """
    Keep only differing parts (sub-keys or differing rows) to reduce noise in diff output.
    """
    eff = {s: v for s, v in per_source.items() if _is_effective_value(v)}
    vals = list(eff.values())
    if not vals:
        return eff

    # dict: include only keys that differ
    if all(isinstance(v, dict) for v in vals):
        keys = set().union(*[v.keys() for v in vals])
        differing = []
        for k in keys:
            sub = [v.get(k) for v in vals]
            if _values_mismatch(k, sub, {}):
                differing.append(k)
        slim = {}
        for src, v in eff.items():
            slim[src] = {k: v.get(k) for k in differing}
        return slim

    # list-of-dict: keep only rows whose presence/count differs across sources; trim to differing keys
    if all(isinstance(v, list) for v in vals) and all(isinstance(x, dict) for v in vals for x in v):
        from collections import Counter

        def row_hash(row):
            return _hashable(row)

        counters = {src: Counter(row_hash(r) for r in lst) for src, lst in eff.items()}
        all_hashes = set().union(*[c.keys() for c in counters.values()])

        differing_hashes = []
        for h in all_hashes:
            counts = [c.get(h, 0) for c in counters.values()]
            # if counts differ across sources (including presence/absence), keep
            if len(set(counts)) > 1:
                differing_hashes.append(h)

        # try to detect identifier key to align rows
        all_rows = [r for lst in vals for r in lst]
        common_keys = set(all_rows[0].keys()) if all_rows else set()
        for r in all_rows[1:]:
            common_keys &= set(r.keys())

        def choose_id_key():
            best_key = None
            best_overlap = 0
            for k in common_keys:
                overlap = None
                unique_ok = True
                for lst in vals:
                    seen_raw = [row.get(k) for row in lst if row.get(k) not in (None, "")]
                    seen = []
                    for v in seen_raw:
                        try:
                            hv = _hashable(v)
                        except Exception:
                            hv = None
                        if hv is None:
                            continue
                        seen.append(hv)
                    if len(seen) != len(set(seen)):
                        unique_ok = False
                        break
                    overlap = overlap & set(seen) if overlap is not None else set(seen)
                if not unique_ok or not overlap:
                    continue
                if len(overlap) > best_overlap:
                    best_overlap = len(overlap)
                    best_key = k
            return best_key

        id_key = choose_id_key()

        if id_key:
            maps = {src: {row[id_key]: row for row in lst if row.get(id_key) not in (None, "")} for src, lst in eff.items()}
            ids = set().union(*[m.keys() for m in maps.values()])
            slim = {}
            for ident in ids:
                rows = {src: m[ident] for src, m in maps.items() if ident in m}
                if len(rows) < 2:
                    continue
                keys = set().union(*[r.keys() for r in rows.values()])
                differing_keys = []
                for k in keys:
                    sub = [r.get(k) for r in rows.values()]
                    if _values_mismatch(f"{id_key}.{k}", sub, {}):
                        differing_keys.append(k)
                if differing_keys:
                    for src, row in rows.items():
                        trimmed = {k: row.get(k) for k in differing_keys}
                        trimmed[id_key] = ident
                        slim.setdefault(src, []).append(trimmed)
            return slim if slim else eff

        # no id: keep differing hashes and trim to differing keys across kept rows
        kept_rows = {src: [r for r in lst if row_hash(r) in differing_hashes] for src, lst in eff.items()}
        all_kept = [r for lst in kept_rows.values() for r in lst]
        if not all_kept:
            return eff
        keys = set().union(*[r.keys() for r in all_kept])
        differing_keys = []
        for k in keys:
            sub = [r.get(k) for r in all_kept]
            if _values_mismatch(f"row.{k}", sub, {}):
                differing_keys.append(k)
        slim = {}
        for src, lst in kept_rows.items():
            trimmed_rows = []
            for r in lst:
                tr = {k: r.get(k) for k in differing_keys}
                trimmed_rows.append(tr)
            if trimmed_rows:
                slim[src] = trimmed_rows
        return slim if slim else eff

    return eff
