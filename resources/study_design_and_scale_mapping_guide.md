# 先定研究设计，再选量表

随机分配看序列和隐藏。队列看来源、暴露定义和混杂。病例对照看对照来源。
非随机干预看基线可比性。综述检查注册、筛选和检索式。横断面看抽样与应答。
动物实验看种系与伦理。计算基准看独立测试和数据泄漏。
各项正、反、部分信号见 config/quality_scales_and_rubrics.yaml。简表不等同于正式量表认证或总分。

## 改用工单规则

复制 scales 下的一组条目至 case.json 的 custom_scales.MY_SCALE 数组。
将 scale_mapping.rct 设为 MY_SCALE。至少覆盖 study_design_validity、evidence_sufficiency、
bias_risk_profile、reporting_completeness 各一次。checkpoint_id 唯一，重复项以后者为准。
positive、negative、partial 是忽略大小写的正则。numeric 为真时检查同篇指标。
追加条目用 extra_checkpoints，可用 designs 数组限范围。默认仅对全文追加。
not_applicable 须有明确的 na_reason。不可把缺失当作不适用。
外部策略以 JSON 对象或 task.md 的 json 围栏提供。自由文本先由评者转录至计划的 scale_selection_policy。
同类配置优先顺序为工单、任务、独立策略、计划、内置。手工设计判定须附本篇原文引句。
为伴随表提供 study_id 或 doi。用 document_order 列出相对文件名固定编号，逐条复核后再比对。
