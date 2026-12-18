# 合成演练
仅用于验证接口，与任何正式案例无关。
在包根运行 `python3 -B examples/run_minimal_demo.py`，可追加 --stdlib-only。
追加 `--keep-out [DIR]` 保留 input/work/output 供核对；省略目录名时自动建临时目录并保留。
每次在临时目录复制 minimal_case，加载 minimal_case_replay.json 的计划与人工意见，
按引句定位附录，重算判定，独立复跑并返回哈希，结束后清理。
sample_outputs 只示意部分字段：expected_result_example.json 为结果节选，
expected_report_excerpt.md 为报告形态节选，均标注 ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY。
对真实材料执行时按上级 README 使用 scripts/skill_runner.py 单入口。
