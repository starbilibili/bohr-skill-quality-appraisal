# report.md 结构节选（ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY）

本文件仅为示意性合成节选，展示 render() 产出的 Markdown 形态：
全部数字与引句均为虚构演练数据，不对应任何真实研究或官方测试集。
完整输出请运行 `python3 -B examples/run_minimal_demo.py --keep-out`。

## 1 研究问题与适用量表

评价 SGLT2 与心衰再入院研究的报告质量，区分全文与摘要。

|范围项|取值|
|---|---|
|纳入词|SGLT2、heart failure|
|排除词|protocol only|

## 2 候选筛选与来源

|研究|题名|决定|来源可用性|相关度|命中纳入词|命中排除词|
|---|---|---|---|---|---|---|
|CW001|SGLT2 randomized trial for heart failure readmission|INCLUDED_FOR_APPRAISAL|readable_full_text|2|SGLT2、heart failure|—|
|CW002|SGLT2 cohort for heart failure readmission|INCLUDED_FOR_APPRAISAL|readable_full_text|2|SGLT2、heart failure|—|
|CW004|Rural SGLT2 heart failure readmission|INCLUDED_FOR_APPRAISAL|abstract_only_insufficient|2|SGLT2、heart failure|—|

## 3 维度—判断—证据—等级（节选）

|研究|检查点|判断|证据锚点|
|---|---|---|---|
|CW001|random_sequence|no_evidence_of_bias|CW001:methods:p2|
|CW001|blinding_of_participants|insufficient_evidence_unreported|—|
|CW002|confounding_adjustment|explicitly_present|CW002:results:p4|
|CW004|outcome_measurement|unassessable_source_unavailable|—|

## 4 结论句链（节选）

[C1] CW001 报告了计算机随机序列与信封隐藏，但盲法与失访处理未报告，判 some_concerns_moderate_quality。 CW001:methods:p2
[C2] CW002 明确未调整混杂因素，关键偏倚域存在明确缺陷，判 high_risk_low_quality。 CW002:results:p4
[C3] CW004 仅有摘要，来源不足以逐项判定，弃权为 unassessable_insufficient_evidence，等待补取全文。 CW004:abstract:p1

## 5 诚实边界

本评价只覆盖提供的合成材料，不替代同行评审或临床决策。
未报告不等于未实施；来源不足时逐项弃权而非推定低风险。
全部人工复核项保留复核入口，待复核人补充证据后重算。
