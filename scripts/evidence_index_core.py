"""Portable corpus index. Study assignments are overlaid at read time."""

import json
import math
import os
import re
import tempfile
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path


HEADER_FOOTER_HINT = re.compile(
    r"\b(?:page\s+#\s+of\s+#|confidential|copyright|issn|running\s+(?:header|footer)"
    r"|journal\s+of\b|page\s+#\s+(?:header|footer))|\|\s*page\s+#|©"
    r"|^\s*(?:page\s+#(?:\s+of\s+#)?|[-–—]?\s*#\s*[-–—]?|第\s*#\s*页)\s*$", re.I
)
CONTENT_PROTECT = re.compile(
    r"^\s*(?:#|\\(?:sub)*section\b)|[-‐‑]\s*$"
    r"|\b(?:(?:HR|RR|OR|MD|SMD|p)\s*=|95\s*%\s*CI\b|paragraph\b|outcome\b"
    r"|conceal|double.?blind|random(?:ized|isation|ization)?\b|dropouts?\b)"
    r"|^(?:references|bibliography|works cited|参考文献)[:：]?$", re.I
)


def strip_pdf_headers_footers(pages):
    """Count signatures separately at each edge and depth, once per page."""
    count = len(pages)
    if count < 2:
        return pages, []
    threshold = 2 if count <= 4 else max(3, math.ceil(count / 2))
    edges = [[i for i, line in enumerate(lines) if line.strip()] for _, lines in pages]
    removed = [dict() for _ in pages]
    for side, direction in (("header", 1), ("footer", -1)):
        eligible = range(count)
        for depth in (0, 1):
            candidates = {}
            signatures, exact = Counter(), Counter()
            for j in eligible:
                if len(edges[j]) <= depth:
                    continue
                i = edges[j][depth if direction == 1 else -1-depth]
                line = pages[j][1][i].strip()
                if len(line) > 120 or CONTENT_PROTECT.search(line):
                    continue
                sig = re.sub(r"\d+", "#", line.casefold())
                hint = bool(HEADER_FOOTER_HINT.search(sig))
                if (depth or count == 2 or len(line) > 100) and not hint:
                    continue
                if count == 2 and len(line) > 100:
                    continue
                signatures[sig] += 1
                exact[line] += 1
                candidates[j] = (i, line, sig, hint)
            eligible = []
            for j, (i, line, sig, hint) in candidates.items():
                if signatures[sig] >= threshold and (count > 4 or hint or exact[line] >= 2):
                    removed[j].setdefault(i, side)
                    eligible.append(j)
    cleaned, records = [], []
    for (page, lines), dropped in zip(pages, removed):
        cleaned.append((page, [s for i, s in enumerate(lines) if i not in dropped]))
        for i in sorted(dropped):
            records.append(dict(page=page, line=i + 1, kind=dropped[i], text=lines[i]))
    return cleaned, records


_TERM_RE = re.compile(r"[a-z0-9]{2,}")
_CJK_RE = re.compile(r"[\u3400-\u9fff]+")
_HYPHEN_BREAK_RE = re.compile(r"(?<=\w)[-‐‑]\s*\n\s*(?=\w)")
_DASH_RE = re.compile(r"[‐‑‒–—―−]")


def bridge_hyphenated_text(text):
    if text.isascii():
        if "-" in text and "\n" in text:
            return _HYPHEN_BREAK_RE.sub("", text)
        return text
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    if "\n" in text:
        text = _HYPHEN_BREAK_RE.sub("", text)
    return _DASH_RE.sub("-", text)


def _bigrams(word):
    return {word[i:i + 2] for i in range(len(word) - 1)}


def _terms(text):
    words = set(_TERM_RE.findall(text.lower()))
    if not text.isascii():
        for word in _CJK_RE.findall(text):
            words.add(word)
            words.update(_bigrams(word))
    return words


def _page(number):
    return dict(page=number, line_range=[0, 0], block_anchors=[], stripped_headers_footers=[])


def _anchor(block, idx):
    return dict(
        idx=idx, asset_id=block["asset_id"], page=block.get("page"),
        start=block.get("start"), end=block.get("end"), section=block.get("section", ""),
        in_references=block.get("in_references", False), code=block.get("code", False),
        same_page=block.get("same_page", False), cross_page=block.get("cross_page", False),
        table=idx is None, study_ids=[],
    )


# Control records and attachment columns can contain local paths as source text.
_LOCAL_PATH = re.compile(
    r"""(?<![\w/])(?:/(?:tmp|var/tmp|private/(?:tmp|local)|personal|Users|home)/|[A-Za-z]:[\\/])[^"'\s,|<>]*"""
)


def _portable(value):
    return _LOCAL_PATH.sub("[local path]", value) if isinstance(value, str) else value


def _index_table(table, number, anchors):
    aid = table["asset_id"]
    tid = f"{aid}:table{number}"
    headers, *cells = ([_portable(v) for v in row] for row in table["rows"])
    mapping = {}
    for k, row in enumerate(cells, 2):
        key = f"[{tid}:r{k}]"
        values = {str(h).strip().lower(): str(v).strip() for h, v in zip(headers, row)}
        sid = values.get("study_id") or values.get("canonical_work_id", "")
        mapping[key] = dict(
            study_id=sid, doi=values.get("doi", "").lower(),
            row_text=" | ".join(f"{h}={v}" for h, v in values.items()),
        )
        anchors[key] = _anchor(dict(asset_id=aid, section=tid, start=k, end=k), None)
    return dict(table_id=tid, asset_id=aid, name=_portable(table["name"]), headers=headers,
                row_count=len(cells), cells=cells, row_study_map=mapping)


def build_evidence_index(inventory, blocks, tables, page_numbers=None, stripped=None):
    """Index the in-memory chunk stream without rereading any source file."""
    assets = {
        a["asset_id"]: dict(asset_id=a["asset_id"], relpath=_portable(a["relpath"]),
                            role=a["role"], status=a["status"],
                            issues=[_portable(s) for s in a.get("issues", [])])
        for a in inventory["assets"]
    }
    pages = {aid: {str(n): _page(n) for n in numbers}
             for aid, numbers in (page_numbers or {}).items()}
    for aid, records in (stripped or {}).items():
        for record in records:
            removed = pages[aid][str(record["page"])]["stripped_headers_footers"]
            removed.append(dict(record, text=_portable(record["text"])))
    indexed, anchors = [], {}
    postings, lexicon = defaultdict(list), defaultdict(list)
    counts, references = Counter(), Counter()
    for idx, row in enumerate(blocks):
        counts[row["asset_id"]] += 1
        if row["in_references"]:
            references[row["asset_id"]] += 1
        block = dict(row, text=_portable(row["text"]), section=_portable(row["section"]),
                     same_page=row.get("same_page", False),
                     cross_page=row.get("cross_page", False))
        indexed.append(block)
        key = block["anchor"]
        anchors[key] = _anchor(block, idx)
        doc = pages.setdefault(row["asset_id"], {})
        number = str(row["page"])
        if number not in doc:
            doc[number] = _page(row["page"])
        page = doc[number]
        page["block_anchors"].append(key)
        lo, hi = page["line_range"]
        page["line_range"] = [min(lo or row["start"], row["start"]), max(hi, row["end"])]
        text = bridge_hyphenated_text(block["text"])
        if text != block["text"]:
            block["bridged_text"] = text
        for word in _terms(text):
            postings[word].append(idx)
    # A character pair leads to a short list of possible superstrings.
    for word in sorted(postings):
        if word.isascii() and len(word) > 2:
            for pair in _bigrams(word):
                lexicon[pair].append(word)
    index = dict(
        schema_version="1.0", studies={}, study_to_assets={}, asset_to_studies={},
        assets=assets, pages=pages, blocks=indexed, anchor_map=anchors,
        tables=[_index_table(t, j, anchors) for j, t in enumerate(tables, 1)],
        inverted_terms=dict(postings), substring_terms=dict(lexicon),
        block_counts=dict(counts), reference_counts=dict(references),
    )
    _assign(index, inventory.get("study_design_assignments") or inventory.get("studies", []))
    return index


def _assign(index, assignments):
    """Bind document anchors and resolve individual companion rows by ID and DOI."""
    studies = index["studies"]
    if isinstance(assignments, dict):
        assignments = [dict(record, study_id=sid) for sid, record in assignments.items()]
    for item in assignments:
        sid = item["study_id"]
        studies[sid] = dict(study_id=sid, documents=sorted(set(item.get("documents", []))),
                            doi=(item.get("doi") or item.get("doi_norm") or "").lower())
    by_study, by_asset, by_doi = {}, defaultdict(set), defaultdict(set)
    for sid, study in studies.items():
        by_study[sid] = set(study["documents"])
        if study["doi"]:
            by_doi[study["doi"]].add(sid)
        for aid in study["documents"]:
            by_asset[aid].add(sid)
    for table in index["tables"]:
        aid = table["asset_id"]
        for key, row in table["row_study_map"].items():
            sid, doi = row["study_id"], row["doi"]
            owners = {sid} if sid else by_doi.get(doi, set())
            known_doi = studies.get(sid, {}).get("doi")
            if doi and known_doi and known_doi != doi:
                owners = set()
            meta = index["anchor_map"][key]
            meta["study_ids"] = sorted(owners)
            meta["unresolved"] = bool(sid or doi) and not owners
            # An embedded table can cite other studies without transferring
            # ownership of the surrounding document to those studies.
            if index["assets"][aid]["role"] == "companion_data_table":
                for owner in owners & studies.keys():
                    by_asset[aid].add(owner)
                    by_study[owner].add(aid)
    index["study_to_assets"] = {k: sorted(v) for k, v in by_study.items()}
    index["asset_to_studies"] = {k: sorted(v) for k, v in by_asset.items()}
    for meta in index["anchor_map"].values():
        if not meta["table"]:
            meta["study_ids"] = index["asset_to_studies"].get(meta["asset_id"], [])


def _file(work, name):
    path = Path(work) / name
    if path.is_symlink():
        raise ValueError("symlink boundary " + name)
    return path


def write_evidence_index(w, index):
    path = _file(w, "evidence_index.json")
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        payload = json.dumps(index, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(",", ":")) + "\n"
        with os.fdopen(fd, "w", encoding="utf8") as f:
            f.write(payload)
        tmp.chmod(0o644)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load_evidence_index(w):
    path = _file(w, "evidence_index.json")
    if path.exists():
        index = json.loads(path.read_text("utf-8-sig"))
    else:
        inventory = json.loads(_file(w, "quality_inventory.json").read_text("utf-8-sig"))
        raw = _file(w, "corpus_chunks.json").read_text("utf-8-sig")
        blocks = (json.loads(raw) if raw.lstrip().startswith("[") else
                  [json.loads(s) for s in raw.splitlines() if s.strip()])
        tables = json.loads(_file(w, "tables_index.json").read_text("utf-8-sig"))
        index = build_evidence_index(inventory, blocks, tables)
    plan = _file(w, "appraisal_plan.json")
    if plan.exists():
        _assign(index, json.loads(plan.read_text("utf-8-sig")).get("study_design_assignments", []))
    return index


def _candidates(index, query):
    postings = index["inverted_terms"]
    lexicon = index.get("substring_terms")
    matches = None
    for term in _terms(bridge_hyphenated_text(query)):
        if not term.isascii():
            # Single characters are not necessarily standalone tokens.
            if len(term) != 2:
                continue
            ids = set(postings.get(term, ()))
        else:
            ids = set(postings.get(term, ()))
            words = (min((lexicon.get(pair, ()) for pair in _bigrams(term)), key=len)
                     if lexicon is not None else postings)
            for word in words:
                if term in word:
                    ids.update(postings[word])
        matches = ids if matches is None else matches & ids
        if not matches:
            break
    return range(len(index["blocks"])) if matches is None else sorted(matches)


def search_evidence_index(index, query="", regex="", doc=None, include_references=False,
                          page=None, study_id=None):
    pattern = re.compile(regex or re.escape(query or ""), re.I)
    hits = []
    for idx in _candidates(index, "" if regex else query or ""):
        row = index["blocks"][idx]
        if doc and row["asset_id"] != doc:
            continue
        if not include_references and row["in_references"]:
            continue
        if page is not None and not (
            row["page"] == page or row["cross_page"] and row["page"] + 1 == page
        ):
            continue
        if study_id and study_id not in index["anchor_map"][row["anchor"]]["study_ids"]:
            continue
        if pattern.search(row["text"]) or (
            "bridged_text" in row and pattern.search(row["bridged_text"])
        ):
            hits.append({k: v for k, v in row.items() if k != "bridged_text"})
    return hits


SYSTEM_ANCHORS = frozenset({
    "[plan:scope]", "[plan:locks]", "[evaluation:counts]", "[evaluation:matrix]",
    "[evaluation:grades]", "[screen:provenance]", "[case:workflow]",
})
STUDY_ID = re.compile(r"(?<![A-Z0-9_])CW\d+(?![A-Z0-9_])")


def verify_study_ownership(entry=None, index=None, *, work=None, study_id=None,
                           anchor=None, anchors=None, allow_system_anchors=True):
    entry = entry or {}
    if index is None:
        index = load_evidence_index(work)
    sid = study_id or entry.get("study_id") or entry.get("canonical_work_id")
    targets = [sid] if sid else sorted({
        match for field in ("text", "answer", "rationale")
        for match in STUDY_ID.findall(str(entry.get(field, "")))
    })
    refs = next((v for v in (anchors, anchor, entry.get("anchors"), entry.get("anchor"),
                             entry.get("evidence_anchor")) if v), [])
    if not isinstance(refs, (list, tuple)):
        refs = [refs]
    mapping = index["study_to_assets"]

    def reject(code, reason, ref, target=None):
        return dict(ok=False, code=code, reason=reason,
                    study_id=target or (targets[0] if len(targets) == 1 else None),
                    mismatches=[ref])

    for ref in refs:
        if not isinstance(ref, str):
            return reject("unknown_anchor", "Invalid evidence anchor", ref)
        if allow_system_anchors and ref in SYSTEM_ANCHORS:
            continue
        meta = index["anchor_map"].get(ref)
        if meta is None:
            return reject("unknown_anchor", f"Unknown anchor {ref}", ref)
        if meta.get("in_references") or meta.get("code"):
            return reject("forbidden_reference_or_code", f"Excluded source {ref}", ref)
        for target in targets:
            if mapping and target not in mapping:
                return reject("unknown_study", f"Unknown study {target}", ref, target)
        owners = meta.get("study_ids")
        if targets and (meta.get("unresolved") or not any(
            t in owners if owners else meta["asset_id"] in mapping.get(t, ())
            for t in targets
        )):
            return reject("study_mismatch", f"{ref} does not belong to {', '.join(targets)}", ref)
    return dict(ok=True, code="ok", study_id=targets[0] if len(targets) == 1 else None,
                mismatches=[])
