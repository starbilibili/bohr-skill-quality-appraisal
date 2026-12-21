"""S18 single-entry stateless runner: Card A harness + quality-appraisal adapter."""

import argparse
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from common import (
    ROOT,
    SCALES,
    ErrorAccumulator,
    discover_output_contract,
    dump,
    load,
    now,
    write,
)
from harness_core.bounded_io import (
    HARD_MAX_CHARS,
    decode_cursor,
    paginate_items,
    truncate_text_bounded,
)
from harness_core.bootstrap_skeleton import bootstrap_outputs
from harness_core.skill_runner import STEPS, StateManager
from quality_reconciler import CATEGORIES, template_fields
from checkpoint_evidence_evaluator import GRADES

ENTRY = 'python3 -B "$S/scripts/skill_runner.py"'
RESUME_ALIASES = {
    "bootstrap": "bootstrap",
    "inventory": "inventory",
    "corpus": "inventory",
    "corpus_inventory": "inventory",
    "plan": "plan",
    "design": "plan",
    "mapper": "plan",
    "design_and_scale_mapper": "plan",
    "execute": "execute",
    "eval": "execute",
    "evaluation": "execute",
    "checkpoint_evidence_evaluator": "execute",
    "reconcile": "reconcile",
    "reconciler": "reconcile",
    "quality_reconciler": "reconcile",
    "compile": "compile",
    "compiler": "compile",
    "contract_compiler": "compile",
    "audit": "audit",
    "auditor": "audit",
    "consistency_auditor": "audit",
}


def entry_cmd(subcmd, extra=""):
    return f'{ENTRY} {subcmd} --work "$W"' + (f" {extra}" if extra else "")


def normalize_step(raw):
    key = str(raw or "").strip().lower()
    if key in RESUME_ALIASES:
        return RESUME_ALIASES[key]
    for step in STEPS:
        if key.startswith(step):
            return step
    raise ValueError(f"unknown step '{raw}'; allowed: {', '.join(STEPS)}")


def resolve_context(args):
    work = Path(getattr(args, "work", None) or os.environ.get("WORK_DIR", "/app/work")).resolve()
    mgr = StateManager(work)
    saved = mgr.load() if mgr.exists() else {}
    paths = saved.get("paths") or {}
    input_dir = Path(
        getattr(args, "input", None) or paths.get("input") or os.environ.get("INPUT_DIR", "/input")
    ).resolve()
    output_dir = Path(
        getattr(args, "output", None) or paths.get("output") or os.environ.get("OUTPUT_DIR", "/app/output")
    ).resolve()
    work.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    case_raw = getattr(args, "case", None)
    task_raw = getattr(args, "task", None)
    if not (isinstance(case_raw, str) and case_raw) and not (input_dir / "case.json").is_file() and input_dir.is_dir():
        children = [d for d in sorted(input_dir.iterdir()) if d.is_dir() and not d.is_symlink() and (d / "case.json").is_file()]
        if len(children) == 1:
            input_dir = children[0]
        else:
            for anc in (input_dir.parent, input_dir.parent.parent):
                if anc != anc.parent and anc not in (work, output_dir) and (anc / "case.json").is_file():
                    input_dir = anc
                    break
    case_path = Path(case_raw).resolve() if isinstance(case_raw, str) and case_raw else input_dir / "case.json"
    task_path = Path(task_raw).resolve() if isinstance(task_raw, str) and task_raw else input_dir / "task.md"
    return dict(
        work=work, input=input_dir, output=output_dir, manager=mgr,
        case_path=case_path, task_path=task_path, saved=saved,
    )


def load_case(ctx):
    try:
        case = load(ctx["case_path"])
        return case if isinstance(case, dict) else {}
    except (OSError, ValueError):
        return {}


def load_inventory(ctx):
    return load(ctx["work"] / "quality_inventory.json")


def run_script(ctx, name, extra=(), timeout=300):
    command = [sys.executable, "-B", str(SCRIPTS / f"{name}.py"), "--work", str(ctx["work"])]
    command += [str(x) for x in extra]
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env, check=False)


def redacted_replay(ctx):
    roots = [
        (ctx["work"], "W"), (ctx["input"], "I"),
        (ctx["output"], "O"), (ROOT.resolve(), "S"),
    ]

    def fmt(val):
        try:
            p = Path(val)
            if p.is_absolute():
                rp = p.resolve()
                for base, key in roots:
                    if rp.is_relative_to(base):
                        tail = str(rp.relative_to(base))
                        return '"$' + key + '"' + ("/" + shlex.quote(tail) if tail != "." else "")
                return '"$W"/external_path'
        except OSError:
            pass
        return shlex.quote(val)

    return "python3 -B " + " ".join(fmt(a) for a in sys.argv)


def trace(ctx, subcmd, status, exit_code):
    path = ctx["work"] / "runner_trace.json"
    rows = load(path) if path.is_file() else []
    if not isinstance(rows, list):
        rows = []
    rows.append(dict(step=subcmd, replay_cmd=redacted_replay(ctx), status=status,
                     exit_code=exit_code, timestamp=now()))
    write(path, rows)


def emit(obj, ctx, subcmd, exit_code=0):
    trace(ctx, subcmd, "ok" if exit_code == 0 else "blocked", exit_code)
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=2)
    print(truncate_text_bounded(text, HARD_MAX_CHARS))
    return exit_code


def ensure_state(ctx, case_id=None):
    return ctx["manager"].init_or_load(
        skill_dir=ROOT, input_dir=ctx["input"], output_dir=ctx["output"], case_id=case_id
    )


def fail(ctx, subcmd, acc, next_cmd):
    write(ctx["work"] / "runner_errors.json", acc.to_dict())
    try:
        ensure_state(ctx)
        ctx["manager"].record_step_fail(subcmd, acc, next_cmd=next_cmd)
    except (OSError, ValueError):
        pass
    trace(ctx, subcmd, "blocked", 2)
    print(truncate_text_bounded(acc.to_bounded_text(HARD_MAX_CHARS) + f"\nnext_cmd: {next_cmd}", HARD_MAX_CHARS))
    return 2


def script_error(acc, name, proc, hint):
    acc.add(
        name.upper().replace("-", "_") + "_FAILED",
        (proc.stderr or proc.stdout).strip()[:600] or f"{name} exited {proc.returncode}",
        path=name, fix_hint=hint,
    )


def cmd_bootstrap(ctx, args):
    case = load_case(ctx)
    case_id = case.get("case_id", case.get("id", "unspecified"))
    ensure_state(ctx, case_id)
    schema = discover_output_contract(case)
    inv_path = ctx["work"] / "quality_inventory.json"
    if inv_path.is_file():
        v = load_inventory(ctx)
        assets = [dict(asset_id=x["asset_id"], path=x["relpath"]) for x in v["assets"]]
    else:
        from common import _CONTROL_DIRS
        assets = [
            dict(asset_id=f"A{i:03d}", path=str(p.relative_to(ctx["input"])))
            for i, p in enumerate(sorted(ctx["input"].rglob("*")), 1)
            if p.is_file() and not (set(p.relative_to(ctx["input"]).parts[:-1]) & _CONTROL_DIRS)
        ][:200]
    next_cmd = entry_cmd("inventory")
    result = bootstrap_outputs(
        ctx["work"], ctx["output"],
        dict(case_id=case_id, assets=assets, tables=[]),
        schema, current_step="bootstrap", next_cmd=next_cmd,
    )
    ctx["manager"].record_step_ok("bootstrap", artifacts={"result": "result.json"},
                                  next_cmd=next_cmd, status="bootstrapped", case_id=case_id)
    return emit(dict(step="bootstrap", case_id=case_id, assets_n=len(assets), **result,
                     next_cmd=next_cmd), ctx, "bootstrap")


def cmd_inventory(ctx, args):
    acc = ErrorAccumulator("inventory")
    ensure_state(ctx)
    if getattr(args, "bootstrap", False) and not (ctx["output"] / "result.json").is_file():
        cmd_bootstrap(ctx, args)
    extra = ["--input", str(ctx["input"]), "--case", str(ctx["case_path"]), "--output", str(ctx["output"])]
    if ctx["task_path"].is_file():
        extra += ["--task", str(ctx["task_path"])]
    if getattr(args, "stdlib_only", False):
        extra += ["--stdlib-only"]
    if getattr(args, "exclude", None):
        extra += ["--exclude", *args.exclude]
    proc = run_script(ctx, "quality_corpus_inventory", extra)
    if proc.returncode != 0:
        script_error(acc, "inventory", proc, "确认 --input/--output 与 --work 互不重叠，且工作区未被其他批次占用。")
        return fail(ctx, "inventory", acc, entry_cmd("inventory"))
    v = load_inventory(ctx)
    next_cmd = entry_cmd("plan", "--emit-skeleton")
    ctx["manager"].record_step_ok(
        "inventory",
        artifacts={"inventory": "quality_inventory.json", "chunks": "corpus_chunks.json"},
        next_cmd=next_cmd, case_id=load_case(ctx).get("case_id"),
    )
    return emit(dict(
        step="inventory", assets_n=len(v["assets"]), records_n=len(v["records"]),
        faults=[f["kind"] for f in v["faults"]][:10],
        workflows=[q["id"] for q in v["workflows"]],
        tables_n=len(load(ctx["work"] / "tables_index.json")),
        next_cmd=next_cmd,
    ), ctx, "inventory")


def cmd_inspect(ctx, args):
    cap = max(200, min(HARD_MAX_CHARS, args.max_chars))
    if getattr(args, "task", None) is True or getattr(args, "case", None) is True or getattr(args, "skeleton_hints", False):
        parts = []
        n_sel = sum(bool(x) for x in (getattr(args, "task", None) is True, getattr(args, "case", None) is True, getattr(args, "skeleton_hints", False)))
        share = cap if n_sel <= 1 else max(900, cap // n_sel)
        if getattr(args, "task", None) is True:
            t = ctx["task_path"].read_text("utf-8") if ctx["task_path"].is_file() else ""
            parts.append("=== task.md ===\n" + t[:share])
        if getattr(args, "case", None) is True:
            c = load_case(ctx)
            parts.append("=== case.json ===\n" + json.dumps(c, ensure_ascii=False, indent=2)[:share])
        if getattr(args, "skeleton_hints", False):
            hp = ctx["work"] / "skeleton_hints.json"
            h = load(hp) if hp.is_file() else {}
            compact_h = dict(
                case_id=h.get("case_id"),
                plan_note=h.get("plan_note"),
                studies_n=len(h.get("auto_detected_designs") or []),
                auto_detected_designs=(h.get("auto_detected_designs") or [])[:12],
                workflows=h.get("workflows"),
                faults=h.get("faults"),
                study_documents=(h.get("study_documents") or [])[:12],
                anchor_grounding_rule=h.get("anchor_grounding_rule"),
                workflow_prefill_note=h.get("workflow_prefill_note"),
            )
            parts.append("=== skeleton_hints ===\n" + json.dumps(compact_h, ensure_ascii=False, indent=2)[:share])
        return emit(truncate_text_bounded("\n".join(parts), cap), ctx, "inspect")
    if args.state:
        st = ctx["manager"].load() if ctx["manager"].exists() else {"status": "uninitialized"}
        return emit(truncate_text_bounded(json.dumps(st, ensure_ascii=False, indent=2), cap), ctx, "inspect")
    if args.contract:
        notes = []
        schema = discover_output_contract(load_case(ctx), notes)
        return emit(truncate_text_bounded(
            json.dumps({"output_contract": schema, "notes": notes}, ensure_ascii=False, indent=2), cap
        ), ctx, "inspect")
    if args.summary:
        v = load_inventory(ctx)
        items = [dict(
            assets=len(v["assets"]), records=len(v["records"]),
            faults=[f["kind"] for f in v["faults"]],
            workflows=[q["id"] for q in v["workflows"]],
            tables=len(load(ctx["work"] / "tables_index.json")),
        )] + [
            dict(asset_id=x["asset_id"], relpath=x["relpath"], role=x["role"], status=x["status"])
            for x in v["assets"]
        ]
        offset = decode_cursor(args.cursor)
        page = paginate_items(
            items, offset=offset if offset is not None else args.offset,
            limit=args.limit, max_chars=cap, search=args.search, regex=bool(args.regex),
            cmd_prefix=entry_cmd("inspect", "--summary"),
        )
        return emit(page["rendered"], ctx, "inspect")
    extra = ["--max-chars", str(cap), "--offset", str(args.offset), "--limit", str(args.limit)]
    offset = decode_cursor(args.cursor)
    if offset is not None:
        extra[extra.index("--offset") + 1] = str(offset)
    for flag in ("list", "tables", "scales", "ref_graph", "faults", "workflows", "include_references"):
        if getattr(args, flag, False):
            extra.append("--" + flag.replace("_", "-"))
    for flag in ("doc", "record", "search", "regex"):
        if getattr(args, flag, None):
            extra += ["--" + flag, getattr(args, flag)]
    proc = run_script(ctx, "inspect_quality_corpus", extra)
    if proc.returncode != 0:
        acc = ErrorAccumulator("inspect")
        script_error(acc, "inspect", proc, "先运行 inventory；分页参数见 inspect --help。")
        return fail(ctx, "inspect", acc, entry_cmd("inventory"))
    return emit(truncate_text_bounded(proc.stdout, cap), ctx, "inspect")


def lock_plan(ctx):
    plan = load(ctx["work"] / "appraisal_plan.json")
    write(ctx["work"] / "plan_locked.json", plan)
    return plan


def cmd_plan(ctx, args):
    acc = ErrorAccumulator("plan")
    ensure_state(ctx)
    w = ctx["work"]
    if args.emit_skeleton:
        if not (w / "appraisal_plan.json").is_file():
            proc = run_script(ctx, "design_and_scale_mapper")
            if proc.returncode != 0:
                script_error(acc, "plan", proc, "读取 $W/plan_errors.json 修复全部阻塞项后重试。")
                return fail(ctx, "plan", acc, entry_cmd("plan", "--emit-skeleton"))
        plan = load(w / "appraisal_plan.json")
        v = load_inventory(ctx)
        write(w / "plan_skeleton.json", dict(
            research_question=plan["research_question"],
            screening_scope=plan["screening_scope"],
            scale_mapping=plan["scale_selection_policy"],
            non_overreach_locks=plan["non_overreach_locks"],
            study_design_assignments=[],
        ))
        if not (w / "payload_skeleton.json").is_file():
            write(w / "payload_skeleton.json", dict(
                study_appraisals=[], screening_rationales=[],
                disagreements_and_scale_refinements=[], source_fault_disclosures=[],
                workflow_responses=[
                    dict(id=q["id"], answer="", anchor="[case:workflow]", quote="")
                    for q in v["workflows"]
                ],
                claims=[
                    dict(id=f"C{i}", category=k, text="", anchors=[])
                    for i, k in enumerate(CATEGORIES, 1)
                ],
                uncertainty=[], contract_values={},
            ))
        write(w / "skeleton_hints.json", dict(
            case_id=load_case(ctx).get("case_id"),
            plan_note=(
                "$W/appraisal_plan.json 与 $W/plan_skeleton.json 均已可直接锁定；"
                "仅需改判设计时才向 study_design_assignments 添加 "
                "{study_id, study_design_type, anchor, quote}。"
            ),
            auto_detected_designs=[
                dict(study_id=x["study_id"], study_design_type=x["study_design_type"],
                     assigned_scale_id=x["assigned_scale_id"],
                     design_evidence=x["design_evidence"])
                for x in plan["study_design_assignments"]
            ],
            scales=sorted(SCALES["scales"]),
            states=SCALES["states"], grades=GRADES,
            dimensions=SCALES["dimensions"], thresholds=SCALES["thresholds"],
            designs=sorted({x["study_design_type"] for x in plan["study_design_assignments"]}),
            workflows=v["workflows"],
            study_documents=[
                dict(asset_id=x["asset_id"], relpath=x["relpath"], status=x["status"])
                for x in v["assets"] if x["role"] == "study_document"
            ],
            faults=[dict(id=f["id"], kind=f["kind"], resolved=f["resolved"]) for f in v["faults"]],
            claims_categories=CATEGORIES,
            valid_system_anchors=[
                "[plan:scope]", "[plan:locks]", "[screen:provenance]",
                "[evaluation:counts]", "[evaluation:matrix]", "[evaluation:grades]",
            ],
            anchor_grounding_rule=(
                "claims[].anchors 与 workflow_responses[].anchor 只能用正文非参考区锚点或 "
                "valid_system_anchors 中的系统锚点；禁用 :References: 或代码块锚点。"
            ),
            workflow_prefill_note=(
                "execute 后已自动预填案例化 quality_eval_payload.json"
                "（含 workflow_responses 与六类 claims），无需再 reconcile --init。"
            ),
            payload_editable_fields=["workflow_responses", "claims", "uncertainty", "contract_values"],
            payload_locked_fields=[k for k in template_fields if k not in
                                   ("workflow_responses", "claims", "uncertainty", "contract_values")],
            edit_rules=[
                "人工改设计须逐项给出 study_id、study_design_type、anchor、quote。",
                "派生计数（total_raw_candidates 等）不可手工编辑。",
                "non_overreach_locks 全部保持 true。",
                "execute 步骤会用真实评估预填 quality_eval_payload.json。",
            ],
        ))
        next_cmd = entry_cmd("plan", '--plan "$W/appraisal_plan.json"')
        return emit(dict(step="plan", skeleton_written=True,
                         plan_skeleton="plan_skeleton.json", payload_skeleton="payload_skeleton.json",
                         hints="skeleton_hints.json",
                         studies_n=len(plan["study_design_assignments"]), next_cmd=next_cmd), ctx, "plan")
    extra = []
    src = args.plan or args.reuse_plan
    if src:
        extra = ["--plan", str(src)]
    proc = run_script(ctx, "design_and_scale_mapper", extra)
    if proc.returncode != 0:
        errs = load(w / "plan_errors.json") if (w / "plan_errors.json").is_file() else {}
        for item in errs.get("error_details", []):
            acc.add(item.get("code", "PLAN_ERROR"), item.get("message", "plan invalid"),
                    path=item.get("path", "$"), fix_hint=item.get("fix_hint", "读取 $W/plan_errors.json。"))
        if not acc.has_errors:
            script_error(acc, "plan", proc, "读取 $W/plan_errors.json 修复全部阻塞项后重试。")
        return fail(ctx, "plan", acc, entry_cmd("plan", '--plan "$W/appraisal_plan.json"'))
    plan = lock_plan(ctx)
    next_cmd = entry_cmd("execute")
    ctx["manager"].record_step_ok("plan", artifacts={"plan": "appraisal_plan.json", "locked": "plan_locked.json"},
                                  next_cmd=next_cmd)
    return emit(dict(step="plan", plan_valid=True, locked="plan_locked.json",
                     studies_n=len(plan["study_design_assignments"]),
                     works=proc.stdout.strip()[:120], next_cmd=next_cmd), ctx, "plan")


def cmd_execute(ctx, args):
    acc = ErrorAccumulator("execute")
    ensure_state(ctx)
    w = ctx["work"]
    if not (w / "appraisal_plan.json").is_file():
        acc.add("PLAN_MISSING", "appraisal_plan.json missing", path="$.plan",
                fix_hint="先运行 plan --emit-skeleton 与 plan --plan。")
        return fail(ctx, "execute", acc, entry_cmd("plan", "--emit-skeleton"))
    if args.rollback_to and ctx["manager"].exists():
        ctx["manager"].rollback_to(normalize_step(args.rollback_to))
    extra = []
    if args.review_overlay:
        extra += ["--review-overlay", str(args.review_overlay)]
    if args.stdlib_only:
        extra += ["--stdlib-only"]
    proc = run_script(ctx, "checkpoint_evidence_evaluator", extra)
    if proc.returncode != 0:
        script_error(acc, "execute", proc, "查看 $W/rejected_overlays.json；复核覆盖须锚定真实原文。")
        return fail(ctx, "execute", acc, entry_cmd("execute"))
    proc = run_script(ctx, "checkpoint_evidence_evaluator", ["--rollback-verify"])
    if proc.returncode != 0:
        script_error(acc, "rollback_verify", proc, "输入或规则漂移：从 inventory/plan 重建后再执行。")
        return fail(ctx, "execute", acc, entry_cmd("execute"))
    payload = w / "quality_eval_payload.json"
    if not payload.is_file():
        proc = run_script(ctx, "quality_reconciler", ["--init"])
        if proc.returncode != 0:
            script_error(acc, "prefill", proc, "确认评估结果与快照一致后重试 execute。")
            return fail(ctx, "execute", acc, entry_cmd("execute"))
    skeleton = w / "payload_skeleton.json"
    if payload.is_file() and (
        not skeleton.is_file()
        or all(not a.get("answer") for a in load(skeleton).get("workflow_responses", []))
    ):
        write(skeleton, load(payload))
    next_cmd = entry_cmd("reconcile")
    ctx["manager"].record_step_ok(
        "execute",
        artifacts={"results": "quality_eval_results.json", "rollback": "rollback_verification.json",
                   "payload": "quality_eval_payload.json"},
        next_cmd=next_cmd,
    )
    return emit(dict(step="execute", evaluation_sha256=proc.stdout.strip()[:64] or None,
                     rollback=load(w / "rollback_verification.json"),
                     payload="quality_eval_payload.json", next_cmd=next_cmd), ctx, "execute")


def cmd_reconcile(ctx, args):
    acc = ErrorAccumulator("reconcile")
    ensure_state(ctx)
    w = ctx["work"]
    if args.init:
        extra = ["--init"]
        if args.payload:
            extra += ["--payload", str(args.payload)]
        proc = run_script(ctx, "quality_reconciler", extra)
        if proc.returncode != 0:
            script_error(acc, "reconcile_init", proc, "--init 需要工作区内尚不存在的新文件路径。")
            return fail(ctx, "reconcile", acc, entry_cmd("execute"))
        return emit(dict(step="reconcile", initialized=str(args.payload or w / "quality_eval_payload.json"),
                         next_cmd=entry_cmd("reconcile")), ctx, "reconcile")
    if args.scaffold_draft:
        draft = w / "draft.md"
        scaffold = "\n".join([
            "# 评价解读草稿",
            "## 1 范围与筛选",
            "{{写筛选结论与检索边界}}",
            "## 2 关键偏倚与等级",
            "{{写各研究关键偏倚驱动项与等级理由}}",
            "## 3 弃权与补取",
            "{{写未报告项、不可用来源与补取计划}}",
            "## 4 边界",
            "{{写诚实边界与人工复核建议}}",
            "",
        ])
        write(w / "draft_scaffold.md", scaffold)
        initialized = not draft.is_file()
        if initialized:
            write(draft, scaffold)
        return emit(dict(step="reconcile", scaffold_written=True, draft_initialized=initialized,
                         next_cmd=entry_cmd("reconcile")), ctx, "reconcile")
    payload = Path(args.payload) if args.payload else (
        w / "quality_eval_payload.json" if (w / "quality_eval_payload.json").is_file()
        else w / "payload_skeleton.json"
    )
    proc = run_script(ctx, "quality_reconciler", ["--payload", str(payload)])
    if proc.returncode != 0:
        errs = load(w / "reconciliation_errors.json") if (w / "reconciliation_errors.json").is_file() else {}
        for item in errs.get("error_details", []):
            acc.add(item.get("code", "RECONCILE_ERROR"), item.get("message", "reconcile failed"),
                    path=item.get("path", "$"), fix_hint=item.get("fix_hint", "读取 $W/reconciliation_errors.json。"))
        if not acc.has_errors:
            script_error(acc, "reconcile", proc, "读取 $W/reconciliation_errors.json 一次性修复全部阻塞项。")
        return fail(ctx, "reconcile", acc, entry_cmd("reconcile"))
    next_cmd = entry_cmd("compile")
    ctx["manager"].record_step_ok("reconcile", artifacts={"reconciled": "reconciled_quality_eval.json"},
                                  next_cmd=next_cmd)
    return emit(dict(step="reconcile", reconciled=True, payload=str(payload.name),
                     next_cmd=next_cmd), ctx, "reconcile")


def cmd_compile(ctx, args):
    acc = ErrorAccumulator("compile")
    ensure_state(ctx)
    w = ctx["work"]
    extra = ["--case", str(ctx["case_path"]), "--output", str(ctx["output"])]
    draft = args.draft_report or (w / "draft.md" if (w / "draft.md").is_file() else None)
    if draft:
        extra += ["--draft-report", str(draft)]
    extra += ["--append-missing-claims"]
    if args.projection:
        extra += ["--projection", str(args.projection)]
    proc = run_script(ctx, "contract_compiler", extra)
    if proc.returncode != 0:
        script_error(acc, "compile", proc, "草稿数字须可核验；修复后重跑 compile。")
        return fail(ctx, "compile", acc, entry_cmd("compile"))
    next_cmd = entry_cmd("audit")
    ctx["manager"].record_step_ok("compile", artifacts={"candidate": "candidate.json"}, next_cmd=next_cmd)
    return emit(dict(step="compile", compiled=True, result="result.json", report="report.md",
                     next_cmd=next_cmd), ctx, "compile")


def cmd_audit(ctx, args):
    acc = ErrorAccumulator("audit")
    ensure_state(ctx)
    proc = run_script(ctx, "consistency_auditor",
                      ["--case", str(ctx["case_path"]), "--output", str(ctx["output"])])
    gate = load(ctx["work"] / "gate_report.json") if (ctx["work"] / "gate_report.json").is_file() else {}
    if proc.returncode != 0:
        for issue in gate.get("blocking_issues", []):
            acc.add("GATE_FAILED", str(issue), path="$.gates",
                    fix_hint="外围文件修复可直接重签；内容变更须重新 compile 后再 audit。")
        if not acc.has_errors:
            script_error(acc, "audit", proc, "读取 $W/gate_report.json 定位失败门禁。")
        return fail(ctx, "audit", acc, entry_cmd("audit"))
    ctx["manager"].record_step_ok("audit", artifacts={"gate_report": "gate_report.json"},
                                  next_cmd="", status="complete")
    return emit(dict(step="audit", gates=gate.get("gates"), status=gate.get("status"),
                     blocking_issues=gate.get("blocking_issues", [])), ctx, "audit")


def _status_snapshot(ctx):
    st = ctx["manager"].load() if ctx["manager"].exists() else {"status": "uninitialized"}
    gate = load(ctx["work"] / "gate_report.json") if (ctx["work"] / "gate_report.json").is_file() else {}
    diag = load(ctx["work"] / "partial_diagnostics.json") if (ctx["work"] / "partial_diagnostics.json").is_file() else {}
    out_dir = ctx["output"]
    res_p = out_dir / "result.json"
    res = load(res_p) if res_p.is_file() else {}
    brief_p = out_dir / "final_reply_brief.md"
    brief_txt = brief_p.read_text("utf-8") if brief_p.is_file() else ""
    gates_map = gate.get("gates") or {}
    gates_passed = sum(1 for v in gates_map.values() if v)
    jsonl_files = sorted(str(p.relative_to(out_dir)) for p in out_dir.rglob("*.jsonl")) if out_dir.is_dir() else []
    repro_p = out_dir / "repro_quality_eval.py"
    from common import tokens as _tok
    return dict(
        case_id=st.get("case_id"), status=st.get("status"),
        current_step=st.get("current_step"), completed_steps=st.get("completed_steps"),
        failed_step=st.get("failed_step"), blocking_issues=st.get("blocking_issues", [])[:10],
        resume_from_hint=st.get("resume_from_hint"), next_cmd=st.get("next_cmd"),
        gate_status=gate.get("status"), gates=gates_map,
        gates_passed=gates_passed, gates_total=len(gates_map),
        pipeline_status=diag.get("pipeline_status"),
        uncomputed_required_fields=diag.get("uncomputed_required_fields", []),
        result_status=res.get("status"),
        result_json_bytes=res_p.stat().st_size if res_p.is_file() else 0,
        result_compacted=(out_dir / "_index" / "result_full.json").is_file(),
        jsonl_files=jsonl_files,
        repro_present=repro_p.is_file(),
        studies_summary=[
            dict(
                study_id=s.get("study_id"),
                design=s.get("study_design_type"),
                scale=s.get("assigned_scale_id"),
                grade=s.get("overall_grade"),
                availability=s.get("source_availability"),
                drivers=(s.get("grade_justification") or {}).get("drivers", [])[:3],
            )
            for s in (res.get("study_appraisals") or [])[:10]
        ],
        brief_tokens=_tok(brief_txt) if brief_txt else 0,
        brief_preview=brief_txt[:1200],
    )


def cmd_status(ctx, args):
    return emit(_status_snapshot(ctx), ctx, "status")


def cmd_probe(ctx, args):
    acc = ErrorAccumulator("probe")
    if not args.cmd:
        acc.add("PROBE_EMPTY", "probe needs a command after --", path="$.cmd",
                fix_hint='示例: probe --work "$W" -- wc -l "$I/task.md"')
        return fail(ctx, "probe", acc, entry_cmd("probe"))
    probe_cmd = list(args.cmd)
    if probe_cmd[:1] == ["--"]:
        probe_cmd = probe_cmd[1:]
    proc = run_script(ctx, "tool_runner", ["--", *probe_cmd])
    out = truncate_text_bounded((proc.stdout or proc.stderr), HARD_MAX_CHARS)
    return emit(out, ctx, "probe", proc.returncode)


def cmd_run_auto(ctx, args):
    st = ctx["manager"].load() if ctx["manager"].exists() else {}
    start = normalize_step(args.resume_from) if args.resume_from else None
    if start is None:
        done = set(st.get("completed_steps") or [])
        start = next((s for s in STEPS if s not in done), "audit")
    start_idx = STEPS.index(start)
    w = ctx["work"]
    plan_path = args.plan or str(w / "appraisal_plan.json")
    payload = args.payload or str(w / "quality_eval_payload.json")
    sequence = [
        ("bootstrap", ["bootstrap"]),
        ("inventory", ["inventory"]),
        ("plan", ["plan", "--emit-skeleton"]),
        ("plan", ["plan", "--plan", plan_path]),
        ("execute", ["execute", *(["--stdlib-only"] if args.stdlib_only else [])]),
        ("reconcile", ["reconcile", "--payload", payload]),
        ("compile", ["compile"]),
        ("audit", ["audit"]),
    ]
    ran = []
    for step, sub_argv in sequence:
        if STEPS.index(step) < start_idx:
            continue
        if step == "inventory" and (w / "quality_inventory.json").is_file():
            continue
        if sub_argv[:2] == ["plan", "--emit-skeleton"] and (w / "payload_skeleton.json").is_file() \
                and (w / "appraisal_plan.json").is_file():
            continue
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = dispatch(sub_argv + ["--work", str(w), "--input", str(ctx["input"]),
                                      "--output", str(ctx["output"]), "--case", str(ctx["case_path"])])
        if rc != 0:
            err_txt = buf.getvalue().strip()
            if err_txt:
                print(truncate_text_bounded(err_txt, HARD_MAX_CHARS))
            return rc
        ran.append(sub_argv[0])
    snap = _status_snapshot(ctx)
    snap["steps_ran"] = ran
    return emit(snap, ctx, "run-auto")


def build_parser():
    p = argparse.ArgumentParser(description="S18 quality-appraisal single-entry runner (Card A harness)")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--work")
        sp.add_argument("--input")
        sp.add_argument("--output")
        sp.add_argument("--case")
        sp.add_argument("--task")

    sp = sub.add_parser("bootstrap"); common(sp)
    sp = sub.add_parser("inventory"); common(sp)
    sp.add_argument("--bootstrap", action="store_true")
    sp.add_argument("--stdlib-only", dest="stdlib_only", action="store_true")
    sp.add_argument("--exclude", nargs="*", default=[])
    sp = sub.add_parser("inspect")
    for opt in ("--work", "--input", "--output"):
        sp.add_argument(opt)
    sp.add_argument("--case", nargs="?", const=True, default=None)
    sp.add_argument("--task", nargs="?", const=True, default=None)
    for flag in ("list", "tables", "scales", "ref-graph", "faults", "workflows",
                 "include-references", "summary", "state", "contract", "skeleton-hints"):
        sp.add_argument("--" + flag, action="store_true")
    for flag in ("doc", "record", "search", "regex", "cursor"):
        sp.add_argument("--" + flag)
    sp.add_argument("--offset", type=int, default=0)
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--max-chars", dest="max_chars", type=int, default=HARD_MAX_CHARS)
    sp = sub.add_parser("plan"); common(sp)
    sp.add_argument("--emit-skeleton", dest="emit_skeleton", action="store_true")
    sp.add_argument("--plan")
    sp.add_argument("--reuse-plan", dest="reuse_plan")
    sp = sub.add_parser("execute"); common(sp)
    sp.add_argument("--review-overlay", dest="review_overlay")
    sp.add_argument("--stdlib-only", dest="stdlib_only", action="store_true")
    sp.add_argument("--resume-from", dest="resume_from")
    sp.add_argument("--rollback-to", dest="rollback_to")
    sp = sub.add_parser("reconcile"); common(sp)
    sp.add_argument("--init", action="store_true")
    sp.add_argument("--scaffold-draft", dest="scaffold_draft", action="store_true")
    sp.add_argument("--payload")
    sp = sub.add_parser("compile"); common(sp)
    sp.add_argument("--draft-report", dest="draft_report")
    sp.add_argument("--projection")
    sp.add_argument("--append-missing-claims", dest="append_missing_claims", action="store_true")
    sp = sub.add_parser("audit"); common(sp)
    sp = sub.add_parser("status"); common(sp)
    sp = sub.add_parser("run-auto"); common(sp)
    sp.add_argument("--resume-from", dest="resume_from")
    sp.add_argument("--stdlib-only", dest="stdlib_only", action="store_true")
    sp.add_argument("--plan")
    sp.add_argument("--payload")
    sp = sub.add_parser("probe"); common(sp)
    sp.add_argument("cmd", nargs=argparse.REMAINDER)
    return p


HANDLERS = dict(
    bootstrap=cmd_bootstrap, inventory=cmd_inventory, inspect=cmd_inspect, plan=cmd_plan,
    execute=cmd_execute, reconcile=cmd_reconcile, compile=cmd_compile, audit=cmd_audit,
    status=cmd_status, probe=cmd_probe,
)
HANDLERS["run-auto"] = cmd_run_auto


def dispatch(argv=None):
    args = build_parser().parse_args(argv)
    try:
        ctx = resolve_context(args)
    except (OSError, ValueError) as exc:
        acc = ErrorAccumulator("init")
        acc.add("INIT_ERROR", str(exc), path="$", fix_hint="检查 --work/--input/--output 路径。")
        print(acc.to_bounded_text(HARD_MAX_CHARS))
        return 2
    try:
        return HANDLERS[args.command](ctx, args)
    except Exception as exc:
        acc = ErrorAccumulator(args.command)
        acc.add("RUNTIME_ERROR", f"{type(exc).__name__}: {str(exc)[:300]}", path="$",
                fix_hint="查看 $W/state.json 与对应诊断 JSON；用 run-auto --resume-from 续跑。")
        return fail(ctx, args.command, acc, entry_cmd("status"))


if __name__ == "__main__":
    raise SystemExit(dispatch())
