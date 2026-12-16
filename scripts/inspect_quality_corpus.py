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
    for k in ("doc", "record", "search", "regex"):
        p.add_argument("--" + k)
    for k, n in [("limit", 20), ("offset", 0), ("max-chars", 6000)]:
        p.add_argument("--" + k, type=int, default=n)
    a = p.parse_args()
    w = a.work
    v = inventory(w)
    rows = lines(w / "corpus_chunks.jsonl")
    skipped = sum(x["in_references"] for x in rows) if not a.include_references else 0
    data = [
        x
        for x in rows
        if (not a.doc or x["asset_id"] == a.doc)
        and (a.include_references or not x["in_references"])
    ]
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
    pat = re.compile(a.regex or re.escape(a.search or ""), re.I)
    hits = [
        strip_private_raw_fields(x)
        for x in data
        if pat.search(obj(x).get("text", dump(x)))
    ]
    cap = min(6000, max(1, a.max_chars))
    n = min(50, max(1, a.limit))
    start = max(a.offset, 0)
    out = dict(
        retrieval_scope=dict(
            searched_assets=len(v["assets"])
            if not a.doc
            else len({x["asset_id"] for x in data}),
            skipped_unreadable=sum(x["status"] != "ok" for x in v["assets"]),
            excluded_references_chunks=skipped,
        ),
        total=len(hits),
        results=[],
        capped=a.limit > 50 or a.max_chars > 6000,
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
    trace(w, "quality_corpus_inspect", len(data), out)
    print(dump(out) if len(dump(out)) <= cap else "{}" if cap >= 2 else "0")


if __name__ == "__main__":
    run(main)
