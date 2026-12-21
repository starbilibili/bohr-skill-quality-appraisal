"""Eight independent release checks. Failure keeps the candidate available."""

from contract_compiler import *
from contract_compiler import _serialized_bytes
from common import _hc_mod


def audit_batch(a):
    w = a.work
    o = a.output
    v = batch(a)
    errors = []
    notes = []
    gates = {}
    schema = discover_output_contract(load(a.case), notes)
    candidate = load(w / "candidate.json")
    logged = lines(w / "tool_trace.json")

    def last(name):
        return next(r for r in reversed(logged) if r["tool"] == name)

    def gate(n, fn):
        try:
            fn()
            gates[str(n)] = True
        except Exception as e:
            errors.append(f"Gate {n} {str(e)[:230]}")
            gates[str(n)] = False

    final = candidate["result"]

    def originals():
        verify_inputs(w)
        require(
            last("quality_corpus_inventory")["output_sha256"]
            == digest(public_inventory(v))
            and Path(v["work"]) == w,
            "inventory drift",
        )
        require(
            last("contract_compiler")["output_sha256"] == digest(candidate),
            "candidate drift",
        )
        current = load(o / "result.json")
        prev = next(
            (x for x in reversed(logged) if x["tool"] == "consistency_auditor"), {}
        )
        require(
            current == candidate["pending"]
            or current == final
            or prev.get("downgrade_sha256") == digest(current)
            and prev.get("candidate_sha256") == digest(candidate),
            "unauthorized result change",
        )
        require(candidate["lock"] == lock(w), "lock drift")
        require(
            last("design_scale_map")["output_sha256"]
            == digest(load(w / "appraisal_plan.json")),
            "plan drift",
        )
        require(
            last("checkpoint_evidence_eval")["output_sha256"]
            == candidate["evaluation_sha256"]
            and last("quality_reconcile")["output_sha256"]
            == digest(load(w / "reconciled_quality_eval.json")),
            "stage drift",
        )

    verified_ctx = {}

    def rules():
        r = recompute(w, _verified=gates.get("1", False))
        s_snap = load(w / "quality_rubric_snapshot.json")
        audit(r, s_snap, v)
        verified_ctx["tuple"] = (v, s_snap, r)

    def contract():
        case = load(a.case)
        expected = case.get("case_id", case.get("id", "unspecified"))
        # A closed result may forbid case_id. The signed candidate always retains it.
        require(candidate["case_id"] == expected, "candidate case id")
        if not closed(schema) or "case_id" in properties(schema):
            require(final.get("case_id") == expected, "case id")
        errors = validate_against_contract(final, schema, notes)
        require(not errors, str(errors))
        require(_serialized_bytes(final) <= RESULT_TRIGGER_BYTES, "result exceeds 72000 B")

    def rebuild():
        require(
            construct(w, candidate["args"], precomputed=verified_ctx.get("tuple")) == candidate,
            "candidate mismatch",
        )

    def artifacts():
        for n, b in csvs(
            load(w / "quality_eval_results.json")
            | {"claims": load(w / "reconciled_quality_eval.json")["claims"]}
        ).items():
            require(readable(o / n).read_bytes() == b.encode(), n)
        for n in COMPANIONS:
            require(sha(o / n) == sha(w / n), n)
        require(
            readable(o / COMPANIONS[1]).read_text() == portable(), "untrusted script"
        )
        replay(o, candidate["evaluation_sha256"])

    def report():
        t = readable(o / "report.md").read_text()
        require(
            t == candidate["report"]
            and all(
                chain(c) in t.splitlines()
                for c in load(w / "reconciled_quality_eval.json")["claims"]
            ),
            "report drift",
        )

    def traces():
        exported = load(o / "tool_trace.json")
        require(
            logged[: len(exported)] == exported
            and last("contract_compiler") in exported,
            "trace drift",
        )
        require(
            all(
                x["tool"]
                in (
                    "quality_corpus_inspect",
                    "tool_runner",
                    "quality_rollback_verify",
                    "consistency_auditor",
                )
                for x in logged[len(exported) :]
            ),
            "unexpected stage",
        )
        for n in (
            "quality_corpus_inventory",
            "design_scale_map",
            "checkpoint_evidence_eval",
            "quality_reconcile",
            "contract_compiler",
        ):
            last(n)
        for x in logged:
            cmd = x["replay_cmd"]
            require(
                '"$S"' in cmd
                and '"$W"' in cmd
                and not re.search(r"(?:^|[\s=\x27])/(?!/)", cmd)
                and not any(str(p) in cmd for p in (ROOT, w, o, v["input"])),
                "trace path",
            )
        b = load(w / "rollback_verification.json")
        require(
            b
            == dict(
                verified=True,
                hash_match_rate=1.0,
                results_sha256=candidate["evaluation_sha256"],
            )
            and last("quality_rollback_verify")["output_sha256"] == digest(b),
            "rollback missing",
        )

    def status():
        t = readable(o / "final_reply_brief.md").read_text()
        require(
            0 < len(t) <= 2500
            and tokens(t) <= 400
            and (
                t == candidate["files"][FILES[3]]
                or t == candidate.get("final_brief")
            ),
            "brief",
        )
        require(load(w / "reconciled_quality_eval.json")["uncertainty"], "uncertainty")
        expected = {}
        set_status_alias(expected, schema, candidate["partial"])
        require(final.get("status") == expected.get("status"), "wrong release status")
        if candidate["partial"]:
            require(
                load(o / "result.json").get("status") == expected.get("status"),
                "false complete",
            )

    for n, fn in enumerate(
        (originals, rules, contract, rebuild, artifacts, report, traces, status), 1
    ):
        gate(n, fn)
    if errors:
        if not gates["1"]:
            # Prefer a fresh reconstruction when the cached candidate was altered.
            try:
                final = construct(w, candidate["args"])["result"]
            except (ValueError, TypeError, KeyError, OSError):
                pass
        final = downgrade(final, schema, errors)
    if _serialized_bytes(final) > RESULT_TRIGGER_BYTES:
        final, _ = compact_result(final, schema)
    assert _serialized_bytes(final) <= RESULT_TRIGGER_BYTES
    write(o / "result.json", final)
    if not errors:
        write(o / "final_reply_brief.md", candidate.get("final_brief") or candidate["files"][FILES[3]])
        diag_path = w / "partial_diagnostics.json"
        diag = load(diag_path) if diag_path.exists() else {}
        diag.update(
            case_id=candidate["case_id"],
            status="partial" if candidate["partial"] else "complete",
            pipeline_status="complete",
            blocking_issues=[],
            uncomputed_required_fields=[],
            bootstrap_only=False,
            bootstrap_placeholder_only=False,
            gates_passed=8,
            stage="audit",
        )
        write(diag_path, diag)
        if (w / "state.json").is_file():
            _sr = _hc_mod("skill_runner")
            STEPS, StateManager = _sr.STEPS, _sr.StateManager
            mgr = StateManager(w)
            state = mgr.init_or_load(
                skill_dir=ROOT,
                input_dir=Path(v["input"]),
                output_dir=o,
                case_id=candidate["case_id"],
            )
            state["status"] = "complete"
            state["current_step"] = "audit"
            state["completed_steps"] = list(STEPS)
            state["failed_step"] = None
            state["blocking_issues"] = []
            state["resume_from_hint"] = "audit"
            state["next_cmd"] = ""
            mgr.save(state)
        else:
            write(
                w / "state.json",
                {
                    "schema_version": "card_a.v1",
                    "case_id": candidate["case_id"],
                    "paths": {
                        "skill": str(ROOT.resolve()),
                        "input": str(Path(v["input"]).resolve()),
                        "work": str(w.resolve()),
                        "output": str(o.resolve()),
                    },
                    "status": "complete",
                    "current_step": "audit",
                    "completed_steps": ["bootstrap", "inventory", "plan", "execute", "reconcile", "compile", "audit"],
                    "failed_step": None,
                    "step_artifacts": {},
                    "blocking_issues": [],
                    "advisory_issues": [],
                    "resume_from_hint": "audit",
                    "next_cmd": "",
                    "history": [],
                    "updated_at": now(),
                },
            )
    report_data = dict(
        gates=gates,
        blocking_issues=errors,
        error_details=[
            dict(code="GATE_" + e.split(" ")[1], message=e)
            for e in errors
            if e.startswith("Gate ")
        ],
        fix_hints=[
            "修复对应门禁后重跑 audit；外围文件修复可直接重签，内容变更须重新 compile。"
        ] if errors else [],
        advisory_issues=sorted(set(notes + candidate["advisory_issues"])),
        status=final.get("status"),
    )
    write(w / "gate_report.json", report_data)
    trace(
        w,
        "consistency_auditor",
        candidate,
        report_data,
        candidate_sha256=digest(candidate),
        downgrade_sha256=digest(final) if errors else None,
    )
    if gates["7"]:
        write(o / "tool_trace.json", lines(w / "tool_trace.json"))
    print(dump(report_data)[:480])
    if errors:
        sys.exit(2)


def main():
    a = parser("case", "output").parse_args()
    try:
        audit_batch(a)
    except Exception as exc:
        # Even unreadable intermediate JSON must produce a visible failure.
        v = batch(a)
        w = a.work
        o = a.output
        errors = ["Gate 1 unreadable verification data: " + type(exc).__name__]
        try:
            schema = discover_output_contract(load(a.case))
        except Exception:
            schema = {}
        try:
            current = load(o / "result.json")
        except Exception:
            current = {}
        try:
            final = downgrade(obj(current), schema, errors)
        except Exception:
            final = dict(obj(current), status="partial")
        write(o / "result.json", final)
        write(
            w / "gate_report.json",
            dict(gates={"1": False}, blocking_issues=errors, status="partial"),
        )
        trace(w, "consistency_auditor", {}, errors, downgrade_sha256=digest(final))
        raise


if __name__ == "__main__":
    run(main)
