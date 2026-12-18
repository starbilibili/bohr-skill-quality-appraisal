"""Typed statistical evidence and per-study reconciliation for offline replay."""

# BEGIN PORTABLE
from decimal import Decimal, InvalidOperation, getcontext
from functools import lru_cache
from itertools import chain
import re, unicodedata

getcontext().prec = 28
_ALPHA = Decimal("0.05")
_RATIO = "OR|AOR|COR|UOR|RR|ARR|HR|AHR|IRR|AIRR"
_DIFF = "MD|WMD|SMD|RD"
_NULL = {name.lower(): Decimal(1) for name in _RATIO.split("|")}
_NULL.update({name.lower(): Decimal(0) for name in _DIFF.split("|")})

# Keep every translation one character wide so quotes retain source offsets.
_TRANSLATE = str.maketrans({
    **dict.fromkeys("−‐‑‒–—―", "-"),
    "＜": "<", "＞": ">", "＝": "=", "：": ":", "，": ",",
    "（": "(", "）": ")", "［": "[", "］": "]", "～": "~", "µ": "μ",
})
_OPERATORS = {"≤": "<=", "≥": ">="}

# Base unit -> exact scale -> accepted, case-sensitive spellings.
_SCALES = {
    "J": {"1": "J", "1000": "kJ", "1000000": "MJ", "0.001": "mJ",
          "4.184": "cal", "4184": "kcal"},
    "mg/L": {"1": "mg/L ug/mL µg/mL mcg/mL", "1000": "mg/mL g/L",
             "0.001": "ug/L µg/L mcg/L ng/mL", "0.000001": "pg/mL",
             "10": "mg/dL", "10000": "g/dL"},
    "umol/L": {"1": "umol/L µmol/L uM µM", "1000": "mmol/L mM",
               "1000000": "mol/L M", "0.001": "nmol/L nM", "0.000001": "pmol/L pM"},
    "mg": {"1000000": "kg", "1000": "g", "1": "mg", "0.001": "ug µg mcg",
           "0.000001": "ng"},
    "mL": {"1000": "L", "100": "dL", "1": "mL", "0.001": "uL µL"},
}
_UNITS = {
    unicodedata.normalize("NFKC", unit): (base, Decimal(scale))
    for base, scales in _SCALES.items()
    for scale, names in scales.items()
    for unit in names.split()
}
_UNIT = "|".join(map(re.escape, sorted(_UNITS, key=len, reverse=True)))
_STOP_NAMES = set(_NULL) | {
    "p", "n", "p_value", "ci", "id", "study_id", "canonical_work_id", "doi",
    "year", "page", "metric", "value", "unit", "units", "table", "figure",
    "mean", "sd", "se", "median", "min", "max", "and", "or", "to", "in",
}
_NUMBER = r"[+-]?(?:\d*\.\d+|\d+)(?!\d|\.\d)"
_TOKEN = re.compile(
    rf"(?<![A-Za-z0-9_])(?:"
    rf"(?:(?P<label>(?i:{_RATIO}|{_DIFF}))\s*[:=]\s*"
    rf"|(?P<bare>{_RATIO}|{_DIFF})\s+)(?P<estimate>{_NUMBER})"
    # source_rows serializes a column named p and a cell "<0.05" as "p=<0.05".
    rf"|(?i:p(?:[_-]|\s+)value|p)\s*(?:=\s*(?=[<>≤≥]))?"
    rf"(?P<op><=|>=|[<>≤≥=:])\s*(?P<p>{_NUMBER})"
    rf"|\b[nN]\s*[:=]\s*(?P<n>\d+(?:\.\d+)?)(?!\d|\.\d)"
    rf"|(?P<name>[A-Za-z][A-Za-z0-9_]*)[ \t]*(?P<sep>[:=|])[ \t]*"
    rf"(?P<amount>{_NUMBER})[ \t]*(?P<unit>{_UNIT})(?![\w/])"
    rf")"
)
_CI = re.compile(
    rf"\s*(?:,\s*)?(?:[(\[]\s*)?(?:(?:\d+(?:\.\d+)?\s*%\s*)?CI\s*"
    rf"(?:[:=]\s*)?(?:[(\[]\s*)?)?"
    rf"(?P<low>{_NUMBER})\s*(?:-|to|,|~|至)\s*(?P<high>{_NUMBER})(?:\s*[\])])?",
    re.I,
)
_CLAUSE = re.compile(r"[。;；!?！？]|\.(?!\d)|,\s*(?:while|whereas|however|but)\b|[但而]", re.I)
_SIGNIFICANCE = re.compile(r"\b(?:in)?significant\b|显著|(?:有|无)统计学意义", re.I)
_NEGATIVE = re.compile(r"\b(?:no|not|never|without|lack of|non)\b|无|未见|未达|不|非|没有", re.I)
_WINDOW_END = re.compile(r"[.。;；!?！？][ \t]*\n")
_PAGE_BRIDGE = re.compile(r"[=:]\s*\n\s*[.0-9]")
_QUICK_STAT = re.compile(r"(?:[:=|：＝]\s*[+\-−‐‑‒–—―.\d<>≤≥＜＞]|[<>≤≥＜＞]\s*[+\-−‐‑‒–—―.\d]|\b(?:OR|AOR|COR|UOR|RR|ARR|HR|AHR|IRR|AIRR|MD|WMD|SMD|RD)\b)", re.I)
_PRIMARY = re.compile(r"primary (?:outcome|endpoint)|主要终点", re.I)


@lru_cache(maxsize=16)
def _negation_pattern(pattern):
    # The taxonomy is supplied at runtime and may vary between snapshots.
    if isinstance(pattern, re.Pattern):
        return pattern
    return re.compile(pattern, re.I) if pattern else None


def _claims(clause, negation):
    previous = 0
    for hit in _SIGNIFICANCE.finditer(clause):
        prefix = clause[max(previous, hit.start() - 32):hit.start()]
        negative = (hit[0].lower() in ("insignificant", "无统计学意义")
                    or _NEGATIVE.search(prefix) or (negation and negation.search(prefix)))
        yield hit.start(), not negative
        previous = hit.end()


def _probability(op, value):
    if (value < 0 or value > 1 or (op == "<" and value == 0)
            or (op == ">" and value == 1)):
        return None, "outside probability range"
    if op in ("=", ":"):
        return (None if value == _ALPHA else value < _ALPHA), None
    if op in ("<", "<=") and value <= _ALPHA:
        return True, None
    if op in (">", ">=") and value >= _ALPHA:
        return False, None
    return None, None


def _measurement(match, clause, original, anchor, table):
    """Return a JSON-safe entry. Keep Decimal values until the serialization boundary."""
    end = match.end()
    entry = dict(anchor=anchor, table=table)
    if match["amount"]:
        name = match["name"].lower()
        if name in _STOP_NAMES:
            return None
        unit = original[slice(*match.span("unit"))]
        base, scale = _UNITS[unicodedata.normalize("NFKC", unit)]
        value = Decimal(match["amount"])
        entry.update(metric=name, unit=unit, dimension=base, canonical_value=str(value * scale),
                     table=table or match["sep"] == "|")
    elif match["n"]:
        value = Decimal(match["n"])
        entry.update(metric="n")
    elif match["p"]:
        op = _OPERATORS.get(match["op"], match["op"])
        value = Decimal(match["p"])
        sig, error = _probability(op, value)
        entry.update(metric="p", op=op, p_sig=sig)
        if error:
            entry["error"] = error
    else:
        metric = (match["label"] or match["bare"]).lower()
        null = _NULL[metric]
        raw = match["estimate"]
        ci = _CI.match(clause, end)
        if match["bare"] and null == 1 and not ci and "." not in raw and not raw.startswith("-"):
            return None
        value = Decimal(raw)
        entry.update(metric=metric, null=str(null))
        if ci:
            low, high = Decimal(ci["low"]), Decimal(ci["high"])
            end = ci.end()
            entry.update(ci_low=str(low), ci_high=str(high), ci_sig=not (low <= null <= high))
            if low > high:
                entry["error"] = "inverted confidence interval"
            elif not low <= value <= high:
                entry["error"] = "estimate outside confidence interval"
    entry.update(value=str(value), quote=original[match.start():end])
    return entry


def _extract(text, anchor, table, negation, last_line=-1):
    normalized = text.translate(_TRANSLATE)
    start = 0
    # Both cursors only advance. A newline can be a soft wrap within a clause.
    boundaries = (m.end() for m in _CLAUSE.finditer(normalized))
    for end in chain(boundaries, (len(text),)):
        if end > last_line:
            clause = normalized[start:end]
            original = text[start:end]
            claims = _claims(clause, negation)
            before, after = None, next(claims, None)
            for match in _TOKEN.finditer(clause):
                if start + match.end() <= last_line:
                    continue
                entry = _measurement(match, clause, original, anchor, table)
                if entry is None:
                    continue
                if "ci_sig" in entry or "p_sig" in entry:
                    while after and after[0] < match.start():
                        before, after = after, next(claims, None)
                    nearest = before
                    if after and (not before or after[0] - match.end() < match.start() - before[0]):
                        nearest = after
                    entry["claimed_sig"] = nearest[1] if nearest else None
                yield entry
        start = end


def extract_typed_measurements(text, anchor="", *, table=False, is_md_table=False):
    return list(_extract(text, anchor, table or is_md_table, None))


def _bounds(entry):
    """Order open endpoints just inside their limits for exact intersection tests."""
    value = Decimal(entry["value"])
    point = (value, 0)
    op = entry.get("op")
    if op in ("<", "<="):
        return (Decimal(0), 0), (value, -1 if op == "<" else 0)
    if op in (">", ">="):
        return (value, 1 if op == ">" else 0), (Decimal(1), 0)
    return point, point


def _reconcile(entries, primary_anchors, conflicts):
    # For exact table cells, retain exact observations and the union of
    # one-sided bounds. For one-sided cells only the outer extrema matter.
    exact = set()
    upper = lower = left = right = None
    primary_low = primary_high = None
    first = None
    for entry in entries:
        if entry["table"]:
            continue
        first = first or entry
        lo, hi = _bounds(entry)
        left = min(left, lo) if left else lo
        right = max(right, hi) if right else hi
        if entry.get("op") in ("<", "<="):
            upper = max(upper, hi) if upper else hi
        elif entry.get("op") in (">", ">="):
            lower = min(lower, lo) if lower else lo
        else:
            exact.add(lo)
        if entry["anchor"] in primary_anchors:
            if not primary_low or lo > primary_low[0]:
                primary_low = lo, entry
            if not primary_high or hi < primary_high[0]:
                primary_high = hi, entry
    if first is None:
        return False
    if primary_low and primary_low[0] > primary_high[0]:
        conflicts.append([primary_high[1], primary_low[1]])
    matched = False
    for entry in entries:
        if not entry["table"]:
            continue
        lo, hi = _bounds(entry)
        if lo == hi:
            agrees = lo in exact or (upper and lo <= upper) or (lower and lo >= lower)
        else:
            agrees = lo <= right and hi >= left
        if agrees:
            matched = True
        else:
            conflicts.append([entry, first])
    return matched


def audit_numeric_semantics(rows, negation):
    """Audit rows from one study, retaining original anchors for checkpoint evidence."""
    row_by_anchor = {row["anchor"]: row for row in rows}
    primary = {key for key, row in row_by_anchor.items() if _PRIMARY.search(row["text"])}
    windows = {}
    for row in rows:
        if row.get("same_page") and not _WINDOW_END.search(row["text"]):
            key = row["last_line"]
            if key not in windows or len(row["text"]) > len(windows[key]["text"]):
                windows[key] = row

    pattern = _negation_pattern(negation)
    measurements, conflicts = [], []
    stats, quantities = {}, {}
    matched = False
    for row in rows:
        if row.get("same_page"):
            continue
        row = windows.get(row["anchor"], row)
        text = row["text"]
        if row.get("cross_page") and not _PAGE_BRIDGE.search(text):
            continue
        if not _QUICK_STAT.search(text):
            continue
        last_line = text.rfind("\n") if row.get("same_page") else -1
        table = bool(row.get("table") or row.get("is_md_table"))
        for entry in _extract(text, row["anchor"], table, pattern, last_line):
            measurements.append(entry)
            metric = entry["metric"]
            if "dimension" in entry:
                key = metric, entry["dimension"]
                other = quantities.setdefault(key, entry)
                if Decimal(entry["canonical_value"]) != Decimal(other["canonical_value"]):
                    conflicts.append([entry, other])
                elif entry["table"] != other["table"]:
                    matched = True
                continue

            reason = entry.get("error")
            sig = entry.get("ci_sig", entry.get("p_sig"))
            claim = entry.get("claimed_sig")
            if not reason and sig is not None and claim is not None and sig != claim:
                reason = "significance contradicts reported statistic"
            if reason:
                conflicts.append([entry, dict(anchor=entry["anchor"], quote=entry["quote"],
                                              reason=reason)])
            if "error" not in entry:
                stats.setdefault(metric, []).append(entry)

    for entries in stats.values():
        matched |= _reconcile(entries, primary, conflicts)
    status = ("conflict" if conflicts else "matched" if matched else
              "reported_only" if measurements else "not_reported")
    return dict(status=status, measurements=measurements, conflicts=conflicts)


# END PORTABLE
