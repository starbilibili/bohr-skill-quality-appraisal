"""Evaluate and package exactly the same computation for offline replay."""

from common import *
import inspect
from design_and_scale_mapper import lock
from quality_corpus_inventory import walk

# BEGIN PORTABLE
from decimal import Decimal, getcontext

getcontext().prec = 28
GRADES = [
    "low_risk_high_quality",
    "some_concerns_moderate_quality",
    "high_risk_low_quality",
    "unassessable_insufficient_evidence",
]
FULL = "readable_full_text"
IN = "INCLUDED_FOR_APPRAISAL"
OUT = "EXCLUDED_OUT_OF_SCOPE"


def compute_study_grade(rows, available, cfg):
    good, maybe, bad, missing, na, unavailable = cfg["states"]
    t = cfg["thresholds"]
    counts = Counter(x["checkpoint_judgment"] for x in rows)
    n = len(rows) - counts[na]
    critical = [
        x["checkpoint_id"]
        for x in rows
        if x["checkpoint_judgment"] == bad
        and x["macro_dimension"] in t["critical_dimensions"]
    ]
    if (
        not available
        or not n
        or counts[missing] + counts[unavailable] >= n * t["missing_ratio"]
    ):
        i = 3
    elif critical or counts[bad] >= t["explicit"] or counts[maybe] >= t["possible"]:
        i = 2
    elif counts[good] != n:
        i = 1
    else:
        i = 0
    return dict(
        grade=GRADES[i],
        grade_rule_id=[
            "ALL_POSITIVE",
            "RESIDUAL_CONCERN",
            "CRITICAL_OR_MULTIPLE",
            "HALF_MISSING_OR_UNAVAILABLE",
        ][i],
        counts=dict(counts),
        applicable=n,
        critical=critical,
        drivers=[
            x["checkpoint_id"]
            for x in rows
            if x["checkpoint_judgment"] not in (good, na)
        ],
    )


def screen(x, scope, rows):
    text = " ".join(
        [x["title"], x["abstract"], *(b["text"] for b in rows if not b.get("table"))]
    ).lower()

    def terms(prefix, alt):
        v = (
            scope.get(prefix + "_terms")
            or scope.get(alt + "_terms")
            or scope.get(alt)
            or []
        )
        return [v] if isinstance(v, str) else v

    inc = terms("inclusion", "include")
    exc = terms("exclusion", "exclude")
    yes = [t for t in inc if t.lower() in text]
    no = [t for t in exc if t.lower() in text]
    decision = OUT if no or inc and not yes else IN
    rationale = dict(
        matched=yes,
        excluded=no,
        required_any=inc,
        source=x["sources"],
        basis=x["title"],
    )
    return dict(
        study_id=x["study_id"],
        title=x["title"],
        doi=x["doi"],
        decision=decision,
        relevance_score=0 if no else round(len(yes) / len(inc), 4) if inc else 1,
        screening_rationale=rationale,
        source_availability=x["source_availability"],
        missing_metadata_fields=x["missing_metadata_fields"],
    )


def source_rows(x, s):
    rows = [
        r
        for r in s["chunks"]
        if r["asset_id"] in x["documents"] and not r["in_references"] and not r["code"]
    ]
    for j, t in enumerate(s["tables"]):
        for k, r in enumerate(t["rows"][1:], 2):
            vals = {h.strip().lower(): v for h, v in zip(t["rows"][0], r)}
            sid = vals.get("study_id") or vals.get("canonical_work_id")
            doi = vals.get("doi", "").lower()
            if (
                (sid or doi)
                and (not sid or sid == x["study_id"])
                and (not doi or doi == x["doi"])
            ):
                rows.append(
                    dict(
                        anchor=f"[{t['asset_id']}:table{j + 1}:r{k}]",
                        table=True,
                        text=" | ".join(f"{h}={v}" for h, v in vals.items()),
                        asset_id=t["asset_id"],
                    )
                )
    return rows


def numeric_check(rows, negation):
    nums = {}
    conflicts = []
    sources = []
    # Each measurement belongs to the line on which its value ends. Use
    # the longest available prefix for negation without counting overlaps.
    context = {}
    for window in rows:
        if window.get("same_page") and not re.search(
            r"[.。;；!?！？][ \t]*\n", window["text"]
        ):
            context[window["last_line"]] = window
    for b in rows:
        if b.get("same_page"):
            continue
        b = context.get(b["anchor"], b)
        if b.get("cross_page") and not re.search(r"[=:]\s*\n\s*[.0-9]", b["text"]):
            continue
        txt = b["text"]
        for m in re.finditer(
            r"(?i)\b(n|hr|rr|or|p(?:_value)?)\s*[:=]\s*(\d*\.\d+|\d+)(?![\d.]+\d)", txt
        ):
            if b.get("same_page") and m.end() <= txt.rfind("\n"):
                continue
            key = m[1].lower().split("_")[0]
            v = Decimal(m[2])
            entry = dict(anchor=b["anchor"], quote=m[0], value=str(v), metric=key)
            sources.append(entry)
            if key == "p" and v > 1:
                conflicts.append(
                    [
                        entry,
                        dict(
                            anchor=b["anchor"],
                            quote=m[0],
                            reason="outside probability range",
                        ),
                    ]
                )
            if key == "p" and v >= Decimal("0.05"):
                prefix = re.split(r"[。;；!?]|\.\s+", txt[:m.start()])[-1]
                clause = normalize(prefix, True)[-110:]
                for sig in re.finditer("significant|显著", clause, re.I):
                    if not re.search(
                        negation, clause[max(0, sig.start() - 32) : sig.start()], re.I
                    ):
                        conflicts.append(
                            [
                                entry,
                                dict(
                                    anchor=b["anchor"],
                                    quote=prefix + m[0],
                                ),
                            ]
                        )
            nums.setdefault(key, []).append((v, entry, b.get("table", False)))
    matched = False
    for pairs in nums.values():
        # Distinct primary reports of the same endpoint require reconciliation.
        primary = [
            (v, e)
            for v, e, t in pairs
            if not t
            and re.search(
                r"primary (?:outcome|endpoint)|主要终点",
                next(b["text"] for b in rows if b["anchor"] == e["anchor"]),
                re.I,
            )
        ]
        if len(set(v for v, e in primary)) > 1:
            conflicts.append([e for v, e in primary])
        for v, e, table in pairs:
            others = [(w, z) for w, z, t in pairs if not t]
            if table and others:
                if all(v != w for w, z in others):
                    conflicts.append([e, others[0][1]])
                else:
                    matched = True
    return dict(
        status="conflict"
        if conflicts
        else "matched"
        if matched
        else "reported_only"
        if sources
        else "not_reported",
        conflicts=conflicts,
        measurements=sources,
    )


def checkpoint(x, cp, rows, num, states, override):
    good, maybe, bad, missing, na, unavailable = states
    v = {
        k: cp[k]
        for k in (
            "checkpoint_id",
            "macro_dimension",
            "design_specific",
            "checkpoint_prompt",
        )
    }
    v.update(
        study_id=x["study_id"],
        evidence_anchor="",
        evidence_quote="",
        scanned_sections_anchor=[],
        numeric_check_status=num["status"] if cp.get("numeric") else "not_requested",
        overlaid_by_review=False,
        uncertainty_flags=x["flags"][:],
    )
    state = missing
    reason = "原文未报告或规则未检出，需人工核读"
    hit = None
    if x["source_availability"] != FULL:
        state = unavailable
        reason = x["source_availability"]
    elif (
        cp.get("not_applicable")
        or cp.get("applicable") is False
        or x["study_design_type"] in cp.get("exclude_designs", [])
    ):
        state = na
        reason = cp.get("na_reason", "量表适用范围排除")
    elif (
        "withdrawn" in x["flags"]
        and cp["macro_dimension"] == "reporting_completeness"
        and rows
    ):
        hit = rows[0]
        state = maybe
        reason = "withdrawal flag in metadata; verify current status"
    elif cp.get("numeric") and num["conflicts"]:
        state = bad
        reason = "统计值与报告或显著性矛盾"
        entry = num["conflicts"][0][0]
        hit = next(r for r in rows if r["anchor"] == entry["anchor"])
    else:
        for key, label in [("negative", bad), ("positive", good), ("partial", maybe)]:
            if not cp[key]:
                continue
            for r in rows:
                t = normalize(r["text"], True)
                m = re.search(cp[key], t, re.I)
                if m:
                    if label == good and (
                        re.search(
                            r"(?:\bnot|\bno|未|没有|无)\s*$",
                            t[max(0, m.start() - 10) : m.start()],
                            re.I,
                        )
                        or re.search(
                            r"not (?:reported|provided|performed)|未报告|未说明",
                            t[m.start() : m.end() + 32],
                            re.I,
                        )
                    ):
                        continue
                    hit = r
                    state = label
                    reason = key + " signal: " + m[0]
                    break
            if hit:
                break
        if state == good and set(x["flags"]) & {
            "preprint",
            "partial_glyph_loss",
            "withdrawn",
        }:
            state = maybe
            reason = "source uncertainty"
    if hit:
        v.update(evidence_anchor=hit["anchor"], evidence_quote=hit["text"])
    if override:
        require(state not in (na, unavailable), "ineligible overlay")
        edit = override
        new = edit.get("checkpoint_judgment", state)
        require(
            new in (good, maybe, bad, missing) and edit.get("rationale"),
            "invalid review",
        )
        if new != missing:
            a = edit.get("evidence_anchor", v["evidence_anchor"])
            q = edit.get("evidence_quote", v["evidence_quote"])
            require(
                any(r["anchor"] == a and quote_in_text(q, r["text"]) for r in rows),
                "unverified or foreign anchor",
            )
            if new == good:
                require(
                    not re.search(r"未报告|not reported|unreported", q, re.I),
                    "missing cannot clear risk",
                )
                if state != good:
                    require(
                        re.search(cp["positive"] or "(?!)", normalize(q, True), re.I),
                        "no positive support",
                    )
                if cp["negative"]:
                    require(
                        not re.search(cp["negative"], normalize(q, True), re.I),
                        "contradictory support",
                    )
            require(
                not (cp.get("numeric") and num["conflicts"] and new != bad),
                "unresolved numeric conflict",
            )
            v.update(evidence_anchor=a, evidence_quote=q)
        else:
            v.update(evidence_anchor="", evidence_quote="")
        v.update(overlaid_by_review=True, previous_judgment=state)
        state = new
        reason = edit["rationale"]
    if state == missing:
        v["scanned_sections_anchor"] = [b["anchor"] for b in rows if not b.get("table")]
    v.update(checkpoint_judgment=state, rationale=reason)
    return v


def conservation(plan, studies, screening, cfg):
    n = len(studies)
    full = sum(x["source_availability"] == FULL for x in studies)
    result = {
        k: plan[k]
        for k in (
            "total_raw_candidates",
            "within_batch_dedup_merged_count",
            "corrupt_or_unparseable_count",
        )
    }
    states = Counter(
        v["checkpoint_judgment"] for x in studies for v in x["checkpoints"]
    )
    grades = Counter(x["overall_grade"] for x in studies)
    return dict(
        result,
        total_canonical_works=len(screening),
        included_for_appraisal_count=n,
        excluded_count=len(screening) - n,
        fulltext_appraised_count=full,
        unavailable_source_unassessable_count=n - full,
        total_appraised_studies=n,
        total_checkpoints_evaluated=sum(states.values()),
        **{k + "_count": states[k] for k in cfg["states"]},
        **{k + "_count": grades[k] for k in GRADES},
    )


def evaluate(snapshot):
    s = strip_private_raw_fields(snapshot)
    plan = s["plan"]
    cfg = s["config"]
    review = s["review"]
    studies = []
    screening = []
    queue = []
    human = []
    changes = []
    edits = {}
    overrides = review.get("checkpoint_overrides", [])[:]
    for e in review.get("study_overrides", []):
        group = e.get("checkpoint_overrides", e.get("checkpoints", [e]))
        overrides.extend(dict(item, study_id=e["study_id"]) for item in group)
    for e in overrides:
        key = (e["study_id"], e["checkpoint_id"])
        require(key not in edits, "duplicate edit")
        edits[key] = e
    for x in plan["study_design_assignments"]:
        sid = x["study_id"]
        rows = source_rows(x, s)
        sc = screen(x, plan["screening_scope"], rows)
        screening.append(sc)
        if sc["decision"] == OUT:
            continue
        full = x["source_availability"] == FULL
        if not full:
            queue.append(dict(study_id=sid, reason=x["source_availability"]))
        num = numeric_check(rows if full else [], s["negation"])
        points = []
        for cp in x["checkpoints"]:
            e = edits.pop((sid, cp["checkpoint_id"]), None)
            v = checkpoint(x, cp, rows, num, cfg["states"], e)
            if e:
                changes.append(
                    dict(
                        e,
                        before=checkpoint(x, cp, rows, num, cfg["states"], None),
                        after=v,
                    )
                )
            if v["checkpoint_judgment"] not in (cfg["states"][0], cfg["states"][4]):
                human.append([sid, cp["checkpoint_id"]])
            points.append(v)
        grade = compute_study_grade(points, full, cfg)
        dims = {
            d: compute_study_grade(
                [p for p in points if p["macro_dimension"] == d], full, cfg
            )
            for d in cfg["dimensions"]
        }
        studies.append(
            dict(
                x,
                canonical_work_id=sid,
                checkpoints=points,
                overall_grade=grade["grade"],
                grade_justification=dict(grade, dimensions=dims),
                numeric_check=num,
                screening_rationale=sc["screening_rationale"],
                human_review_required=any(h[0] == sid for h in human),
            )
        )
    require(not edits, "unmatched review")
    screening.sort(key=lambda r: (-r["relevance_score"], r["study_id"]))
    for i, r in enumerate(screening, 1):
        r["rank"] = i
    return dict(
        study_appraisals=studies,
        screening_provenance=screening,
        conservation_summary=conservation(plan, studies, screening, cfg),
        human_review_items=human,
        unassessable_queue=queue,
        disagreements_and_scale_refinements=changes,
        rejected_overlays=[],
    )


# END PORTABLE


def portable():
    src = Path(__file__).read_text()
    funcs = [
        as_str,
        dump,
        digest,
        require,
        normalize,
        quote_in_text,
        strip_private_raw_fields,
    ]
    return (
        "import hashlib, json, re, unicodedata\nfrom pathlib import Path\nfrom collections import Counter\nPRIVATE_RAW_KEYS=frozenset("
        + repr(sorted(PRIVATE_RAW_KEYS))
        + ")\n"
        + "\n".join(inspect.getsource(f) for f in funcs)
        + "\nstring=as_str\n"
        + src[src.index("# BEGIN PORTABLE") : src.index("# END PORTABLE")]
        + """
s=json.loads(Path(__file__).with_name('quality_rubric_snapshot.json').read_text('utf8'))
h=digest(evaluate(strip_private_raw_fields(s)))
require(h==s['expected_sha256'],'replay mismatch')
print(h)
"""
    )


def verify_inputs(w, restore=None):
    v = inventory(w)
    i = Path(v["input"])
    require(Path(v["work"]) == w and Path(v["case"]).is_relative_to(i), "root drift")
    require(lock(w) == load(w / "rules_lock.json"), "rules drift")
    for n, h in v["artifacts"].items():
        require(sha(w / n) == h, "artifact drift")
    current = {
        str(p.relative_to(i)): (err, stat.S_IMODE(p.lstat().st_mode))
        for p, err in walk(i)
    }
    for x in v["assets"]:
        rel = x["relpath"]
        err, mode = current.pop(rel)
        require(
            mode == x["mode"] and (not err if "sha256" in x else err == x["status"]),
            "mode drift",
        )
        if "sha256" in x:
            p = w / "snapshots/raw" / x["snapshot"]
            require(sha(p) == x["sha256"] == sha(i / rel), "source drift")
            if restore:
                copy(p, restore / rel, x["sha256"])
    require(not current, "new inputs")
    return v


def snapshot(w, review):
    verify_inputs(w)
    plan = load(w / "appraisal_plan.json")
    assets = {a for x in plan["study_design_assignments"] for a in x["documents"]}
    return strip_private_raw_fields(
        dict(
            plan=plan,
            review=review,
            config=SCALES,
            negation=TAX["significance_negation"],
            tables=load(w / "tables_index.json"),
            chunks=[
                x for x in lines(w / "corpus_chunks.jsonl") if x["asset_id"] in assets
            ],
        )
    )


def recompute(w):
    s = snapshot(w, load(w / "applied_review.json"))
    r = evaluate(s)
    s["expected_sha256"] = digest(r)
    require(
        s == load(w / "quality_rubric_snapshot.json")
        and r == load(w / "quality_eval_results.json"),
        "evaluation drift",
    )
    require(
        readable(w / "repro_quality_eval.py").read_text() == portable(), "script drift"
    )
    return r


def replay(folder, h):
    proc = subprocess.run(
        [sys.executable, "-B", "-I", str(folder / "repro_quality_eval.py")],
        capture_output=True,
        timeout=60,
    )
    require(
        proc.returncode == 0 and proc.stdout.decode().strip() == h,
        "replay mismatch " + proc.stderr.decode()[-220:],
    )


def rollback(w):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp).resolve()
        verify_inputs(w, d / "raw")
        h = digest(recompute(w))
        for n in ("repro_quality_eval.py", "quality_rubric_snapshot.json"):
            copy(w / n, d / n, sha(w / n))
        replay(d, h)
    result = dict(verified=True, hash_match_rate=1.0, results_sha256=h)
    write(w / "rollback_verification.json", result)
    trace(w, "quality_rollback_verify", lock(w), result, **result)
    print(dump(result))


def main():
    p = parser("review-overlay")
    p.add_argument("--rollback-verify", action="store_true")
    a = p.parse_args()
    w = a.work
    if a.rollback_verify:
        return rollback(w)
    review = load(a.review_overlay) if a.review_overlay else {}
    s = snapshot(w, review)
    try:
        r = evaluate(s)
    except Exception as e:
        write(w / "rejected_overlays.json", dict(rejected_overlays=[str(e)]))
        raise
    s["expected_sha256"] = digest(r)
    write(w / "applied_review.json", review)
    write(w / "quality_eval_results.json", r)
    write(w / "quality_rubric_snapshot.json", s)
    write(w / "repro_quality_eval.py", portable())
    trace(w, "checkpoint_evidence_eval", s, r)
    print(digest(r))


if __name__ == "__main__":
    run(main)
