# Windows 部署说明

## 一键部署

在项目根目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\deploy_windows.ps1
```

默认动作：

- 创建或复用 `.venv`
- 安装 `requirements.txt`
- 加载 `scripts\dashboard_env.ps1` 中的数据库与服务配置
- 测试本地写入库和远程只读源库连接
- 创建 Windows 定时任务 `DashboardDailyUpdate`
- 定时任务每天上海时间 `08:30` 执行 `scripts\run_daily_update_task.ps1`

2026-11-05 调整：默认 Python 调度入口的业务源预检最多检查三次；每次未通过后等待 15 分钟，再重试，最多重试两次。任一次通过即继续后续流程，三次均未通过才发送一次失败通知并停止。每次检查的标准和错误日志分别保存为 `.attempt1`／`.attempt2`／`.attempt3` 文件，汇总记录实际检查次数。dry-run 不等待重试、不发送通知。旧 PowerShell `--serial` 恢复入口仍采用原流程。

## 常用命令

只安装环境和注册定时任务：

```powershell
.\scripts\deploy_windows.ps1
```

部署后立刻跑一次数据更新：

```powershell
.\scripts\deploy_windows.ps1 -RunUpdateNow
```

只手动跑一次数据更新：

```powershell
.\scripts\run_daily_update_task.ps1
```

PowerShell 启动脚本不可用时，可使用独立的 Python 汇总调度入口：

```powershell
python -m etl.daily_update_runner
```

只做流程验证，不写业务结果表、不发送钉钉通知：

```powershell
python -m etl.daily_update_runner --dry-run
```

Python 调度器不执行 PowerShell 脚本，会独立加载看板环境配置。当前顺序为：
业务源预检、补货必需输入、补货、补货追踪、产品表现历史、销售角色、返厂品、
晚到的定价及其他分析、本地标签、断货前历史经营结果，并为每一步生成独立日志。
补货成功立即通知钉钉；全部步骤成功后再通知全部完成。远端标签结果不再作为预检条件。
定价后段会等待当天源任务成功，09:30 仍未就绪则失败通知。
依赖核对及原 08:00 调度的历史验证记录见[每日任务补货优先与分阶段通知](2026-10-14-每日任务补货优先与分阶段通知.md)；当前默认启动时间以上文 08:30 为准。

启动局域网看板服务：

```powershell
.\scripts\run_web_server.ps1
```

启动测试版服务，默认使用 `8001` 端口：

```powershell
.\scripts\run_web_server_test.ps1
```

如需让应用版和测试版代码完全隔离，先创建测试 worktree：

```powershell
.\scripts\setup_test_worktree.ps1 -BaseBranch release -BranchName test\summary-page
cd .worktrees\dashboard-test
.\scripts\run_web_server_test.ps1
```

如果需要自动放行 8000 端口，使用管理员 PowerShell 执行：

```powershell
.\scripts\deploy_windows.ps1 -OpenFirewall
```

## 数据更新策略

数据更新逻辑保持不变：

- 产品表现日表：每天回滚刷新最近 50 天
- 快照表：刷新当前快照日期
- 预计算周期表：刷新 7 天、14 天、30 天、90 天、上月
- 交叉矩阵汇总表：跟随预计算周期一起刷新
- 远程数据库只做查询，本地数据库负责建表、删除、插入和汇总

## 脚本目录

- `scripts\dashboard_env.ps1`：统一环境变量和数据库连接配置
- `scripts\dashboard_env.test.example.ps1`：测试版环境变量覆盖示例
- `scripts\deploy_windows.ps1`：Windows 部署入口
- `scripts\run_daily_update_task.ps1`：定时任务执行入口
- `etl\daily_update_runner.py`：不依赖 PowerShell 的每日 ETL 汇总调度入口
- `scripts\run_web_server.ps1`：局域网服务启动入口
- `scripts\run_web_server_test.ps1`：测试版服务启动入口，默认端口 `8001`
- `scripts\setup_test_worktree.ps1`：创建隔离测试工作区
- `scripts\release_app_version.ps1`：应用版发布前测试和打 tag
- `logs\`：数据更新日志目录
