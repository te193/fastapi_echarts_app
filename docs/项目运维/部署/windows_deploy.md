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

启用本机发布包后，Web 和定时任务都从当前选定版本启动。开发目录、Git 标签与已选版本各自独立。详见[看板版本切换与每日 ETL](看板版本切换与每日ETL.md)。

预检最多三次，重试间隔 15 分钟。首次失败提醒等待，最终未通过会发失败通知。只有完整识别缺项时，无依赖的任务才可继续。日志分别保留每次尝试和最终结果。预演跳过等待、业务写入和通知。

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

用正式入口预演已选版本。

~~~powershell
.\scripts\run_daily_update_task.ps1 --dry-run --no-notify
~~~

每日任务依次执行上游预检、公共快照、补货、补货追踪和产品历史修正，再并行执行销售角色和定价。补货依赖业务日的 90、180、365 天销售角色。历史冻结任务不随每日链路重启。补货成功立即发送阶段通知，全部必需任务成功后才发送整批完成通知。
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
