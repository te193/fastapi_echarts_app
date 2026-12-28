# FastAPI ECharts 产品结构看板

## 目录

- `app/`：FastAPI 应用、模板、静态资源
- `dashboard_core/`　看板与 ETL 共用的配置、依赖和补货规则
- `etl/`　数据同步、计算、发布与续跑校验
- `scripts/`：Windows 部署、启动、定时任务脚本
- `docs/`：指标口径、更新方案、部署说明
- `logs/`：ETL 执行日志
- `sqlcode/`：原始 SQL 代码
- `backups/`：版本备份

## Windows 一键部署

在项目根目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\deploy_windows.ps1
```

部署脚本会创建或复用 `.venv`，安装依赖，加载本地库和远程只读库配置，测试连接，并创建每天早上 `08:30` 执行的 Windows 定时任务 `DashboardDailyUpdate`。

更多参数见 [Windows 部署说明](docs/项目运维/部署/windows_deploy.md)。

## 开发与测试依赖

运行测试前安装开发依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## 正式版本与运行状态

[看板版本切换与每日 ETL](docs/项目运维/部署/看板版本切换与每日ETL.md) 说明构建、回退、预演和失败续跑。启用发布包后，正式 Web 和计划任务在启动时选择同一份代码。只改工作区或 Git 分支不会改变已选版本。打开 [ETL 运行监控](http://127.0.0.1:8000/etl-monitor) 可查询进度、依赖和通知记录。

## 手动启动

启动局域网看板服务：

```powershell
.\scripts\run_web_server.ps1
```

本机访问：

```text
http://127.0.0.1:8000
```

同一局域网访问：

```text
http://你的本机局域网IP:8000
```

## 测试版启动

新需求先在测试版预览，默认端口 `8001`：

```powershell
.\scripts\run_web_server_test.ps1
```

完整隔离开发建议先创建测试 worktree，再在测试目录启动测试版：

```powershell
.\scripts\setup_test_worktree.ps1 -BaseBranch release -BranchName test\summary-page
cd .worktrees\dashboard-test
.\scripts\run_web_server_test.ps1
```

版本控制和发布流程见 [应用版 / 测试版版本控制流程](docs/项目运维/协作规范/version_control_workflow.md)。

## 手动更新数据

```powershell
.\scripts\run_daily_update_task.ps1
```

只检查选定版本的执行计划，跳过业务写入和通知。

~~~powershell
.\scripts\run_daily_update_task.ps1 --dry-run --no-notify
~~~

开发目录可直接执行 `python -m etl.daily_update_runner --dry-run`。这个入口使用当前工作目录的代码。需要实跑时，先确认数据库、上游日期和任务锁。调度器会记录每一步的耗时、日志、失败依赖和补货发布状态。

数据更新策略：

- 产品表现日表每天回滚刷新最近 50 天
- 快照表刷新当前快照日期
- 预计算周期表刷新 7 天、14 天、30 天、90 天、上月
- 交叉矩阵汇总表跟随周期表刷新
- 远程数据库只做查询，本地数据库负责写入和汇总
