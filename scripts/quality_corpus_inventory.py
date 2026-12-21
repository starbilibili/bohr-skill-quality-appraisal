"""Read-only inventory and searchable source locations."""

from common import *
from evidence_index_core import (
    build_evidence_index, strip_pdf_headers_footers, write_evidence_index,
)

FAULTS = re.compile(TAX["faults"], re.I)
BODY_HEADING = re.compile(
    r"[#\s\d.IVX-]*(?:Appendix|Supplementary|Supporting Information|Extended Data|Tables|Figures|"
    rf"{STUDY_SECTION}|Conclusions?|附录|补充材料)"
    r"(?:\s*(?:[A-Z]\d*|\d+|Materials?|Information|Methods|Tables|Figures))?"
    r"(?:\s*[:：–—-].*)?",
    re.I,
)


def leaves_references(title, line):
    if len(title) > 80 or re.search(
        r"[.。]$|https?://|doi|\b(?:19|20)\d{2}\b|10\.\d+/", title, re.I
    ):
        return False
    parts = re.split(r"[:：–—-]", title.lstrip("- "), maxsplit=1)
    if len(parts) == 1 or not parts[1].strip():
        return True
    head, subtitle = parts
    if re.search(
        r"\b(?:press|publisher\w*|springer|elsevier|wiley|proceedings|journal|vol|pp?|pages?|eds?|"
        r"et al|review)\b|^\s*in\b|\d+\s*[-–—]\s*\d+|出版社|综述|第.+页",
        subtitle,
        re.I,
    ):
        return False
    return bool(
        re.match(r"^(?:#|\d|[IVX]+\.|\\(?:sub)*section)", line)
        or re.search(
            r"\b(?:Appendix|Supplementary|Supporting Information|Extended Data)\b|附录|补充材料",
            head,
            re.I,
        )
    )


ABSTRACT_LABEL = re.compile(rf"^(?:{STUDY_SECTION}|Conclusions?)\s*[:：]", re.I)
ARTICLE_SECTION = re.compile(
    rf"^(?:\d+(?:\.\d+)*[.)]?|[IVX]+\.)?\s*(?:{STUDY_SECTION})\b", re.I
)
DOCS = ".md .markdown .txt .tex .pdf .html .htm .docx".split()
FEEDS = ".json .jsonl .ndjson .bib .ris .nbib .xml .csv .tsv .sqlite .db .xlsx".split()
KEYS = "candidates papers records articles items entries studies".split()

# Empty user password only, PDF Standard Security revisions 2 and 3.
def rc4(key, b):
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for x in b:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(x ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


PAD = bytes.fromhex("28bf4e5e4e758a4164004e56fffa01082e2e00b6d0683e802f0ca9fe6453697a")


def md5(b):
    return hashlib.md5(b).digest()


def empty_key(data):
    if re.search(rb"/Encrypt\s*<<", data):
        enc = next(values(pdf_tokens(re.split(rb"/Encrypt\s*(?=<<)", data, 1)[1])))
    else:
        ref = re.search(rb"/Encrypt\s+(\d+)\s+\d+\s+R", data)[1]
        enc = next(
            values(
                pdf_tokens(
                    re.search(rb"\b" + ref + rb"\s+\d+\s+obj\b(.*?)endobj", data, re.S)[
                        1
                    ]
                )
            )
        )
    fid = next(values(pdf_tokens(data.split(b"/ID", 1)[1])))[0]
    rev = enc["/R"]
    require(rev in (2, 3) and enc["/Filter"] == "/Standard", "unsupported encryption")
    n = 5 if rev == 2 else int(enc.get("/Length", 128)) // 8
    key = md5(PAD + enc["/O"] + enc["/P"].to_bytes(4, "little", signed=True) + fid)[:n]
    if rev == 2:
        check = rc4(key, PAD)
    else:
        for _ in range(50):
            key = md5(key)[:n]
        check = md5(PAD + fid)
        for i in range(20):
            check = rc4(bytes(x ^ i for x in key), check)
    require(enc["/U"].startswith(check), "locked")
    return key


def decrypt_stream(key, num, gen, raw, size):
    seed = key + num.to_bytes(3, "little") + gen.to_bytes(2, "little")
    return rc4(md5(seed)[: min(16, len(key) + 5)], raw[:size])


def pdfstr(b):
    if not isinstance(b, bytes):
        return str(b or "")
    if b.startswith((b"\xfe\xff", b"\xff\xfe")):
        return b.decode("utf-16", "replace")
    try:
        return b.decode()
    except UnicodeError:
        return b.decode("cp1252", "replace")


LEX = re.compile(rb"%[^\r\n]*|<<|>>|<[a-fA-F0-9\s]*>|\[|\]|\(|/?[^\s<>\[\]()%/]+")
REF = re.compile(rb"(\d+)\s+\d+\s+R\b")


def pdf_tokens(data):
    i = 0
    while True:
        m = LEX.search(data, i)
        if not m:
            return
        t, i = m[0], m.end()
        if t.startswith(b"%"):
            continue
        if t == b"(":
            depth, buf = 1, bytearray()
            while i < len(data) and depth:
                c = data[i : i + 1]
                i += 1
                if c == b"\\":
                    octal = re.match(rb"[0-7]{1,3}", data[i : i + 3])
                    if octal:
                        buf.append(int(octal[0], 8) % 256)
                        i += len(octal[0])
                        continue
                    c = data[i : i + 1]
                    i += 1
                    if c in (b"\r", b"\n"):
                        i += int(c == b"\r" and data[i : i + 1] == b"\n")
                        continue
                    c = {
                        b"n": b"\n",
                        b"r": b"\r",
                        b"t": b"\t",
                        b"b": b"\b",
                        b"f": b"\f",
                    }.get(c, c)
                else:
                    depth += (c == b"(") - (c == b")")
                if depth:
                    buf.extend(c)
            yield bytes(buf)
        elif t.startswith(b"<") and t != b"<<":
            h = b"".join(t[1:-1].split())
            yield bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
        elif re.fullmatch(rb"[+-]?(?:\d+\.?\d*|\.\d+)", t):
            ref = REF.match(data, m.start())
            if ref:
                yield (int(t),)
                i = ref.end()
            else:
                yield float(t) if b"." in t else int(t)
        else:
            yield t.decode("latin1")


def values(stream):
    for t in stream:
        if t in ("]", ">>"):
            return
        if t in ("[", "<<"):
            a = list(values(stream))
            yield a if t == "[" else dict(zip(a[::2], a[1::2]))
        else:
            yield t


def pdf_lines(stream, maps):
    x = y = ox = oy = leading = 0
    sx = sy = 1
    size, font, stack, spans = 12, "", [], []
    ctm = (1, 0, 0, 1, 0, 0)
    saved = []

    def point(x, y):
        a, b, c, d, e, f = ctm
        return a * x + c * y + e, b * x + d * y + f

    for op in values(pdf_tokens(stream)):
        if not isinstance(op, str) or op.startswith("/"):
            stack.append(op)
            continue
        args, stack = stack, []
        if op == "q":
            saved.append(ctm)
        elif op == "Q" and saved:
            ctm = saved.pop()
        elif op == "cm" and len(args) >= 6:
            a, b, c, d, e, f = args[-6:]
            A, B, C, D, _, _ = ctm
            ctm = (
                a * A + b * C,
                a * B + b * D,
                c * A + d * C,
                c * B + d * D,
                *point(e, f),
            )
        elif op == "BT":
            x = y = ox = oy = 0
            sx = sy = 1
        elif op == "Tf":
            font, size = args[-2:]
        elif op == "Tm":
            sx, sy = args[-6], args[-3]
            x, y = ox, oy = args[-2:]
        elif op in ("Td", "TD"):
            if op == "TD":
                leading = -args[-1]
            x = ox = ox + sx * args[-2]
            y = oy = oy + sy * args[-1]
        elif op == "TL":
            leading = args[-1]
        elif op in ("T*", "'", '"', "Tj", "TJ"):
            if op in ("T*", "'", '"'):
                x = ox
                y = oy = oy - sy * leading
            if op == "T*":
                continue
            cmap = maps.get(font, {})

            def decode(raw):
                if not cmap:
                    return pdfstr(raw)
                n = len(next(iter(cmap)))
                return "".join(
                    cmap.get(raw[i : i + n], "�") for i in range(0, len(raw), n)
                )

            s = "".join(
                decode(v) if isinstance(v, bytes) else (" " if v < -120 else "")
                for v in (args[-1] if op == "TJ" else [args[-1]])
            )
            width = sx * size * sum(1 if ord(c) > 255 else 0.5 for c in s)
            X, Y = point(x, y)
            if s.strip():
                spans.append(
                    (X, Y, s, abs(point(x + width, y)[0] - X), abs(sy * size * ctm[3]))
                )
            x += width
    return spans


def ordered(spans, width):
    rows = sorted(spans, key=lambda s: (-round(s[1], 1), s[0]))
    left = [s for s in rows if s[0] < width * 0.45 and s[0] + s[3] <= width * 0.54]
    right = [s for s in rows if s[0] >= width * 0.48]
    if min(len(left), len(right)) >= 2 and max(
        min(s[1] for s in col) for col in (left, right)
    ) <= min(max(s[1] for s in col) for col in (left, right)):
        top = max(s[1] for s in right)
        return (
            [s for s in rows if s[1] > top]
            + [s for s in left if s[1] <= top]
            + [s for s in right]
            + [s for s in rows if s not in left + right and s[1] <= top]
        ), True
    return rows, False


def cmap_for(data):
    out = {}
    for kind, block in re.findall(rb"beginbf(char|range)(.*?)endbf\1", data, re.S):
        entries = values(pdf_tokens(block))
        for first in entries:
            last = first if kind == b"char" else next(entries)
            dest = next(entries)
            start = int.from_bytes(first, "big")
            count = min(65536, int.from_bytes(last, "big") - start + 1)
            for j in range(count):
                key = (start + j).to_bytes(len(first), "big")
                if isinstance(dest, list):
                    value = dest[j]
                else:
                    value = (int.from_bytes(dest, "big") + j).to_bytes(len(dest), "big")
                out[key] = value.decode("utf-16-be", "replace")
    return out


TEXT_MARKS = ("highlight", "underline", "strikeout", "squiggly")


def pdf_boxes(rect, quads):
    boxes = []
    for i in range(0, len(quads) - 7, 8):
        xx, yy = quads[i : i + 8 : 2], quads[i + 1 : i + 8 : 2]
        boxes.append([min(xx), min(yy), max(xx), max(yy)])
    return boxes or ([rect] if len(rect) == 4 else [])


def parse_pdf(data, path, stdlib):
    import base64, zlib
    if b"%PDF-" not in data[:1024] or b"%%EOF" not in data[-2048:]:
        raise ValueError("truncated_pdf")
    key = empty_key(data) if re.search(rb"/Encrypt\b", data) else None
    budget = 64000000
    objects, streams, issues = {}, {}, []

    def resolve(obj):
        return objects.get(obj[0]) if isinstance(obj, tuple) else obj

    def dictionary(ref):
        obj = resolve(ref)
        return obj if isinstance(obj, dict) else {}

    def numbers(ref):
        seq = resolve(ref)
        if not isinstance(seq, list):
            return []
        try:
            vals = [float(resolve(v)) for v in seq]
            return (
                [int(v) if v.is_integer() else v for v in vals]
                if all(map(math.isfinite, vals))
                else []
            )
        except (TypeError, ValueError, OverflowError):
            return []

    pending = []
    for m in re.finditer(rb"(?s)(\d+)\s+\d+\s+obj\b(.*?)endobj", data):
        num = int(m[1])
        parts = re.split(rb"\bstream\r?\n|\bstream\r", m[2], 1)
        obj = next(values(pdf_tokens(parts[0])), None)
        objects[num] = obj
        if len(parts) > 1:
            pending.append(
                (num, int(m[0].split()[1]), parts[1].rsplit(b"endstream", 1)[0])
            )

    # Length objects can follow the stream in file order.
    for num, generation, raw in pending:
        obj = objects[num]
        size = resolve(dictionary(obj).get("/Length"))
        if isinstance(size, int):
            raw = raw[:size]
        if key:
            require(
                type(size) is int and 0 <= size <= len(raw), "invalid stream length"
            )
            raw = decrypt_stream(key, num, generation, raw, size)
        filters = obj.get("/Filter", []) if isinstance(obj, dict) else []
        if isinstance(filters, str):
            filters = [filters]
        if isinstance(obj, dict) and obj.get("/Subtype") == "/Image":
            continue
        try:
            for filt in filters:
                if filt in ("/ASCII85Decode", "/A85"):
                    b85 = raw.strip()
                    if b85.endswith(b"~>") and not b85.startswith(b"<~"):
                        b85 = b"<~" + b85
                    raw = base64.a85decode(b85, adobe=True)
                elif filt in ("/ASCIIHexDecode", "/AHx"):
                    hx = b"".join(raw.strip().rstrip(b">").split())
                    raw = bytes.fromhex((hx + b"0" * (len(hx) % 2)).decode())
                elif filt in ("/FlateDecode", "/Fl"):
                    raw = zlib.decompressobj().decompress(raw, budget + 1)
                    require(len(raw) <= budget, "PDF stream limit")
                else:
                    raise ValueError("unsupported PDF filter")
        except (ValueError, zlib.error):
            issues.append("stream_decode_error")
            continue
        budget -= len(raw)
        require(budget >= 0, "PDF stream limit")
        streams[num] = raw
        if isinstance(obj, dict) and obj.get("/Type") == "/ObjStm":
            try:
                first = int(obj["/First"])
                idx = list(map(int, raw[:first].split()))
                if not 0 < first < len(raw) or not idx or len(idx) % 2:
                    raise ValueError("invalid index")
                for k, off in zip(idx[::2], idx[1::2]):
                    if not 0 <= off < len(raw) - first:
                        raise ValueError("invalid offset")
                    objects[k] = next(values(pdf_tokens(raw[first + off :])))
            except (
                KeyError,
                ValueError,
                TypeError,
                OverflowError,
                StopIteration,
                RecursionError,
            ):
                issues.append("invalid_object_stream")
    meta, marks, pages, columns = {}, [], [], []
    for i in re.findall(rb"/Info\s+(\d+)\s+\d+\s+R", data):
        d = dictionary((int(i),))
        for key in [
            "Title",
            "Author",
            "Subject",
            "Keywords",
            "CreationDate",
            "DOI",
            "ModDate",
        ]:
            if d.get("/" + key):
                meta[key.lower()] = pdfstr(resolve(d["/" + key]))
    if key:
        meta.clear()
    tree, seen = [], set()

    def descend(node, inherited):
        d = resolve(node)
        if not isinstance(d, dict) or id(d) in seen:
            return
        seen.add(id(d))
        params = {
            **inherited,
            **{k: d[k] for k in ["/MediaBox", "/Resources", "/Rotate"] if k in d},
        }
        if d.get("/Type") == "/Page":
            tree.append({**params, **d})
        for child in resolve(d.get("/Kids")) or []:
            descend(child, params)

    for d in objects.values():
        if isinstance(d, dict) and d.get("/Type") == "/Catalog":
            descend(d.get("/Pages"), {})
    if not tree:
        tree = [
            d
            for d in objects.values()
            if isinstance(d, dict) and d.get("/Type") == "/Page"
        ]
        issues.append("page_order_unverified")
    if not tree:
        raise ValueError("no_page_tree")
    has_content = False
    for p, d in enumerate(tree, 1):
        media = numbers(d.get("/MediaBox"))
        if len(media) != 4:
            media = [0, 0, 612, 792]
        contents = d.get("/Contents")
        refs = resolve(contents) if isinstance(resolve(contents), list) else [contents]
        spans, maps = [], {}
        resources = dictionary(d.get("/Resources"))
        for name, ref in dictionary(resources.get("/Font")).items():
            font = dictionary(ref)
            to = font.get("/ToUnicode")
            if isinstance(to, tuple):
                try:
                    maps[name] = cmap_for(streams[to[0]])
                except Exception:
                    issues.append("unsupported_cmap")
            elif font.get("/Subtype") == "/Type0":
                issues.append("missing_cmap")
        for ref in refs:
            if isinstance(ref, tuple):
                try:
                    has_content |= bool(streams[ref[0]].strip())
                    spans.extend(pdf_lines(streams[ref[0]], maps))
                except Exception:
                    issues.append("unsupported_page_stream")
        rows, two = ordered(spans, media[2] - media[0])
        if two:
            columns.append(p)
        pages.append("\n".join(s[2] for s in rows))
        for index, ref in enumerate(resolve(d.get("/Annots")) or []):
            a = resolve(ref)
            if not isinstance(a, dict):
                issues.append("missing_annotation_object")
                continue
            subtype = a.get("/Subtype", "/Other")[1:]
            rect = numbers(a.get("/Rect"))
            if len(rect) == 4:
                x0, y0, x1, y1 = rect
                rect = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            marks.append(dict(page=p, rect=rect, kind=subtype))
    backend = "stdlib"
    return dict(
        text="\f".join(pages),
        annotations=marks,
        metadata=meta,
        issues=sorted(set(issues)),
        two_column_pages=columns,
        backend=backend,
        empty_pages=[i for i, s in enumerate(pages, 1) if not s.strip()],
    )


PDF_BACKENDS = {
    "fitz": """import fitz
doc=fitz.open(p)
if doc.needs_pass and not doc.authenticate(''): raise ValueError('locked')
pages=[x.get_text('text') for x in doc]""",
    "pdftotext": None,
    "pypdf": """from pypdf import PdfReader
doc=PdfReader(p)
if doc.is_encrypted and not doc.decrypt(''): raise ValueError('locked')
pages=[x.extract_text() or '' for x in doc.pages]""",
    "pdfminer": "from pdfminer.high_level import extract_text\npages=extract_text(p).split('\\f')",
    "pdfplumber": "import pdfplumber\npages=[x.extract_text() or '' for x in pdfplumber.open(p,password='').pages]",
}


BAD_GLYPH = re.compile(r"�|\(cid:\d+\)")
UNSAFE_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f]")
MIN_READABLE = 20


def clean(s):
    return any(c.isalnum() for c in s) and not (
        BAD_GLYPH.search(s) or UNSAFE_CONTROL.search(s)
    )


def _extract_pdf_impl(path, stdlib_only=False, parse_fn=None):
    import subprocess
    path = readable(path)
    raw = path.read_bytes()
    locked = bool(re.search(rb"/Encrypt\s+(?:\d+\s+\d+\s+R\b|<<)", raw))
    images = len(re.findall(rb"/Subtype\s*/Image\b", raw))
    issues = []
    attempts = []
    text = ""
    engine = "none"
    base = {}
    best_fallback = None

    def consider(out, name):
        nonlocal text, engine, best_fallback
        if clean(out):
            text, engine = out, name
            return True
        readable, lost = BAD_GLYPH.subn("", out)
        count = sum(c.isalnum() for c in readable)
        if count >= MIN_READABLE and lost * 10 < count + lost:
            score = (count, -lost)
            if best_fallback is None or score > best_fallback[0]:
                best_fallback = score, name, UNSAFE_CONTROL.sub("", out)
        return False

    if b"%%EOF" not in raw[-2048:] or b"%PDF-" not in raw[:1024]:
        issues.append("truncated_pdf")
    else:
        if not stdlib_only:
            for name, script in PDF_BACKENDS.items():
                cmd = ["pdftotext", "-enc", "UTF-8", "-raw", "-W", "10000", "-H", "10000", str(path), "-"]
                if script:
                    cmd = [
                        sys.executable,
                        "-I",
                        "-B",
                        "-c",
                        "import sys\np=sys.argv[1]\n"
                        + script
                        + "\nsys.stdout.buffer.write('\\f'.join(pages).encode())",
                        str(path),
                    ]
                attempts.append(name)
                try:
                    out = subprocess.run(
                        cmd, capture_output=True, check=True, timeout=30
                    ).stdout.decode("utf8", errors="replace")
                    if consider(out, name):
                        break
                except (subprocess.SubprocessError, OSError):
                    pass
        if not text:
            try:
                base = (parse_fn or parse_pdf)(raw, path, True)
                issues.extend(base["issues"])
                attempts.append("stdlib")
                consider(base["text"], "stdlib")
            except Exception as exc:
                issues.append("stdlib:" + str(exc)[:120])
    status = "ok"
    if not text and best_fallback:
        _, engine, text = best_fallback
        issues.append("partial_glyph_loss")
    elif not text and (locked or "truncated_pdf" in issues or not images):
        status = "corrupt_or_encrypted"
    elif images and sum(c.isalnum() for c in text) < min(
        MIN_READABLE, max(8, images * 3)
    ):
        status = "unextractable_scan_layer"
    # Stream exporters terminate pages. Page-list backends only join them.
    if engine in ("pdftotext", "pdfminer"):
        text = text.rstrip("\r\n \t")
        n = text.count("\f") + 1
        real_blank = (
            bool(base) and n in base.get("empty_pages", [])
            and n == base["text"].count("\f") + 1
        )
        if not real_blank:
            text = text.removesuffix("\f")
    pages = (
        [(i, p.splitlines()) for i, p in enumerate(text.split("\f"), 1)]
        if status == "ok"
        else []
    )
    meta = base.get("metadata") or {}

    if status == "ok" and any(not any(s.strip() for s in ls) for _, ls in pages):
        issues.append("empty_pdf_page")
    return dict(
        pages=pages,
        metadata=meta,
        status=status,
        extractor=engine,
        issues=issues,
        encrypted=locked,
        attempts=attempts,
        two_column_pages=base.get("two_column_pages") or [],
        annotations=base.get("annotations") or [],
    )



def extract_pdf(path, stdlib_only=False):
    return _extract_pdf_impl(path, stdlib_only, parse_pdf)


def bib_entries(text, issues):
    macros = {}
    pat = re.compile(r"(?im)(?:^[ \t]*|(?<=[})])[ \t]*)@([\w-]+)\s*([({])")
    markers = list(pat.finditer(text))
    for n, m in enumerate(markers):
        kind = m[1].lower()
        if kind in ("preamble", "comment"):
            continue
        t = text[
            m.end() : markers[n + 1].start() if n + 1 < len(markers) else len(text)
        ].strip()
        close = "}" if m[2] == "{" else ")"
        try:
            rec = {} if kind == "string" else {"type": kind}
            if kind != "string":
                rec["bibkey"], t = t.split(",", 1)
            while True:
                t = t.lstrip(" \t\r\n,")
                if t.startswith(close):
                    break
                key = re.match(r"([A-Za-z0-9_.:/-]+)\s*=\s*", t)
                field = key[1].lower()
                t = t[key.end() :]
                parts = []
                while True:
                    t = t.lstrip()
                    if t[0] in '{"':
                        end = "}" if t[0] == "{" else '"'
                        depth = 0
                        j = 1
                        while j < len(t):
                            c = t[j]
                            if c == "\\":
                                j += 2
                                continue
                            if depth == 0 and c == end:
                                break
                            depth += (c == "{") - (c == "}")
                            j += 1
                        require(j < len(t), "unterminated")
                        parts.append(t[1:j])
                        t = t[j + 1 :]
                    else:
                        bare = re.match(r"[^,\s#})]+", t)[0]
                        parts.append(macros.get(bare.lower(), bare))
                        t = t[len(bare) :]
                    t = t.lstrip()
                    if not t.startswith("#"):
                        break
                    t = t[1:]
                rec[field] = "".join(parts)
            if kind == "string":
                macros.update({k: v for k, v in rec.items() if k != "type"})
                continue
            if "file" in rec:
                rec["file_paths"] = [
                    s.strip().strip(":").removesuffix(":PDF")
                    for s in rec["file"].split(";")
                ]
            yield rec
        except (ValueError, TypeError, IndexError, AttributeError):
            issues.append("bib_entry_malformed")
            yield {"_corrupt": t}


def ris_entries(text):
    rec = {}
    last = ""
    for line in text.splitlines() + ["ER  -"]:
        m = re.match(r"^([A-Z0-9]{2})\s*-\s*(.*)", line)
        if not m:
            if last:
                rec[last][-1] += "\n" + line
            continue
        if m[1] in ("TY", "ER") and rec:
            yield rec
            rec = {}
            last = ""
        if m[1] != "ER":
            last = m[1]
            rec.setdefault(last, []).append(m[2])


def nbib_entries(text):
    rec = {}
    last = ""
    for line in text.splitlines() + [""]:
        if not line.strip():
            if rec:
                yield rec
                rec = {}
                last = ""
            continue
        m = re.match(r"^([A-Z]{2,4})\s*-\s*(.*)", line)
        if m:
            tag, val = m[1].strip(), m[2].strip()
            last = tag
            if tag == "TI":
                rec["title"] = (rec.get("title", "") + " " + val).strip()
            elif tag == "AB":
                rec["abstract"] = (rec.get("abstract", "") + " " + val).strip()
            elif tag in ("AU", "FAU"):
                rec.setdefault("author", []).append(val)
            elif tag == "DP":
                rec.setdefault("year", val)
            elif tag == "PMID":
                rec["pmid"] = val
            elif tag == "PMC":
                rec["pmcid"] = val
            elif tag in ("JT", "TA"):
                rec.setdefault("journal", val)
            elif tag == "PT":
                rec.setdefault("publication_types", []).append(val)
                if not rec.get("design") and re.search(r"randomized controlled trial|meta-analysis|systematic review|cohort|case-control", val, re.I):
                    rec["design"] = val
            elif tag == "AID":
                dm = re.search(r"(10\.\d{4,9}/[^\s]+)\s*\[doi\]", val, re.I)
                if dm:
                    rec["doi"] = dm[1].rstrip(".;")
        elif last and line[:6].strip() == "" and line.strip():
            val = line.strip()
            if last == "TI":
                rec["title"] = (rec.get("title", "") + " " + val).strip()
            elif last == "AB":
                rec["abstract"] = (rec.get("abstract", "") + " " + val).strip()


def pubmed_xml_entries(text):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(text.lstrip("\ufeff \t\r\n"))
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]

    def _txt(node, *paths):
        for path in paths:
            el = node.find(path)
            if el is not None:
                val = "".join(el.itertext()).strip()
                if val:
                    return val
        return ""

    articles = root.findall(".//PubmedArticle")
    if not articles:
        articles = root.findall(".//Article") or root.findall(".//record")
    for art in articles:
        title = _txt(art, ".//ArticleTitle", ".//title")
        abs_parts = ["".join(n.itertext()).strip() for n in art.findall(".//AbstractText")]
        if not abs_parts:
            abs_parts = ["".join(n.itertext()).strip() for n in art.findall(".//abstract")]
        abstract = " ".join(p for p in abs_parts if p)
        pmid = _txt(art, ".//PMID", ".//pmid")
        doi = ""
        for aid in art.findall(".//ArticleId") + art.findall(".//ELocationID"):
            if (aid.get("IdType") or aid.get("EIdType") or "").lower() == "doi":
                doi = "".join(aid.itertext()).strip()
                break
        if not doi:
            doi = _txt(art, ".//doi")
        yr = ""
        for ytag in (".//PubDate/Year", ".//JournalIssue/PubDate/MedlineDate", ".//year"):
            yn = art.find(ytag)
            if yn is not None and "".join(yn.itertext()).strip():
                ym = re.search(r"(?:19|20)\d{2}", "".join(yn.itertext()))
                if ym:
                    yr = ym[0]
                    break
        authors = []
        for au in art.findall(".//Author"):
            ln = _txt(au, "LastName")
            fn = _txt(au, "ForeName")
            if ln:
                authors.append(f"{ln}, {fn}".strip(", "))
        pts = ["".join(pt.itertext()).strip() for pt in art.findall(".//PublicationType") if "".join(pt.itertext()).strip()]
        rec = {k: v for k, v in dict(title=title, abstract=abstract, pmid=pmid, doi=doi, year=yr, author=authors, publication_types=pts).items() if v}
        if rec:
            yield rec


def xlsx(path):
    import datetime, zipfile
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(path) as z:

        def xml(name):
            if name not in z.namelist():
                return ET.Element("empty")
            tree = ET.fromstring(z.read(name))
            for e in tree.iter():
                e.tag = e.tag.split("}")[-1]
            return tree

        shared = ["".join(s.itertext()) for s in xml("xl/sharedStrings.xml").iter("si")]
        styles = xml("xl/styles.xml")
        dates = set(range(14, 23)) | {45, 46, 47}
        for fmt in styles.iter("numFmt"):
            if re.search(
                "[ymdhs]",
                re.sub(r'\[[^\]]*\]|"[^"]*"|\\.', "", fmt.get("formatCode", "")),
                re.I,
            ):
                dates.add(int(fmt.get("numFmtId")))
        ids = [int(f.get("numFmtId", "0")) for f in styles.findall("cellXfs/xf")]
        epoch = (
            datetime.datetime(1904, 1, 1)
            if any(
                e.get("date1904") in ("true", "1")
                for e in xml("xl/workbook.xml").iter("workbookPr")
            )
            else datetime.datetime(1899, 12, 30)
        )
        for sheet in sorted(z.namelist()):
            if not re.fullmatch(r"xl/worksheets/sheet\d+.xml", sheet):
                continue
            rows = []
            for r in xml(sheet).iter("row"):
                row = []
                for c in r.findall("c"):
                    col = 0
                    for a in re.findall("[A-Z]", c.get("r", "")):
                        col = 26 * col + ord(a) - 64
                    require(col <= 16384, "column")
                    row.extend([""] * (col - 1 - len(row)))
                    v = c.findtext("v") or ""
                    k = c.get("t", "n")
                    s = int(c.get("s", "0"))
                    if k == "inlineStr":
                        v = "".join(c.itertext())
                    elif k == "s":
                        v = shared[int(v)] if v else ""
                    elif k == "n" and v and 0 <= s < len(ids) and ids[s] in dates:
                        v = (
                            (epoch + datetime.timedelta(days=float(v)))
                            .date()
                            .isoformat()
                        )
                    row.append(v)
                if row:
                    rows.append(row)
            yield rows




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


def sqlite_tables(path):
    import sqlite3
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
        import zipfile
        import xml.etree.ElementTree as ET
        with zipfile.ZipFile(path) as z:
            xml = ET.fromstring(z.read("word/document.xml"))
            text = "\n".join(
                "".join(n.itertext()) for n in xml.iter() if n.tag.endswith("}p")
            )
    if ext in (".html", ".htm"):
        from html.parser import HTMLParser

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
    page_numbers = {}
    stripped = {}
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
    for mk in ("materials_dir", "corpus_dir", "documents_dir", "source_root"):
        mval = case.get(mk)
        if isinstance(mval, str) and mval.strip():
            cand = Path(mval.strip())
            if not cand.is_absolute():
                cand = (i / cand)
            try:
                cand_res = cand.resolve()
                if cand_res.is_dir() and not cand_res.is_relative_to(i) and not cand_res.is_relative_to(w) and not cand_res.is_relative_to(o):
                    if cand_res.is_relative_to(i.parent):
                        paths.extend(walk(cand_res))
            except OSError:
                pass
    for j, (p, err) in enumerate(paths, 1):
        aid = f"A{j:04d}"
        rel = str(p.relative_to(i)) if p.is_relative_to(i) else str(p.relative_to(i.parent))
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
            if ext == ".pdf" and d["pages"]:
                d["pages"], stripped[aid] = strip_pdf_headers_footers(d["pages"])
            page_numbers[aid] = [number for number, _ in d["pages"]]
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
                    import csv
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
            elif ext in (".bib", ".ris", ".nbib", ".xml"):
                if ext == ".bib":
                    entries = bib_entries(text, [])
                elif ext == ".ris":
                    entries = ris_entries(text)
                elif ext == ".nbib":
                    entries = nbib_entries(text)
                else:
                    entries = pubmed_xml_entries(text)
                for k, r in enumerate(entries):
                    record(r if ext != ".ris" or r.get("TY") else None, str(k))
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
    write(w / "corpus_chunks.json", blocks)
    write(w / "tables_index.json", tables)
    index = build_evidence_index(inv, blocks, tables, page_numbers, stripped)
    write_evidence_index(w, index)
    inv["artifacts"] = {
        n: sha(w / n)
        for n in ("snapshot_manifest.json", "corpus_chunks.json", "tables_index.json",
                  "evidence_index.json")
    }
    write(w / "quality_inventory.json", inv)
    trace(w, "quality_corpus_inventory", manifest, public_inventory(inv))
    if not (w / "candidate.json").exists():
        from common import _hc_mod
        bootstrap_outputs = _hc_mod("bootstrap_skeleton").bootstrap_outputs
        bootstrap_outputs(
            w,
            o,
            dict(
                case_id=case.get("case_id", case.get("id", "unspecified")),
                assets=[
                    dict(asset_id=x["asset_id"], path=x["relpath"]) for x in assets
                ],
                tables=tables,
            ),
            discover_output_contract(case),
            current_step="inventory",
            next_cmd='python3 -B "$S/scripts/skill_runner.py" plan --work "$W" --emit-skeleton',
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
