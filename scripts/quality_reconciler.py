"""Independent conservation, evidence and authored claim checks."""

from checkpoint_evidence_evaluator import *
from functools import partial

CATEGORIES = "scope_and_scale_mapping corpus_and_screening_provenance checkpoint_evidence_grounding abstention_and_bias_grading conservation_and_reconciliation boundaries_and_review_overlay".split()
LABELS = dict(
    total_raw_candidates="(?:原始)?候选(?:文献|条目)?|raw candidates?",
    total_canonical_works="规范(?:文献)?|去重后(?:文献)?|canonical works?|唯一文献",
    included_for_appraisal_count="纳入(?:评价|文献|研究)?|included",
    excluded_count="排除(?:文献|研究)?|excluded",
    total_checkpoints_evaluated="检查点|checkpoints?",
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


def verify_quality_numbers(text, counts, quotes=(), verified=()):
    text = without_quotes(text, quotes)
    text = ANCHOR.sub(" ", text)

    def date(m):
        try:
            datetime.date(int(m[1]), int(m[2]), int(m[3] or 1))
            return " "
        except ValueError:
            return m[0]

    text = re.sub(
        r"(?<!\d)(\d{4})[-年/](\d{1,2})(?:[-月/](\d{1,2})日?|月)?(?!\d)", date, text
    )
    text = re.sub(
        r"(?i)(?<!\d)(?:19|20)\d{2}\s*(?:[-–—至]|vs\.?)\s*(?:19|20)\d{2}(?!\d)",
        " ", text,
    )
    # Keep the subject until checkpoint and state counts have been scoped.
    text = LOCAL_SUBJECT.sub(" \ue000 ", text.replace("\ue000", " "))
    text = re.sub(TAX["scientific"], " ", text)
    text = re.sub(
        r"(?i)\b(?:R|S|W|O|Q|P|WQ|RQ)\d+\b|(?:ROB|NOS|COMP|ARRIVE|STROBE|AMSTAR|ROBINS)[A-Z0-9_]+_V\d+",
        " ",
        text,
    )
    text = re.sub(
        r"(?i)\b(?:CW|R|C|F|A)\d+\b|\d+(?:\.\d+)?\s*(?:days?|mg/L|mmol/L|weeks?|hours?|kg)\b",
        " ",
        text,
    )
    errors = []
    for key, label in LABELS.items():
        name = f"(?:{key}|{key.removesuffix('_count')}|{label})"
        for pat in [
            name + r"[总一共数量计为有:：=是了 \t]*(\d+)",
            r"(\d+)[ \t]*(?:篇|条|个|项|份|studies|trials?)?[ \t]*" + name,
        ]:

            def check(m):
                if key in LOCAL_KEYS:
                    prefix = re.split(r"[。；;.!?！？\n]", text[:m.start()])[-1]
                    _, subject, tail = prefix.rpartition("\ue000")
                    if subject and not re.search(
                        r"全局|总体|整体|全部|总计|汇总|合计|总数|总量|overall|global|total|_count",
                        tail + m[0], re.I
                    ):
                        return " "
                if int(m[1]) != counts.get(key):
                    errors.append(m[0])
                return " "

            text = re.sub(pat, check, text, flags=re.I)
    # Years and study units can also be explicit totals ("included 9 studies").
    text = re.sub(r"\b(?:19|20)\d{2}\b", " ", text)
    text = re.sub(TAX["study_units"], " ", text)
    quoted = {q.strip() for q in quotes if q and q.strip().isdigit()}
    if any(n not in verified and n not in quoted for n in re.findall(r"\d+", text)):
        errors.append("unverified number " + text[:120])
    return errors


def check_values(value, counts, key="", depth=0, *, verified=(), quotes=()):
    if key in TAX["skip"] + [
        "raw_task",
        "sources",
        "raw",
        "quote",
        "study_text",
        "abstract",
        "title",
    ] or key.endswith("_quote"):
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
        errors = overclaim_scan(without_quotes(value, quotes)) + verify_quality_numbers(
            value, counts, quotes, verified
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


def template(w):
    r = recompute(w)
    inv = inventory(w)
    plan = load(w / "appraisal_plan.json")
    c = r["conservation_summary"]
    texts = [
        "按研究设计匹配量表，缺乏设计依据时采用通用条目。",
        f"原始候选 {c['total_raw_candidates']}，纳入 {c['included_for_appraisal_count']}，排除 {c['excluded_count']}。",
        "逐项记录所见证据和检索范围，排除参考区。",
        "未报告不能视为低风险，来源不足时弃权。",
        f"检查点总数 {c['total_checkpoints_evaluated']}，已核验各态之和。",
        "仅供独立复核，分歧须保留原判与理由。",
    ]
    anchors = [
        "[plan:scope]",
        "[screen:provenance]",
        "[evaluation:matrix]",
        "[evaluation:grades]",
        "[evaluation:counts]",
        "[plan:locks]",
    ]
    answers = dict(
        query="按工单范围匹配题名、摘要和正文，详见筛选记录。",
        reference="单列引用图，文末书目不参与正文评级。",
        iteration="补取缺失原文并重新清点，再由独立评者复核。",
        quality="按设计展开量表，缺证据时弃权。",
    )
    return dict(
        study_appraisals=r["study_appraisals"],
        screening_rationales=r["screening_provenance"],
        disagreements_and_scale_refinements=r["disagreements_and_scale_refinements"],
        source_fault_disclosures=inv["faults"],
        workflow_responses=[
            dict(
                id=q["id"],
                answer=answers.get(q["id"], ""),
                anchor="[case:workflow]",
                quote=dump(q["question"]),
            )
            for q in inv["workflows"]
        ],
        claims=[
            dict(id=f"C{i}", category=k, text=t, anchors=[a])
            for i, (k, t, a) in enumerate(zip(CATEGORIES, texts, anchors), 1)
        ],
        uncertainty=["自动匹配可能漏掉同义表述，需逐项核读。"],
        contract_values={},
    )


def build(w, payload):
    inv = inventory(w)
    s = load(w / "quality_rubric_snapshot.json")
    r = strip_private_raw_fields(recompute(w))
    audit(r, s, inv)
    schema_check(payload, "quality_eval_payload")
    for k, target in [
        ("study_appraisals", r["study_appraisals"]),
        ("screening_rationales", r["screening_provenance"]),
        ("source_fault_disclosures", inv["faults"]),
        (
            "disagreements_and_scale_refinements",
            r["disagreements_and_scale_refinements"],
        ),
    ]:
        require(payload[k] == target, "changed verified field " + k)
    c = r["conservation_summary"]
    check = partial(check_values, verified=verified_numbers(s, r))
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
    questions = {q["id"]: q for q in inv["workflows"]}
    require(
        len(payload["workflow_responses"]) == len(questions) == len(inv["workflows"]),
        "workflow coverage",
    )
    for a in payload["workflow_responses"]:
        q = questions.pop(a["id"])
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
        check(a["answer"], c, quotes=[a["quote"]])
    claims = payload["claims"]
    require(
        {x["category"] for x in claims} >= set(CATEGORIES)
        and len({x["id"] for x in claims}) == len(claims),
        "claim coverage",
    )
    for x in claims:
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
    for x in r["disagreements_and_scale_refinements"]:
        check([x["rationale"], x.get("scale_refinement_note", "")], c)
    require(payload["uncertainty"], "missing uncertainty")
    for k in ("uncertainty", "contract_values"):
        check(payload[k], c)
    for k, v in payload.items():
        if k not in template_fields:
            check(v, c, k)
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
    try:
        v = load(path)
        r = build(w, v)
        write(w / "submitted_payload.json", v)
        write(w / "reconciled_quality_eval.json", r)
        write(
            w / "verified_quality_snippet.md", "\n".join(x["text"] for x in r["claims"])
        )
        trace(w, "quality_reconcile", v, r)
        print("reconciled")
    except Exception as e:
        write(w / "reconciliation_errors.json", dict(blocking_issues=[str(e)]))
        raise


if __name__ == "__main__":
    run(main)
