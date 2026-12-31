# 看板版本切换与每日 ETL

适用于使用本机发布包的 Windows 看板。每日 ETL 默认在上海时间 08:30 由 `DashboardDailyUpdate` 启动，Web 由 `DashboardWebServer` 启动。实际时间以任务计划程序为准。

## 先确认运行状态

| 想确认什么 | 查看位置 | 判断方法 |
| --- | --- | --- |
| 正式 Web 使用哪份代码 | `/health` | `release` 为版本号，`dev` 表示直接使用工作目录。该接口只检查 Web 进程。 |
| 今天运行到哪一步 | `/etl-monitor` | 选最近批次，核对业务日、快照日、执行进度、预检结果、失败原因和通知记录。可见时每 15 秒刷新。 |
| 补货数据能否使用 | `/replenishment` 和监控页的补货步骤 | 对照快照日和发布记录。预检通过、工作表建好、追踪完成分别对应不同阶段。 |
| 需要进一步排查 | `logs/etl_run_summary_<批次>.json` 和 `logs/etl_run_progress_<批次>.json` | 摘要保存状态和发布依据，进度文件保存心跳和阶段。再看同批次的分步日志及 `.err.log`。 |

监控页只读最近 30 轮非预演记录。超过 3 分钟无心跳时先检查进程、调度锁和机器状态。预检卡显示该次检查时的结果，不能用它判断当前远端是否已经补齐。通知超时只说明未收到确认，重发前先核对群内记录。

### 数据库磁盘与内存

监控页的「当前剩余」读取本机数据库盘，切换批次只会改变「本批最低剩余」。近 7 天按北京时间的批次开始日统计，同一天取最低采样值。图中空白表示当天没有采样，不能按零处理。

| 数据库盘可用空间 | 默认动作 | 环境变量 |
| --- | --- | --- |
| 低于 60 GiB | 监控页提示，运行时记录预警，不自动清理 | `DASHBOARD_DISK_WARN_GIB` |
| 启动前低于 40 GiB | 拦截本轮启动 | `DASHBOARD_DISK_STARTUP_MIN_GIB` |
| 阶段检查时低于 16 GiB | 拦截后续执行 | `DASHBOARD_DISK_STAGE_MIN_GIB` |

自定义阈值时核对 Web 和每日任务的环境变量是否一致。MySQL 的 `innodb_buffer_pool_size` 独立于运行包。调整前记录生效值和持久值，回退时在空闲窗口分别核对并恢复，确认缓冲池调整完成且主机内存充足。

## 构建并切换

版本号按运行文件的实际字节计算，换行符也会影响结果。用 Git 在干净目录检出同一提交，保留仓库的 `.gitattributes` 换行规则。版本号不同可先比较两个包的 `manifest.json` 中的文件摘要，再用 `git ls-files --eol` 检查差异文件。

在项目根目录执行。先检查 `git status --short` 以及本次需要发布的文件。构建读取当前目录下的运行文件，包含符合清单的未提交文件。测试工作树、正式目录和数据库分别核对。

~~~powershell
$python = ".\.venv\Scripts\python.exe"
$tool = ".\scripts\dashboard_release.py"
$version = & $python -I -B $tool build
if ($LASTEXITCODE -ne 0) { throw "Build failed" }
& $python -I -B $tool verify $version
if ($LASTEXITCODE -ne 0) { throw "Verification failed" }
~~~

构建将代码、模板、静态文件、计算配置和 SQL 放在 `.dashboard-releases/<版本号>/`。生产数据库配置、访问统计、日志、虚拟环境和 Windows 启动脚本仍在主机上。发布前确认当前环境已经安装依赖。不要在包内编辑文件、存日志或生成 `__pycache__`。AG Grid Community 和 ECharts 由本地提供，来源、版本及压缩包校验值记录在各自的 `app/static/vendor/<组件>/version.json`。

确认版本号及验收结果后，在没有正式更新运行时选择该版本。

~~~powershell
& $python -I -B $tool activate $version
if ($LASTEXITCODE -ne 0) { throw "Activation failed" }
& $python -I -B $tool resolve
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_daily_update_task.ps1 --dry-run --no-notify
if ($LASTEXITCODE -ne 0) { throw "Preview failed" }
~~~

`activate` 原子替换本机 `active.json`。启动时自动复核，选定的包缺件或被改写会停止启动。已有进程继续使用原来的代码。未首次启用的目录仍使用工作目录。

1. 检查预演中 7 步全部成功。预演不写业务结果，也不检查实时数据是否齐备。
2. 使用原有的 Web 任务重启服务。手动运行环境使用 `.\scripts\run_web_server.ps1`。不要同时启动两个实例。
3. 核对 `/health` 返回的 `release` 与 `resolve` 相同。打开补货页并检查静态资源地址含 `/static/v-<版本号>/`。首轮真实调度后再核对监控中的批次版本、发布结果和通知。

开发启动脚本 `scripts/run_web_server_test.ps1` 默认使用 8001，访问统计单独保存。测试端口不能重用正式端口。测试写库前明确配置独立数据库，正式库的名字也可能含有 `test`。直接在工作目录运行 `python -m etl.daily_update_runner` 会使用工作目录代码。

## 回退本机版本

先查看 `.dashboard-releases/active.json` 的 `previous`，确认它确实是希望回退的版本并核对数据兼容性。如果没有上一版，使用 `verify` 和 `activate` 指定已验证的版本。

~~~powershell
& $python -I -B $tool rollback
if ($LASTEXITCODE -ne 0) { throw "Rollback failed" }
& $python -I -B $tool resolve
~~~

重启 Web，核对版本后重新预演。切换只影响代码，不会改动数据库、Git 或已发布的快照。回退到不支持发布标记的旧代码时，先暂停人工补跑并确认任务版本，避免旧流程改写已带标记的同日快照。

## 每日依赖与续跑

- 默认业务日为运行日前一天，快照日为运行日。八项来源检查最多三次，间隔 15 分钟。重试耗尽后，只有完整识别缺项时才允许无关步骤继续。
- 产品表现、补货建议、FBA 库存和 Listing 价格支撑公共快照。运营状态、302 新品建议覆盖及业务日 90、180、365 天销售角色决定是否允许补货。仅限价缺失时可完成补货，定价仍受阻。缺少必需来源时整批保留失败状态。
- 补货先于产品历史修正，防止改写选月依据。补货追踪明确失败时，历史修正仍可运行。修正完成后，销售角色和定价可并行。已选版本的 `--serial` 只关闭最后这组并行。
- 首次正常写入会在目标库创建 `dashboard_replenishment_publication` 和 `dashboard_replenishment_trial_evidence`。首次运行保留建表步骤。明细、清货审计、国家表现、试销依据和发布标记同事务提交。失败时回滚本轮写入。历史数据无需补造标记。
- 国家表现、层级流转和导出携带列表返回的 `batch_id`。所选日期或对比批次重新发布时返回 HTTP 409，刷新后再试。库容、商品标签、清货与区域禁补等实时核对仍遵守各自口径。

需要续跑时，先核实故障已经解除、原进程已经退出、日期和参数与原批次相同。以下命令会实际写库并按正常策略通知。将参数替换为失败或中断的正式批次号。

~~~powershell
.\scripts\run_daily_update_task.ps1 --resume "YYYYMMDD_HHMMSS"
~~~

每次续跑都先获取调度锁并重新预检。核验代码、配置、三类快照内容、共享产品表现、滚动日表和已发布批次。只复用核验通过的公共快照与已发布补货。没有证据、源数据修订或强制全量时重新计算。续跑复用已通知的补货结果时不重复发送完成通知。日期不匹配会拒绝启动，跨日处理必须显式核实原业务日与快照日。

## 验收范围

在隔离环境运行 `python -m pytest` 和 `node --test tests/*.test.cjs`。MySQL 集成用例需要独立临时实例和相应测试开关。前端验收使用项目的 `tests/etl_monitor.browser.cjs`、`tests/replenishment_batch.browser.cjs` 和 `tests/replenishment_export.browser.cjs`，将 `PREVIEW_URL` 指向隔离预览服务。浏览器使用无头 Edge，补货样例需包含可打开依据的商品。
