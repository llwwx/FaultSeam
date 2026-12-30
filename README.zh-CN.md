<div align="center">

[English](README.md) · **简体中文** · [CI](https://github.com/llwwx/FaultSeam/actions/workflows/ci.yml) · [许可](LICENSE)

</div>

<p align="center"><img src="assets/banner.zh-CN.svg" alt="一次扣款在不安全的重试后可能对应两份回执。" width="960"></p>

<h1 align="center">FaultSeam</h1>

<p align="center"><strong>本地进程中断又重试，核对账本里最终留下几次写入。</strong></p>

**一分钟验证多步重试** · 模拟发出回执后、保存检查点前进程中断。在仓库根目录用 Python 3.10+ 运行示例，数据写入临时 SQLite 账本。表格下方会出现这一行。

```bash
python faultseam.py probe --stage after_effect --target send-receipt-108 --expect charge-invoice-108 --expect send-receipt-108 --pretty --no-color -- python examples/agent_tool_harness.py
```

```text
Target "send-receipt-108" @ after_effect: effects=1, checkpoint=no, window=verified
```

退出 `0` 表示恢复后扣款和回执各有一条记录。仅对接可信的本地测试进程与模拟写入端。在命令末尾追加 `--unsafe`，即可复现重复发送回执，退出 `1`。

<p align="center"><img src="assets/badges.zh-CN.svg" width="566" alt="FaultSeam 0.2.1 · Python · 标准库 · Ruff"></p>

[为什么需要 FaultSeam？](#为什么需要-faultseam) · [快速上手](#快速上手) · [解读结果](#解读结果) · [输入、输出与退出码](#输入输出与退出码) · [发布前验证](#发布前验证)

## 为什么需要 FaultSeam？

在具备工具调用能力的 AI Agent 系统中，大多数执行框架都会引入超时重试或步骤检查点（Step Checkpointing）。然而常规的 `try/except` 模拟异常测试往往会漏掉最危险的真实故障窗口：

1. **外部写操作已经生效**（工具调用已完成外部状态变更）；
2. **Worker 进程突然硬崩溃**（如 `SIGKILL`、OOM 强杀、容器驱逐或宿主机断电），Python 的 `finally` 块与上下文管理器均不会执行，本地检查点未能保存；
3. **守护进程拉起新 Worker 恢复执行**，由于未读取到检查点，再次重放同一工具调用。

如果你的执行器未携带幂等保护，或错误地使用了**单次尝试随机 UUID（Attempt ID）**而非**确定性业务操作 ID（Business Operation ID）**，重启后就会静默产生**重复副作用**。FaultSeam 通过真实的操作系统级子进程硬退出与本地原子 SQLite 测试账本，将这一模糊窗口完全隔离并自动化验证。

<p align="center">
  <img src="assets/concept.zh-CN.svg" width="960" alt="在 send-message-42 示例中，只有不安全的重试重复写入了模拟消息。">
</p>

## 快速上手

需要 **Python 3.10+** 和 Git。无需 API 密钥，克隆后直接运行，不必先安装依赖。

```bash
git clone https://github.com/llwwx/FaultSeam.git
cd FaultSeam
python faultseam.py demo --mode idempotent --pretty --no-color
```

终端会显示三个故障接缝均通过（每次运行耗时不同）：

```text
Summary: 3 passed (3 trials ...)
```

运行反例，验证工具能够主动发现问题：

```bash
python faultseam.py demo --pretty --no-color
```

预期退出码 **1**，汇总为 `5 passed, 1 failed`；只有无幂等保护的 `after_effect` 接缝出现 1 次重复副作用。该失败是预设反例，不能当作软件安装失败。

如果希望使用独立命令（可选）:

```bash
python -m pip install .
faultseam demo --mode idempotent
```

交互终端默认展示表格，管道输出或 `--json` 生成结构化 JSON；可在 CI 中依据退出码判定。

<p align="center">
  <img src="assets/demo.zh-CN.svg" width="960" alt="对照演示发现一次重复写入。单独运行幂等模式可通过。">
</p>

图中只运行 `after_effect`。完整演示还会检查 `before_effect` 与 `after_checkpoint`。

## 解读结果

沿着 `send-message-42` 查看两次执行。直接重试时，进程虽正常结束，账本却记录了两笔写入。下面用两个业务标识检查多步示例。

```python
import sys
from faultseam import run_trial

trial = run_trial(
    [sys.executable, "examples/agent_tool_harness.py"],
    "after_effect",
    ["charge-invoice-108", "send-receipt-108"],
    target="send-receipt-108",
)
assert trial["passed"] and trial["window_verified"], trial
```

安装后可将这条命令加入 CI，检查示例是否通过。

```bash
python faultseam.py demo --mode idempotent --json
```

## 输入、输出与退出码

| 项目 | 约束 |
| --- | --- |
| `--expect` | 每个非空业务标识传一次，不得重复。 |
| `--target OP_ID` | 选择一个预期操作，重启前核验它的故障窗口。 |
| `--timeout` | 每个进程的秒数上限，必须为有限正数。 |
| `--json` | 单个阶段的 probe 输出对象，遍历所有阶段或运行 demo 时输出数组。 |

`0` 全部通过 · `1` 至少一项失败 · `2` 参数无效。

## 工作原理

在每一次试验（Trial）中，`faultseam` 都会创建独立的临时 SQLite 账本（`FAULTSEAM_LEDGER`），并启动注入故障的本地 Worker。确认注入后才再次启动 Worker 执行恢复。

| 阶段 | 环境变量状态 | 探针判定契约 |
| :--- | :--- | :--- |
| **1. 故障注入运行** | `FAULTSEAM_STAGE=<seam>` | Worker 必须真实命中所指定的 `crash_at(seam)` 接缝，输出 `FAULTSEAM_INJECTED:<seam>` 证明标记并以 `os._exit(73)` 立即终止。 |
| **2. 干净重启恢复** | 移除 `FAULTSEAM_STAGE` | 启动全新子进程连接**同一个** SQLite 账本，关闭故障注入完成恢复流程，要求退出码为 `0`。 |
| **3. 账本一致性审计** | 父进程核验 | 每个预期业务操作 ID 在 `effects` 表中的提交次数必须**严格等于 1**（零重复写入），且在 `checkpoints` 表中已完成持久化。 |

## 接入你的 Agent 框架

### 1. 编写本地测试适配 Worker

将业务执行器中的外部副作用替换为测试替身 `Ledger.effect(...)`，并在提交前后与检查点前后布设 `crash_at(...)` 接缝（示例保存为 `worker.py`）：

```python
import os
from faultseam import Ledger, crash_at

ledger = Ledger(os.environ["FAULTSEAM_LEDGER"])
op = "ticket-42"  # 稳定的业务操作 ID，切勿使用每次重试重新生成的随机 UUID

if not ledger.completed(op):
    crash_at("before_effect", op)
    ledger.effect(op, idempotent=True)
    crash_at("after_effect", op)
    ledger.checkpoint(op)
    crash_at("after_checkpoint", op)
```

### 2. 扫描单个或全部故障接缝

```bash
# 单独验证最关键的“提交后、检查点保存前”故障接缝
python faultseam.py probe --stage after_effect --expect ticket-42 -- python worker.py

# 一键横扫全部 3 个故障接缝并输出矩阵报告
python faultseam.py probe --stage all --expect ticket-42 -- python worker.py
```

### 3. 多步 Agent 工具调用链示例

仓库内置了完整的多步工具执行示例 [`examples/agent_tool_harness.py`](examples/agent_tool_harness.py)（模拟 `charge-invoice-108` 扣款与 `send-receipt-108` 发送回执两步链路）：

```bash
# 确定性业务键保护：3 个故障接缝全部通过，两步操作均严格执行 1 次
python faultseam.py probe --stage all \
  --expect charge-invoice-108 \
  --expect send-receipt-108 \
  -- python examples/agent_tool_harness.py

# 传入 --unsafe 关闭幂等保护，复现中间崩溃导致的重复扣款诊断报警
python faultseam.py probe --stage all \
  --expect charge-invoice-108 \
  --expect send-receipt-108 \
  -- python examples/agent_tool_harness.py --unsafe
```

### 核验后续操作的故障窗口

用 `--target OP_ID` 选择一个已在 `--expect` 中声明的操作，Python 对应 `run_trial(..., target=op)`。在每个操作的三个位置分别调用 `crash_at("before_effect", op)`、`crash_at("after_effect", op)` 和 `crash_at("after_checkpoint", op)`。不指定目标时仍在该阶段第一次命中时终止。指定后，只有操作标识匹配才能触发，未标注操作的钩子不会通过检查。

首轮进程收到 `FAULTSEAM_TARGET`，注入标记追加经 JSON 编码的操作标识。确认注入后，探针在**重启前**读取账本，记录 `target`、`target_before_resume` 和 `window_verified`。三个阶段依次要求（写入次数，检查点是否保存）为 `(0, false)`、`(1, false)`、`(1, true)`。即使最终次数正确，钩子错位也会判为失败。恢复时移除两个注入变量。不同目标需要分次验证。检查覆盖指定操作和最终账本，无法由此推断其他操作的中间执行顺序。

## 命令行与 JSON 规范

### 参数速查表

| 命令 / 参数 | 说明 |
| :--- | :--- |
| `faultseam demo` | 运行内置 `unsafe` 与 `idempotent` 双模式故障矩阵对比。 |
| `--mode {unsafe,idempotent,both}` | 选择演示模式（默认：`both`）。 |
| `faultseam probe ... -- <cmd>` | 对自定义本地 Worker 命令执行故障接缝探测。 |
| `--stage {all,before_effect,after_effect,after_checkpoint}` | 指定注入位置；`all` 会依次扫描全部三个接缝。 |
| `--expect OP_ID` | 预期收敛的业务操作 ID（多步流程可重复传入多次 `--expect`）。 |
| `--timeout SECONDS` | 单次子进程超时时间（秒，默认：`15`）。 |
| `--format {auto,pretty,json}` | 输出格式控制；也可直接使用 `--pretty` 或 `--json` 快捷参数。 |
| `--no-color` | 禁用 ANSI 终端颜色（同时支持标准 `NO_COLOR=1` 环境变量）。 |

### JSON 报告结构

在 CI 管道或 `--json` 模式下，探针输出如下结构化证据（完整示例见 [`examples/comparison.json`](examples/comparison.json)）：

```json
{
  "mode": "unsafe",
  "stage": "after_effect",
  "passed": false,
  "injected": true,
  "first_exit": 73,
  "resume_exit": 0,
  "before_resume": { "send-message-42": 1 },
  "after_resume": { "send-message-42": 2 },
  "expected": { "send-message-42": 1 },
  "incomplete_checkpoints": [],
  "duplicates": { "send-message-42": 1 },
  "duration_ms": 15.1
}
```

## 适用边界与非目标

FaultSeam 坚持克制、诚实的工程边界声明：

| FaultSeam 覆盖的能力 | 不在 FaultSeam 覆盖范围内的目标 |
| :--- | :--- |
| 绕过 Python `finally` 清理逻辑的真实子进程硬退出（`os._exit(73)`） | 在不接入测试适配器的前提下无侵入劫持任意第三方业务代码 |
| 隔离并验证“副作用已提交但检查点未落盘”的重试模糊窗口 | 提供分布式共识或跨网络端到端 Exactly-Once 保证 |
| 基于 `BEGIN IMMEDIATE` 串行化事务的本地 SQLite 模拟副作用账本 | 验证外部真实商业 API 服务端的幂等实现正确性 |
| 多步顺序工具调用的副作用计数与检查点完整性审计 | 操作系统内核级掉电模拟、文件系统损坏或多线程并发竞态模糊测试 |

> **安全提示：** 请仅在本地可信测试命令与模拟账本（`Ledger`）上运行探针，切勿在探针脚本中直接连接真实的生产支付、邮件或外部线上数据库。

## 常见问题

- **退出码 1：**检查 JSON 中的 `duplicates`、`incomplete_checkpoints` 或 `error`；内置对照的失败是预期行为。
- **没有发生注入：**Worker 必须读取 `FAULTSEAM_LEDGER`。调用 `crash_at(stage, op)` 时，操作标识须与 `--target` 完全相同。只有省略 `--target` 时才能只调用 `crash_at(stage)`。
- **超时：**探针每次子进程运行默认超时 15 秒。可用 `--timeout` 调整，并检查 Worker 是否阻塞。
- **中文终端与二进制日志：**探针捕获任意字节输出并匹配 ASCII 注入标记；用 `--json` 取得机器可读报告。

## 开发与测试

```bash
python -m pip install -e ".[dev]"
ruff check .
mypy faultseam.py examples tests/test_faultseam.py
pytest
```

贡献前请参阅 [贡献指南](CONTRIBUTING.md) 与 [更新日志](CHANGELOG.md)。提交修复时请提供最小本地复现用例和故障接缝。

## 发布前验证

在独立环境中，从干净的仓库根目录运行。完整平台组合见 [CI 配置](.github/workflows/ci.yml)。

```bash
python -m pip install ".[dev]" build "ruff==0.17.8" "mypy==2.5.0"
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
python -m build
python tools/check_release.py dist
```

## 开源许可

本项目采用零条款 BSD 许可证（[Zero-Clause BSD, `0BSD`](LICENSE)）发布。
