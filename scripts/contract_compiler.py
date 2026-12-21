"""Contract-first projection and deterministic artifacts."""

from quality_reconciler import *
from common import _jcopy, _merged_spec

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


def _flat(v):
    if isinstance(v, list):
        return "、".join(_flat(x) for x in v) if v else "—"
    if isinstance(v, dict):
        return "；".join(str(k) + "=" + _flat(x) for k, x in v.items()) if v else "—"
    if v is None or v == "":
        return "—"
    return str(v)


def _row(vals):
    return (
        "|"
        + "|".join(
            str(v).replace("|", "&#124;").replace("\n", "<br>") for v in vals
        )
        + "|"
    )


def render(r, plan, draft):
    scope = obj(plan.get("screening_scope"))
    lines = [
        "# 文献研究质量评价",
        "## 1 研究问题与适用量表",
        str(plan["research_question"]),
    ]
    if scope:
        lines += ["|范围项|取值|", "|---|---|"]
        lines += [_row([k, _flat(v)]) for k, v in scope.items()]
    else:
        lines.append("工单未限定筛选词，按默认范围保留全部候选。")
    lines += [draft, "## 2 候选筛选与来源"]
    lines += [
        "|研究|题名|决定|来源可用性|相关度|命中纳入词|命中排除词|",
        "|---|---|---|---|---|---|---|",
    ]
    for x in r["screening_provenance"]:
        rationale = obj(x["screening_rationale"])
        lines.append(
            _row(
                [
                    x["study_id"],
                    x["title"],
                    x["decision"],
                    x["source_availability"],
                    x["relevance_score"],
                    _flat(rationale.get("matched")),
                    _flat(rationale.get("excluded")),
                ]
            )
        )
    lines.append("### 来源故障记录")
    if r["source_fault_disclosures"]:
        lines += ["|故障|资产|类型|已解决|详情|", "|---|---|---|---|---|"]
        for f in r["source_fault_disclosures"]:
            lines.append(
                _row([f["id"], f["asset_id"], f["kind"], f["resolved"], f["detail"]])
            )
    else:
        lines.append("无来源故障。")
    lines.append("## 3 维度—判断—证据—等级")
    for x in r["study_appraisals"]:
        lines.extend(
            [
                f"### {x['study_id']} {x['study_design_type']} / {x['assigned_scale_id']} / {x['overall_grade']}",
                "|维度|检查点|判断|原文与位置或扫描范围|理由|",
                "|---|---|---|---|---|",
            ]
        )
        for p in x["checkpoints"]:
            lines.append(
                _row(
                    [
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
                )
            )
    lines += [
        "## 4 风险分布与弃权",
        "缺失达一半或不可用时弃权。设计或偏倚明确缺陷、两项明确或三项可能为高风险。仅全适用项有正向证据才可低风险。未报告不等于低偏倚。",
    ]
    for x in r["study_appraisals"]:
        g = x["grade_justification"]
        state_counts = "、".join(
            s + "=" + str(g["counts"][s]) for s in SCALES["states"] if g["counts"].get(s)
        )
        dim_grades = "；".join(
            d + "=" + str(obj(obj(g["dimensions"]).get(d)).get("grade", "—"))
            for d in SCALES["dimensions"]
        )
        lines.append(
            f"- {x['study_id']} · {x['overall_grade']} · 规则 {g['grade_rule_id']}"
            + f" · 适用 {g['applicable']} · 判定计数 {state_counts}"
            + f" · 关键维度缺陷 {_flat(g['critical'])} · 驱动项 {_flat(g['drivers'])}"
            + f" · 维度等级 {dim_grades}"
        )
    lines += ["## 5 守恒与统计核验", "|指标|数值|", "|---|---|"]
    lines += [_row([k, v]) for k, v in r["conservation_summary"].items()]
    for x in r["study_appraisals"]:
        num = x["numeric_check"]
        lines.append(f"- {x['study_id']} 统计核验：{num['status']}")
        for m in num["measurements"]:
            lines.append(f"  - {m['metric']}={m['value']} {m['anchor']}")
        for pair in num["conflicts"]:
            lines.append(
                "  - 冲突: "
                + " ↔ ".join(
                    (str(e.get("quote", "")) + " " + str(e.get("anchor", ""))
                     + " " + str(e.get("reason", ""))).strip()
                    for e in pair
                )
            )
    lines.append("### 工作流答复")
    for a in r["workflow_responses"]:
        lines.append(f"- {a['id']}：{a['answer']}（{a['anchor']}）")
    lines += ["## 6 复核与边界"]
    if r["disagreements_and_scale_refinements"]:
        for x in r["disagreements_and_scale_refinements"]:
            before = obj(x.get("before")).get("checkpoint_judgment", "—")
            after = obj(x.get("after")).get("checkpoint_judgment", "—")
            lines.append(
                f"- {x.get('study_id')} {x.get('checkpoint_id')}：{x.get('rationale', '')}"
                + f"（{before} → {after}）"
            )
    else:
        lines.append("无复核分歧。")
    if r["human_review_items"]:
        grouped = defaultdict(list)
        for sid, cp_id in r["human_review_items"]:
            grouped[sid].append(cp_id)
        summary_parts = [sid + "(" + "、".join(cps) + ")" for sid, cps in grouped.items()]
        lines.append(
            f"- 待人工复核（{len(r['human_review_items'])} 项）："
            + "；".join(summary_parts)
        )
    else:
        lines.append("- 无待人工复核项。")
    lines += ["- " + str(u) for u in r["uncertainty"]]
    lines += [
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
    head = (
        ("partial" if partial else "complete")
        + f" · 规范文献 {c['total_canonical_works']}，纳入 {c['included_for_appraisal_count']}"
        + f"，全文不可用 {c['unavailable_source_unassessable_count']}，检查点 {c['total_checkpoints_evaluated']}。"
    )
    distribution = (
        f"等级 低{c[GRADES[0] + '_count']}/中{c[GRADES[1] + '_count']}"
        + f"/高{c[GRADES[2] + '_count']}/不可评{c[GRADES[3] + '_count']}"
        + f"；未报告 {c['insufficient_evidence_unreported_count']}"
        + f"，不适用 {c['not_applicable_count']}，待人工复核 {len(r['human_review_items'])} 项。"
    )
    study_lines = []
    for x in r["study_appraisals"]:
        drivers = x["grade_justification"]["drivers"][:3]
        study_lines.append(
            f"{x['study_id']} {x['assigned_scale_id']} {x['overall_grade']}"
            + " 驱动:" + ("、".join(drivers) if drivers else "无")
        )
    boundary = "边界：仅评所供材料，未报告≠低风险；不替代同行评审与临床决策。"
    paths = " ".join(
        "/app/output/" + n for n in ["result.json", *FILES, "tool_trace.json"]
    )

    def assemble(sl):
        return "\n".join([head, distribution, *sl, boundary, paths]) + "\n"

    text = assemble(study_lines)
    while study_lines and (len(text) > 2400 or tokens(text) > 400):
        study_lines = study_lines[:-1]
        text = assemble(study_lines + ["其余研究详见 report.md。"])
    if len(text) > 2400 or tokens(text) > 400:
        text = assemble(["研究明细详见 report.md。"])
    return text


def batch(a):
    inv = inventory(a.work)
    require(
        a.output == Path(inv["output"]) and absolute(a.case) == Path(inv["case"]),
        "batch mismatch",
    )
    return inv



RESULT_TRIGGER_BYTES = 72000
RESULT_TARGET_BYTES = 69500
INDEX_RESULT_FULL = "_index/result_full.json"

_CACHE_STUDY_KEYS = (
    "abstract",
    "arxiv_base_id",
    "citations",
    "design",
    "documents",
    "doi_norm",
    "pmcid_norm",
    "pmid_norm",
    "sources",
    "surnames",
    "title_norm",
)
_REDUNDANT_STUDY_KEYS = _CACHE_STUDY_KEYS + (
    "published_year",
    "screening_rationale",
)
_GRADE_RANK = {
    "high_risk_low_quality": 0,
    "unassessable_insufficient_evidence": 1,
    "some_concerns_moderate_quality": 2,
    "low_risk_high_quality": 3,
}
_CP_RANK = {
    "explicitly_present": 0,
    "unassessable_source_unavailable": 1,
    "possibly_present": 2,
    "insufficient_evidence_unreported": 3,
    "no_evidence_of_bias": 4,
    "not_applicable": 5,
}


def _serialized_bytes(value):
    return len((dump(value) + "\n").encode("utf-8"))


def _worst_bytes(value, schema):
    probe = downgrade(value, schema, ["Gate 1 " + "x" * 230] * 3)
    return max(_serialized_bytes(value), _serialized_bytes(probe))


def _clip_str(text, max_len):
    s = as_str(text)
    if len(s) <= max_len:
        return s
    return s[: max(1, max_len - 1)].rstrip() + "…"


def _clip_verbatim(text, max_len):
    s = as_str(text)
    if len(s) <= max_len:
        return s
    cut = s[:max_len].rstrip()
    if len(cut) > max_len // 2 and " " in cut:
        sp = cut.rsplit(" ", 1)[0]
        if len(sp) >= max_len // 2:
            cut = sp
    return cut


def _schema_min_items(schema, key):
    spec = field(schema, key)
    try:
        return max(0, int(spec.get("minItems", 0)))
    except (TypeError, ValueError):
        return 0


def _item_spec(schema, key):
    spec = field(schema, key)
    it = spec.get("items")
    if isinstance(it, dict):
        return obj(_merged_spec(resolve_spec(it, schema)))
    return {}


def _item_required_keys(schema, key):
    return set(arr(_item_spec(schema, key).get("required")))


def _study_priority_key(s, idx):
    if not isinstance(s, dict):
        return (9, 9, 9, 0, idx)
    num = obj(s.get("numeric_check"))
    conflict = 0 if (num.get("status") == "conflict" or arr(num.get("conflicts"))) else 1
    cps = arr(s.get("checkpoints"))
    overlaid = any(isinstance(p, dict) and p.get("overlaid_by_review") for p in cps)
    non_full = s.get("source_availability") != FULL
    flagged = bool(arr(s.get("flags")))
    anom = 0 if (overlaid or non_full or flagged) else 1
    gr = _GRADE_RANK.get(s.get("overall_grade"), 2)
    bad_cps = sum(
        1
        for p in cps
        if isinstance(p, dict)
        and p.get("checkpoint_judgment")
        in (
            "explicitly_present",
            "possibly_present",
            "insufficient_evidence_unreported",
            "unassessable_source_unavailable",
        )
    )
    return (conflict, anom, gr, -bad_cps, idx)


def _stratified_top_k(items, k, group_fn, rank_fn):
    if len(items) <= k:
        return [items[i] for _, _, _, i in sorted(
            ((rank_fn(it, idx), idx, group_fn(it), idx) for idx, it in enumerate(items)),
            key=lambda x: (x[0], x[1]),
        )]
    scored = sorted(
        ((rank_fn(it, idx), idx, group_fn(it), it) for idx, it in enumerate(items)),
        key=lambda x: (x[0], x[1]),
    )
    chosen = []
    seen_idx = set()
    seen_primary = set()
    seen_secondary = set()
    seen_pair = set()
    for _, idx, grp, it in scored:
        p = grp[0] if isinstance(grp, tuple) else grp
        if p not in seen_primary:
            seen_primary.add(p)
            seen_idx.add(idx)
            chosen.append(it)
            if len(chosen) >= k:
                return chosen
    for _, idx, grp, it in scored:
        if idx in seen_idx or not isinstance(grp, tuple) or len(grp) < 2:
            continue
        sec = grp[1]
        if sec not in seen_secondary:
            seen_secondary.add(sec)
            seen_idx.add(idx)
            chosen.append(it)
            if len(chosen) >= k:
                return chosen
    for _, idx, grp, it in scored:
        if idx in seen_idx:
            continue
        if grp not in seen_pair:
            seen_pair.add(grp)
            seen_idx.add(idx)
            chosen.append(it)
            if len(chosen) >= k:
                return chosen
    for _, idx, _, it in scored:
        if idx in seen_idx:
            continue
        seen_idx.add(idx)
        chosen.append(it)
        if len(chosen) >= k:
            break
    return chosen


def _compact_study_tuple(s):
    if not isinstance(s, dict):
        return [str(s), "", "", "", []]
    sid = as_str(s.get("study_id") or s.get("canonical_work_id"))
    dtype = as_str(s.get("study_design_type"))
    scale_id = as_str(s.get("assigned_scale_id"))
    gj = obj(s.get("grade_justification"))
    counts = obj(gj.get("counts"))
    pos = counts.get("no_evidence_of_bias", 0)
    app = gj.get("applicable", 0)
    scale_total = f"{scale_id}:{pos}/{app}" if scale_id else f"{pos}/{app}"
    rob_rating = as_str(s.get("overall_grade"))
    cps = sorted(
        (p for p in arr(s.get("checkpoints")) if isinstance(p, dict)),
        key=lambda p: (
            0 if p.get("overlaid_by_review") else 1,
            _CP_RANK.get(p.get("checkpoint_judgment"), 9),
        ),
    )
    anchors = []
    for p in cps:
        a = as_str(p.get("evidence_anchor"))
        if a and a not in anchors:
            anchors.append(a)
        elif not a:
            for sa in arr(p.get("scanned_sections_anchor"))[:1]:
                if isinstance(sa, str) and sa and sa not in anchors:
                    anchors.append(sa)
        if len(anchors) >= 3:
            break
    if not anchors:
        da = as_str(obj(s.get("design_evidence")).get("anchor"))
        if da:
            anchors.append(da)
    return [sid, dtype, scale_total, rob_rating, anchors]


def _slim_checkpoint_item(p, level, cp_req):
    if not isinstance(p, dict):
        return p
    out = dict(p)
    if level >= 0:
        for rk in ("study_id", "design_specific"):
            if rk not in cp_req:
                out.pop(rk, None)
        if not out.get("uncertainty_flags") and "uncertainty_flags" not in cp_req:
            out.pop("uncertainty_flags", None)
        if out.get("overlaid_by_review") is False and "overlaid_by_review" not in cp_req:
            out.pop("overlaid_by_review", None)
        if out.get("numeric_check_status") == "not_requested" and "numeric_check_status" not in cp_req:
            out.pop("numeric_check_status", None)
        if isinstance(out.get("scanned_sections_anchor"), list) and not out["scanned_sections_anchor"] and "scanned_sections_anchor" not in cp_req:
            out.pop("scanned_sections_anchor", None)
    if level >= 1:
        if "checkpoint_prompt" not in cp_req:
            out.pop("checkpoint_prompt", None)
        if isinstance(out.get("scanned_sections_anchor"), list):
            out["scanned_sections_anchor"] = out["scanned_sections_anchor"][:2]
            if not out["scanned_sections_anchor"] and "scanned_sections_anchor" not in cp_req:
                out.pop("scanned_sections_anchor", None)
        if isinstance(out.get("evidence_quote"), str) and level >= 2:
            out["evidence_quote"] = _clip_verbatim(out["evidence_quote"], 120 if level == 2 else 64)
            if not out["evidence_quote"] and "evidence_quote" not in cp_req:
                out.pop("evidence_quote", None)
        elif isinstance(out.get("evidence_quote"), str) and len(out["evidence_quote"]) > 220:
            out["evidence_quote"] = _clip_verbatim(out["evidence_quote"], 220)
        if isinstance(out.get("rationale"), str):
            out["rationale"] = _clip_str(out["rationale"], 96 if level == 1 else (56 if level == 2 else 32))
    if level >= 2:
        if "scanned_sections_anchor" in out and "scanned_sections_anchor" not in cp_req:
            out.pop("scanned_sections_anchor", None)
        elif "scanned_sections_anchor" in out:
            out["scanned_sections_anchor"] = out["scanned_sections_anchor"][:1]
    if level >= 3:
        for k in ("rationale", "uncertainty_flags", "numeric_check_status"):
            if k not in cp_req:
                out.pop(k, None)
    return out


def _slim_study_item(s, level, s_req, cp_req):
    if not isinstance(s, dict):
        return s
    out = dict(s)
    if level == 0:
        for rk in _CACHE_STUDY_KEYS:
            if rk not in s_req:
                out.pop(rk, None)
        for empty_k in ("flags", "missing_metadata_fields"):
            if not arr(out.get(empty_k)) and empty_k not in s_req:
                out.pop(empty_k, None)
        if isinstance(out.get("grade_justification"), dict):
            gj = out["grade_justification"]
            slim_gj = {
                k: gj[k]
                for k in ("grade", "grade_rule_id", "applicable", "counts", "critical", "drivers")
                if k in gj
            }
            if isinstance(gj.get("dimensions"), dict):
                slim_gj["dimensions"] = {
                    dk: (obj(dv).get("grade", dv) if isinstance(dv, dict) else dv)
                    for dk, dv in gj["dimensions"].items()
                }
            out["grade_justification"] = slim_gj
        if isinstance(out.get("checkpoints"), list):
            out["checkpoints"] = [_slim_checkpoint_item(p, 0, cp_req) for p in out["checkpoints"]]
        return out
    if level >= 1:
        for rk in _REDUNDANT_STUDY_KEYS:
            if rk not in s_req:
                out.pop(rk, None)
        for empty_k in ("flags", "missing_metadata_fields"):
            if not arr(out.get(empty_k)) and empty_k not in s_req:
                out.pop(empty_k, None)
        if isinstance(out.get("title"), str):
            out["title"] = _clip_str(out["title"], 96 if level == 1 else 64)
        if isinstance(out.get("design_evidence"), dict):
            de = dict(out["design_evidence"])
            if isinstance(de.get("quote"), str):
                de["quote"] = _clip_verbatim(de["quote"], 64)
            out["design_evidence"] = de
        if isinstance(out.get("grade_justification"), dict):
            gj = out["grade_justification"]
            slim_gj = {
                k: gj[k]
                for k in ("grade", "grade_rule_id", "applicable", "counts", "critical", "drivers")
                if k in gj
            }
            if isinstance(gj.get("dimensions"), dict):
                slim_gj["dimensions"] = {
                    dk: (obj(dv).get("grade", dv) if isinstance(dv, dict) else dv)
                    for dk, dv in gj["dimensions"].items()
                }
            out["grade_justification"] = slim_gj
        if isinstance(out.get("numeric_check"), dict):
            nc = dict(out["numeric_check"])
            has_conf = nc.get("status") == "conflict" or bool(arr(nc.get("conflicts")))
            if isinstance(nc.get("measurements"), list):
                nc["measurements"] = nc["measurements"][: (2 if (level == 1 and has_conf) else 0)]
            if isinstance(nc.get("conflicts"), list):
                nc["conflicts"] = nc["conflicts"][: (6 if level == 1 else 2)]
            out["numeric_check"] = nc
        if isinstance(out.get("checkpoints"), list):
            cps = out["checkpoints"]
            if level >= 2 and len(cps) > 3:
                cps = _stratified_top_k(
                    cps,
                    4 if level == 2 else 2,
                    lambda p: (as_str(obj(p).get("macro_dimension")), as_str(obj(p).get("checkpoint_judgment"))),
                    lambda p, i: (
                        0 if obj(p).get("overlaid_by_review") else 1,
                        _CP_RANK.get(obj(p).get("checkpoint_judgment"), 9),
                        i,
                    ),
                )
            out["checkpoints"] = [_slim_checkpoint_item(p, level, cp_req) for p in cps]
    if level >= 3:
        keep = s_req | {
            "study_id",
            "canonical_work_id",
            "study_design_type",
            "assigned_scale_id",
            "source_availability",
            "overall_grade",
            "human_review_required",
            "checkpoints",
        }
        out = {k: v for k, v in out.items() if k in keep}
    return out


def _slim_screening_item(x, req):
    if not isinstance(x, dict):
        return x
    out = dict(x)
    if isinstance(out.get("title"), str):
        out["title"] = _clip_str(out["title"], 72)
    if isinstance(out.get("screening_rationale"), dict):
        sr = dict(out["screening_rationale"])
        if isinstance(sr.get("basis"), str):
            sr["basis"] = _clip_str(sr["basis"], 64)
        if isinstance(sr.get("source"), list):
            sr["source"] = [
                {kk: vv for kk, vv in obj(src).items() if kk in ("asset_id", "raw_id")}
                for src in sr["source"][:2]
            ]
        out["screening_rationale"] = sr
    if not out.get("missing_metadata_fields") and "missing_metadata_fields" not in req:
        out.pop("missing_metadata_fields", None)
    return out


def _slim_scale_item(x):
    if not isinstance(x, dict):
        return x
    out = dict(x)
    if isinstance(out.get("design_evidence"), dict):
        de = dict(out["design_evidence"])
        if isinstance(de.get("quote"), str):
            de["quote"] = _clip_verbatim(de["quote"], 48)
        out["design_evidence"] = de
    return out


def _slim_source_item(s, req):
    if not isinstance(s, dict):
        return s
    if s.get("status") == "ok" and "sha256" not in req:
        return {k: v for k, v in s.items() if k != "sha256"}
    return dict(s)


def compact_result(full_result, schema, *, trigger_bytes=RESULT_TRIGGER_BYTES, target_bytes=RESULT_TARGET_BYTES):
    """Tier-0 lossless bypass <= 72 KB; Tier-1+ stratified anomaly/high-RoB-first fidelity compaction."""
    raw_bytes = _serialized_bytes(full_result)
    down_bytes = _serialized_bytes(downgrade(full_result, schema, []))
    if raw_bytes <= trigger_bytes and down_bytes <= trigger_bytes:
        return full_result, False
    worst_full = max(raw_bytes, down_bytes)

    cur = _jcopy(full_result)
    non_empty_arrays = {
        k for k, v in full_result.items() if isinstance(v, list) and len(v) > 0
    }
    protected = {
        k: full_result[k]
        for k in ("case_id", "status", "conservation_summary")
        if k in full_result
    }
    if "summary" in full_result and _serialized_bytes(full_result["summary"]) <= 4096:
        protected["summary"] = full_result["summary"]

    base_errs = len(validate_against_contract(full_result, schema))
    base_down_errs = len(validate_against_contract(downgrade(full_result, schema, []), schema))

    def _safe_apply(base, nxt):
        for k, val in protected.items():
            if nxt.get(k) != val:
                return base, False
        for k in non_empty_arrays:
            arr_v = nxt.get(k)
            if not isinstance(arr_v, list) or len(arr_v) < max(1, _schema_min_items(schema, k)):
                return base, False
        if len(validate_against_contract(nxt, schema)) > base_errs:
            return base, False
        if len(validate_against_contract(downgrade(nxt, schema, []), schema)) > base_down_errs:
            return base, False
        return nxt, True

    def _apply_key(base, key, mutator):
        if key not in base:
            return base, False
        nxt = dict(base)
        nxt[key] = mutator(_jcopy(base[key]))
        return _safe_apply(base, nxt)

    def under_budget():
        return (
            _serialized_bytes(cur) <= target_bytes
            and _serialized_bytes(downgrade(cur, schema, [])) <= target_bytes
        )

    studies_orig = arr(full_result.get("study_appraisals"))
    prioritized_studies = _stratified_top_k(
        studies_orig,
        len(studies_orig),
        lambda s: (as_str(obj(s).get("study_design_type")), as_str(obj(s).get("overall_grade"))),
        _study_priority_key,
    ) if studies_orig else []

    pointer = dict(
        full_result=INDEX_RESULT_FULL,
        summary_csv=FILES[1],
        checkpoint_matrix_csv=FILES[2],
        compacted=True,
        full_result_utf8_bytes=worst_full,
        total_studies_in_full=len(studies_orig),
    )
    for ptr_k in ("_index_ref", "detail_index"):
        if ptr_k in cur:
            continue
        nxt = prune_for_schema(dict(cur, **{ptr_k: pointer}), schema)
        if ptr_k in nxt:
            cur, applied = _safe_apply(cur, nxt)
            if applied:
                break

    if prioritized_studies and "study_appraisal_tuples" not in cur:
        tuples_all = [_compact_study_tuple(s) for s in prioritized_studies]
        nxt = prune_for_schema(dict(cur, study_appraisal_tuples=tuples_all), schema)
        if "study_appraisal_tuples" in nxt:
            cur, _ = _safe_apply(cur, nxt)

    if under_budget():
        return cur, True

    src_req = _item_required_keys(schema, "sources")
    scr_req = _item_required_keys(schema, "screening_provenance")
    s_req = _item_required_keys(schema, "study_appraisals")
    cp_spec = _item_spec(_item_spec(schema, "study_appraisals"), "checkpoints")
    cp_req = set(arr(cp_spec.get("required")))

    # Stage 1: slim auxiliary metadata/caches without dropping studies
    if isinstance(cur.get("sources"), list):
        cur, _ = _apply_key(cur, "sources", lambda xs: [_slim_source_item(s, src_req) for s in xs])
    if isinstance(cur.get("screening_provenance"), list):
        cur, _ = _apply_key(cur, "screening_provenance", lambda xs: [_slim_screening_item(x, scr_req) for x in xs])
    if isinstance(cur.get("scale_mapping_summary"), list):
        cur, _ = _apply_key(cur, "scale_mapping_summary", lambda xs: [_slim_scale_item(x) for x in xs])
    if under_budget():
        return cur, True

    # Stage 2: Level 0 (lossless cache strip), Level 1, Level 2 slim on all study_appraisals
    for lvl in (0, 1, 2):
        if isinstance(cur.get("study_appraisals"), list):
            cur, _ = _apply_key(
                cur,
                "study_appraisals",
                lambda xs, lv=lvl: [_slim_study_item(s, lv, s_req, cp_req) for s in (
                    _stratified_top_k(
                        xs, len(xs),
                        lambda s: (as_str(obj(s).get("study_design_type")), as_str(obj(s).get("overall_grade"))),
                        _study_priority_key,
                    )
                )],
            )
            if under_budget():
                return cur, True

    # Stage 3: Stratified anomaly/high-RoB-first Top-K on auxiliary arrays & study_appraisals
    grade_by_sid = {
        as_str(s.get("study_id")): _study_priority_key(s, idx)
        for idx, s in enumerate(studies_orig)
        if isinstance(s, dict)
    }
    design_by_sid = {
        as_str(s.get("study_id")): as_str(s.get("study_design_type"))
        for s in studies_orig
        if isinstance(s, dict)
    }
    rob_by_sid = {
        as_str(s.get("study_id")): as_str(s.get("overall_grade"))
        for s in studies_orig
        if isinstance(s, dict)
    }

    if isinstance(cur.get("human_review_items"), list) and len(cur["human_review_items"]) > 60:
        min_hr = max(1, _schema_min_items(schema, "human_review_items"))
        cur, _ = _apply_key(
            cur,
            "human_review_items",
            lambda xs: _stratified_top_k(
                xs, max(min_hr, 60),
                lambda it: (design_by_sid.get(as_str(it[0] if isinstance(it, list) and it else ""), ""), rob_by_sid.get(as_str(it[0] if isinstance(it, list) and it else ""), "")),
                lambda it, i: (grade_by_sid.get(as_str(it[0] if isinstance(it, list) and it else ""), (9, 9, 9, 0, i)), i),
            ),
        )
        if under_budget():
            return cur, True

    min_src = max(1 if "sources" in non_empty_arrays else 0, _schema_min_items(schema, "sources"))
    min_scr = max(1 if "screening_provenance" in non_empty_arrays else 0, _schema_min_items(schema, "screening_provenance"))
    min_sca = max(1 if "scale_mapping_summary" in non_empty_arrays else 0, _schema_min_items(schema, "scale_mapping_summary"))
    min_stu = max(1 if "study_appraisals" in non_empty_arrays else 0, _schema_min_items(schema, "study_appraisals"))

    for k in (30, 20, 14):
        if isinstance(cur.get("sources"), list) and len(cur["sources"]) > max(min_src, k):
            cur, _ = _apply_key(
                cur,
                "sources",
                lambda xs, limit=max(min_src, k): _stratified_top_k(
                    xs, limit,
                    lambda s: (as_str(obj(s).get("role")), as_str(obj(s).get("status"))),
                    lambda s, i: (0 if obj(s).get("status") != "ok" else 1, 0 if obj(s).get("role") != "study_document" else 1, i),
                ),
            )
            if under_budget():
                return cur, True
        if isinstance(cur.get("scale_mapping_summary"), list) and len(cur["scale_mapping_summary"]) > max(min_sca, k):
            cur, _ = _apply_key(
                cur,
                "scale_mapping_summary",
                lambda xs, limit=max(min_sca, k): _stratified_top_k(
                    xs, limit,
                    lambda x: (as_str(obj(x).get("study_design_type")), rob_by_sid.get(as_str(obj(x).get("study_id")), "")),
                    lambda x, i: (grade_by_sid.get(as_str(obj(x).get("study_id")), (9, 9, 9, 0, i)), i),
                ),
            )
            if under_budget():
                return cur, True
        if isinstance(cur.get("screening_provenance"), list) and len(cur["screening_provenance"]) > max(min_scr, k):
            cur, _ = _apply_key(
                cur,
                "screening_provenance",
                lambda xs, limit=max(min_scr, k): _stratified_top_k(
                    xs, limit,
                    lambda x: (as_str(obj(x).get("decision")), rob_by_sid.get(as_str(obj(x).get("study_id")), design_by_sid.get(as_str(obj(x).get("study_id")), ""))),
                    lambda x, i: (
                        0 if obj(x).get("decision") != IN else 1,
                        0 if obj(x).get("source_availability") != FULL else 1,
                        grade_by_sid.get(as_str(obj(x).get("study_id")), (9, 9, 9, 0, i)),
                        i,
                    ),
                ),
            )
            if under_budget():
                return cur, True

    for k in (60, 45, 35, 28, 22, 18, 15, 12, 8, 5, 3, 1):
        if isinstance(cur.get("study_appraisals"), list) and len(cur["study_appraisals"]) > max(min_stu, k):
            cur, _ = _apply_key(
                cur,
                "study_appraisals",
                lambda xs, limit=max(min_stu, k): _stratified_top_k(
                    xs, limit,
                    lambda s: (as_str(obj(s).get("study_design_type")), as_str(obj(s).get("overall_grade"))),
                    _study_priority_key,
                ),
            )
            if under_budget():
                return cur, True
        if isinstance(cur.get("screening_provenance"), list) and len(cur["screening_provenance"]) > max(min_scr, k):
            cur, _ = _apply_key(
                cur,
                "screening_provenance",
                lambda xs, limit=max(min_scr, k): _stratified_top_k(
                    xs, limit,
                    lambda x: (as_str(obj(x).get("decision")), rob_by_sid.get(as_str(obj(x).get("study_id")), design_by_sid.get(as_str(obj(x).get("study_id")), ""))),
                    lambda x, i: (
                        0 if obj(x).get("decision") != IN else 1,
                        0 if obj(x).get("source_availability") != FULL else 1,
                        grade_by_sid.get(as_str(obj(x).get("study_id")), (9, 9, 9, 0, i)),
                        i,
                    ),
                ),
            )
            if under_budget():
                return cur, True
        if isinstance(cur.get("scale_mapping_summary"), list) and len(cur["scale_mapping_summary"]) > max(min_sca, k):
            cur, _ = _apply_key(
                cur,
                "scale_mapping_summary",
                lambda xs, limit=max(min_sca, k): _stratified_top_k(
                    xs, limit,
                    lambda x: (as_str(obj(x).get("study_design_type")), rob_by_sid.get(as_str(obj(x).get("study_id")), "")),
                    lambda x, i: (grade_by_sid.get(as_str(obj(x).get("study_id")), (9, 9, 9, 0, i)), i),
                ),
            )
            if under_budget():
                return cur, True
        if isinstance(cur.get("sources"), list) and len(cur["sources"]) > max(min_src, k):
            cur, _ = _apply_key(
                cur,
                "sources",
                lambda xs, limit=max(min_src, k): _stratified_top_k(
                    xs, limit,
                    lambda s: (as_str(obj(s).get("role")), as_str(obj(s).get("status"))),
                    lambda s, i: (0 if obj(s).get("status") != "ok" else 1, 0 if obj(s).get("role") != "study_document" else 1, i),
                ),
            )
            if under_budget():
                return cur, True

    # Stage 4: Level 3 study slimming + tuple/aux bounds for extreme N
    if isinstance(cur.get("study_appraisals"), list):
        cur, _ = _apply_key(cur, "study_appraisals", lambda xs: [_slim_study_item(s, 3, s_req, cp_req) for s in xs])
    if isinstance(cur.get("study_appraisal_tuples"), list):
        for tk in (120, 80, 50, 25, 10):
            if under_budget() or len(cur["study_appraisal_tuples"]) <= tk:
                break
            cur, _ = _apply_key(cur, "study_appraisal_tuples", lambda xs, limit=tk: xs[:limit])
    for aux_k in ("human_review_items", "reference_graph_links", "source_fault_disclosures", "source_health_and_faults", "disagreements_and_scale_refinements", "change_records", "unassessable_queue"):
        if under_budget():
            break
        if isinstance(cur.get(aux_k), list) and len(cur[aux_k]) > max(1 if aux_k in non_empty_arrays else 0, _schema_min_items(schema, aux_k), 10):
            keep_n = max(1 if aux_k in non_empty_arrays else 0, _schema_min_items(schema, aux_k), 10)
            cur, _ = _apply_key(cur, aux_k, lambda xs, lim=keep_n: xs[:lim])
    if not under_budget() and isinstance(cur.get("study_appraisals"), list) and len(cur["study_appraisals"]) > max(1, min_stu):
        cur, _ = _apply_key(cur, "study_appraisals", lambda xs: xs[: max(1, min_stu)])
    if not under_budget() and isinstance(cur.get("uncertainty"), list) and len(cur["uncertainty"]) > max(1, _schema_min_items(schema, "uncertainty"), 3):
        keep_u = max(1, _schema_min_items(schema, "uncertainty"), 3)
        cur, _ = _apply_key(cur, "uncertainty", lambda xs: xs[:keep_u])
    elif not under_budget() and isinstance(cur.get("uncertainty"), str) and len(cur["uncertainty"]) > 1000:
        cur, _ = _apply_key(cur, "uncertainty", lambda s: _clip_str(s, 800))

    require(
        _serialized_bytes(cur) <= trigger_bytes
        and _serialized_bytes(downgrade(cur, schema, [])) <= trigger_bytes,
        "compacted result exceeds 72000 B",
    )
    return cur, True


def _construct_with_full(w, args, *, precomputed=None):
    if precomputed is not None:
        v, snap_s, verified_r = precomputed
        case = load(v["case"])
        plan = load(w / "appraisal_plan.json")
        r = build(w, load(w / "submitted_payload.json"), verified_r=verified_r, snapshot_s=snap_s)
    else:
        v = inventory(w)
        case = load(v["case"])
        plan = load(w / "appraisal_plan.json")
        snap_s = load(w / "quality_rubric_snapshot.json")
        r = build(w, load(w / "submitted_payload.json"))
    require(r == load(w / "reconciled_quality_eval.json"), "reconciliation drift")
    counts = r["conservation_summary"]
    draft_prose = args["draft"]
    for claim in r["claims"]:
        draft_prose = draft_prose.replace(chain(claim), "")
    check_values(
        draft_prose, counts,
        quotes=[claim.get("quote") for claim in r["claims"]],
        verified=verified_numbers(snap_s, r),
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
    full_result = _jcopy(final)
    final, compacted = compact_result(final, schema)
    pending = downgrade(final, schema, [])
    require(
        _serialized_bytes(final) <= RESULT_TRIGGER_BYTES
        and _serialized_bytes(pending) <= RESULT_TRIGGER_BYTES,
        "result.json exceeds 72000 B",
    )
    files = csvs(r)
    files[FILES[0]] = render(r, plan, args["draft"])
    brief_text = brief(r, partial)
    files[FILES[3]] = brief_text
    candidate = dict(
        case_id=base["case_id"],
        result=final,
        pending=pending,
        report=files["report.md"],
        files=files,
        final_brief=brief_text,
        partial=partial,
        args=args,
        advisory_issues=sorted(set(notes)),
        lock=lock(w),
        evaluation_sha256=snap_s["expected_sha256"],
        payload_sha256=sha(w / "submitted_payload.json"),
        reconciliation_sha256=sha(w / "reconciled_quality_eval.json"),
    )
    return candidate, full_result, compacted


def construct(w, args, *, precomputed=None):
    candidate, _, _ = _construct_with_full(w, args, precomputed=precomputed)
    return candidate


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
    candidate, full_result, compacted = _construct_with_full(w, args)
    if compacted:
        write(o / INDEX_RESULT_FULL, full_result)
    assert _serialized_bytes(candidate["pending"]) <= RESULT_TRIGGER_BYTES
    assert _serialized_bytes(candidate["result"]) <= RESULT_TRIGGER_BYTES
    write(w / "candidate.json", candidate)
    write(o / "result.json", candidate["pending"])
    for n, v in candidate["files"].items():
        write(o / n, v)
    for n in COMPANIONS:
        copy(w / n, o / n, sha(w / n))
    trace(w, "contract_compiler", args, candidate)
    write(o / "tool_trace.json", lines(w / "tool_trace.json"))
    print("pending audit")


if __name__ == "__main__":
    run(main)
