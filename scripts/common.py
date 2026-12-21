"""Shared file boundaries, evidence matching and portable readers."""

import hashlib, importlib, io, json, math, os, re
import stat, sys, types, unicodedata
from collections import defaultdict, Counter
from pathlib import Path
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _hc_mod(name):
    if "harness_core" in sys.modules:
        return importlib.import_module("harness_core." + name)
    if "_hc_lite" not in sys.modules:
        pkg = types.ModuleType("_hc_lite")
        pkg.__path__ = [str(SCRIPTS / "harness_core")]
        pkg.__package__ = "_hc_lite"
        sys.modules["_hc_lite"] = pkg
    return importlib.import_module("_hc_lite." + name)


_cs_mod = None


def _get_cs():
    global _cs_mod
    if _cs_mod is None:
        _cs_mod = _hc_mod("common_schema")
    return _cs_mod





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
    import datetime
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
    text = readable(p).read_text("utf-8-sig")
    if text.lstrip().startswith("["):
        rows = json.loads(text)
        require(isinstance(rows, list), "records must be a JSON array")
        return rows
    return [json.loads(l) for l in text.splitlines() if l.strip()]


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
    import tempfile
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
    import shutil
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
        self.path = w / "tool_trace.json"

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
        write(self.path, history)


def trace(w, tool, inputs, outputs, **extra):
    TraceLogger(w).record(tool, inputs, outputs, **extra)


def parser(*names):
    import argparse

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


def normalize(s, join=False, _c={}):
    if not _c:
        _c["t"] = str.maketrans("‐‑‒–—―−‘’“”", "-------''\"\"")
        _c["j"] = re.compile(r"(?<=\w)-[ \t]*\n\s*(?=\w)")
        _c["h"] = re.compile(r"-\s*\n\s*")
        _c["w"] = re.compile(r"\s+")
    if s.isascii():
        if "-" in s and "\n" in s:
            if join:
                s = _c["j"].sub("", s)
            s = _c["h"].sub("-", s)
        if "\r" not in s and "\t" not in s and "\f" not in s and "\v" not in s:
            if "\n" in s:
                s = s.replace("\n", " ")
            if "  " not in s:
                return s.strip()
        return _c["w"].sub(" ", s).strip()
    s = unicodedata.normalize("NFKC", s).replace("\u00ad", "").translate(_c["t"])
    if "-" in s and "\n" in s:
        if join:
            s = _c["j"].sub("", s)
        s = _c["h"].sub("-", s)
    return _c["w"].sub(" ", s).strip()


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
    sink = [] if notes is None else notes
    schema, discovered = _get_cs().discover_output_contract(
        case_obj,
        notes=sink,
        fallback_schema=load(ROOT / "schemas/result_fallback.schema.json"),
    )
    sink.extend(discovered[len(sink):])
    return schema


def resolve_spec(s, root):
    return _get_cs().deref(s, root)


_FLAT_SCHEMA_KEYS = frozenset({"type", "properties", "required", "$schema", "title", "description"})
_FLAT_PROP_KEYS = frozenset({"type", "description", "title"})


def _flat_validate(value, schema):
    if not isinstance(schema, dict) or root_complex(schema):
        return None
    if schema.get("type") != "object" or not isinstance(value, dict):
        return None
    errs = []
    for req_k in schema.get("required") or ():
        if req_k not in value:
            errs.append(f"$.{req_k}: missing required property {req_k}")
    props = schema.get("properties") or {}
    for k, pspec in props.items():
        if k not in value:
            continue
        if not isinstance(pspec, dict) or not set(pspec).issubset(_FLAT_PROP_KEYS):
            return None
        pt = pspec.get("type")
        if pt is None:
            continue
        pts = pt if isinstance(pt, list) else [pt]
        v = value[k]
        ok = False
        for tname in pts:
            if tname == "integer":
                ok |= type(v) is int
            elif tname == "number":
                ok |= type(v) in (int, float)
            elif tname == "boolean":
                ok |= type(v) is bool
            elif tname == "string":
                ok |= type(v) is str
            elif tname == "array":
                ok |= type(v) is list
            elif tname == "object":
                ok |= type(v) is dict
            elif tname == "null":
                ok |= v is None
        if not ok:
            errs.append(f"$.{k}: expected {pt}, got {type(v).__name__}")
    return errs


def root_complex(schema):
    return not set(schema).issubset(_FLAT_SCHEMA_KEYS)


def validate_against_contract(value, contract, notes=None, root=None):
    if root is None and notes is None:
        fast = _flat_validate(value, contract)
        if fast is not None:
            return fast
    try:
        return _get_cs().validate_against_contract(
            value, contract, notes, root_schema=contract if root is None else root
        )
    except (ValueError, KeyError, IndexError, TypeError, re.error, RecursionError) as exc:
        return ["contract: " + str(exc)]


def properties(contract):
    out = {}
    try:
        for group in _get_cs().schema_choices(contract, contract):
            for s in group:
                out.update(obj(s.get("properties")))
    except (ValueError, KeyError, IndexError, TypeError, re.error, RecursionError):
        pass
    return out


def closed(contract):
    try:
        return any(
            s.get("additionalProperties") is False
            or s.get("unevaluatedProperties") is False
            for group in _get_cs().schema_choices(contract, contract)
            for s in group
        )
    except (ValueError, KeyError, IndexError, TypeError, re.error, RecursionError):
        return False


def _merged_spec(spec):
    if not isinstance(spec, dict) or "allOf" not in spec:
        return spec
    out = {k: v for k, v in spec.items() if k != "allOf"}
    for sub in arr(spec.get("allOf")):
        sub = _merged_spec(sub)
        if isinstance(sub, dict):
            for k, v in sub.items():
                out.setdefault(k, v)
    return out


def field(contract, k):
    try:
        return obj(_merged_spec(next(_get_cs().property_specs(contract, k), {})))
    except (ValueError, KeyError, IndexError, TypeError, re.error, RecursionError):
        return {}

def set_status_alias(out, contract, partial=False):
    state = _get_cs().status_of(contract, not partial)
    if state is not None:
        out["status"] = state
        return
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


import copy as clone


def _jcopy(x, _leaf=(str, int, float, bool, type(None))):
    t = type(x)
    if t is dict:
        return {k: v if type(v) in _leaf else _jcopy(v) for k, v in x.items()}
    if t is list:
        return [v if type(v) in _leaf else _jcopy(v) for v in x]
    return x


def project_to_contract(contract, base, extra, overrides, notes):
    data = {**obj(extra), **base}
    required = arr(obj(_merged_spec(resolve_spec(contract, contract))).get("required"))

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
            return _jcopy(x)
        if isinstance(v, list):
            return [project(x) for x in v]
        if isinstance(v, dict):
            return {k: project(x) for k, x in v.items()}
        return v

    out = _jcopy(data) if not closed(contract) else {}
    for k in properties(contract):
        if k in data and data[k] is not None:
            out[k] = _jcopy(data[k])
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


def parse_pdf(data, path, stdlib):
    from quality_corpus_inventory import parse_pdf as _fn
    return _fn(data, path, stdlib)


def extract_pdf(path, stdlib_only=False):
    from quality_corpus_inventory import _extract_pdf_impl
    return _extract_pdf_impl(path, stdlib_only, parse_pdf)


def csv_text(rows, keys):
    import csv
    f = io.StringIO()
    writer = csv.DictWriter(f, keys, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(
            {
                k: ("[]" if v == [] else "{}" if v == {} else dump(v))
                if isinstance(v, (dict, list))
                else v
                for k, v in r.items()
            }
        )
    return f.getvalue()


def tokens(s):
    return sum(1 if ord(c) > 127 else 0 for c in s) + sum(
        max(1, math.ceil(len(t) / 3))
        for t in re.findall(r"[a-zA-Z0-9]+|[^\w\s]|_|\n", s, re.ASCII)
        if t.isascii()
    )


def bib_entries(text, issues):
    from quality_corpus_inventory import bib_entries as _fn
    return _fn(text, issues)


def ris_entries(text):
    from quality_corpus_inventory import ris_entries as _fn
    return _fn(text)


def xlsx(path):
    from quality_corpus_inventory import xlsx as _fn
    return _fn(path)


def replay_command(w, roots=None):
    """Use the SKILL.md shell variables for the package and batch directories."""
    import shlex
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
        "--reuse-plan",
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
            or (
                Path(sys.argv[0]).stem in ("tool_runner", "skill_runner")
                and Path(value).is_file()
            )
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
            Path(sys.argv[0]).stem in ("quality_corpus_inventory", "skill_runner")
            and any(x["relpath"].lower().endswith(".pdf") for x in inv["assets"])
        )
    ]
    return " ".join(["python3", "-B", script, *args])


SCALES = config("quality_scales_and_rubrics.yaml")
TAX = config("evidence_and_audit_taxonomy.yaml")
deref = resolve_spec


def prune_for_schema(value, schema, root=None):
    return _get_cs().prune_closed(value, schema, schema if root is None else root)


def downgrade(result, schema, errors):
    out = _get_cs().with_status(_jcopy(result), schema, False)
    if "status" not in out:
        set_status_alias(out, schema, True)
    if not closed(schema) or "blocking_issues" in properties(schema):
        out["blocking_issues"] = errors
    return prune_for_schema(out, schema)


def schema_check(v, name):
    errs = validate_against_contract(
        v, load(ROOT / "schemas" / (name + ".schema.json"))
    )
    require(not errs, str(errs))


_OC_CACHE = None


def overclaim_scan(text):
    global _OC_CACHE
    if _OC_CACHE is None:
        _OC_CACHE = (
            re.compile(r"[，。；,;!！\n]|但|然而|\bbut\b|\bhowever\b", re.I),
            re.compile(TAX["overclaim"], re.I),
            re.compile(TAX["negation"], re.I),
            re.compile(r"^(?:未报告|缺失报告|unreported).*(?:不|不能|≠|not|never)", re.I),
        )
    split_re, oc_pat, neg_re, unrep_re = _OC_CACHE
    errors = []
    for clause in split_re.split(text):
        for m in oc_pat.finditer(clause):
            if not neg_re.search(clause[max(0, m.start() - 24) : m.start()]):
                if unrep_re.search(m[0]):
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


def strip_private_raw_fields(x, _leaf=(str, int, float, bool, type(None))):
    t = type(x)
    if t is dict:
        return {
            k: v if type(v) in _leaf else strip_private_raw_fields(v)
            for k, v in x.items()
            if k.lower() not in PRIVATE_RAW_KEYS
        }
    if t is list:
        return [
            v if type(v) in _leaf else strip_private_raw_fields(v)
            for v in x
        ]
    return x


def public_inventory(inv):
    return {
        k: x for k, x in inv.items() if k not in ("work", "input", "output", "case")
    }


_CONTROL_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", "node_modules", ".venv",
    "_index", "work", "output", "artifacts",
})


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
                if e.name in _CONTROL_DIRS:
                    continue
                stack.append(p)
            else:
                yield (
                    p,
                    ""
                    if e.is_file() and e.stat().st_mode & 0o444
                    else "file_unreadable",
                )


def lock(w):
    return dict(
        rules_sha256=digest(TAX),
        scales_sha256=digest(SCALES),
        inventory_sha256=digest(public_inventory(inventory(w))),
        plan_sha256=sha(w / "appraisal_plan.json"),
    )


def bridge_hyphenated_text(text):
    from evidence_index_core import bridge_hyphenated_text as _fn
    return _fn(text)


def load_evidence_index(w):
    from evidence_index_core import load_evidence_index as _fn
    return _fn(w)


def search_evidence_index(index, query="", regex="", doc=None, include_references=False, page=None, study_id=None):
    from evidence_index_core import search_evidence_index as _fn
    return _fn(index, query=query, regex=regex, doc=doc, include_references=include_references, page=page, study_id=study_id)


def strip_pdf_headers_footers(pages):
    from evidence_index_core import strip_pdf_headers_footers as _fn
    return _fn(pages)


def verify_study_ownership(entry=None, index=None, *, work=None, study_id=None, anchor=None, anchors=None, allow_system_anchors=True):
    from evidence_index_core import verify_study_ownership as _fn
    return _fn(entry=entry, index=index, work=work, study_id=study_id, anchor=anchor, anchors=anchors, allow_system_anchors=allow_system_anchors)


def __getattr__(name):
    if name in ("argparse", "base64", "csv", "datetime", "gzip", "shlex", "shutil", "subprocess", "tarfile", "tempfile", "zipfile", "zlib"):
        return importlib.import_module(name)
    if name == "ET":
        return importlib.import_module("xml.etree.ElementTree")
    if name in ("AccumulatedValidationError", "ErrorAccumulator"):
        return getattr(_hc_mod("error_accumulator"), name)
    if name == "clone":
        return importlib.import_module("copy")
    if name in ("BODY_HEADING", "leaves_references", "ABSTRACT_LABEL", "ARTICLE_SECTION", "abstract_only"):
        import quality_corpus_inventory as _qci
        return getattr(_qci, name)
    if name in ("rc4", "PAD", "md5", "decrypt_stream"):
        from quality_corpus_inventory import rc4, PAD, md5, decrypt_stream
        return {"rc4": rc4, "PAD": PAD, "md5": md5, "decrypt_stream": decrypt_stream}[name]
    raise AttributeError(name)
