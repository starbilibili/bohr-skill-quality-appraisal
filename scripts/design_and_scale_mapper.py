"""Canonical works, source-backed design selection and rubric lock."""

from common import *
from common import ErrorAccumulator

AUTHOR_YEAR_STOPWORDS = set(TAX["stopwords"])
DOI = r"10\.\d{4,9}/[-._;()/:a-z0-9]+"
_SIGNAL_PATTERNS = [(k, re.compile(p, re.I)) for k, p in SCALES["signals"].items() if p]
_METHOD_BLOCK_RE = re.compile(r":(?:Methods|Study[_ ]?Design|Design|Materials|Patients|Participants|Title|Abstract):", re.I)
_BG_BLOCK_RE = re.compile(r":(?:Introduction|Background|Discussion|Related[_ ]?Work):", re.I)
_DIAG_PROMOTE_RE = re.compile(r"QUADAS-?2|diagnostic accuracy|诊断准确[性度]", re.I)
_DIAG_PAIR_A = re.compile(r"index test|待评价试验", re.I)
_DIAG_PAIR_B = re.compile(r"reference standard|金标准", re.I)


def citations(text):
    return [
        m[0]
        for m in re.finditer(TAX["author_year"], text)
        if m[1].lower() not in AUTHOR_YEAR_STOPWORDS
    ] + re.findall(r"\[\d+(?:[-, ]+\d+)*\]|\\cite\{[^}]+\}|" + DOI, text, re.I)


def first(x):
    return first(x[0]) if isinstance(x, list) and x else str(x or "")


def match(pattern, text):
    m = re.search(pattern, text, re.I)
    return m[0].lower().rstrip(".,;)") if m else ""


def metadata(fields):
    f = {k.lower(): v for k, v in fields.items()}

    def get(*keys):
        return next((first(f[k]) for k in keys if f.get(k)), "")

    title = get("title", "ti", "t1", "display_name", "articletitle", "题名", "标题")
    header = get("header")
    ids = obj(f.get("ids"))
    doi = match(DOI, get("doi", "do") or str(ids.get("doi") or "") or header)
    arxiv = match(
        r"(?:[a-z-]+/\d{7}|\d{4}\.\d{4,5})",
        get("arxiv", "eprint") or match(r"arxiv[: ]+[\d.]+", header),
    )
    year = match(
        r"(?:19|20)\d\d",
        get(
            "year",
            "publication_year",
            "pubyear",
            "py",
            "issued",
            "date",
            "firstpublicationdate",
        )
        or header,
    )
    auth = (
        f.get("author")
        or f.get("authors")
        or f.get("au")
        or f.get("authorships")
        or get("authorstring", "a1")
    )
    names = []
    for a in auth if isinstance(auth, list) else re.split(r" and |;", str(auth)):
        name = (
            obj(a).get("family")
            or obj(obj(a).get("author")).get("display_name")
            or first(a).split(",")[0]
        )
        if name.strip():
            names.append(name.split()[-1])
    return dict(
        title=title,
        title_norm=re.sub(r"\W", "", title.lower()),
        doi=doi,
        doi_norm=doi,
        arxiv_base_id=arxiv,
        pmid_norm=match(
            r"\d+",
            get("pmid") or str(ids.get("pmid", "")) or match(r"PMID[: ]+\d+", header),
        ),
        pmcid_norm=match(
            r"PMC\d+", get("pmcid") or str(ids.get("pmcid", "")) or header
        ),
        surnames=names,
        published_year=year,
        abstract=get("abstract", "abstracttext", "ab"),
        design=get("study_design_type", "design"),
    )


def same(a, b):
    for k in ("doi_norm", "arxiv_base_id", "pmid_norm", "pmcid_norm"):
        if a[k] and b[k]:
            return a[k] == b[k]
    return all(
        a[k] and str(a[k]).lower() == str(b[k]).lower()
        for k in ("title_norm", "surnames", "published_year")
    )


def canonical(inv):
    assets = {x["asset_id"]: x for x in inv["assets"]}
    works = []
    bad = 0
    for r in strip_private_raw_fields(inv["records"]):
        f = r["fields"]
        if f.get("_corrupt"):
            bad += 1
            continue
        m = metadata(f)
        row = next(
            (
                x
                for x in works
                if same(x, m)
                or (not x["doi"] or not m["doi"] or x["doi"] == m["doi"])
                and any(
                    Path(assets[k]["relpath"]).name in f.get("attachment_names", [])
                    for k in x["documents"]
                )
            ),
            None,
        )
        if row is None:
            row = dict(
                m,
                study_id=f"CW{len(works) + 1:03}",
                documents=[],
                sources=[],
                source_availability="missing_source_file",
                flags=[],
            )
            works.append(row)
        row.update({k: v for k, v in m.items() if v and not row[k]})
        row["sources"].append({k: r[k] for k in ("asset_id", "raw_id", "locator")})
        a = assets[r["asset_id"]]
        if r["document"]:
            row["documents"].append(a["asset_id"])
            row["flags"].extend(a.get("issues", []))
            if row["source_availability"] != "readable_full_text":
                row["source_availability"] = (
                    "readable_full_text" if a["status"] == "ok" else a["status"]
                )
        elif row["abstract"] and row["source_availability"] == "missing_source_file":
            row["source_availability"] = "abstract_only_insufficient"
        if re.search(
            "preprint|预印本", str(f.get("type", "")) + str(f.get("header", "")), re.I
        ):
            row["flags"].append("preprint")
        if any(
            str(v).lower() in ("true", "1", "yes", "y")
            for k, v in f.items()
            if k.lower() in ("iswithdrawn", "withdrawn", "retracted", "is_retracted")
        ):
            row["flags"].append("withdrawn")
    for row in works:
        for x in inv["states"]:
            if (
                obj(x).get("study_id") == row["study_id"]
                or row["doi"]
                and obj(x).get("doi") == row["doi"]
            ):
                availability = (
                    x.get("source_availability")
                    or x.get("availability")
                    or x.get("status")
                )
                if availability in (
                    "abstract_only",
                    "paywall",
                    "abstract_only_insufficient",
                ):
                    availability = "abstract_only_insufficient"
                if availability in (
                    "abstract_only_insufficient",
                    "file_unreadable",
                    "missing_source_file",
                    "directory_unreadable",
                    "corrupt_or_encrypted",
                    "unextractable_scan_layer",
                ):
                    row["source_availability"] = availability
        row["missing_metadata_fields"] = [
            k for k in ("title", "doi", "surnames", "published_year") if not row[k]
        ]
    return works, bad


def policy(inv, case, plan):
    mapping = SCALES["mapping"].copy()
    scales = SCALES["scales"].copy()
    extra = []
    snippets = []
    for block in re.findall(r"```json\b(.*?)```", inv["task"], re.I | re.S):
        try:
            value = json.loads(block)
        except ValueError:
            continue
        if has_policy(value):
            snippets.append(value)
    for v in [plan, *inv["policies"], *snippets, case]:
        v = {
            **obj(v),
            **obj(obj(v).get("scale_selection_policy")),
            **obj(obj(v).get("quality_rubric")),
            **obj(obj(v).get("appraisal_rubric")),
        }
        mapping.update(
            obj(
                v.get("mapping")
                or v.get("scale_mapping")
                or v.get("study_design_to_scale")
                or v.get("design_to_scale")
            )
        )
        defs = (
            v.get("custom_scales")
            or v.get("quality_scales")
            or v.get("rubrics")
            or v.get("scales")
            or {}
        )
        if isinstance(defs, list):
            defs = {x["scale_id"]: x for x in defs}
        if "checkpoints" in v:
            defs = {**defs, v.get("scale_id", "CUSTOM"): v}
        for name, x in defs.items():
            if isinstance(x, str):
                mapping[name] = x
                continue
            if name in mapping:
                mapping[name] = name
            scales[name] = x if isinstance(x, list) else x["checkpoints"]
            for t in obj(x).get("designs", []) or [obj(x).get("study_design_type")]:
                if t:
                    mapping[t] = name
        extra.extend(arr(v.get("extra_checkpoints")))
    return mapping, scales, extra


def expand(items):
    result = {}
    for x in items:
        cp = dict(x)
        key = cp.get("checkpoint_id") or cp["id"]
        dim = cp.get("macro_dimension") or cp.get("dimension")
        require(dim in SCALES["dimensions"], "bad dimension")
        for k, alias in [
            ("positive", "positive_patterns"),
            ("negative", "negative_patterns"),
            ("partial", "partial_patterns"),
        ]:
            v = (
                cp.get(k)
                or cp.get(alias)
                or (
                    (
                        cp.get("required_signals")
                        or cp.get("signals")
                        or cp.get("evidence_patterns")
                    )
                    if k == "positive"
                    else ""
                )
                or ""
            )
            cp[k] = "|".join(v) if isinstance(v, list) else v
            if cp[k]:
                re.compile(cp[k], re.I)
        cp.update(
            checkpoint_id=key,
            checkpoint_prompt=cp.get("checkpoint_prompt") or cp.get("prompt") or key,
            macro_dimension=dim,
            design_specific=bool(cp.get("design_specific", True)),
            unreported_is_never_low_risk=True,
        )
        require(
            cp.get("not_applicable")
            or any(cp[k] for k in ("positive", "negative", "partial")),
            "missing signal " + key,
        )
        result[key] = cp
    require(
        {x["macro_dimension"] for x in result.values()} == set(SCALES["dimensions"]),
        "rubric must cover four dimensions",
    )
    return list(result.values())


def manual_evidence(manual):
    ev = obj(manual.get("design_evidence"))
    return (
        manual.get("anchor") or ev.get("anchor"),
        manual.get("quote") or ev.get("quote"),
    )


def make_plan(inv, case, blocks, plan):
    locks = {
        k: True
        for k in "does_not_replace_peer_review does_not_replace_clinical_or_policy_decision does_not_fabricate_unreported_evidence unreported_not_equal_low_bias".split()
    }
    require(
        all(obj(plan.get("non_overreach_locks")).get(k, True) is True for k in locks),
        "unsafe locks",
    )
    mapping, scales, extra = policy(inv, case, plan)
    assignments = {x["study_id"]: x for x in arr(plan.get("study_design_assignments"))}
    works, bad = canonical(inv)
    for x in works:
        rows = [
            b
            for b in blocks
            if b["asset_id"] in x["documents"]
            and not b["in_references"]
            and not b["code"]
            and not b.get("cross_page")
        ]
        manual_rows = [
            b
            for b in blocks
            if b["asset_id"] in x["documents"]
            and not b["in_references"]
            and not b["code"]
        ]
        manual = assignments.pop(x["study_id"], {})
        full = x["source_availability"] == "readable_full_text"
        t = x["design"] if x["design"] in mapping else "unclassified_or_unavailable"
        evidence = {}
        ordered_rows = (
            [r for r in rows if re.match(r"(?im)^(?:Design|Study Design)\s*[:：]", r["text"]) or _METHOD_BLOCK_RE.search(r["anchor"])]
            + [r for r in rows if not (re.match(r"(?im)^(?:Design|Study Design)\s*[:：]", r["text"]) or _METHOD_BLOCK_RE.search(r["anchor"]) or _BG_BLOCK_RE.search(r["anchor"]))]
            + [r for r in rows if _BG_BLOCK_RE.search(r["anchor"])]
        )
        for r in ordered_rows:
            txt = r["text"]
            for k, pat in _SIGNAL_PATTERNS:
                m = pat.search(txt)
                if m:
                    t = k
                    evidence = dict(anchor=r["anchor"], quote=m[0])
                    break
            if evidence:
                break
        if "diagnostic_accuracy" in mapping and t in (
            "case_control", "cohort", "unclassified_or_unavailable"
        ):
            diag_hit = next(
                ((r, _DIAG_PROMOTE_RE.search(r["text"])) for r in rows if _DIAG_PROMOTE_RE.search(r["text"])),
                None,
            )
            if not diag_hit:
                idx_r = next((r for r in rows if _DIAG_PAIR_A.search(r["text"])), None)
                ref_r = next((r for r in rows if _DIAG_PAIR_B.search(r["text"])), None)
                if idx_r and ref_r:
                    m_idx = _DIAG_PAIR_A.search(idx_r["text"])
                    diag_hit = (idx_r, m_idx)
            if diag_hit:
                t = "diagnostic_accuracy"
                evidence = dict(anchor=diag_hit[0]["anchor"], quote=diag_hit[1][0])
        if not evidence and re.search(
            "propensity score", " ".join(r["text"] for r in rows), re.I
        ):
            t = "non_randomized_intervention"
        manual_t = manual.get("study_design_type")
        if manual_t:
            anchor, quote = manual_evidence(manual)
            if any(
                r["anchor"] == anchor and quote_in_text(quote, r["text"])
                for r in manual_rows
            ):
                t = manual_t
                evidence = dict(anchor=anchor, quote=quote)
            elif manual_t == "unclassified_or_unavailable" and not full:
                t, evidence = manual_t, {}
            elif manual_t != t:
                require(False, "unsupported assignment")
        name = mapping[t]
        items = scales[name] + [
            p
            for p in extra
            if (full or not p.get("requires_full_text", True))
            and t in p.get("designs", [t])
        ]
        x.update(
            study_design_type=t,
            assigned_scale_id=name,
            design_evidence=evidence,
            checkpoints=expand(items),
            citations=[
                dict(anchor=r["anchor"], citation=c)
                for r in rows
                if not r.get("same_page")
                for c in citations(r["text"])
            ],
        )
    require(not assignments, "unknown study")
    return dict(
        research_question=case.get("research_question")
        or plan.get("research_question")
        or inv["task"][:500]
        or "Appraise supplied studies",
        screening_scope=(
            case["screening_scope"]
            if isinstance(case.get("screening_scope"), dict)
            else (
                {"scope_text": case["screening_scope"].strip()}
                if isinstance(case.get("screening_scope"), str) and case["screening_scope"].strip()
                else (
                    {"inclusion_terms": [str(t) for t in case["screening_scope"]]}
                    if isinstance(case.get("screening_scope"), list)
                    else obj(plan.get("screening_scope"))
                )
            )
        ),
        scale_selection_policy=dict(mapping=mapping),
        study_design_assignments=works,
        non_overreach_locks=locks,
        corrupt_or_unparseable_count=bad,
        total_raw_candidates=len(inv["records"]),
        within_batch_dedup_merged_count=len(inv["records"]) - bad - len(works),
    )


def lock(w):
    return dict(
        rules_sha256=digest(TAX),
        scales_sha256=digest(SCALES),
        inventory_sha256=digest(public_inventory(inventory(w))),
        plan_sha256=sha(w / "appraisal_plan.json"),
    )


def requested_plan(w, src, inv, case, blocks, acc=None):
    if acc is None:
        acc = ErrorAccumulator("plan")
    edited = load(src) if src.exists() else {}
    if "total_raw_candidates" not in edited:
        for item in arr(edited.get("study_design_assignments")):
            anchor, quote = manual_evidence(obj(item))
            if anchor:
                obj(item)["anchor"] = anchor
            if quote:
                obj(item)["quote"] = quote
        return edited
    saved = w / "requested_plan.json"
    prior = load(saved) if saved.exists() else {}
    stamp = w / "rules_lock.json"
    if stamp.exists() and saved.exists() and sha(src) == load(stamp)["plan_sha256"]:
        return prior

    # Expanded rows contain derived fields. Replay the previous request so
    # untouched rows stay automatic and only explicit assignments need quotes.
    baseline = make_plan(inv, case, blocks, prior)
    old = {x["study_id"]: x for x in baseline["study_design_assignments"]}
    manual = {x["study_id"]: x for x in arr(prior.get("study_design_assignments"))}
    changes = {k: v for k, v in edited.items() if v != baseline.get(k)}
    for k in ("total_raw_candidates", "within_batch_dedup_merged_count",
              "corrupt_or_unparseable_count"):
        acc.check(k not in changes, "PLAN_DERIVED_COUNT",
                  "derived count cannot be edited: " + k, path="$." + k,
                  fix_hint="删除对派生计数字段的手工修改，由盘点脚本自动计算。")
    if "study_design_assignments" in changes:
        assignments = []
        for item in changes["study_design_assignments"]:
            sid = obj(item).get("study_id")
            if not sid:
                acc.add("PLAN_ASSIGNMENT_ID", "assignment missing study_id",
                        path="$.study_design_assignments",
                        fix_hint="每条人工指派须携带真实 study_id。")
                continue
            if old.get(sid) != item:
                anchor, quote = manual_evidence(obj(item))
                design = obj(item).get("study_design_type")
                if not anchor and not quote and design in (
                    "unclassified_or_unavailable",
                    obj(old.get(sid)).get("study_design_type"),
                ):
                    continue
                evidenced = acc.check(
                    bool(anchor and quote),
                    "PLAN_ASSIGNMENT_EVIDENCE",
                    "assignment needs anchor and quote",
                    path="$.study_design_assignments[" + str(sid) + "]",
                    fix_hint="人工改设计须给出原文 anchor 与逐字 quote。",
                )
                if not evidenced:
                    continue
                assignments.append(dict(study_id=sid, study_design_type=design,
                                        anchor=anchor, quote=quote))
            elif sid in manual:
                assignments.append(manual[sid])
        changes["study_design_assignments"] = assignments
    return {**prior, **changes}


def main():
    a = parser("plan").parse_args()
    w = a.work
    inv = inventory(w)
    src = a.plan or w / "appraisal_plan.json"
    case = load(inv["case"])
    blocks = lines(w / "corpus_chunks.json")
    acc = ErrorAccumulator("plan")
    plan = requested_plan(w, src, inv, case, blocks, acc)
    out = None
    if not acc.has_errors:
        try:
            out = make_plan(inv, case, blocks, plan)
        except (ValueError, KeyError, TypeError, re.error) as e:
            acc.add("PLAN_INVALID", str(e)[:300], path="$.appraisal_plan",
                    fix_hint=(
                        "仅在人工改判某研究设计时填写 study_design_assignments"
                        "（须附非参考区 anchor 与 quote），保持自动检测则留空 []。"
                        if "unsupported assignment" in str(e)
                        else "按报错修正计划：锁不可关闭、量表须覆盖四维、信号正则须合法。"
                    ))
    if out is not None:
        for err in validate_against_contract(
            out, load(ROOT / "schemas" / "appraisal_plan.schema.json")
        ):
            acc.add("PLAN_SCHEMA", str(err), path="$.appraisal_plan",
                    fix_hint="按 schemas/appraisal_plan.schema.json 修正字段。")
    if acc.has_errors:
        write(
            w / "plan_errors.json",
            dict(
                blocking_issues=acc.blocking_issues(),
                error_details=acc.errors,
                fix_hints=acc.fix_hints(),
            ),
        )
        print(acc.to_bounded_text(3200), file=sys.stderr)
        sys.exit(2)
    write(w / "requested_plan.json", plan)
    write(w / "appraisal_plan.json", out)
    write(w / "rules_lock.json", lock(w))
    trace(w, "design_scale_map", lock(w), out)
    print(len(out["study_design_assignments"]), "works")


if __name__ == "__main__":
    run(main)
