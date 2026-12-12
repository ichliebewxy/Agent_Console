# Docker 命令隔离验收

会话设置中的 `sandbox` 适合运行短时、非交互式的程序和测试。选择托管会话并清空本地工作目录，再启用 Docker 隔离。把待测脚本用文件工具写入会话后，可让 Agent 执行 `python probe.py`。如果启用了本地工具审批，请在界面中核对命令后批准。示例脚本如下。

```python
import os
from pathlib import Path

print(os.getuid(), os.getcwd())
Path("temporary.txt").write_text("sandbox")
```

应看到 `65534 /work`，结束后会话里仍有 `probe.py`，没有 `temporary.txt`。每条命令单独创建容器，重试时重新读取当前工作区。需要交付的文件应通过文件工具明确写入，然后单独验证。

## 复现自动验收

在已安装项目依赖和 Docker CLI 的开发机上启用 Linux 容器。先检查本地镜像，缺失时在开发机执行一次 `docker pull python:3.12-alpine`。运行时只使用本机引擎和已缓存镜像，Docker 不可用或镜像缺失时直接返回错误，不会回退到宿主机执行。

在项目根目录的 PowerShell 中运行以下命令。`evals/check.py` 会在临时目录执行后端测试。未传入 `--docker` 时会跳过两条真实 Docker 用例。

```powershell
docker image inspect python:3.12-alpine --format '{{index .RepoDigests 0}}'
.\.venv\Scripts\python.exe -B evals/check.py --all --docker
docker ps --all --filter 'name=agent-console-sandbox-' --format '{{.Names}}'
```

[回归用例](../backend/tests/test_sandbox_runtime.py) 从 `bash.ainvoke` 和验收入口 `run_checks` 调用[隔离执行器](../backend/sandbox_runtime.py)。2026-12-12 在 Docker Desktop 的 Linux 引擎 29.8.0 上运行了 10 条沙箱用例，全部通过。镜像为 `python@sha256:bc21b0346f531d55bcf3759f1f03df668fa0f0ba6bb1f5fa50f395f9dd680ea7`。

| 观察项 | 实际结果 |
| --- | --- |
| 容器身份与网络 | UID 65534，仅有回环接口，生效的 Linux capabilities 为 0，NoNewPrivs 为 1，根文件系统只读 |
| 会话边界 | 容器读到当前输入，拿不到测试环境变量、Docker 套接字或交互式标准输入。覆盖输入和新增文件均未回写 |
| 验收可信度 | 进程打印伪造的成功标记并退出 7，验收记录退出码 7，判定失败 |
| 超时和输出 | 睡眠 30 秒的程序在 1 秒运行预算下超时。200,000 字节输出在 64 字节测试上限处截断并注明。结束后未发现遗留测试容器 |
| 策略与重试 | 模拟缺少 Docker、创建失败、审批缺失、请求取消和工作流重试。确认失败时不会启动宿主 shell，取消时只清理本次容器，重试不沿用旧输出 |

## 实现范围与限制

- `bash` 和 `test_exit_code` 共用命令审查、审批和运行入口。外部 MCP 工具在此模式下禁用。模型调用、检索和文件工具仍由后端处理，整套 Agent 仍可能访问网络和持久化数据。
- 只传当前托管会话或步骤暂存区的内存 tar 快照，拒绝所选本地项目、链接和特殊文件。输入上限为 512 个目录项、8 MiB 文件内容、单个相对路径 1024 字节。隐藏项、运行历史、部分缓存及常见凭证文件会被排除。文件名过滤无法识别普通文本中的密钥。命令和输出可能进入审计记录、模型上下文或界面，请勿放入敏感信息。
- 执行参数用 POSIX 引号拆分，作为参数数组传递。容器内固定脚本完成解包后关闭标准输入。无宿主路径挂载，不向容器传递宿主环境。客户端使用独立临时配置，以避免继承 [Docker CLI 代理设置](https://docs.docker.com/engine/cli/proxy/)。仅连接 Windows 本机 `docker_engine` 命名管道或 Linux 的 `/var/run/docker.sock`。
- [容器运行限制](https://docs.docker.com/reference/cli/docker/container/run/)包括 1 CPU、192 MiB 内存、64 个进程、每进程 256 个文件描述符，禁用特权提升、删除所有 capabilities。[none 网络](https://docs.docker.com/engine/network/drivers/none/)仍保留回环接口。工作区和临时目录分别使用 32 MiB、16 MiB 的 [tmpfs](https://docs.docker.com/engine/storage/tmpfs/)，生命周期随容器结束。tmpfs 可能使用交换区，不保证数据物理擦除。
- 命令运行时间取 `LOCAL_RUN_TIMEOUT` 和 120 秒中的较小值，容器内另有延迟 2 秒的兜底超时。创建、清理另计时间。标准输出与错误输出各保留至多 `min(LOCAL_RUN_OUTPUT_MAX_CHARS, 65536)` **字节**，再按 UTF-8 解码。所有输出都应作为不可信文本处理。
- 镜像由管理员通过 `AGENT_SANDBOX_IMAGE` 设置，需信任其内容，包含 `/bin/sh`、`tar`、支持 `-s KILL` 的 `timeout` 及目标程序。需要稳定复现时可指定上面的镜像摘要。容器共享 Linux 内核，后端仍拥有调用 Docker 引擎的权限。该模式仅用于受信任开发机上的命令隔离，不提供多租户安全保证。
- 正常退出使用 `--rm`，超时、取消或启动异常时按本次容器标识执行强制清理。引擎失联、断电或后端被强行终止可能导致残留。恢复后先按上面的命名前缀检查，再核对具体容器的归属后单独清理。
