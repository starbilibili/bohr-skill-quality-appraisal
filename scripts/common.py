"""Shared file boundaries, evidence matching and portable readers."""

import gzip
import argparse, base64, csv, datetime, hashlib, io, json, math, os, re, shlex
import shutil, stat, subprocess, sys, tarfile, tempfile, unicodedata, zipfile, zlib
import xml.etree.ElementTree as ET
from collections import defaultdict, Counter
from pathlib import Path
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]


def as_dict(v):
    return v if isinstance(v, dict) else {}


def as_list(v):
    return v if isinstance(v, list) else []


def as_str(v):
    return v if isinstance(v, str) else ""


def dump(v):
    return json.dumps(
        v, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def digest(v):
    return hashlib.sha256(v if isinstance(v, bytes) else dump(v).encode()).hexdigest()


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# Each CLI process handles one batch. Keep the resolved roots for subsequent
# reads and writes, including paths reconstructed from the inventory.
_batch_roots = set()


def absolute(p):
    raw = Path(p).absolute()
    require(not raw.is_symlink(), "symlink boundary " + str(raw))
    require(".." not in raw.parts, "unsafe parent")
    if _batch_roots:
        for parent in raw.parents:
            if parent in _batch_roots:
                require(not parent.is_symlink(), "symlink boundary " + str(parent))
                break
            if parent.is_symlink():
                # Resolve only the prefix preceding this link. An ancestor
                # outside the batch (e.g. the system temp alias) is allowed.
                base = parent.parent.resolve()
                require(
                    not any(base.is_relative_to(root) for root in _batch_roots),
                    "symlink boundary " + str(parent),
                )
    return raw.resolve()


def safe(rel):
    require(
        isinstance(rel, str)
        and rel
        and not re.search(r"(^/|\\|^[A-Za-z]:|[\x00])", rel)
        and all(t not in (".", "..", "") for t in rel.split("/")),
        "unsafe path " + str(rel),
    )
    return rel


def readable(p):
    p = absolute(p)
    m = p.stat().st_mode
    require(stat.S_ISREG(m) and m & 0o444, "file_unreadable " + str(p))
    return p


def sha(p):
    h = hashlib.sha256()
    with readable(p).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def load(p):
    return json.loads(readable(p).read_text("utf-8-sig"))


def lines(p):
    return [json.loads(l) for l in readable(p).read_text().splitlines() if l]


def chmod(p, m):
    try:
        os.chmod(p, m)
    except OSError:
        pass


def mkdir(p):
    p = absolute(p)
    if not p.exists():
        mkdir(p.parent)
        p.mkdir(exist_ok=True)
        chmod(p, 0o755)
    return p


@contextmanager
def atomic(p):
    p = absolute(p)
    require(not p.is_relative_to("/input"), "read-only input")
    mkdir(p.parent)
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    os.close(fd)
    try:
        yield Path(tmp)
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    finally:
        Path(tmp).unlink(missing_ok=True)


def write(p, v):
    with atomic(p) as t:
        if isinstance(v, bytes):
            t.write_bytes(v)
        else:
            t.write_text(v if isinstance(v, str) else dump(v) + "\n", "utf8")


def copy(src, dst, h):
    with atomic(dst) as t:
        shutil.copyfile(readable(src), t)
        try:
            shutil.copystat(src, t)
        except OSError:
            chmod(t, 0o644)
        chmod(t, 0o644)
        require(sha(t) == h, "HASH_MISMATCH_ABORT")


def write_lines(p, rows):
    write(p, "".join(dump(x) + "\n" for x in rows))


class TraceLogger:
    def __init__(self, w):
        self.path = w / "tool_trace.jsonl"

    def record(self, tool, inputs, outputs, **extra):
        history = lines(self.path) if self.path.exists() else []
        history.append(
            dict(
                tool=tool,
                sequence=len(history) + 1,
                input_sha256=digest(inputs),
                output_sha256=digest(outputs),
                replay_cmd=replay_command(self.path.parent),
                **extra,
            )
        )
        write_lines(self.path, history)


def trace(w, tool, inputs, outputs, **extra):
    TraceLogger(w).record(tool, inputs, outputs, **extra)


class BatchParser(argparse.ArgumentParser):
    def parse_args(self, *args, **kwargs):
        opts = super().parse_args(*args, **kwargs)
        _batch_roots.clear()
        for name in ("work", "input", "output"):
            path = getattr(opts, name, None)
            if path:
                _batch_roots.add(absolute(path))
        # Resolve the roots together, independent of argument order. During
        # replay keep auxiliary paths intact until inventory() registers the
        # input and output roots and readable() can check every component.
        for name, value in vars(opts).items():
            if isinstance(value, Path):
                if hasattr(opts, "input") or name in (
                    "work",
                    "output",
                ):
                    setattr(opts, name, absolute(value))
                else:
                    absolute(value)
                    setattr(opts, name, value.absolute())
        return opts


def parser(*names):
    a = BatchParser()
    a.add_argument("--work", type=Path, required=True)
    a.add_argument("--stdlib-only", action="store_true")
    for n in names:
        a.add_argument("--" + n, type=Path)
    return a


def run(main):
    try:
        main()
    except Exception as e:
        print("BLOCKED", str(e)[:390], file=sys.stderr)
        sys.exit(2)


def separate(*paths):
    for a in paths:
        for b in paths:
            if a is not b:
                require(not a.is_relative_to(b), "overlapping roots")
    require(len(set(paths)) == len(paths), "duplicate root")


def inventory(w):
    inv = load(w / "quality_inventory.json")
    roots = (Path(inv["input"]), w, Path(inv["output"]))
    separate(*roots)
    _batch_roots.update(roots)
    require(all(absolute(p) == p for p in roots), "batch root changed")
    return inv


def config(n):
    return load(ROOT / "config" / n)


def normalize(s, join=False):
    s = unicodedata.normalize("NFKC", s).replace("\u00ad", "")
    s = re.sub("[‐‑‒–—―−]", "-", s)
    s = s.translate(str.maketrans("‘’“”", "''\"\""))
    if join:
        s = re.sub(r"(?<=\w)-[ \t]*\n\s*(?=\w)", "", s)
    return re.sub(r"\s+", " ", re.sub(r"-\s*\n\s*", "-", s)).strip()


POLICY_KEYS = frozenset(
    "scale_selection_policy quality_rubric appraisal_rubric mapping scale_mapping "
    "study_design_to_scale design_to_scale custom_scales quality_scales rubrics "
    "scales checkpoints extra_checkpoints".split()
)


def has_policy(value):
    return isinstance(value, dict) and any(
        isinstance(value.get(key), (dict, list)) for key in POLICY_KEYS
    )


STUDY_SECTION = (
    r"Introduction|Background|Methods?|Materials?\s+and\s+Methods|Patients?\s+and\s+Methods|"
    r"Methods\s+and\s+Materials|Study\s+Design|Methodology|Experimental(?:\s+\w+)?|"
    r"Results(?:\s+and\s+Discussion)?|Discussion|引言|背景|材料与方法|研究方法|方法|结果|讨论"
)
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


TYPES = {
    "array": list,
    "object": dict,
    "string": str,
    "integer": int,
    "number": (float, int),
    "boolean": bool,
    "null": type(None),
}
ANNOTATIONS = {
    "type",
    "description",
    "title",
    "nullable",
    "required",
    "properties",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "default",
    "examples",
    "$schema",
    "$id",
    "minItems",
    "minLength",
    "minimum",
    "maximum",
}

WRAPS = "schema json_schema output_schema result_schema result_json response_schema result_json_schema".split()
obj, arr, string, signature = as_dict, as_list, as_str, digest
import copy as clone


def quote_in_text(quote, text):
    if not string(quote).strip() or not string(text):
        return False

    def form(s):
        return normalize(re.sub(r"(?<=\w)[-‐‑]\s*\n\s*(?=\w)", "\ue000", s))

    hay = form(text)
    for join in (False, True):
        parts = [p.strip() for p in re.split(r"\.{3,}", normalize(quote, join))]
        if not all(parts):
            continue
        pos = 0
        for part in parts:
            if not part:
                break
            if "\ue000" in hay or part[0].isdigit() or part[-1].isdigit():
                pattern = "\ue000?".join(
                    "[-\ue000]" if c == "-" else re.escape(c) for c in part
                )
                if part[0].isdigit():
                    pattern = r"(?<![\d.])" + pattern
                if part[-1].isdigit():
                    pattern = pattern + r"(?!\d|\.\d)"
                m = re.search(pattern, hay[pos:])
                if not m:
                    break
                pos += m.end()
            else:
                index = hay.find(part, pos)
                if index < 0:
                    break
                pos = index + len(part)
        else:
            return True
    return False


ANCHOR = re.compile(r"\[[\w.-]+:[^\]\n]+\]")


def compact_anchors(anchors, max_n=12):
    if isinstance(anchors, str):
        matches = list(ANCHOR.finditer(anchors))
        if len(matches) <= max_n:
            return anchors
        pos = matches[max_n].start()
        return (
            anchors[:pos].rstrip(" ,|–-")
            + f" …(+{len(matches) - max_n}) "
            + ANCHOR.sub("", anchors[pos:]).strip(" ,|[]–-")
        )
    return compact_anchors(" ".join(anchors), max_n)


def compact(text):
    return "\n".join(compact_anchors(x) for x in text.split("\n"))


def discover_output_contract(case_obj, notes=None):
    notes = [] if notes is None else notes
    raw = obj(case_obj).get("output_contract")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {"text_spec": raw}

    def unpack(x):
        if not isinstance(x, dict):
            return x
        x = x.copy()
        for key in WRAPS:
            val = x.get(key)
            if isinstance(val, str) and val.strip().startswith("{"):
                try:
                    val = json.loads(val)
                except ValueError:
                    continue
            if isinstance(val, dict):
                x[key] = unpack(val)
        return x

    raw = unpack(raw)

    def structured(x):
        return isinstance(x, dict) and (
            bool(
                set(x)
                & {
                    "type",
                    "properties",
                    "fields",
                    "required",
                    "required_fields",
                    "anyOf",
                    "oneOf",
                    "$ref",
                    "$schema",
                }
            )
            or any(structured(x.get(k)) for k in WRAPS)
        )

    def unwrap(x):
        if not isinstance(x, dict) or "properties" in x:
            return x
        for k in WRAPS:
            if structured(x.get(k)):
                return {
                    **{
                        j: x[j]
                        for j in (
                            "required",
                            "additionalProperties",
                            "$defs",
                            "definitions",
                        )
                        if j in x
                    },
                    **unwrap(x[k]),
                }
        return x

    raw = unwrap(raw)
    if isinstance(raw, dict) and set(raw) <= set(WRAPS) and not structured(raw):
        notes.append("artifact names only")
        raw = None
    if (
        not raw
        or (obj(raw).get("text_spec") and not structured(raw))
        or isinstance(raw, str)
    ):
        notes.append("text_spec: " + str(raw) if raw else "fallback contract")
        return load(ROOT / "schemas/result_fallback.schema.json")
    if isinstance(raw, list):
        raw = {"fields": raw}
    raw = obj(raw).copy()
    if "properties" in raw or "required" in raw:
        for key in WRAPS:
            if key in raw and isinstance(raw[key], str) and raw[key].endswith(".json"):
                notes.append("artifact filename " + raw.pop(key))
    fields = raw.pop("fields", None) or raw.pop("required_fields", None)
    if isinstance(fields, list):
        fields = {
            v
            if isinstance(v, str)
            else string(obj(v).get("name") or obj(v).get("key")): obj(v)
            for v in fields
        }
        fields.pop("", None)
    if isinstance(fields, dict):
        raw["properties"] = fields
    if not set(raw) & {"type", "properties", "oneOf", "anyOf", "allOf", "$ref"}:
        raw["properties"] = {k: raw.pop(k) for k in list(raw) if k not in ANNOTATIONS}

    ANNOTATED = ANNOTATIONS | {
        "$ref",
        "$defs",
        "definitions",
        "anyOf",
        "oneOf",
        "allOf",
        "pattern",
        "uniqueItems",
        "maxItems",
        "maxLength",
        "exclusiveMinimum",
        "exclusiveMaximum",
    }

    def shape(v):
        if isinstance(v, str) and v in TYPES:
            return {"type": v}
        if isinstance(v, bool):
            return v
        if not isinstance(v, dict):
            notes.append("descriptive field: " + str(v))
            return {}
        out = v.copy()
        for k in v.keys() - ANNOTATED:
            notes.append("unverified annotation: " + k)
        for k in ("properties", "$defs", "definitions"):
            if k in v:
                out[k] = {name: shape(val) for name, val in obj(v[k]).items()}
        if "items" in v:
            out["items"] = shape(v["items"])
        for k in ("anyOf", "oneOf", "allOf"):
            if k in v:
                out[k] = list(map(shape, arr(v[k])))
        return out

    return shape(raw)


def resolve_spec(s, root):
    seen = set()
    while isinstance(s, dict) and "$ref" in s:
        ref = s["$ref"]
        dest = root
        if not string(ref).startswith("#/") or ref in seen:
            raise ValueError("unsupported reference " + str(ref))
        seen.add(ref)
        for key in ref[2:].split("/"):
            key = key.replace("~1", "/").replace("~0", "~")
            dest = dest[int(key)] if isinstance(dest, list) else dest[key]
        s = (
            {**dest, **{k: v for k, v in s.items() if k != "$ref"}}
            if isinstance(dest, dict)
            else dest
        )
    return s


def validate_against_contract(value, contract, notes=None, root=None):
    notes = [] if notes is None else notes

    def check(v, s, path):
        s = resolve_spec(s, contract if root is None else root)
        if s is False:
            return [path + " forbidden"]
        s = obj(s)
        if v is None and s.get("nullable"):
            return []
        errs = []
        for kind in ("anyOf", "oneOf", "allOf"):
            if kind in s:
                variants = arr(s[kind])
                count = sum(not check(v, r, path) for r in variants)
                if not {
                    "anyOf": count > 0,
                    "oneOf": count == 1,
                    "allOf": count == len(variants),
                }[kind]:
                    errs.append(path + " " + kind)
        types = s.get("type") or []
        if isinstance(types, str):
            types = [types]
        known = [t for t in arr(types) if string(t) in TYPES]
        if known != types:
            notes.append(path + " unknown type")
        if known and not any(
            isinstance(v, TYPES[t])
            and not (type(v) == bool and t in ("number", "integer"))
            for t in known
        ):
            return [path + " expected " + str(types)]
        if ("enum" in s and v not in arr(s["enum"])) or (
            "const" in s and s["const"] != v
        ):
            errs.append(path + " enum/const")
        if isinstance(v, dict):
            for k in arr(s.get("required")):
                if k not in v:
                    errs.append(path + "." + str(k) + " missing")
            for k, x in v.items():
                sub = obj(s.get("properties")).get(k)
                if sub is None:
                    sub = s.get("additionalProperties")
                if sub is not None:
                    errs += check(x, sub, path + "." + k)
        if isinstance(v, list) and "items" in s:
            for i, x in enumerate(v):
                errs += check(x, s["items"], f"{path}[{i}]")
        if (
            isinstance(v, list)
            and s.get("uniqueItems")
            and len(set(map(signature, v))) != len(v)
        ):
            errs.append(path + " duplicates")
        if isinstance(v, str) and s.get("pattern") and not re.search(s["pattern"], v):
            errs.append(path + " pattern")
        if isinstance(v, (str, list)) or type(v) in (int, float):
            suffix = (
                "Length"
                if isinstance(v, str)
                else "Items"
                if isinstance(v, list)
                else "imum"
            )
            num = len(v) if suffix != "imum" else v
            for k, sign in [("min", 1), ("max", -1)]:
                bound = s.get(k + suffix)
                if bound is not None and sign * num < sign * bound:
                    errs.append(path + " " + k + suffix)
                exc = s.get("exclusive" + k.capitalize() + "imum")
                if suffix == "imum" and exc is not None and sign * num <= sign * exc:
                    errs.append(path + " exclusive " + k)
        return errs

    try:
        return check(value, contract, "$")
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        re.error,
        RecursionError,
    ) as exc:
        return ["contract: " + str(exc)]


def properties(contract):
    try:
        return obj(obj(resolve_spec(contract, contract)).get("properties"))
    except (ValueError, KeyError, IndexError, TypeError):
        return {}


def closed(contract):
    try:
        return (
            obj(resolve_spec(contract, contract)).get("additionalProperties") is False
        )
    except (ValueError, KeyError, IndexError, TypeError):
        return False


def field(contract, k):
    try:
        return obj(resolve_spec(properties(contract).get(k), contract))
    except (ValueError, KeyError, IndexError, TypeError):
        return {}


def set_status_alias(out, contract, partial=False):
    if closed(contract) and "status" not in properties(contract):
        out.pop("status", None)
        return
    spec = field(contract, "status")
    choices = arr(spec.get("enum")) or ([spec["const"]] if "const" in spec else [])
    for sub in arr(spec.get("anyOf")) + arr(spec.get("oneOf")):
        choices = (
            choices
            + arr(obj(sub).get("enum"))
            + ([sub["const"]] if "const" in obj(sub) else [])
        )
    aliases = (
        ("partial", "incomplete", "pending", "blocked", "failed", "error")
        if partial
        else ("complete", "completed", "ok", "success", "done")
    )
    for a in aliases:
        for v in choices:
            if string(v).lower() == a:
                out["status"] = v
                return
    if choices and partial:
        out["status"] = "partial"
    else:
        out["status"] = aliases[0]


def project_to_contract(contract, base, extra, overrides, notes):
    data = {**obj(extra), **base}
    required = arr(obj(resolve_spec(contract, contract)).get("required"))

    def project(v):
        if isinstance(v, str) and v.startswith("$."):
            x = data
            for key in v[2:].split("."):
                if isinstance(x, list) and key.isdigit() and int(key) < len(x):
                    x = x[int(key)]
                elif key in obj(x):
                    x = x[key]
                else:
                    notes.append("missing projection " + v)
                    return None
            return clone.deepcopy(x)
        if isinstance(v, list):
            return [project(x) for x in v]
        if isinstance(v, dict):
            return {k: project(x) for k, x in v.items()}
        return v

    out = clone.deepcopy(data) if not closed(contract) else {}
    for k in properties(contract):
        if k in data and data[k] is not None:
            out[k] = clone.deepcopy(data[k])
    for k in properties(contract):
        if out.get(k) is None and k not in required:
            out.pop(k, None)
    if "summary" in out:
        spec = field(contract, "summary")
        types = []
        for t in [spec, *arr(spec.get("anyOf")), *arr(spec.get("oneOf"))]:
            kind = obj(t).get("type")
            types.extend(kind if isinstance(kind, list) else [kind])
        if "string" in types and not isinstance(out["summary"], str):
            out["summary"] = json.dumps(out["summary"], ensure_ascii=False)
        elif "array" in types and not isinstance(out["summary"], list):
            item = obj(spec.get("items")).get("type")
            out["summary"] = [
                json.dumps(out["summary"], ensure_ascii=False)
                if item == "string"
                else out["summary"]
            ]
        elif "object" in types and not isinstance(out["summary"], dict):
            out["summary"] = {"text": out["summary"]}
    out.update({k: v for k, v in project(obj(overrides)).items() if v is not None})
    if "uncertainty" in out and field(contract, "uncertainty").get("type") == "string":
        value = out["uncertainty"]
        if isinstance(value, list) and all(isinstance(t, str) for t in value):
            out["uncertainty"] = "\n".join(value)
        elif not isinstance(value, str):
            out["uncertainty"] = dump(value)
    for k in required:
        if (
            k not in out
            and k in properties(contract)
            and not validate_against_contract(None, field(contract, k), root=contract)
        ):
            out[k] = None
    if "case_id" in base:
        out["case_id"] = base["case_id"]
    set_status_alias(out, contract)
    return prune_for_schema(out, contract)


def decode(b):
    for e in (
        ["utf-8-sig"]
        + (["utf-16"] if b.startswith((b"\xff\xfe", b"\xfe\xff")) else [])
        + ["gb18030", "cp1252"]
    ):
        try:
            return b.decode(e), e
        except UnicodeError:
            pass
    return b.decode("cp1252", "replace"), "cp1252-lossy"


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


def extract_pdf(path, stdlib_only=False):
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
                cmd = ["pdftotext", "-enc", "UTF-8", str(path), "-"]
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
        try:
            base = parse_pdf(raw, path, True)
            issues.extend(base["issues"])
            if not text:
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
            n in base.get("empty_pages", []) and n == base["text"].count("\f") + 1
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


def csv_text(rows, keys):
    f = io.StringIO()
    writer = csv.DictWriter(f, keys, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(
            {k: dump(v) if isinstance(v, (dict, list)) else v for k, v in r.items()}
        )
    return f.getvalue()


def tokens(s):
    return sum(1 if ord(c) > 127 else 0 for c in s) + sum(
        max(1, math.ceil(len(t) / 3))
        for t in re.findall(r"[a-zA-Z0-9]+|[^\w\s]|_|\n", s, re.ASCII)
        if t.isascii()
    )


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


def xlsx(path):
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


def replay_command(w, roots=None):
    """Use the SKILL.md shell variables for the package and batch directories."""
    inv = load(w / "quality_inventory.json")
    roots = (
        list(roots)
        if roots
        else [
            (Path(inv[k]), name)
            for k, name in (("input", "I"), ("work", "W"), ("output", "O"))
        ]
    )
    roots.append((ROOT, "S"))

    path_flags = {
        "--input",
        "--output",
        "--work",
        "--case",
        "--task",
        "--plan",
        "--review-overlay",
        "--payload",
        "--draft-report",
        "--projection",
    }

    def argument(previous, arg):
        flag, sep, value = arg.partition("=")
        if not sep or flag not in path_flags:
            flag, sep, value = "", "", arg
        if (
            value.startswith("/")
            or (Path(sys.argv[0]).stem == "tool_runner" and Path(value).is_file())
            or ((flag or previous) in path_flags and not value.strip().startswith("{"))
        ):
            path = Path(value).resolve()
            for root, name in roots:
                if Path(value).absolute().is_relative_to(root):
                    path = Path(value).absolute()
                if path.is_relative_to(root):
                    rel = path.relative_to(root)
                    suffix = "/" + shlex.quote(str(rel)) if rel.parts else ""
                    return flag + sep + '"$' + name + '"' + suffix
        return shlex.quote(
            "[external]" if re.search(r"""(?:^|[=\s'":])/(?!/)""", arg) else arg
        )

    script = '"$S"/scripts/' + shlex.quote(Path(sys.argv[0]).name)
    args = [
        argument(prev, arg)
        for prev, arg in zip(sys.argv, sys.argv[1:])
        if arg != "--stdlib-only"
        or (
            Path(sys.argv[0]).stem == "quality_corpus_inventory"
            and any(x["relpath"].lower().endswith(".pdf") for x in inv["assets"])
        )
    ]
    return " ".join(["python3", "-B", script, *args])


SCALES = config("quality_scales_and_rubrics.yaml")
TAX = config("evidence_and_audit_taxonomy.yaml")
deref = resolve_spec


def prune_for_schema(value, schema, root=None):
    if root is None:
        root = schema
    s = obj(deref(schema, root))
    for k in ("oneOf", "anyOf", "allOf"):
        for sub in arr(s.get(k)):
            v = prune_for_schema(value, sub, root)
            if k == "allOf" or not validate_against_contract(v, sub, root=root):
                value = v
                if k != "allOf":
                    break
    if isinstance(value, dict):
        props = obj(s.get("properties"))
        extra = s.get("additionalProperties", True)
        return {
            k: prune_for_schema(v, props.get(k, extra), root)
            for k, v in value.items()
            if k in props or extra is not False
        }
    if isinstance(value, list):
        return [prune_for_schema(v, s.get("items", {}), root) for v in value]
    return value


def downgrade(result, schema, errors):
    out = clone.deepcopy(result)
    set_status_alias(out, schema, True)
    if not closed(schema) or "blocking_issues" in properties(schema):
        out["blocking_issues"] = errors
    return prune_for_schema(out, schema)


def schema_check(v, name):
    errs = validate_against_contract(
        v, load(ROOT / "schemas" / (name + ".schema.json"))
    )
    require(not errs, str(errs))


def overclaim_scan(text):
    errors = []
    for clause in re.split(
        r"[，。；,;!！\n]|但|然而|\bbut\b|\bhowever\b", text, flags=re.I
    ):
        for m in re.finditer(TAX["overclaim"], clause, re.I):
            if not re.search(
                TAX["negation"], clause[max(0, m.start() - 24) : m.start()], re.I
            ):
                if re.search(
                    r"^(?:未报告|缺失报告|unreported).*(?:不|不能|≠|not|never)",
                    m[0],
                    re.I,
                ):
                    continue
                errors.append(m[0])
    return errors


PRIVATE_RAW_KEYS = frozenset(
    {
        "file",
        "file_paths",
        "path",
        "local_path",
        "attachment",
        "attachments",
        "abs_path",
        "local_uri",
    }
)


def strip_private_raw_fields(x):
    if isinstance(x, dict):
        return {
            k: strip_private_raw_fields(v)
            for k, v in x.items()
            if k.lower() not in PRIVATE_RAW_KEYS
        }
    if isinstance(x, list):
        return [strip_private_raw_fields(v) for v in x]
    return x


def public_inventory(inv):
    return {
        k: x for k, x in inv.items() if k not in ("work", "input", "output", "case")
    }
