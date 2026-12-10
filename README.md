# ai-lead-codex

一套面向分层模型协作（Tiered Delegation）的 Agent Skills：**把更强、更贵的前沿模型用在刀刃上，把重体力执行交给性价比更高的 Codex**。

- **前沿模型作为 `ai-lead`**：负责与用户对齐需求、架构与边界设计、任务拆解、并发编排，以及最终的 diff 审核与质量验收。
- **Codex 作为 `codex-worker`**：承接高 token 消耗的后端/核心实现、重构、编译测试循环、高噪声代码调研与独立评审，避免把冗长的执行细节塞进主控上下文。

---

## 包含内容

| 组件 | 路径 | 说明 |
| :--- | :--- | :--- |
| **`ai-lead`** | [`skills/ai-lead/SKILL.md`](skills/ai-lead/SKILL.md) | 主控开发模式：定义主控与 worker 的职责边界、单回合最多 8 路并行派发、后台异步执行，以及针对 Codex 防御性编码习惯的验收规范。 |
| **`codex-worker`** | [`skills/codex-worker/SKILL.md`](skills/codex-worker/SKILL.md) | Codex 执行器：通过 Python 脚本调用 Codex CLI（`start` / `reply` / `quota` / `codex_review.py`），支持持久化线程、只读/可写沙箱控制、双超时机制与进程树清理。 |
| **可选 Codex 规则** | [`rules/codex-avoid-speculative-defenses.md`](rules/codex-avoid-speculative-defenses.md) | 约束 Codex 在代码编写与评审中减少过度防御性代码和臆测式挑刺。 |

---

## 目录结构

```text
ai-lead-codex/
├── README.md
├── rules/
│   └── codex-avoid-speculative-defenses.md
└── skills/
    ├── ai-lead/
    │   └── SKILL.md
    └── codex-worker/
        ├── SKILL.md
        ├── config.json
        ├── references/
        │   ├── adversarial.prompt.md
        │   ├── doc.prompt.md
        │   ├── focus.prompt.md
        │   └── turn-schema.json
        └── scripts/
            ├── codex_worker.py
            ├── codex_review.py
            ├── process_tree.py
            └── test_*.py
```

---

## 环境要求

- **Python 3.10+**（Windows 下请确保 `python --version` 指向真实 Python，而非 Windows Store 空别名）
- **Codex CLI**（已完成 `codex login`，或已在 `~/.codex/config.toml` 配置好可用的模型网关）
- **Git**（使用 `codex_review.py` 进行 diff 评审时需要）

---

## 安装与使用

### 在 Antigravity 中安装

`ai-lead` 依赖 `codex-worker`，请将两个目录**一起**复制到 Antigravity 的技能目录：

- **全局安装**（所有项目生效）：复制到 `~/.gemini/config/skills/`
- **项目级安装**（仅当前仓库生效）：复制到 `<project>/.agents/skills/`

复制完成后重启 Antigravity（或新开对话），即可启用 `ai-lead` 与 `codex-worker`。

### 在 Claude Code 中安装

将 `skills/ai-lead` 与 `skills/codex-worker` **一起**复制到 Claude Code 的技能目录：

- **全局安装**（所有项目生效）：复制到 `~/.claude/skills/`（Windows 为 `%USERPROFILE%\.claude\skills\`）
- **项目级安装**（仅当前仓库生效）：复制到 `<project>/.claude/skills/`

复制完成后重启 Claude Code（或新开会话），即可按描述自动触发，或直接输入 `/ai-lead`、`/codex-worker` 手动调用。

### 在 Codex 中安装

将 `skills/ai-lead` 与 `skills/codex-worker` **一起**复制到 Codex 的技能目录：

- **全局安装**（所有项目生效）：复制到 `~/.agents/skills/`（通用标准路径）或 `~/.codex/skills/`（受 `CODEX_HOME` 环境变量控制）
- **项目级安装**（仅当前仓库生效）：复制到 `<project>/.agents/skills/` 或 `<project>/.codex/skills/`

复制完成后重启 Codex（或新开会话），即可按描述自动加载，或在对话中通过 `$ai-lead`、`$codex-worker` 手动触发。

> **可选规则**：如需约束 Codex 减少过度防御性编码与臆测式评审，可将 [`rules/codex-avoid-speculative-defenses.md`](rules/codex-avoid-speculative-defenses.md) 的正文内容合并到全局 `~/.codex/AGENTS.md` 或项目根目录的 `AGENTS.md` 中。

### 其他支持 `SKILL.md` 的 Agent 客户端

将 `skills/ai-lead` 与 `skills/codex-worker` 复制到对应客户端的 skills 发现目录即可。

### 模型档位与缓存说明

- `codex-worker` 支持通过 `--tier`（`mid` / `high` / `max`）按配额档位自动选择模型与推理强度，也支持显式传入 `--model` 和 `--effort`。
- 查看或切换全局配额模式（`save` / `normal` / `burn`）：
  ```sh
  python skills/codex-worker/scripts/codex_worker.py quota
  ```
- 如果使用 `--tier` 时提示缺少 `~/.codex/models_cache.json`，可先刷新模型目录：
  ```sh
  python skills/codex-worker/scripts/codex_review.py models --refresh
  ```
  > 若使用自定义网关导致 `models --refresh` 未自动落盘缓存，可将 `codex debug models` 的 JSON 输出直接保存为 `~/.codex/models_cache.json`，或改用显式 `--model` / `--effort`。

更多 Bash / PowerShell 调用示例、沙箱参数（默认只读，需修改文件时加 `--write`）和超时配置，见 [`skills/codex-worker/SKILL.md`](skills/codex-worker/SKILL.md)。

---

## 离线测试

在仓库根目录运行离线单元测试（无需登录 Codex，也不触发任何模型调用）：

```sh
python -m unittest discover -s skills/codex-worker/scripts -p "test_*.py"
```
