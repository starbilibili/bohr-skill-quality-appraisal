"""Offline distribution checks and disposable format probes."""

from quality_reconciler import *
from design_and_scale_mapper import citations, metadata
from quality_corpus_inventory import (
    chunks,
    cross_page_chunks,
    md_tables,
    FAULTS,
    sqlite_tables,
)
import sqlite3, py_compile

sys.path.insert(0, str(ROOT / "examples"))
from run_minimal_demo import Batch


def package(root, d):
    files = list(root.rglob("*"))
    url = root / "GITHUB_URL.txt"
    require(
        not any(
            p.is_symlink() or p.name in (".git", ".DS_Store", "__pycache__")
            for p in files
        ),
        "unexpected entry",
    )
    fs = [p for p in files if p.is_file()]
    require(len(fs) == 35 + int((root / "GITHUB_URL.txt").is_file()), "package count")
    require(sum(p.stat().st_size for p in fs) <= 2000000, "size")
    if url.is_file():
        require(
            re.fullmatch(
                r"https://github\.com/[\w.-]+/[\w.-]+(?:/(?:tree|blob)/[\w./-]+)?/?",
                url.read_text().strip(),
            ),
            "GitHub URL",
        )
    for p in files:
        require(
            stat.S_IMODE(p.stat().st_mode) == (0o755 if p.is_dir() else 0o644),
            "mode " + p.name,
        )
    for j, p in enumerate(fs):
        require(
            p.name == "LICENSE"
            or p.suffix in ".md .json .yaml .py .bib .ris .csv".split()
            or p == url,
            "type",
        )
        t = p.read_text("utf8")
        require(
            p.stat().st_size <= 500000
            and not any(
                b in t for b in ("\x00", "/Us" + "ers/", "/ho" + "me/", "C:" + chr(92))
            ),
            "unsafe text " + p.name,
        )
        require(
            not re.search(
                r"(?:ghp_|sk-)[A-Za-z0-9]{24,}|AKIA[A-Z0-9]{16}|[\w.+-]+@[\w.-]+\.[a-z]{2,}",
                t,
            ),
            "private data " + p.name,
        )
        if p.suffix == ".py":
            py_compile.compile(str(p), cfile=str(d / (str(j) + ".pyc")), doraise=True)
        if p.suffix in (".json", ".yaml"):
            json.loads(t)
    skill = (root / "SKILL.md").read_text()
    require(
        175 <= len(skill.splitlines()) <= 195 and tokens(skill) < 3000, "skill budget"
    )
    desc = (root / "SUBMISSION.md").read_text()
    require(
        50 <= len(desc.splitlines()) <= 70
        and re.findall(r"^## (.+)$", desc, re.M) == ["好任务", "好作品", "好效果"],
        "submission budget",
    )
    return len(fs)


def pdf_fixture(rev=0, inline=False, scan=False, flate=True, glyph=False):
    data = (
        b"BT /F1 10 Tf 1 0 0 1 10 20 Tm (Study evidence for independent synthetic appraisal"
        + (b" \\(cid:12\\)" if glyph else b"")
        + b") Tj ET"
    )
    stream = base64.a85encode(zlib.compress(data) if flate else data) + b"~>"
    extra = b""
    if rev:
        owner = b"Z" * 32
        fid = b"A" * 16
        key = md5(PAD + owner + (-4).to_bytes(4, "little", signed=True) + fid)[
            : 5 if rev == 2 else 16
        ]
        if rev == 2:
            user = rc4(key, PAD)
        else:
            for _ in range(50):
                key = md5(key)
            user = md5(PAD + fid)
            for i in range(20):
                user = rc4(bytes(x ^ i for x in key), user)
            user += bytes(16)
        stream = decrypt_stream(key, 2, 0, stream, len(stream))
        enc = b"<< /R %d /Filter /Standard /P -4 /O <%s> /U <%s> >>" % (
            rev,
            owner.hex().encode(),
            user.hex().encode(),
        )
        extra = (
            (b"" if inline else b"3 0 obj " + enc + b" endobj\n")
            + b"trailer << /Encrypt "
            + (enc if inline else b"3 0 R")
            + b" /ID [<"
            + fid.hex().encode()
            + b"><00>] >>"
        )
    return (
        b"%PDF-1.4\n1 0 obj << /Type /Page /Contents 2 0 R >> endobj\n2 0 obj << "
        + (b"/Subtype /Image " if scan else b"")
        + b"/Length 4 0 R /Filter "
        + (b"[/ASCII85Decode /FlateDecode]" if flate else b"/ASCII85Decode")
        + b" >>\nstream\n"
        + stream
        + b"\nendstream\nendobj\n4 0 obj %d endobj\n" % len(stream)
        + extra
        + b"\n%%EOF"
    )


def pdf_checks(d):
    p = d / "probe.pdf"
    for rev in (0, 2, 3):
        for inline in (False, True):
            for flate in (False, True):
                write(p, pdf_fixture(rev, inline, flate=flate))
                r = extract_pdf(p, True)
                require("Study evidence" in str(r["pages"]), str(r))
    write(p, pdf_fixture(scan=True))
    require(extract_pdf(p, True)["status"] == "unextractable_scan_layer", "scan")
    write(p, pdf_fixture(glyph=True))
    require("partial_glyph_loss" in extract_pdf(p, True)["issues"], "glyph")


def formats(d):
    p = d / "test.xlsx"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr(
            "xl/styles.xml",
            '<styleSheet><numFmt numFmtId="201" formatCode="[Red]0.00&quot;days&quot;"/><cellXfs><xf numFmtId="201"/></cellXfs></styleSheet>',
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet><row><c t="str"><v>Na</v></c><c t="e"><v>#N/A</v></c><c><v/></c><c><v>42</v></c></row></worksheet>',
        )
    require(next(xlsx(p))[0] == ["Na", "#N/A", "", "42"], "xlsx")
    db = d / "test.sqlite"
    conn = sqlite3.connect(db)
    try:
        conn.executescript(
            'CREATE TABLE papers(id INTEGER PRIMARY KEY AUTOINCREMENT,title TEXT);INSERT INTO papers(title) VALUES ("Trial");'
        )
    finally:
        conn.close()
    require([n for n, t in sqlite_tables(db)] == ["papers"], "sqlite")
    require(not FAULTS.search("4019283 published success complete"), "faults")
    require(
        citations("In 2023 Since 2020 January 2024 Lee (2019)") == ["Lee (2019)"],
        "citation",
    )
    require(not list(bib_entries('@string{j="Journal"}', [])), "macro")
    require(
        metadata({"author": [{"family": "Lee"}], "issued": {"date-parts": [[2019]]}})[
            "published_year"
        ]
        == "2019",
        "CSL",
    )


def probes(d):
    formats(d)
    pdf_checks(d)
    table = ["|a|b|", "|--|--|"] + ["|x|y|"] * 25
    for ext in (".json", ".yaml", ".yml"):
        require(len(list(chunks("A", [(1, table + ["", "x"])], ext))) == 1, "atomic")
    rows = list(
        chunks(
            "A",
            [
                (
                    1,
                    table
                    + [
                        "~~~",
                        "References",
                        "~~~",
                        "References",
                        "Methods in clinical research",
                        "Appendix A",
                        "allo-",
                    ],
                ),
                (2, ["cation"]),
            ],
            ".md",
        )
    )
    require(
        len(next(md_tables(rows))) == 26
        and rows[3]["in_references"]
        and not rows[4]["in_references"],
        "references",
    )
    require(
        quote_in_text("allocation", next(cross_page_chunks(rows))["text"]), "bridge"
    )
    for term in (
        "non-significant",
        "no significant",
        "not statistically significant",
        "insignificant",
        "无显著",
    ):
        require(
            not numeric_check(
                [dict(text=term + " p=0.14", anchor="a")], TAX["significance_negation"]
            )["conflicts"],
            "negation",
        )
    require(
        not overclaim_scan("本评价不替代正式同行评审。建议作者补充报告")
        and overclaim_scan("本评价替代同行评审"),
        "boundaries",
    )
    require(
        not verify_quality_numbers("2024-05，p < 0.01，保留 30 天，v1.2", {})
        and verify_quality_numbers("纳入 9 篇", {"included_for_appraisal_count": 1}),
        "numbers",
    )
    s = {
        "properties": {
            "a": {"type": "object", "additionalProperties": False},
            "b": {"$ref": "#/properties/a"},
        }
    }
    require(prune_for_schema({"b": {"x": 1}}, s) == {"b": {}}, "closed")
    p = d / "blocked"
    write(p, "x")
    try:
        p.chmod(0)
        require(
            any(e == "file_unreadable" for path, e in walk(d) if path == p),
            "permission",
        )
    finally:
        p.chmod(0o644)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stdlib-only", action="store_true")
    a = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp).resolve()
        n = package(ROOT, d)
        probes(d)
        isolated = d / "offline"
        shutil.copytree(ROOT, isolated)
        (isolated / "GITHUB_URL.txt").unlink(missing_ok=True)
        require(package(isolated, d) == 35, "missing URL allowance")
        real = mkdir(d / "real")
        alias = d / "alias"
        alias.symlink_to(real, target_is_directory=True)
        try:
            batch = Batch(alias / "batch", a.stdlib_only)
            r = batch.demo()
            excerpt = batch.call(7, "--search", "unknownword")
            require(
                len(excerpt) <= 6000 and "retrieval_diagnostics" in json.loads(excerpt),
                "inspect",
            )
            batch.call(6)
            brief = batch.o / "final_reply_brief.md"
            old = brief.read_text()
            write(brief, "x" * 2600)
            batch.call(6, code=2)
            require(load(batch.o / "result.json")["study_appraisals"], "lost content")
            write(brief, old)
            batch.call(6)
            other = Batch(real / "other", not a.stdlib_only).demo()
            require(r == other, "mode drift")
        finally:
            alias.unlink(missing_ok=True)
        print(dump(dict(r, files=n, mode_match=True)))


if __name__ == "__main__":
    run(main)
