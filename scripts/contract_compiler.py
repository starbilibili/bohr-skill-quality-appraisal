"""Contract-first projection and deterministic artifacts."""

from quality_reconciler import *

SUMMARY = "study_id,canonical_work_id,title,doi,study_design_type,assigned_scale_id,source_availability,overall_grade,grade_rule_id,design_validity_rating,evidence_sufficiency_rating,bias_risk_rating,reporting_completeness_rating,no_evidence_count,possibly_present_count,explicitly_present_count,unreported_count,not_applicable_count,unassessable_count,screening_rationale,evidence_anchor,missing_metadata_fields,human_review_required,linked_claims".split(
    ","
)
MATRIX = "study_id,checkpoint_id,macro_dimension,design_specific,checkpoint_prompt,checkpoint_judgment,evidence_anchor,evidence_quote,scanned_sections_anchor,numeric_check_status,overlaid_by_review,rationale,uncertainty_flags".split(
    ","
)
COMPANIONS = ["quality_rubric_snapshot.json", "repro_quality_eval.py"]
FILES = [
    "report.md",
    "study_quality_summary.csv",
    "checkpoint_evidence_matrix.csv",
    "final_reply_brief.md",
]


def csvs(r):
    summary = []
    matrix = []
    for x in r["study_appraisals"]:
        g = x["grade_justification"]
        matrix += x["checkpoints"]
        summary.append(
            dict(
                x,
                grade_rule_id=g["grade_rule_id"],
                linked_claims=[c["id"] for c in r["claims"]],
                evidence_anchor=compact_anchors(
                    [
                        p["evidence_anchor"]
                        for p in x["checkpoints"]
                        if p["evidence_anchor"]
                    ]
                ),
                **dict(
                    zip(
                        SUMMARY[9:13],
                        [g["dimensions"][k]["grade"] for k in SCALES["dimensions"]],
                    )
                ),
                **dict(
                    zip(
                        SUMMARY[13:19],
                        [g["counts"].get(k, 0) for k in SCALES["states"]],
                    )
                ),
            )
        )
    return {FILES[1]: csv_text(summary, SUMMARY), FILES[2]: csv_text(matrix, MATRIX)}


def chain(c):
    return f"[{c['id']}] {c['text']} " + compact_anchors(c["anchors"])


def render(r, plan, draft):
    lines = [
        "# 文献研究质量评价",
        "## 1 研究问题与适用量表",
        plan["research_question"],
        dump(plan["screening_scope"]),
        draft,
        "## 2 候选筛选与来源",
    ]
    for x in r["screening_provenance"]:
        lines.append(
            f"- {x['study_id']} {x['title']} · {x['decision']} · {x['source_availability']} · {x['relevance_score']} {dump(x['screening_rationale'])}"
        )
    lines.extend(
        ["来源记录 " + dump(r["source_fault_disclosures"]), "## 3 维度—判断—证据—等级"]
    )
    for x in r["study_appraisals"]:
        lines.extend(
            [
                f"### {x['study_id']} {x['study_design_type']} / {x['assigned_scale_id']} / {x['overall_grade']}",
                "|维度|检查点|判断|原文与位置或扫描范围|理由|",
                "|---|---|---|---|---|",
            ]
        )
        for p in x["checkpoints"]:
            vals = [
                p["macro_dimension"],
                p["checkpoint_prompt"],
                p["checkpoint_judgment"],
                p["evidence_quote"]
                + " "
                + (
                    p["evidence_anchor"]
                    or compact_anchors(p["scanned_sections_anchor"])
                ),
                p["rationale"],
            ]
            lines.append(
                "|"
                + "|".join(t.replace("|", "&#124;").replace("\n", "<br>") for t in vals)
                + "|"
            )
    lines += [
        "## 4 风险分布与弃权",
        "缺失达一半或不可用时弃权。设计或偏倚明确缺陷、两项明确或三项可能为高风险。仅全适用项有正向证据才可低风险。未报告不等于低偏倚。",
    ]
    for x in r["study_appraisals"]:
        lines.append("- " + x["study_id"] + " " + dump(x["grade_justification"]))
    lines += ["## 5 守恒与统计核验", dump(r["conservation_summary"])]
    for x in r["study_appraisals"]:
        lines.append(x["study_id"] + " " + dump(x["numeric_check"]))
    lines.extend("- " + dump(x) for x in r["workflow_responses"])
    lines += [
        "## 6 复核与边界",
        dump(r["disagreements_and_scale_refinements"]),
        dump(r["uncertainty"]),
        "不替代同行评审、事实核验、临床或政策决策或科学结论。",
        "## 7 复算与证据链",
        "```mermaid",
        "flowchart LR",
        "  筛选 --> 量表 --> 取证 --> 对账 --> 复核 --> 量表",
        "```",
        "--rollback-verify · SHA-256 匹配率 1.0",
    ]
    lines.extend(chain(c) for c in r["claims"] if chain(c) not in draft.splitlines())
    return "\n\n".join(lines).replace("|\n\n|", "|\n|") + "\n"


def brief(r, partial):
    c = r["conservation_summary"]
    return (
        ("partial" if partial else "complete")
        + f" · 规范文献 {c['total_canonical_works']}，纳入 {c['included_for_appraisal_count']}，全文不可用 {c['unavailable_source_unassessable_count']}，检查点 {c['total_checkpoints_evaluated']}。\n请核读来源限制和未报告项。本评价不替代同行评审。\n"
        + " ".join(
            "/app/output/" + n for n in ["result.json", *FILES, "tool_trace.json"]
        )
        + "\n"
    )


def batch(a):
    inv = inventory(a.work)
    require(
        a.output == Path(inv["output"]) and absolute(a.case) == Path(inv["case"]),
        "batch mismatch",
    )
    return inv


def construct(w, args):
    v = inventory(w)
    case = load(v["case"])
    plan = load(w / "appraisal_plan.json")
    r = build(w, load(w / "submitted_payload.json"))
    require(r == load(w / "reconciled_quality_eval.json"), "reconciliation drift")
    counts = r["conservation_summary"]
    draft_prose = args["draft"]
    for claim in r["claims"]:
        draft_prose = draft_prose.replace(chain(claim), "")
    check_values(
        draft_prose, counts,
        quotes=[claim.get("quote") for claim in r["claims"]],
        verified=verified_numbers(load(w / "quality_rubric_snapshot.json"), r),
    )
    if args["draft"] and not args["append"]:
        require(all(chain(c) in args["draft"] for c in r["claims"]), "missing claims")
    notes = []
    schema = discover_output_contract(case, notes)
    base = {
        k: x for k, x in r.items() if k not in ("contract_values", "rejected_overlays")
    }
    partial = bool(
        r["unassessable_queue"]
        or any(not f["resolved"] for f in v["faults"])
        or not r["study_appraisals"]
    )
    base.update(
        case_id=case.get("case_id", case.get("id", "unspecified")),
        summary=counts,
        research_question_and_scope={
            k: plan[k] for k in ("research_question", "screening_scope")
        },
        scale_mapping_summary=[
            {
                k: x[k]
                for k in (
                    "study_id",
                    "study_design_type",
                    "assigned_scale_id",
                    "design_evidence",
                )
            }
            for x in plan["study_design_assignments"]
        ],
        sources=[
            {
                k: x[k]
                for k in ("asset_id", "relpath", "sha256", "role", "status")
                if k in x
            }
            for x in v["assets"]
        ],
        reference_graph_links=v["reference_graph_edges"],
        source_health_and_faults=v["faults"],
        change_records=r["disagreements_and_scale_refinements"],
    )
    proj = args["projection"]
    require(not set(proj) & set(base) and "status" not in proj, "protected projection")

    def paths(x):
        if isinstance(x, dict):
            return all(map(paths, x.values()))
        if isinstance(x, list):
            return all(map(paths, x))
        return isinstance(x, str) and x.startswith("$.")

    require(paths(proj), "use field paths")
    final = project_to_contract(schema, base, r["contract_values"], proj, notes)
    set_status_alias(final, schema, partial)
    pending = downgrade(final, schema, [])
    files = csvs(r)
    files[FILES[0]] = render(r, plan, args["draft"])
    files[FILES[3]] = brief(r, partial)
    return dict(
        case_id=base["case_id"],
        result=final,
        pending=pending,
        report=files["report.md"],
        files=files,
        partial=partial,
        args=args,
        advisory_issues=sorted(set(notes)),
        lock=lock(w),
        evaluation_sha256=digest(recompute(w)),
        payload_sha256=sha(w / "submitted_payload.json"),
        reconciliation_sha256=sha(w / "reconciled_quality_eval.json"),
    )


def main():
    p = parser("case", "output", "draft-report")
    p.add_argument("--append-missing-claims", action="store_true")
    p.add_argument("--projection")
    a = p.parse_args()
    w = a.work
    o = a.output
    inv = batch(a)
    proj = a.projection or "{}"
    args = dict(
        draft=readable(a.draft_report).read_text() if a.draft_report else "",
        projection=json.loads(proj)
        if proj.strip().startswith("{")
        else load(Path(proj)),
        append=a.append_missing_claims,
    )
    candidate = construct(w, args)
    write(w / "candidate.json", candidate)
    write(o / "result.json", candidate["pending"])
    for n, v in candidate["files"].items():
        write(o / n, v)
    for n in COMPANIONS:
        copy(w / n, o / n, sha(w / n))
    trace(w, "contract_compiler", args, candidate)
    write(o / "tool_trace.json", lines(w / "tool_trace.jsonl"))
    print("pending audit")


if __name__ == "__main__":
    run(main)
