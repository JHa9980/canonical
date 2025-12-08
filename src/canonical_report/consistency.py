"""Deterministic consistency checks across extracted section payloads."""

from __future__ import annotations

from collections import Counter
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


def _str_norm(s: str) -> str:
    return s.strip().lower()


def _dict_items_match(a: dict, b: dict) -> bool:
    """Check if two ingredient/spec dicts likely refer to same item using shared identifiers."""
    keys = ["CAS_NO", "원료코드_내부", "원료명_영문", "원료명_국문", "원료표준명_영문"]

    def candidates(d: dict):
        vals = []
        for k in keys:
            if k in d:
                vals.append(d[k])
        # also inspect nested '규격' dict for identifiers
        if isinstance(d.get("규격"), dict):
            for k in keys:
                if k in d["규격"]:
                    vals.append(d["규격"][k])
        # names
        for name_key in ["원료규격서목록", "규격", "원료명", "이름", "원료표준명_영문"]:
            if name_key in d and isinstance(d[name_key], str):
                vals.append(d[name_key])
        return vals

    cand_a, cand_b = candidates(a), candidates(b)
    for va in cand_a:
        for vb in cand_b:
            if va and vb and _hashable(va) == _hashable(vb):
                return True
            if isinstance(va, str) and isinstance(vb, str):
                na, nb = _str_norm(va), _str_norm(vb)
                if na in nb or nb in na:
                    return True
    return False


def _list_partial_match(a: list, b: list) -> bool:
    # strings: allow substring containment
    if all(isinstance(x, str) for x in a + b):
        small, large = (a, b) if len(a) <= len(b) else (b, a)
        for s in small:
            ns = _str_norm(s)
            if not any(ns == _str_norm(l) or ns in _str_norm(l) or _str_norm(l) in ns for l in large):
                return False
        return True
    # dicts: match by identifier overlap
    if all(isinstance(x, dict) for x in a + b):
        small, large = (a, b) if len(a) <= len(b) else (b, a)
        for d in small:
            if not any(_dict_items_match(d, ld) for ld in large):
                return False
        return True
    return False


def _is_partial_match(a, b) -> bool:
    """Return True if one value is a subset/less-informative version of the other."""
    # dict: all keys/values in smaller dict match larger dict
    if isinstance(a, dict) and isinstance(b, dict):
        if len(a) == len(b):
            return False
        small, large = (a, b) if len(a) <= len(b) else (b, a)
        for k, v in small.items():
            if k not in large or _hashable(large[k]) != _hashable(v):
                return False
        return True
    # list of scalars/strings: check subset
    if isinstance(a, list) and isinstance(b, list):
        if len(a) == len(b):
            return False
        return _list_partial_match(a, b)
    return False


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
        values = [v for v in per_source.values() if v is not None]
        if not values:
            continue
        numeric_values = [_as_number(v) for v in values]
        numeric_values = [v for v in numeric_values if v is not None]
        mismatch = False
        partial_only = False
        if numeric_values and len(numeric_values) == len(values):
            base = numeric_values[0]
            tol = tolerance.get(field, 0.0)
            for v in numeric_values[1:]:
                if abs(v - base) > tol:
                    mismatch = True
                    break
        else:
            # Skip ingredient list diff to allow language/ordering differences
            if field in ("ingredient_list", "원재료명_목록"):
                mismatch = False
            elif field in ("product_name_ko", "제품명_국문"):
                mismatch = False
            else:
                hashed = [_hashable(v) for v in values]
                first = hashed[0]
                if any(h != first for h in hashed[1:]):
                    mismatch = True
                    # check partial match case (info amount difference)
                    for i in range(len(values)):
                        for j in range(i + 1, len(values)):
                            if _is_partial_match(values[i], values[j]):
                                partial_only = True
                                mismatch = False
                                break
                        if partial_only:
                            break

        if mismatch:
            suggested = _resolve_suggested_value(per_source, priority_list)
            diffs.append(
                ConsistencyDiff(
                    field=field,
                    values=per_source,
                    unit_mismatch=False,
                    suggested_value=suggested,
                    rationale=_rationale(per_source, suggested, priority_list),
                )
            )

    status = "CONSISTENT" if not diffs else "INCONSISTENT"
    return ConsistencyResult(status=status, diffs=diffs)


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
        canonical_fields[field] = canonical_value
        provenance[field] = prov_list
    return CanonicalRecord(
        schema_version=schema_version,
        fields=canonical_fields,
        provenance=provenance,
        resolution_policy="single_or_consensus",
    )
