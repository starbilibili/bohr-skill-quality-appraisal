"""Independent conservation, evidence and authored claim checks."""

from checkpoint_evidence_evaluator import *
from common import ErrorAccumulator
from functools import partial

CATEGORIES = "scope_and_scale_mapping corpus_and_screening_provenance checkpoint_evidence_grounding abstention_and_bias_grading conservation_and_reconciliation boundaries_and_review_overlay".split()
LABELS = dict(
    total_raw_candidates="(?:原始)?候选(?:文献|条目)?|raw candidates?",
    total_canonical_works="规范(?:文献)?|去重后(?:文献)?|canonical works?|唯一文献",
    included_for_appraisal_count="纳入(?:评价|文献|研究)?|included",
    excluded_count="排除(?:文献|研究)?|excluded",
    total_checkpoints_evaluated="检查点|checkpoints?|各态之和|各状态之和",
    fulltext_appraised_count="全文评价",
    within_batch_dedup_merged_count="合并|去重合并",
    total_appraised_studies="评价文献",
    corrupt_or_unparseable_count="损坏",
    unavailable_source_unassessable_count="全文不可用",
)
LABELS.update(
    {
        k + "_count": v
        for k, v in zip(
            SCALES["states"] + GRADES,
            [
                "未见偏倚",
                "可能存在",
                "明确存在",
                "未报告",
                "不适用",
                "来源不可用",
                "低风险",
                "中风险",
                "高风险",
                "不可评价",
            ],
        )
    }
)


LOCAL_SUBJECT = re.compile(
    r"(?<![A-Z0-9_])(?:CW\d+|RoB\s*2|"
    + "|".join(map(re.escape, SCALES["scales"]))
    + r")(?![A-Z0-9_])", re.I
)
LOCAL_KEYS = {"total_checkpoints_evaluated", *(k + "_count" for k in SCALES["states"])}


def verified_numbers(snapshot, result):
    """Only numeric cells linked to appraised studies and replayed measurements."""
    numbers = set()
    for study in result["study_appraisals"]:
        numbers.update(m["value"] for m in study["numeric_check"]["measurements"])
        for row in source_rows(study, snapshot):
            if row.get("table"):
                for cell in row["text"].split(" | "):
                    value = cell.partition("=")[2].strip()
                    if re.fullmatch(r"\d+", value):
                        numbers.add(value)
            elif "|" in row["text"] and not row.get("same_page"):
                numbers.update(re.findall(r"(?<=\|)[ \t]*(\d+)(?=[ \t]*\|)", row["text"]))
    return numbers


def without_quotes(text, quotes):
    for q in quotes:
        if q and not q.strip().isdigit():
            pattern = (r"(?<!\d)" if q[0].isdigit() else "") + re.escape(q)
            text = re.sub(pattern + (r"(?!\d)" if q[-1].isdigit() else ""), " ", text)
    return text


_VQN_CACHE = None
_HAS_DIGIT_VQN = re.compile(r"\d")
_LABEL_KEYS = list(LABELS)


_SKIP_VQN_KEYS = frozenset(
    TAX["skip"] + ["raw_task", "sources", "raw", "quote", "study_text", "abstract", "title"]
)


def _vqn_init():
    global _VQN_CACHE
    if _VQN_CACHE is None:
        name_parts = []
        for idx, (key, label) in enumerate(LABELS.items()):
            short = key.removesuffix("_count")
            k_pat = f"(?i:{key}|{short})" if short != key else f"(?i:{key})"
            name_parts.append(f"(?P<k_{idx}>{k_pat}|{label})")
        names = "|".join(name_parts)
        _VQN_CACHE = (
            re.compile(r"(?<!\d)(\d{4})[-年/](\d{1,2})(?:[-月/](\d{1,2})日?|月)?(?!\d)"),
            re.compile(r"(?i)(?<!\d)(?:19|20)\d{2}\s*(?:[-–—至]|vs\.?)\s*(?:19|20)\d{2}(?!\d)"),
            re.compile(TAX["scientific"]),
            re.compile(r"(?<=[;；])[ \t]*\d{1,3}\.[ \t]+"),
            re.compile(r"(?:^|(?<=[;；\s]))\d{1,2}\)[ \t]+", flags=re.M),
            re.compile(r"(?<![A-Za-z0-9_])(?:OR|RR|HR)[ \t]+(?:\d+(?:\.\d+)?|\.\d+)(?![\d.])"),
            re.compile(r"(?i)\b(?:R|S|W|O|Q|P|WQ|RQ)\d+\b|(?:ROB|NOS|COMP|ARRIVE|STROBE|AMSTAR|ROBINS|QUADAS)[A-Z0-9_]+_V\d+"),
            re.compile(r"(?i)\b(?:CW|R|C|F|A)\d+\b|\d+(?:\.\d+)?\s*(?:days?|mg/L|mmol/L|weeks?|hours?|kg)\b"),
            re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]{2,}(?:(?:-[A-Za-z0-9]+)*-\d+[A-Za-z0-9_-]*|\d+[A-Za-z0-9_-]*)(?![A-Za-z0-9_])"),
            re.compile(r"[。；;.!?！？\n]"),
            re.compile(r"全局|总体|整体|全部|总计|汇总|合计|总数|总量|overall|global|total|_count", re.I),
            re.compile(r"(?i)(?:不可评|unassessable)[ \t]*(\d+)[ \t]*项?"),
            re.compile(r"\b(?:19|20)\d{2}\b"),
            re.compile(TAX["study_units"]),
            re.compile(r"\d+"),
            re.compile(rf"(?:{names})[总一共数量计为有:：=是了 \t]*(?P<val>\d+)"),
            re.compile(rf"(?P<val>\d+)[ \t]*(?:篇|条|个|项|份|(?i:studies|trials?))?[ \t]*(?:{names})"),
            re.compile(rf"^[ \t]*(?:篇|条|个|项|份|(?i:studies|trials?))?[ \t]*(?:{names})(?![总一共数量计为有:：=是了 \t]*\d)"),
        )
    return _VQN_CACHE


def verify_quality_numbers(text, counts, quotes=(), verified=(), *, _prestripped=None):
    if _prestripped is None:
        if not _HAS_DIGIT_VQN.search(text):
            return []
        text = without_quotes(text, quotes)
    else:
        text = _prestripped
        if not _HAS_DIGIT_VQN.search(text):
            return []
    text = ANCHOR.sub(" ", text)
    if not _HAS_DIGIT_VQN.search(text):
        return []
    (
        _date_re, _yrange_re, _sci_re, _semi_re, _paren_re, _ratio_re,
        _scale_re, _id_re, _alnum_re, _split_re, _glob_re, _unass_re,
        _year_re, _unit_re, _dig_re, _fwd_re, _rev_re, _rev_follow_re,
    ) = _vqn_init()

    import datetime

    def date(m):
        try:
            datetime.date(int(m[1]), int(m[2]), int(m[3] or 1))
            return " "
        except ValueError:
            return m[0]

    text = _date_re.sub(date, text)
    text = _yrange_re.sub(" ", text)
    # Keep the subject until checkpoint and state counts have been scoped.
    text = LOCAL_SUBJECT.sub(" \ue000 ", text.replace("\ue000", " "))
    text = _sci_re.sub(" ", text)
    text = _semi_re.sub(" ", text)
    text = _paren_re.sub(" ", text)
    text = _ratio_re.sub(" ", text)
    text = _scale_re.sub(" ", text)
    text = _id_re.sub(" ", text)
    text = _alnum_re.sub(" ", text)
    errors = []
    def check_lbl(m):
        g = m.lastgroup
        if not g or g[0] != "k":
            g = next(k for k, v in m.groupdict().items() if v is not None and k[0] == "k")
        idx = int(g[2:])
        key = _LABEL_KEYS[idx]
        if key in LOCAL_KEYS:
            prefix = _split_re.split(text[:m.start()])[-1]
            _, subject, tail = prefix.rpartition("\ue000")
            if subject and not _glob_re.search(tail + m[0]):
                return " "
        if int(m["val"]) != counts.get(key):
            errors.append(m[0])
        return " "

    def check_fwd_lbl(m):
        if _rev_follow_re.match(text[m.end() :]):
            return m[0]
        return check_lbl(m)

    text = _fwd_re.sub(check_fwd_lbl, text)
    text = _rev_re.sub(check_lbl, text)

    def unassessable(m):
        if int(m[1]) not in (
            counts.get("unassessable_insufficient_evidence_count"),
            counts.get("unassessable_source_unavailable_count"),
        ):
            errors.append(m[0])
        return " "

    text = _unass_re.sub(unassessable, text)
    # Years and study units can also be explicit totals ("included 9 studies").
    text = _year_re.sub(" ", text)
    text = _unit_re.sub(" ", text)
    quoted = {q.strip() for q in quotes if q and q.strip().isdigit()}
    if any(n not in verified and n not in quoted for n in _dig_re.findall(text)):
        errors.append("unverified number " + text[:120])
    return errors


def check_values(value, counts, key="", depth=0, *, verified=(), quotes=()):
    if key in _SKIP_VQN_KEYS or key.endswith("_quote"):
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if k in counts:
                require(v == counts[k], "wrong aggregate " + k)
            elif not depth and k in ("year", "version", "schema_version"):
                continue
            else:
                check_values(v, counts, k, depth + 1, verified=verified, quotes=quotes)
    elif isinstance(value, list):
        for x in value:
            check_values(x, counts, key, depth + 1, verified=verified, quotes=quotes)
    elif isinstance(value, str):
        stripped = without_quotes(value, quotes) if quotes else value
        errors = overclaim_scan(stripped) + verify_quality_numbers(
            value, counts, quotes, verified, _prestripped=stripped
        )
        require(not errors, str(errors))
    elif type(value) in (float, int):
        require(False, "unverified numeric field " + key)


def audit(r, s, inv):
    c = r["conservation_summary"]
    rows = r["study_appraisals"]
    screen = r["screening_provenance"]
    inc = sum(x["decision"] == IN for x in screen)
    bad = sum(bool(x["fields"].get("_corrupt")) for x in inv["records"])
    require(
        len(inv["records"])
        == c["total_raw_candidates"]
        == inc + c["excluded_count"] + c["within_batch_dedup_merged_count"] + bad
        and bad == c["corrupt_or_unparseable_count"],
        "raw balance",
    )
    require(
        len(screen) == c["total_canonical_works"] == inc + c["excluded_count"]
        and inc
        == c["included_for_appraisal_count"]
        == len(rows)
        == c["fulltext_appraised_count"] + c["unavailable_source_unassessable_count"],
        "study balance",
    )
    states = Counter()
    grades = Counter()
    for x in rows:
        pts = x["checkpoints"]
        full = x["source_availability"] == FULL
        require(
            set(p["macro_dimension"] for p in pts) == set(SCALES["dimensions"]),
            "missing dimension",
        )
        evidence = {b["anchor"]: b["text"] for b in source_rows(x, s)}
        for p in pts:
            j = p["checkpoint_judgment"]
            states[j] += 1
            require(full == (j != SCALES["states"][5]), "fabricated full text")
            if j in SCALES["states"][:3]:
                require(
                    quote_in_text(
                        p["evidence_quote"], evidence.get(p["evidence_anchor"])
                    ),
                    "ungrounded",
                )
            if j == SCALES["states"][3]:
                require(
                    p["scanned_sections_anchor"] and x["overall_grade"] != GRADES[0],
                    "unsupported clearance",
                )
        g = compute_study_grade(pts, full, SCALES)["grade"]
        require(x["overall_grade"] == g, "grade drift")
        grades[g] += 1
    for cnt, labels, n in [
        (states, SCALES["states"], c["total_checkpoints_evaluated"]),
        (grades, GRADES, c["total_appraised_studies"]),
    ]:
        require(
            sum(cnt.values()) == n == sum(c[k + "_count"] for k in labels)
            and all(cnt[k] == c[k + "_count"] for k in labels),
            "state/grade balance",
        )


def scope_terms(scope, prefix, alt):
    value = scope.get(prefix + "_terms") or scope.get(alt + "_terms") or scope.get(alt) or []
    return [value] if isinstance(value, str) else [str(t) for t in value]


def workflow_answer(q, r, inv, plan, c):
    """Case-specific response anchored to verifiable records; never empty."""
    if not r["screening_provenance"] or not r["study_appraisals"]:
        question = dump(q["question"])
        return "依工单原文回答：" + question, "[case:workflow]", question
    scope = obj(plan.get("screening_scope"))
    inc = scope_terms(scope, "inclusion", "include")
    exc = scope_terms(scope, "exclusion", "exclude")
    counts_phrase = (
        f"原始候选 {c['total_raw_candidates']}，纳入 {c['included_for_appraisal_count']}，"
        f"排除 {c['excluded_count']}"
    )
    key = (str(q["id"]) + " " + dump(q["question"])).lower()
    if re.search(r"检索|查询|query|search|scope|范围", key):
        terms = inc + exc
        digit_terms = [t for t in terms if re.search(r"\d", t)]
        if terms and len(digit_terms) <= 1:
            parts = []
            if inc:
                parts.append("纳入词 " + "、".join(inc))
            if exc:
                parts.append("排除词 " + "、".join(exc))
            answer = (
                "按工单检索词匹配题名、摘要与正文：" + "，".join(parts) + "；"
                + counts_phrase + f"，去重合并 {c['within_batch_dedup_merged_count']}。"
            )
            quote = digit_terms[0] if digit_terms else (
                "inclusion_terms" if inc else "exclusion_terms"
            )
            if quote_in_text(quote, dump(scope)):
                return answer, "[plan:scope]", quote
        return (
            "按工单筛选范围逐条判定并留痕；" + counts_phrase
            + f"，去重合并 {c['within_batch_dedup_merged_count']}。",
            "[screen:provenance]",
            "decision",
        )
    if re.search(r"引文|参考|引用|reference|citation|追踪", key):
        return (
            "引文追踪单列参考图记录，文末书目不参与正文评级；全文不可用 "
            f"{c['unavailable_source_unassessable_count']} 篇排队补取，来源见筛选溯源。",
            "[screen:provenance]",
            "screening_rationale",
        )
    if re.search(r"更新|迭代|复核|iteration|update|review", key):
        return (
            "补取缺失原文后重新清点，再由独立评者复核分歧并保留原判；当前未报告 "
            f"{c['insufficient_evidence_unreported_count']}，来源不可用 "
            f"{c['unassessable_source_unavailable_count']}。",
            "[evaluation:counts]",
            "insufficient_evidence_unreported_count",
        )
    if re.search(r"评级|评价|质量|量表|quality|grade|rating|risk|偏倚", key):
        names = sorted({x["assigned_scale_id"] for x in plan["study_design_assignments"]})
        safe = [
            n for n in names
            if not re.search(r"\d", n)
            or re.fullmatch(r"(?i)(?:ROB|NOS|COMP|ARRIVE|STROBE|AMSTAR|ROBINS|QUADAS)[A-Z0-9_]+_V\d+", n)
        ]
        scale_note = "（" + "、".join(safe) + "）" if safe else ""
        return (
            "按研究设计匹配量表" + scale_note + "展开检查点；未报告不视为低风险，"
            f"来源不足时弃权；高风险 {c['high_risk_low_quality_count']}，"
            f"不可评价 {c['unassessable_insufficient_evidence_count']}。",
            "[evaluation:grades]",
            "grade_rule_id",
        )
    study_tags = [
        f"{x['study_id']}({x['study_design_type']}/{x['overall_grade']})"
        for x in r["study_appraisals"][:6]
    ]
    study_note = "，涵盖 " + "、".join(study_tags) if study_tags else ""
    return (
        "依本例核验结果回答：" + counts_phrase + study_note
        + f"；检查点总数 {c['total_checkpoints_evaluated']}，"
        + f"未报告 {c['insufficient_evidence_unreported_count']}，"
        "未报告不视为低风险，待补取来源与故障见弃权及故障记录。",
        "[evaluation:counts]",
        "included_for_appraisal_count",
    )


def template(w):
    r = recompute(w)
    inv = inventory(w)
    plan = load(w / "appraisal_plan.json")
    c = r["conservation_summary"]
    safe_scales = sorted({
        x["assigned_scale_id"]
        for x in r["study_appraisals"]
        if not re.search(r"\d", x["assigned_scale_id"])
        or re.fullmatch(r"(?i)(?:ROB|NOS|COMP|ARRIVE|STROBE|AMSTAR|ROBINS|QUADAS)[A-Z0-9_]+_V\d+", x["assigned_scale_id"])
    })
    scale_txt = "（" + "、".join(safe_scales[:6]) + "）" if safe_scales else ""
    grade_pairs = "、".join(
        f"{x['study_id']}:{x['overall_grade']}" for x in r["study_appraisals"][:5]
    )
    grade_txt = ("；各研究评级：" + grade_pairs) if grade_pairs else ""
    texts = [
        f"按研究设计匹配量表{scale_txt}，缺乏设计依据时采用通用条目。",
        f"原始候选 {c['total_raw_candidates']}，纳入 {c['included_for_appraisal_count']}，排除 {c['excluded_count']}，合并 {c['within_batch_dedup_merged_count']}。",
        "逐项记录非参考区正文与伴随表逐字证据及扫描范围，隔离参考文献与代码块。",
        f"未报告 {c['insufficient_evidence_unreported_count']}，来源不可用 {c['unassessable_source_unavailable_count']}，未报告不视为低风险{grade_txt}。",
        f"检查点总数 {c['total_checkpoints_evaluated']}，已核验设计—状态—等级—守恒四重平衡。",
        "仅供独立复核与人工裁决参考，分歧须保留原判、理由及量表改进记录。",
    ]
    anchors = [
        "[plan:scope]",
        "[screen:provenance]",
        "[evaluation:matrix]",
        "[evaluation:grades]",
        "[evaluation:counts]",
        "[plan:locks]",
    ]
    responses = []
    for q in inv["workflows"]:
        answer, anchor, quote = workflow_answer(q, r, inv, plan, c)
        require(
            not verify_quality_numbers(answer, c, quotes=[quote]),
            "template answer numbers",
        )
        responses.append(dict(id=q["id"], answer=answer, anchor=anchor, quote=quote))
    return dict(
        study_appraisals=r["study_appraisals"],
        screening_rationales=r["screening_provenance"],
        disagreements_and_scale_refinements=r["disagreements_and_scale_refinements"],
        source_fault_disclosures=inv["faults"],
        workflow_responses=responses,
        claims=[
            dict(id=f"C{i}", category=k, text=t, anchors=[a])
            for i, (k, t, a) in enumerate(zip(CATEGORIES, texts, anchors), 1)
        ],
        uncertainty=["自动匹配可能漏掉同义表述，需逐项核读。"],
        contract_values={},
    )


def build(w, payload, acc=None, *, verified_r=None, snapshot_s=None):
    own = acc is None
    if own:
        acc = ErrorAccumulator("reconcile")

    def fail():
        if own:
            raise ValueError("; ".join(acc.blocking_issues(5)))
        return None

    inv = inventory(w)
    if verified_r is None:
        s = load(w / "quality_rubric_snapshot.json")
        r = strip_private_raw_fields(recompute(w))
        audit(r, s, inv)
    else:
        s = snapshot_s
        r = verified_r
    for err in validate_against_contract(
        payload, load(ROOT / "schemas" / "quality_eval_payload.schema.json")
    ):
        acc.add("PAYLOAD_SCHEMA", str(err), path="$",
                fix_hint="按 schemas/quality_eval_payload.schema.json 修正字段类型与必填项。")
    for k, target in [
        ("study_appraisals", r["study_appraisals"]),
        ("screening_rationales", r["screening_provenance"]),
        ("source_fault_disclosures", inv["faults"]),
        (
            "disagreements_and_scale_refinements",
            r["disagreements_and_scale_refinements"],
        ),
    ]:
        acc.check(payload.get(k) == target, "VERIFIED_FIELD_CHANGED",
                  "changed verified field " + k, path="$." + k,
                  fix_hint="保留脚本已核验的 " + k + "，不要手工改动，如有异议走 review_overlay。")
    if acc.has_errors:
        return fail()
    c = r["conservation_summary"]
    _SYS_ANCHORS = frozenset({
        "[plan:scope]", "[plan:locks]", "[evaluation:counts]", "[evaluation:matrix]",
        "[evaluation:grades]", "[screen:provenance]", "[case:workflow]",
    })
    _need_idx = (
        any(obj(a).get("anchor") and obj(a).get("anchor") not in _SYS_ANCHORS for a in arr(payload.get("workflow_responses")))
        or any(
            not isinstance(ref, str) or ref not in _SYS_ANCHORS
            for x in arr(payload.get("claims"))
            for ref in arr(obj(x).get("anchors"))
        )
        or any(bool(obj(x).get("evidence_anchor")) for x in r["disagreements_and_scale_refinements"])
    )
    idx = load_evidence_index(w) if _need_idx else None
    check = partial(check_values, verified=verified_numbers(s, r))
    ev = {}
    if _need_idx:
        ev = {
            x["anchor"]: x["text"]
            for x in s["chunks"]
            if not x["in_references"] and not x["code"]
        }
        for x in r["study_appraisals"]:
            ev.update({b["anchor"]: b["text"] for b in source_rows(x, s)})
    ev.update(
        {
            "[plan:scope]": dump(s["plan"]["screening_scope"]),
            "[plan:locks]": dump(s["plan"]["non_overreach_locks"]),
            "[evaluation:counts]": dump(c),
            "[evaluation:matrix]": dump(r["study_appraisals"]),
            "[evaluation:grades]": dump(
                [x["grade_justification"] for x in r["study_appraisals"]]
            ),
            "[screen:provenance]": dump(r["screening_provenance"]),
        }
    )
    banned = {x["anchor"] for x in s["chunks"] if x["in_references"] or x["code"]}
    anchor_fix = (
        "禁用 :References: 或代码块锚点；请使用正文非参考区锚点或系统锚点 "
        "[plan:scope]/[plan:locks]/[screen:provenance]/[evaluation:counts]/"
        "[evaluation:matrix]/[evaluation:grades]。"
    )
    questions = {q["id"]: q for q in inv["workflows"]}
    responses = payload["workflow_responses"]
    acc.check(
        len(responses) == len(questions) == len(inv["workflows"]),
        "WORKFLOW_COVERAGE", "workflow coverage", path="$.workflow_responses",
        fix_hint="每个工单 workflow 问题须恰有一条响应，id 与工单一致。",
    )
    for a in responses:
        q = questions.pop(obj(a).get("id"), None)
        if q is None:
            acc.add("WORKFLOW_UNKNOWN_ID", "unknown workflow id " + str(obj(a).get("id")),
                    path="$.workflow_responses", fix_hint="使用工单 workflows 中的真实 id。")
            continue
        if obj(a).get("anchor") in banned:
            acc.add("WORKFLOW_ANCHOR_FORBIDDEN",
                    "forbidden anchor " + str(obj(a).get("anchor")),
                    path="$.workflow_responses[" + str(a.get("id")) + "].anchor",
                    fix_hint=anchor_fix)
        own_wf = verify_study_ownership(obj(a), index=idx) if idx is not None else {"ok": True}
        if not own_wf["ok"]:
            acc.add("WORKFLOW_OWNERSHIP_" + own_wf["code"].upper(),
                    own_wf["reason"],
                    path="$.workflow_responses[" + str(a.get("id")) + "].anchor",
                    fix_hint="workflow_responses 锚点须归属对应研究且不得引用参考文献或代码块。")
        try:
            require(
                a["answer"].strip()
                and quote_in_text(
                    a["quote"],
                    dump(q["question"])
                    if a["anchor"] == "[case:workflow]"
                    else ev.get(a["anchor"]),
                ),
                "bad workflow citation",
            )
        except (ValueError, KeyError, TypeError) as exc:
            acc.add("WORKFLOW_CITATION", str(exc), path="$.workflow_responses[" + str(a.get("id")) + "]",
                    fix_hint="answer 不得为空；quote 须逐字出自 anchor 对应记录。")
        try:
            check(a["answer"], c, quotes=[a.get("quote", "")])
        except ValueError as exc:
            acc.add("WORKFLOW_NUMBERS", str(exc), path="$.workflow_responses[" + str(a.get("id")) + "].answer",
                    fix_hint="答案中的总数须与 conservation_summary 一致，原文数字放入 quote。")
    claims = payload["claims"]
    acc.check(
        {x.get("category") for x in claims} >= set(CATEGORIES)
        and len({x.get("id") for x in claims}) == len(claims),
        "CLAIM_COVERAGE", "claim coverage", path="$.claims",
        fix_hint="六类 claims 各至少一条且 id 唯一。",
    )
    for x in claims:
        cid = str(obj(x).get("id"))
        if any(a in banned for a in arr(obj(x).get("anchors"))):
            acc.add("CLAIM_ANCHOR_FORBIDDEN", "forbidden anchor",
                    path="$.claims[" + cid + "].anchors", fix_hint=anchor_fix)
        own_cl = verify_study_ownership(obj(x), index=idx) if idx is not None else {"ok": True}
        if not own_cl["ok"]:
            acc.add("CLAIM_OWNERSHIP_" + own_cl["code"].upper(),
                    own_cl["reason"],
                    path="$.claims[" + cid + "].anchors",
                    fix_hint="claims 锚点须归属对应研究且不得引用参考文献或代码块。")
        try:
            require(
                re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", x["id"])
                and x["text"].strip()
                and "\n" not in x["text"]
                and x["anchors"]
                and all(a in ev for a in x["anchors"]),
                "claim grounding",
            )
            q = x.get("quote", "")
            if q:
                require(any(quote_in_text(q, ev[a]) for a in x["anchors"]), "claim quote")
            check(x["text"], c, quotes=[q])
            check(
                {
                    k: v
                    for k, v in x.items()
                    if k not in ("id", "category", "quote", "text", "anchors")
                },
                c,
            )
        except (ValueError, KeyError, TypeError) as exc:
            acc.add("CLAIM_INVALID", str(exc), path="$.claims[" + cid + "]",
                    fix_hint="claim 须单行、锚点真实存在，quote 逐字可定位，数字与守恒计数一致。")
    for x in r["disagreements_and_scale_refinements"]:
        if x.get("evidence_anchor"):
            own_ov = verify_study_ownership(x, index=idx, allow_system_anchors=False) if idx is not None else {"ok": True}
            if not own_ov["ok"]:
                acc.add("OVERLAY_OWNERSHIP_" + own_ov["code"].upper(),
                        own_ov["reason"],
                        path="$.disagreements_and_scale_refinements",
                        fix_hint="checkpoint_overrides 锚点须归属对应研究正文或伴随表。")
        try:
            check([x["rationale"], x.get("scale_refinement_note", "")], c)
        except ValueError as exc:
            acc.add("REVIEW_NUMBERS", str(exc), path="$.disagreements_and_scale_refinements",
                    fix_hint="复核理由中的数字须可核验。")
    acc.check(bool(payload["uncertainty"]), "UNCERTAINTY_MISSING", "missing uncertainty",
              path="$.uncertainty", fix_hint="补充非空 uncertainty，说明边界与待核读项。")
    for k in ("uncertainty", "contract_values"):
        try:
            check(payload[k], c)
        except ValueError as exc:
            acc.add("FIELD_NUMBERS", str(exc), path="$." + k,
                    fix_hint="总数须与 conservation_summary 一致，原文数字放入 quote 或 verified 测量。")
    for k, v in payload.items():
        if k not in template_fields:
            try:
                check(v, c, k)
            except ValueError as exc:
                acc.add("EXTRA_FIELD_NUMBERS", str(exc), path="$." + k,
                        fix_hint="扩展字段不得引入未核验数字或夸大表述。")
    if acc.has_errors:
        return fail()
    return dict(
        r,
        **{
            k: payload[k]
            for k in (
                "workflow_responses",
                "claims",
                "uncertainty",
                "contract_values",
                "source_fault_disclosures",
            )
        },
    )


template_fields = "study_appraisals screening_rationales disagreements_and_scale_refinements source_fault_disclosures workflow_responses claims uncertainty contract_values".split()


def main():
    p = parser("payload")
    p.add_argument("--init", action="store_true")
    a = p.parse_args()
    w = a.work
    path = a.payload or w / "quality_eval_payload.json"
    if a.init:
        require(
            path.resolve().is_relative_to(w) and not path.exists(),
            "new work file required",
        )
        write(path, template(w))
        return
    acc = ErrorAccumulator("reconcile")
    r = None
    try:
        v = load(path)
        r = build(w, v, acc)
    except Exception as e:
        acc.add("RECONCILE_RUNTIME", str(e)[:300], path="$",
                fix_hint="检查上游评估与快照是否一致；必要时从 execute 步骤重跑后再对账。")
    if acc.has_errors or r is None:
        write(
            w / "reconciliation_errors.json",
            dict(
                blocking_issues=acc.blocking_issues(),
                error_details=acc.errors,
                fix_hints=acc.fix_hints(),
            ),
        )
        print(acc.to_bounded_text(3200), file=sys.stderr)
        sys.exit(2)
    write(w / "submitted_payload.json", v)
    write(w / "reconciled_quality_eval.json", r)
    write(
        w / "verified_quality_snippet.md", "\n".join(x["text"] for x in r["claims"])
    )
    trace(w, "quality_reconcile", v, r)
    print("reconciled")


if __name__ == "__main__":
    run(main)
