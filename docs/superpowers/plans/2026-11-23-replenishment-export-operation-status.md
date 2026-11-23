# 补货导出运营状态 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在补货 Excel 导出中增加按最新 DWS 运营状态快照匹配的“运营状态”列。

**Architecture:** 复用 `ReplenishmentDataService._attach_new_product_export_marks` 的单次远端读取。该读取同时构建精确业务键到 `status_name` 的映射，并继续生成现有新品测款标记。导出列通过 `get_export_payload` 注入，补货计算查询和页面接口保持不变。

**Tech Stack:** Python、FastAPI 服务层、PyMySQL、openpyxl、pytest。

**Spec:** `docs/superpowers/specs/2026-11-23-replenishment-export-operation-status-design.md`

## Global Constraints

- 来源表固定为 `dws_datasync.dws_product_operation_status_daily`。
- 最新快照按 `max(data_date) where data_date <= selected_date` 取得。
- 关联键固定为国家类别、店铺和 MSKU，比较时沿用现有去空格和大小写归一化。
- 只改变补货导出内容，不改变补货数量、补货层级、筛选条件或页面明细。
- 远端快照缺失、超过一天未更新、读取失败或业务键不完整时显示“运营状态待核”。

## Review Focus

- 同一 MSKU 在不同店铺或国家类别存在时不能串状态。由精确键匹配测试覆盖。
- 运营状态表同一日期含多种状态记录时不能造成导出行倍增。由状态映射构建测试覆盖。
- 运营状态快照过期时不能误导出空状态。由过期快照测试覆盖。
- 远端读取失败时不能影响补货数量。由失败保护测试覆盖。
- 现有 302 新品标记和状态日期必须继续工作。由兼容性测试覆盖。

### Task 1: 扩展运营状态读取与导出列

**Files:**
- Modify: `app/services/replenishment_data.py:615-656`
- Modify: `tests/test_replenishment_new_product_export.py`
- Modify: `tests/test_replenishment_data.py`

**Interfaces:**
- `ReplenishmentDataService._attach_new_product_export_marks(rows, selected_date)` 继续作为导出增强入口。
- 每行新增 `operation_status` 字段，值为匹配到的 `status_name`，异常或无法匹配时为 `运营状态待核`。
- `get_export_payload` 返回的 columns 增加 `{"name": "operation_status", "label": "运营状态"}`。

- [ ] **Step 1: 写失败测试**

  扩展现有 source mock，返回 `status_name` 和 `status_id`。断言同一精确键得到状态名称，其他店铺或站点不匹配，302 仍得到“新品·测款扶持”，并且导出列包含“运营状态”。

- [ ] **Step 2: 运行定向测试确认失败**

  运行 `pytest tests/test_replenishment_new_product_export.py tests/test_replenishment_data.py -q`，预期新增断言失败。

- [ ] **Step 3: 实现最小改动**

  在同一远端查询中读取 `country_category, store, msku, status_id, status_name`，按精确归一化键构建状态映射和 302 键集合。保留现有快照日期、过期保护、缓存和异常处理。状态列插入新品标记附近，避免改变原有列顺序之外的计算字段。

- [ ] **Step 4: 运行定向测试确认通过**

  运行 `pytest tests/test_replenishment_new_product_export.py tests/test_replenishment_data.py -q`，预期全部通过。

- [ ] **Step 5: 运行完整相关回归**

  运行 `pytest tests/test_replenishment* -q`，确认补货导出、跟卖标记、MOQ、库容和清货附表相关测试通过。

## Self-review

- 来源、日期、键和缺失处理均在 Task 1 覆盖。
- 不新增数据库表，不修改 ETL，不重算历史快照。
- 状态映射按唯一业务键存储，不会把远端多行直接连接到导出明细造成倍增。
