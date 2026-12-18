"""Paginate source records and disclose search boundaries."""

from common import *


def main():
    p = parser()
    for k in (
        "list",
        "tables",
        "scales",
        "ref-graph",
        "faults",
        "workflows",
        "include-references",
    ):
        p.add_argument("--" + k, action="store_true")
    for k in ("doc", "record", "search", "regex", "study"):
        p.add_argument("--" + k)
    p.add_argument("--page", type=int)
    for k, n in [("limit", 20), ("offset", 0), ("max-chars", 3200)]:
        p.add_argument("--" + k, type=int, default=n)
    a = p.parse_args()
    w = a.work
    v = inventory(w)
    index = load_evidence_index(w)
    excluded = {} if a.include_references else index["reference_counts"]
    skipped = sum(excluded.values())
    data = None
    if a.list:
        data = v["assets"]
    if a.tables:
        data = load(w / "tables_index.json")
    if a.record:
        data = [x for x in v["records"] if a.record in (x["raw_id"], "all")]
    if a.scales:
        data = v["policies"] + list(SCALES["scales"].values())
    if a.ref_graph:
        data = v["reference_graph_edges"]
    if a.faults:
        data = v["faults"]
    if a.workflows:
        data = v["workflows"]
    if data is None:
        counts = index["block_counts"]
        scope = set(counts)
        if a.doc:
            scope.intersection_update([a.doc])
        if a.study:
            scope.intersection_update(index["study_to_assets"].get(a.study, []))
        sizes = [counts[aid] - excluded.get(aid, 0) for aid in scope]
        scope_size = sum(sizes)
        searched = sum(n > 0 for n in sizes) if a.doc or a.study else len(v["assets"])
        matches = search_evidence_index(
            index, query=a.search, regex=a.regex, doc=a.doc,
            include_references=a.include_references, page=a.page, study_id=a.study,
        )
        for row in matches:
            for flag in ("same_page", "cross_page"):
                if not row[flag]:
                    del row[flag]
    else:
        scope_size = len(data)
        searched = len(v["assets"])
        if a.doc:
            searched = len({x["asset_id"] for x in data if "asset_id" in obj(x)})
        pat = re.compile(a.regex or re.escape(a.search or ""), re.I)
        matches = [x for x in data if pat.search(obj(x).get("text", dump(x)))]
    hits = [strip_private_raw_fields(x) for x in matches]
    cap = min(3200, max(1, a.max_chars))
    n = min(50, max(1, a.limit))
    start = max(a.offset, 0)
    out = dict(
        retrieval_scope=dict(
            searched_assets=searched,
            skipped_unreadable=sum(x["status"] != "ok" for x in v["assets"]),
            excluded_references_chunks=skipped,
        ),
        total=len(hits),
        results=[],
        capped=a.limit > 50 or a.max_chars > 3200,
        next_offset=None,
    )
    if not hits:
        out.update(
            retrieval_diagnostics="No matches in selected scope",
            suggested_relaxations=[
                "broaden keywords",
                "check --faults",
                "inspect metadata",
            ],
        )
    for x in hits[start : start + n]:
        out["results"].append(x)
        if len(dump(out)) + 18 > cap:
            out["results"].pop()
            if not out["results"]:
                out["results"].append(
                    dict(
                        anchor=str(obj(x).get("anchor", ""))[:100],
                        excerpt=dump(x)[: max(0, (cap - len(dump(out)) - 170) // 2)],
                    )
                )
                out["capped"] = True
            break
    end = start + len(out["results"])
    if end < len(hits):
        out.update(next_offset=end, capped=True)
    trace(w, "quality_corpus_inspect", scope_size, out)
    output = dump(out)
    if len(output) > cap:
        output = "{}" if cap >= 2 else "0"
    print(output, end="\n" if len(output) < cap else "")


if __name__ == "__main__":
    run(main)
