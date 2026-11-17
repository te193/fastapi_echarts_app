# 补货工作表索引固化 Implementation Plan

> **For agentic workers:** Use inline execution for this small, shared-file change; validate each task before proceeding.

**Goal:** 每次补货工作表重建后自动恢复五个非唯一关联索引，并验证冻结输入上的结果一致性和耗时。

**Architecture:** 索引配置按逻辑工作表名维护，经现有 schema 映射生成 DDL，紧跟建表执行。补货计算、筛选、分配、清货参考量、MOQ 公式均保持原文。实测使用新建的隔离库复制固定中间输入，比较有索引／无索引的主结果生成尾段、清货审计和 MOQ；不把此测试冒充整条日更耗时。

**Tech Stack:** Python、PyMySQL、MySQL 8、pytest。

**Spec:** 本会话用户要求：先固化补货索引，不改业务口径，测试耗时和结果一致性。

## Global Constraints

- 保留当前工作区其他未提交改动；不改 LLMWiki、不提交或推送。
- 四张表：replenish_calc、asin_merge_groups、asin_latest_performance、asin_merge_purchase_fields。
- 五个普通索引：计算表的对象键／ASIN键，组表ASIN键，最近业绩对象键，采购字段ASIN键。
- 使用原字段、原排序规则；不得增加 UNIQUE 或变更 SELECT／数量公式。
- 真实对照只写新建的隔离测试库，不覆盖正式快照；冻结输入在两组测试之间不得变化。

## Review Focus

- 重建后漏索引：实际 MySQL 连续重建两遍核对索引。
- 索引误去重：重复键、空值、大小写／空格样例核对行数和结果。
- 测试库写错库：检查所有目标 DDL 的 schema，并核对正式快照指纹前后不变。
- 结果比较漏字段：主表除运行时间戳之外全部字段、清货参考量和 MOQ 后结果完整比较。
- 夸大性能结论：分别记录建索引成本、主结果生成尾段、审计、MOQ，明确非整条ETL测试。

## Tasks

- [x] Task 1：在 `tests/test_replenishment_work_indexes.py` 添加自动重建、非唯一及schema定向回归，先确认失败；另保存改前SQL，比较业务SQL及非索引语句序列。
- [x] Task 2：在 `etl/replenishment_update.py` 配置五个索引并紧跟工作表建表生成；运行补货相关回归。
- [x] Task 3：在独立 MySQL 库验证重复重建和重复键数据；复制同一份真实工作输入执行无索引／有索引对照，保存耗时、全字段指纹和差异报告到 `logs/`。
- [x] Task 4：检查差异与正式数据未改变，更新项目运维说明并报告证据及测试范围。

## Execution rulings

- 用户已明确授权直接修改和测试，本轮自行执行，不额外增加计划审批。
- 当前只完成用户优先指定的补货索引阶段，其他源同步／追踪增量策略不在本次改动中。

## 验证进展

- 先观察新增回归缺少索引而失败，再加入实现。相关回归目前 176 passed、1 skipped；单独启用隔离 MySQL 测试后 3 passed。
- MySQL 连续重建两遍，验证五个非唯一索引保留、重复键和 NULL 数据未丢失、原大小写与尾随空格比较行为不变。
- 三段业务 SQL 的 SHA256 未改变；去除五条新索引 DDL 后，生成语句与修改前保存的完整序列完全一致。证据：`logs/replenishment_index_sql_invariance_20261110.json`。
- ASIN 上游分组单独重算对照，310 行全字段指纹在有／无索引及正式输入之间相同。证据：`logs/replenishment_group_index_check_20261110.json`。
- 真实输入主结果尾段、审计、MOQ 对照完成：1233.2063 秒 → 58.5911 秒；其中审计 1175.0016 秒 → 0.5525 秒。7865 行主表（除运行时间戳）和 54 行审计的全部字段指纹分别一致，正式快照指纹未改变。
- 对照报告：`logs/replenishment_index_benchmark_20261110_110808.json`（success）；维护说明：`docs/项目运维/部署/2026-11-10-补货工作表索引固化与验证.md`。本次未提交或推送。
