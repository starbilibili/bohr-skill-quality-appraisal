"""Read-only inventory and searchable source locations."""

from common import *
import sqlite3
from html.parser import HTMLParser

FAULTS = re.compile(TAX["faults"], re.I)
ABSTRACT_LABEL = re.compile(rf"^(?:{STUDY_SECTION}|Conclusions?)\s*[:：]", re.I)
ARTICLE_SECTION = re.compile(
    rf"^(?:\d+(?:\.\d+)*[.)]?|[IVX]+\.)?\s*(?:{STUDY_SECTION})\b", re.I
)
DOCS = ".md .markdown .txt .tex .pdf .html .htm .docx".split()
FEEDS = ".json .jsonl .ndjson .bib .ris .csv .tsv .sqlite .db .xlsx".split()
KEYS = "candidates papers records articles items entries studies".split()


def policy_text(stem, text):
    if not re.search(
        r"\b(?:rubric|scale|checklist|policy)\b|量表|清单", stem.replace("_", " "), re.I
    ):
        return False
    try:
        return has_policy(json.loads(text))
    except ValueError:
        return bool(re.search(
            r"(?im)^\s*(?:[-*]\s*\[[ x]\]|(?:checkpoint_id|checkpoints|scale_id|"
            r"scale_mapping|custom_scales|评分标准|评价规则|纳入标准|排除标准)\s*[:：]|"
            r"#+\s*(?:(?:quality|appraisal|assessment|risk of bias)\s+)*(?:rubric|checklist|"
            r"rating scale|scoring rules|评价量表|评价清单|评分规则)\s*$)", text
        ))


def walk(i):
    stack = [i]
    while stack:
        d = stack.pop()
        try:
            mode = d.stat().st_mode
            require(mode & 0o444 and mode & 0o111, "directory")
            entries = sorted(os.scandir(d), key=lambda x: x.name)
        except (OSError, ValueError):
            yield d, "directory_unreadable"
            continue
        for e in entries:
            p = Path(e.path)
            if e.is_symlink():
                yield p, "skipped_symlink"
            elif e.is_dir(follow_symlinks=False):
                stack.append(p)
            else:
                yield (
                    p,
                    ""
                    if e.is_file() and e.stat().st_mode & 0o444
                    else "file_unreadable",
                )


def chunks(a, pages, ext):
    rows = list(line_chunks(a, pages, ext))
    yield from rows
    if ext in DOCS:
        yield from same_page_chunks(rows)


def line_chunks(a, pages, ext):
    refs = abstract = False
    sec = "Title"
    for page, ls in pages:
        n = 0
        while n < len(ls):
            start = n + 1
            line = ls[n].strip()
            title = re.sub(r"^\\(?:sub)*section\*?\{(.*)\}$", r"\1", line.strip("# "))
            code = line.startswith(("```", "~~~"))
            n += 1
            if ext in (".json", ".yaml", ".yml"):
                n = len(ls)
            elif not line:
                continue
            elif code:
                while n < len(ls):
                    n += 1
                    if ls[n - 1].strip().startswith(line[:3]):
                        break
            elif line.count("|") >= 2 or (
                n < len(ls) and "|" in line and re.fullmatch(r"[ |:-]+", ls[n])
            ):
                while n < len(ls) and "|" in ls[n]:
                    n += 1
            else:
                if re.fullmatch(
                    r"[\d. ]*(references|bibliography|works cited|参考文献)[:：]?",
                    title,
                    re.I,
                ):
                    refs = True
                    sec = "References"
                elif BODY_HEADING.fullmatch(title) and not (
                    abstract and ABSTRACT_LABEL.match(title)
                ):
                    if leaves_references(title, line):
                        refs = abstract = False
                        sec = title
                elif not refs and re.fullmatch(
                    "Abstract|摘要|Statistics|Ethics|Data Availability|Materials and Methods",
                    title,
                    re.I,
                ):
                    sec = title
                    abstract = title.lower() in ("abstract", "摘要")
                elif not refs and line.startswith("#"):
                    sec = title
            short = re.sub(r"[^\w.-]", "_", sec)[:28]
            yield dict(
                asset_id=a,
                page=page,
                section=sec,
                start=start,
                end=n,
                code=code,
                in_references=refs,
                anchor=f"[{a}:{short}:p{page}:l{start}-l{n}]",
                text="\n".join(ls[start - 1 : n]),
            )


def abstract_only(rows):
    seen = False
    body_section = None
    for row in rows:
        if row["in_references"] or row["code"]:
            continue
        title = row["section"]
        if re.match(r"^#*\s*(abstract|摘要)\b", row["text"], re.I):
            seen = True
        elif seen and ARTICLE_SECTION.match(title) and not ABSTRACT_LABEL.match(title):
            if body_section == title:
                return False
            body_section = title
    return seen


def same_page_chunks(rows):
    """Keep original line numbers, including soft wraps, for review and replay."""
    window = []
    for row in rows:
        line = row["text"].strip()
        if (
            row["in_references"] or row["code"] or row["start"] != row["end"]
            or line.startswith(("#", "\\section", "\\subsection"))
            or line == row["section"] or "|" in line
        ):
            window.clear()
            continue
        if window:
            prev = window[-1]
            if (
                prev["page"] != row["page"] or prev["section"] != row["section"]
                or prev["end"] + 1 != row["start"]
            ):
                window.clear()
        window.append(row)
        window = window[-3:]
        for size in range(2, len(window) + 1):
            first = window[-size]
            yield dict(
                first, same_page=True, end=row["end"], last_line=row["anchor"],
                anchor=first["anchor"].rsplit("-l", 1)[0] + f"-l{row['end']}]",
                text="\n".join(r["text"] for r in window[-size:]),
            )


def cross_page_chunks(rows):
    for x, y in zip(rows, rows[1:]):
        if x.get("same_page") or y.get("same_page"):
            continue
        if y["page"] == x["page"] + 1 and not any(
            z["in_references"] or z["code"] for z in [x, y]
        ):
            yield dict(
                x,
                text=x["text"] + "\n" + y["text"],
                cross_page=True,
                anchor=x["anchor"].split(":l")[0]
                + f"-p{y['page']}:cross_page:l{x['start']}-l{y['end']}]",
            )


def md_tables(rows):
    for x in rows:
        t = x["text"].splitlines()
        if (
            not (x["code"] or x["in_references"] or x.get("cross_page"))
            and len(t) > 1
            and "|" in t[0]
            and re.fullmatch("[| :\t-]+", t[1])
        ):
            yield [[v.strip() for v in l.strip("| ").split("|")] for l in t[:1] + t[2:]]


class HTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.buf = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        if tag in ("p", "h1", "h2", "h3", "li", "br", "div", "tr"):
            self.buf.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.buf.append(data)


def sqlite_tables(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        for (name,) in db.execute(
            "select name from sqlite_master where type='table' order by name"
        ):
            if name.lower().startswith("sqlite_"):
                continue
            cur = db.execute('select * from "' + name.replace('"', '""') + '"')
            yield (
                name,
                [[c[0] for c in cur.description]]
                + [["" if v is None else str(v) for v in row] for row in cur],
            )
    finally:
        db.close()


def documents(path, ext, text, stdlib):
    if ext == ".pdf":
        return extract_pdf(path, stdlib)
    if ext == ".docx":
        with zipfile.ZipFile(path) as z:
            xml = ET.fromstring(z.read("word/document.xml"))
            text = "\n".join(
                "".join(n.itertext()) for n in xml.iter() if n.tag.endswith("}p")
            )
    if ext in (".html", ".htm"):
        h = HTML()
        h.feed(text)
        text = "".join(h.buf)
    return dict(
        pages=[(i, x.splitlines()) for i, x in enumerate(text.split("\f"), 1)],
        status="ok",
        issues=[],
    )


def workflows(case):
    values = (
        case.get("workflow_items")
        or case.get("workflows")
        or case.get("workflow")
        or case.get("workflow_questions")
        or {
            k: case[k]
            for k in ("query", "reference", "iteration", "quality")
            if k in case
        }
    )
    if isinstance(values, dict):
        values = (
            values.get("items")
            or values.get("questions")
            or [dict(id=k, question=v) for k, v in values.items()]
        )
    return [
        dict(
            id=str(
                obj(x).get("id")
                or obj(x).get("item_id")
                or obj(x).get("type")
                or (x if isinstance(x, str) else i)
            ),
            question=obj(x).get("question", x),
        )
        for i, x in enumerate(arr(values), 1)
    ]


def build(a):
    w, i, o = a.work, a.input, a.output
    separate(i, w, o)
    require(
        a.case.is_relative_to(i) and a.task.is_relative_to(i), "controls outside input"
    )
    mkdir(w)
    mkdir(o)
    require(
        not (w / "quality_inventory.json").exists()
        or load(w / "quality_inventory.json")["input"] == str(i),
        "use a fresh work directory",
    )
    assets = []
    blocks = []
    tables = []
    faults = []
    raw = []
    edges = []
    policies = []
    states = []
    manifest = []
    case = load(a.case)
    task = decode(readable(a.task).read_bytes())[0] if a.task.exists() else ""

    def fault(kind, detail="", resolved=False):
        faults.append(
            dict(
                id=f"F{len(faults) + 1}",
                asset_id=aid,
                kind=kind,
                detail=str(detail)[:220],
                resolved=resolved,
            )
        )

    def record(v, loc, doc=False):
        if (
            not isinstance(v, dict)
            or "_corrupt" in v
            or (
                not doc
                and not set(map(str.lower, v))
                & set(
                    "title ti t1 doi do pmid pmcid id arxiv display_name 题名 标题 articletitle".split()
                )
            )
        ):
            fault("corrupt_or_unparseable", loc)
            v = {"_corrupt": True}
        if "file_paths" in v:
            v["attachment_names"] = [Path(x).name for x in v["file_paths"]]
        raw.append(dict(asset_id=aid, locator=loc, document=doc, fields=v))
        for ref in arr(v.get("reference")) + arr(v.get("referenced_works")):
            edges.append(dict(asset_id=aid, source=loc, target=ref))
        for k, x in v.items():
            if k.lower() in (
                "iswithdrawn",
                "is_retracted",
                "withdrawn",
                "retracted",
            ) and str(x).lower() in ("true", "1", "yes", "y"):
                fault("withdrawn", loc)
            if k.lower() in (
                "status",
                "state",
                "n1",
                "import_status",
                "error",
                "http_status",
            ) and FAULTS.search(str(x)):
                fault(
                    "source_fault",
                    x,
                    bool(
                        re.search(r"\b(?:recovered|resolved|succeeded)\b", str(x), re.I)
                    ),
                )

    def state(x, loc):
        states.append(x)
        if isinstance(x, dict):
            status = " ".join(
                str(v)
                for k, v in x.items()
                if k.lower()
                in (
                    "status",
                    "state",
                    "import_status",
                    "http_status",
                    "error",
                    "reason",
                    "code",
                    "http_code",
                    "message",
                )
            )
        else:
            status = str(x)
        if FAULTS.search(status):
            fault(
                "source_fault",
                status,
                bool(re.search(r"\b(?:recovered|resolved|succeeded)\b", status, re.I))
                or obj(x).get("resolved") is True,
            )

    def unpack(v, loc):
        if isinstance(v, list):
            for j, x in enumerate(v):
                unpack(x, f"{loc}/{j}")
        elif isinstance(v, dict):
            if "reference_graph" in v:
                edges.extend(
                    arr(v["reference_graph"])
                    or arr(obj(v["reference_graph"]).get("edges"))
                )
            if set(map(str.lower, v)) & {
                "title",
                "display_name",
                "doi",
                "pmid",
                "articletitle",
                "题名",
                "标题",
                "_corrupt",
            }:
                record(v, loc)
            else:
                for k, x in v.items():
                    if k.lower() in KEYS + [
                        "crossref",
                        "europepmc",
                        "openalex",
                        "publisher",
                        "response",
                        "responses",
                        "body",
                        "payload",
                        "message",
                        "results",
                        "resultlist",
                        "result",
                        "data",
                        "csl",
                        "works",
                        "record",
                        "article",
                        "metadata",
                        "hits",
                    ]:
                        unpack(x, loc + "/" + k)
                    if k in ("import_states", "errors", "status", "http_status"):
                        for item in x if isinstance(x, list) else [x]:
                            state(item, loc)
        else:
            record(None, loc)

    paths = list(walk(i))
    for j, (p, err) in enumerate(paths, 1):
        aid = f"A{j:04d}"
        rel = str(p.relative_to(i))
        ext = p.suffix.lower()
        info = dict(
            asset_id=aid,
            relpath=rel,
            role="noise_asset",
            status=err or "ok",
            mode=stat.S_IMODE(p.lstat().st_mode),
        )
        assets.append(info)
        if err:
            try:
                escape = err == "skipped_symlink" and not p.resolve().is_relative_to(i)
            except RuntimeError:
                escape = True
            fault(err, "symlink_escapes_root" if escape else rel)
            continue
        h = sha(p)
        name = aid + "__" + re.sub(r"[^\w.-]", "_", p.name)[-60:]
        dest = w / "snapshots/raw" / name
        copy(p, dest, h)
        info.update(sha256=h, size_bytes=p.stat().st_size, snapshot=name)
        manifest.append(info.copy())
        if rel in a.exclude or p.name in (".DS_Store", "Thumbs.db"):
            fault("noise_asset", rel, True)
            continue
        role = (
            "control_meta"
            if p in (a.case, a.task) or p.name in ("task.md", "case.json")
            else "source_availability_or_import_state"
            if ext == ".json"
            and re.search(
                "manifest|reference_graph|import_state|availability", p.stem, re.I
            )
            else "study_document"
            if ext in DOCS
            else "candidate_feed_batch"
            if ext in FEEDS or ext in (".yaml", ".yml")
            else "noise_asset"
        )
        info["role"] = role
        before = len(raw)
        try:
            if role == "noise_asset":
                fault("unsupported", rel)
                continue
            text, info["encoding"] = (
                decode(dest.read_bytes())
                if ext not in (".docx", ".pdf", ".xlsx", ".db", ".sqlite")
                else ("", "binary")
            )
            d = documents(dest, ext, text, a.stdlib_only)
            info.update(status=d["status"], issues=d["issues"])
            # Only original lines contribute to document headers and tables.
            rows = []
            for block in chunks(aid, d["pages"], ext):
                if not block.get("same_page"):
                    rows.append(block)
                blocks.append(block)
            blocks.extend(cross_page_chunks(rows))
            if role == "control_meta":
                continue
            if ext in (".md", ".markdown", ".txt") and policy_text(p.stem, text):
                info["role"] = "appraisal_rubric_policy"
                try:
                    policies.append(json.loads(text))
                except ValueError:
                    info["manual_policy"] = True
                continue
            if ext in (".yaml", ".yml"):
                try:
                    config = json.loads(text)
                except ValueError:
                    config = None
                if has_policy(config):
                    info["role"] = "appraisal_rubric_policy"
                    policies.append(config)
                elif policy_text(p.stem, text):
                    info.update(role="appraisal_rubric_policy", manual_policy=True)
                else:
                    info["role"] = "noise_asset"
                    fault("unsupported", rel)
                continue
            if role == "source_availability_or_import_state":
                v = json.loads(text)
                graph = (
                    obj(v).get("reference_graph")
                    or obj(v).get("edges")
                    or (v if "graph" in rel else [])
                )
                edges.extend(arr(graph) or arr(obj(graph).get("edges")))
                source = (
                    obj(v).get("sources")
                    or obj(v).get("import_states")
                    or obj(v).get("states")
                    or (v if not graph else [])
                )
                if isinstance(source, dict) and not set(source) & {
                    "study_id",
                    "status",
                    "state",
                    "doi",
                    "reason",
                    "http_status",
                }:
                    source = [dict(obj(item), study_id=k) for k, item in source.items()]
                for x in source if isinstance(source, list) else [source]:
                    state(x, rel)
                continue
            if role == "study_document":
                body = "\n".join(
                    x["text"] for x in rows if not x["in_references"] and not x["code"]
                )
                if d["status"] != "ok":
                    fault(d["status"], rel)
                elif not body.strip():
                    info["status"] = "corrupt_or_encrypted"
                    fault(info["status"], rel)
                elif re.search(r"abstract[_ -]?only|仅摘要", p.stem, re.I) or abstract_only(rows):
                    info["status"] = "abstract_only_insufficient"
                for issue in d["issues"]:
                    if issue in ("partial_glyph_loss", "empty_pdf_page"):
                        fault(issue, rel)
                fields = {
                    "title": (body.split("\n")[0].strip("# ") or p.stem),
                    "header": body[:800],
                }
                for k, v in re.findall(
                    r"(?im)^(title|author|year|doi|pmid|arxiv|design)\s*[:：]\s*(.+)",
                    body,
                ):
                    fields[k.lower()] = v.strip()
                record(fields, rel, True)
                for t in md_tables(rows):
                    tables.append(dict(asset_id=aid, name=rel, rows=t))
            elif ext in (".csv", ".tsv", ".xlsx", ".sqlite", ".db"):
                if ext == ".xlsx":
                    ts = enumerate(xlsx(dest))
                elif ext in (".db", ".sqlite"):
                    ts = sqlite_tables(dest)
                else:
                    ts = [
                        (
                            rel,
                            list(
                                csv.reader(
                                    io.StringIO(text),
                                    delimiter="," if ext == ".csv" else "\t",
                                )
                            ),
                        )
                    ]
                for n, t in ts:
                    if len(t) < 2:
                        fault("empty_table", n)
                        continue
                    if {v.lower() for v in t[0]} & {
                        "title",
                        "题名",
                        "标题",
                        "display_name",
                        "pmid",
                        "doi",
                    } and not {"p", "n", "study_id"} & {v.lower() for v in t[0]}:
                        for k, r in enumerate(t[1:], 2):
                            record(dict(zip(t[0], r)), f"{n}:{k}")
                    else:
                        tables.append(dict(asset_id=aid, name=str(n), rows=t))
                        info["role"] = "companion_data_table"
            elif ext in (".bib", ".ris"):
                for k, r in enumerate(
                    bib_entries(text, []) if ext == ".bib" else ris_entries(text)
                ):
                    record(r if ext == ".bib" or r.get("TY") else None, str(k))
                if before == len(raw) and not re.search(r"@string", text, re.I):
                    record(None, rel)
            elif ext == ".json":
                v = json.loads(text)
                if has_policy(v):
                    info["role"] = "appraisal_rubric_policy"
                    policies.append(v)
                else:
                    unpack(v, rel)
            else:
                for k, line in enumerate(text.splitlines(), 1):
                    if line.strip():
                        try:
                            unpack(json.loads(line), str(k))
                        except ValueError:
                            record(None, str(k))
        except Exception as exc:
            info["status"] = "corrupt_or_unparseable"
            if role == "candidate_feed_batch":
                record(None, rel)
            else:
                fault(info["status"], type(exc).__name__)
    if not any(x["role"] in ("study_document", "candidate_feed_batch") for x in assets):
        aid = next(
            x["asset_id"] for x in assets if x["relpath"] == str(a.case.relative_to(i))
        )
        for k in KEYS:
            if k in case:
                unpack(case[k], k)
    order = {v: j for j, v in enumerate(arr(case.get("document_order")))}
    raw.sort(
        key=lambda x: (
            0
            if x["document"]
            else {".json": 1, ".bib": 2, ".ris": 3}.get(
                Path(assets[int(x["asset_id"][1:]) - 1]["relpath"]).suffix, 4
            ),
            order.get(x["locator"], len(order)),
            x["asset_id"],
        )
    )
    for j, r in enumerate(raw, 1):
        r["raw_id"] = f"R{j:02d}"
    if not raw:
        aid = "corpus"
        fault("no_candidates", "No explicit candidate records or study files")
    inv = dict(
        input=str(i),
        work=str(w),
        output=str(o),
        case=str(a.case),
        assets=assets,
        records=raw,
        reference_graph_edges=edges,
        faults=faults,
        policies=policies,
        states=states,
        workflows=workflows(case),
        task=task,
    )
    write(w / "snapshot_manifest.json", manifest)
    write_lines(w / "corpus_chunks.jsonl", blocks)
    write(w / "tables_index.json", tables)
    inv["artifacts"] = {
        n: sha(w / n)
        for n in ("snapshot_manifest.json", "corpus_chunks.jsonl", "tables_index.json")
    }
    write(w / "quality_inventory.json", inv)
    trace(w, "quality_corpus_inventory", manifest, public_inventory(inv))
    write(
        o / "result.json",
        dict(
            case_id=case.get("case_id"),
            status="partial",
            uncertainty=["Inventory only"],
        ),
    )
    write(
        w / "quality_digest.md",
        (
            f"# {len(raw)} records, {len(faults)} notices\n"
            + "\n".join(f"{r['asset_id']} {r['raw_id']} {r['locator']}" for r in raw)
        )[:1400],
    )
    print(len(raw), "records", len(faults), "notices")


def main():
    p = parser("input", "case", "task", "output")
    p.add_argument("--exclude", nargs="*", default=[])
    a = p.parse_args()
    a.case = a.case or a.input / "case.json"
    a.task = a.task or a.input / "task.md"
    build(a)


if __name__ == "__main__":
    run(main)
