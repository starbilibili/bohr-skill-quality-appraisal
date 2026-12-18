# 文献研究质量评价 1.0

在包根运行 `python3 -B examples/run_minimal_demo.py`。无需网络、安装或外部服务。
加 `--keep-out [DIR]` 可保留演练输出目录，默认自动清理。
支持 Python 3.9+，Linux 文件权限语义。自检用 `python3 -B scripts/self_check.py --stdlib-only`。
默认 PDF 模式可尝试已安装的本地提取器。加 --stdlib-only 限定标准库。无 OCR。

## 对实际输入执行

先设置 S 为本包根，I 为只读材料目录，W 为空工作目录，O 为独立输出目录。
I 下放 case.json 与 task.md。命令从本包根运行，统一走单入口 skill_runner.py。

```sh
S=$(pwd -P)
I=/input
mkdir -p /app/work
W=$(mktemp -d /app/work/quality.XXXXXXXX)
chmod 755 "$W"
O=/app/output
R="python3 -B $S/scripts/skill_runner.py"
$R bootstrap --input "$I" --case "$I/case.json" --work "$W" --output "$O"
$R inventory --work "$W" --input "$I" --case "$I/case.json" --output "$O"
$R plan --work "$W" --emit-skeleton
# 按工单核读并补全 W 中的 appraisal_plan.json 后锁定
$R plan --work "$W" --plan "$W/appraisal_plan.json"
$R execute --work "$W"
# 按工单核读并补全 W 中的 quality_eval_payload.json，尤其未知工作流答案
$R reconcile --work "$W" --payload "$W/quality_eval_payload.json"
$R compile --work "$W" --case "$I/case.json" --output "$O"
$R audit --work "$W" --case "$I/case.json" --output "$O"
```

中断后用 `$R run-auto --work "$W" --resume-from 步骤` 续跑至 audit；`$R status --work "$W"` 查进度。
复核阶段用 `$R inspect --work "$W" --search 关键词`（单页上限 3200 字符，--offset/--limit 分页）。
`$R probe --work "$W" -- wc -l "$I/task.md"` 留存只读命令证据。
原有分脚本 CLI（quality_corpus_inventory.py 等）保持兼容，参数不变。
自定义规则、复核覆盖和六态阈值见 resources 与 config。两个 YAML 均采用 JSON 子集，直接由标准库读取。
目录按原件哈希锁定。使用新目录重跑。若仅修复摘要，可直接重跑末步。

## 产物

result.json 按 output_contract 投影。内部引用、联合类型、嵌套封闭对象等常用 2020-12 子集受支持。
未实现的注解仅记录，复杂契约需独立验证。report.md 提供完整评价及 [Cid] 句链。
study_quality_summary.csv 每篇纳入文献一行，checkpoint_evidence_matrix.csv 每项判断一行。
tool_trace.json 保留变量化命令。final_reply_brief.md 供终答。
在输出目录执行 `python3 -B -I repro_quality_eval.py`，读取同目录 quality_rubric_snapshot.json，校验判定指纹。
快照含原文，工作目录含原件，限获授权人员使用。不要公开个案数据。

退 0 表示门禁通过，材料不全仍为 partial。退 2 查工作区门禁报告或协调错误。
本包聚焦已提供的本地材料。词法规则不能判定因果、证实数据真实性或识别所有同义表达。
配置为原创教学简表，仅借用量表名称标明应用范围。示例均为合成，MIT 许可见 LICENSE。
