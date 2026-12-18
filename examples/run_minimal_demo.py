"""Synthetic fixture runner. All writes are ephemeral by default."""

import argparse, shutil, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from common import *

EX = ROOT / "examples"
STAGES = "quality_corpus_inventory design_and_scale_mapper checkpoint_evidence_evaluator quality_reconciler contract_compiler consistency_auditor inspect_quality_corpus tool_runner".split()


class Batch:
    def __init__(self, d, stdlib=False):
        self.d = d
        self.i = d / "input"
        self.w = d / "work"
        self.o = d / "output"
        self.stdlib = stdlib
        self.case = self.i / "case.json"
        shutil.copytree(EX / "minimal_case", self.i)

    def call(self, n, *args, code=0):
        more = {
            1: ["--case", self.case, "--input", self.i, "--output", self.o],
            5: ["--case", self.case, "--output", self.o],
            6: ["--case", self.case, "--output", self.o],
        }
        cmd = [
            sys.executable,
            "-B",
            ROOT / "scripts" / (STAGES[n - 1] + ".py"),
            "--work",
            self.w,
            *more.get(n, []),
        ]
        if self.stdlib and n <= 3:
            cmd += ["--stdlib-only"]
        r = subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=60)
        if r.returncode != code:
            raise RuntimeError(f"{n}: {r.returncode} {r.stdout} {r.stderr}")
        return r.stdout

    def prepare(self, review=True):
        data = load(EX / "minimal_case_replay.json")
        self.call(1)
        if review:
            write(self.w / "appraisal_plan.json", data["appraisal_plan"])
        self.call(2)
        args = []
        if review:
            v = data["review_overlay"]
            for e in v["checkpoint_overrides"]:
                e["evidence_anchor"] = next(
                    b["anchor"]
                    for b in lines(self.w / "corpus_chunks.json")
                    if e["evidence_quote"] in b["text"] and not b["in_references"]
                )
            write(self.w / "review_overlay.json", v)
            args = ["--review-overlay", self.w / "review_overlay.json"]
        self.call(3, *args)
        self.call(3, "--rollback-verify")
        self.call(4, "--init")
        p = self.w / "quality_eval_payload.json"
        v = load(p)
        if review:
            v.update(data["quality_eval_payload"])
        write(p, v)
        write(self.w / "draft.md", data["draft.md"] if review else "")

    def finish(self, *args):
        self.call(4, "--payload", self.w / "quality_eval_payload.json")
        self.call(
            5, "--draft-report", self.w / "draft.md", "--append-missing-claims", *args
        )
        self.call(6)
        return load(self.o / "result.json")

    def demo(self):
        self.prepare()
        r = self.finish()
        c = r["conservation_summary"]
        require(
            [
                c[k]
                for k in (
                    "total_raw_candidates",
                    "total_canonical_works",
                    "included_for_appraisal_count",
                    "excluded_count",
                    "total_checkpoints_evaluated",
                )
            ]
            == [6, 4, 3, 1, 17]
            and r["status"] == "partial",
            "fixture mismatch",
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-I", self.o / "repro_quality_eval.py"],
            capture_output=True,
            check=True,
        )
        h = digest(load(self.w / "quality_eval_results.json"))
        require(proc.stdout.decode().strip() == h, "replay mismatch")
        return dict(
            status=r["status"],
            checkpoints=c["total_checkpoints_evaluated"],
            fingerprint=h,
            gates=sum(load(self.w / "gate_report.json")["gates"].values()),
            hash_match_rate=load(self.w / "rollback_verification.json")[
                "hash_match_rate"
            ],
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--stdlib-only", action="store_true")
    p.add_argument("--keep-out", nargs="?", const="", default=None, metavar="DIR")
    a = p.parse_args()
    if a.keep_out is None:
        with tempfile.TemporaryDirectory() as tmp:
            print(dump(Batch(Path(tmp).resolve(), a.stdlib_only).demo()))
    else:
        base = Path(a.keep_out).resolve() if a.keep_out else Path(tempfile.mkdtemp())
        mkdir(base)
        print(dump(Batch(base, a.stdlib_only).demo()))
