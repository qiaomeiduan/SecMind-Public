# SecMind 本地安全分析工作台

在 Windows 上，双击本目录的 **`start-all.cmd`** 即可准备依赖并启动工作台。看到 `Workbench ready` 后，在浏览器打开 <http://127.0.0.1:5173/>。使用完毕后双击 **`stop-all.cmd`**。

## 第一次使用

1. 安装 **uv** 和 **Node.js LTS（22.12 或更高版本）**。本机已经装好两项工具时，可直接跳到第二步。在有 winget 的 Windows 上可执行：

   ```powershell
   winget install --id Astral-sh.uv -e
   winget install --id OpenJS.NodeJS.LTS -e
   ```

   安装后重新打开终端。用 `uv --version`、`node --version` 和 `npm.cmd --version` 确认工具可用。启动器使用 uv 管理的 Python 3.13，首次运行需要联网下载解释器和锁文件指定的依赖。

2. 打开同时包含 `an`、`secmind`、`README.md` 和 `start-all.cmd` 的目录，双击 **`start-all.cmd`**。如果终端已经位于本目录，也可运行：

   ```powershell
   .\start-all.cmd
   ```

3. 等待 `Workbench ready: http://127.0.0.1:5173/`。启动器会先检查端口，再准备依赖，启动两个 API 和前端，最后通过前端代理请求统一 API。可以重复运行同一命令检查已启动的工作台。

## 默认启动范围

| 组件 | 本地地址 | 用途 |
| --- | --- | --- |
| 工作台 | <http://127.0.0.1:5173/> | 上传代码、提交分析任务、查看报告 |
| 统一 API | <http://127.0.0.1:8001/docs> | 任务、报告和事件接口，健康检查为 `/health` |
| SecMind 审计 API | <http://127.0.0.1:8002/docs> | 本地分析服务，存活检查为 `/health/live` |

此入口面向单机演示和静态审计，统一平台默认使用演示模式，SecMind 使用离线模型。首次启动无需模型密钥、Docker 或外部数据库。工作台仅监听本机回环地址。本公开版提供离线静态审计和工作台参考实现。

要验证从输入到报告的流程，可在工作台上传一份自己的简短 Python 源文件，提交“对上传的 Python 文件做静态代码审计”任务。任务完成后打开报告。这个检查同时覆盖文件上传、任务调度、分析和报告读取。

## 数据与日志

工作台使用独立的运行目录。首次打开时任务列表为空。本次启动生成的任务和报告保存在本机，Git 会忽略这些目录。

| 目录 | 内容 |
| --- | --- |
| `_runtime/workbench/api/data/` | 工作台任务、上传、报告及本地设置 |
| `_runtime/workbench/audit/data/` | 审计服务数据库与产物 |
| `_runtime/workbench/logs/` | `api`、`audit`、`frontend` 各自的标准输出和错误日志 |
| `_runtime/workbench/envs/` | 两个 API 独立的 Python 3.13 虚拟环境 |

双击 `stop-all.cmd` 会停止本入口记录的服务和子进程，并保留数据。再次启动可继续查看工作台中创建的任务。

## 启动失败时

- **提示端口被占用**：检查 5173、8001 和 8002 的占用者。启动器会报错退出，并保留原进程。在 PowerShell 中运行：

  ```powershell
  Get-NetTCPConnection -State Listen |
    Where-Object { $_.LocalPort -in 5173,8001,8002 } |
    Select-Object LocalPort, OwningProcess
  ```

- **依赖下载失败**：检查错误信息中对应的 Python 或 npm 下载源，恢复网络后重新双击 `start-all.cmd`。也可单独执行 `.\setup-all.cmd` 预装依赖。
- **某个服务退出或超时**：查看启动器指出的日志。例如 `Get-Content .\_runtime\workbench\logs\api.err.log -Tail 40`。处理后重新启动。已经运行的工作台可先用 `stop-all.cmd` 关闭。
- **页面能打开，但任务列表加载失败**：打开 <http://127.0.0.1:5173/health>。该地址通过前端代理访问平台，正常时 JSON 中的 `status` 为 `ok`。仅首页返回 200 无法验证代理链路。

## 公开测试材料

- `secmind/examples/safe_app.py`、`secmind/examples/vulnerable_app.py` 可作为上传样例，用于比较静态审计结果。
- `an/tests/`、`an/frontend/tests/`、`secmind/tests/` 保留测试代码和固定输入。契约快照、预期值和合成样本用于断言。
- `secmind/evaluation/cases.json` 保存测试题定义，`tool-calibration/fixtures*/` 保存静态扫描正反例。凭据检测样例中的模拟字符串用于测试扫描规则。
- 依赖历史发布产物、外部服务或私有评测数据的集成测试需要相应条件。

在套件根目录运行离线测试示例：

```powershell
npm.cmd --prefix an/frontend test
uv run --project an --python 3.13 --extra dev --extra qdrant pytest an/tests/test_tools.py an/tests/test_ledger.py -q
uv run --project secmind --python 3.13 --extra dev --extra full pytest secmind/tests/test_memory_curator.py secmind/tests/test_context_manager.py -q
```
