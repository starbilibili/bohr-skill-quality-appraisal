# 文献研究质量评价 1.0

在包根运行 `python3 -B examples/run_minimal_demo.py`。无需网络、安装或外部服务，加 `--keep-out [DIR]` 可保留演练目录。支持 Python 3.9+（Linux 权限语义），纯标准库自检：`python3 -B scripts/self_check.py --stdlib-only`。默认 PDF 模式可尝试本地已安装提取器，加 `--stdlib-only` 强制纯标准库（无 OCR）。

## 对实际输入执行

设 `S` 为本包根、`I` 为只读输入目录（含 `case.json` 与 `task.md`，支持 nested `materials_dir`）、`W` 为空工作目录、`O` 为独立输出目录。统一通过单入口 `skill_runner.py` 执行：

```sh
export PYTHONDONTWRITEBYTECODE=1
R="python3 -B $S/scripts/skill_runner.py"
$R bootstrap --input "$I" --work "$W" --output "$O"
$R inventory --work "$W"
$R plan --work "$W" --emit-skeleton
$R inspect --work "$W" --task --case --skeleton-hints --max-chars 3200
# 按需用 $R inspect --doc A0001 / --tables / --search 词 核读原文后再锁计划
$R plan --work "$W" --plan "$W/appraisal_plan.json"
$R run-auto --work "$W" --input "$I" --output "$O" --resume-from execute
$R status --work "$W"
```

- **单步与人工复核**：可按 `execute -> reconcile -> compile -> audit` 分步执行；如需改判设计，更新 `$W/appraisal_plan.json` 的 `study_design_assignments` 后重跑 `plan --plan`；如需纠偏检查点，写 `$W/review_overlay.json` 并运行 `execute --review-overlay "$W/review_overlay.json"`；如需补充案例解读，编辑 `$W/quality_eval_payload.json` 与 `$W/draft.md` 后重跑 `reconcile -> compile -> audit`。
- **中断续跑与探针**：`$R run-auto --work "$W" --resume-from 步骤` 续跑至 `audit`；`$R probe --work "$W" -- 命令` 留存只读命令证据。原有分脚本 CLI 保持兼容。
- **格式与量表配置**：支持 PubMed `.xml`/`.nbib`、`.ris`、`.bib`、CSL-JSON、PDF/DOCX/XLSX/SQLite 与 Markdown/HTML/TeX；自定义规则、阈值与量表映射见 `config/` 与 `resources/`（JSON 子集 YAML，纯标准库读取）。

## 标准产物与压缩保真策略

- `result.json`：按 `output_contract`（支持 2020-12 `$ref`/联合类型/嵌套封闭对象）投影；`<= 72,000 B` 全量直通，超大批量先原子存档 `$O/_index/result_full.json`，再按异常/高偏倚优先执行分层保真压缩（保留四维等级、逐字引句与非空数组），确保严格 `<= 72,000 B`。
- `report.md`、`study_quality_summary.csv`、`checkpoint_evidence_matrix.csv`、`final_reply_brief.md`、`tool_trace.json`。
- `repro_quality_eval.py` 与 `quality_rubric_snapshot.json`：在输出目录执行 `python3 -B -I repro_quality_eval.py` 校验独立复算与判定指纹一致。工作区含原件快照，限授权人员使用，勿公开个案数据。

退出码 `0` 表示 8/8 门禁通过（材料不全时诚实签发 `partial`）；退出码 `2` 查看 `$W/gate_report.json` 或 `$W/reconciliation_errors.json` 的 `fix_hints`。本包仅评估所供本地材料，配置为原创教学简表，示例均为合成数据，按 `LICENSE`（MIT）许可复用。
