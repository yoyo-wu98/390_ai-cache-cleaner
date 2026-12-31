<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg">
    <img src="assets/hero-light.svg" width="100%" alt="Prune · AI 空间修剪 — 在本机审计 AI 编程工具的缓存、旧版产物与会话">
  </picture>
</p>

<p align="center">点开一个方块，看看谁占了空间、哪些文件可以回收、哪些需要留下。</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#preview">界面预览</a> ·
  <a href="#核心能力">核心能力</a> ·
  <a href="#产物与会话-review">产物与会话 Review</a> ·
  <a href="#agent-与-mcp">Agent 与 MCP</a> ·
  <a href="#安全设计">安全设计</a>
</p>

<p align="center">
  <a name="preview"></a>
  <img src="assets/demo.gif" width="100%" alt="Prune 从深色 BLOCK 缩放到 ASCII 树图，审计目录、授权查看会话摘要，再切换浅色主题">
  <br>
  <sub>本机演示 · 使用隔离的模拟目录和合成对话，未执行清理。</sub>
</p>

<table>
  <tr>
    <td width="50%">
      <a href="assets/preview-ascii.png"><img src="assets/preview-ascii.png" width="100%" alt="按工具折叠的 ASCII 树图，逐行对照可清理量与总占用"></a>
      <br><code>01 / ASCII 交互树图</code>
    </td>
    <td width="50%">
      <a href="assets/preview-light.png"><img src="assets/preview-light.png" width="100%" alt="浅色 BLOCK 块图，用面积和纹理区分空间占用与优先级"></a>
      <br><code>02 / 建筑制图纸浅色主题</code>
    </td>
  </tr>
  <tr>
    <td colspan="2">
      <a href="assets/preview-sessions.png"><img src="assets/preview-sessions.png" width="100%" alt="授权后展开 Antigravity 会话，对照脱敏摘要、最终成果与中间产物"></a>
      <br><code>03 / 跨会话产物与脱敏 Review</code>
    </td>
  </tr>
</table>

## 核心能力

```text
Prune
  ├─ 01  Rules       193 条内置规则，定位缓存、日志、模型与产物
  ├─ 02  Directory   指定输出目录，找出同族旧版、备份与中间产物
  └─ 03  Sessions    按会话区分成果与草稿，授权后才做跨会话脱敏 Review

  Scan → Inspect / Review → Plan & Confirm → Trash
```

**BLOCK 看分布，ASCII 核对明细。** 点击组名放大或折叠，按 <kbd>/</kbd> 搜索。切换「总占用 / 可清理」，就能看出时间条件和保留规则排除了多少内容。勾选项不会随筛选消失，确认前留意「含筛选外」。

## 快速开始

**Python 3.10+** · 浏览器、CLI 和 MCP 只需标准库。在仓库根目录任选一条，依次为本机界面、隔离演示和只读报告。

**macOS / Linux**

```sh
python3 app.py --browser
python3 tools/preview.py
python3 app.py --report
```

**Windows · PowerShell**

```powershell
python app.py --browser
python tools/preview.py
python app.py --report
```

演示会在终端打印 `ai-outputs` 路径，可粘贴到「目录审计」。按 <kbd>Ctrl</kbd> + <kbd>C</kbd> 退出并移除临时目录。日常使用可直接运行 `app.py` 或双击 `启动.bat`：已安装可选的 `pywebview` 时打开桌面窗口，否则使用浏览器。

## 产物与会话 Review

**目录审计。** 进入「产物审计」，指定一个输出目录。若 `report_v1.md` 旁标明 → `report_v2.md`，先打开新版核实内容，再勾选旧版。整目录按一项计算，默认不勾选。

**全部会话产物。** 列表只看元数据。可以直接核对草稿和最终成果，无需读取聊天记录。要了解上下文，先勾选会话，再点「授权并 Review 聊天记录」；未勾选时，范围是当前筛选下所有可访问会话。

展开会话即可对照首条需求、最近回复、脱敏次数和文件明细。**阅读授权不等于清理授权。** Web 端需二次确认，且仅回收所选会话的中间产物。

**评审引擎。** 默认「规则初筛」完全离线。点「扫描可用 AI」可查看本地模型、已配置的 API 和已安装的 CLI；扫描不发送会话。选择 AI 后，须另外勾选同意发送脱敏摘要。Web 输入的密钥仅用于本次请求，不保存。AI 失败时保留规则评分。

## Agent 与 MCP

加载 [skills/ai-cache-cleaner/SKILL.md](skills/ai-cache-cleaner/SKILL.md)，或在 MCP 客户端添加以下配置。工作目录不在仓库根目录时，把 `app.py` 换成绝对路径；Windows 可将 `python3` 换成 `python`。

```json
{
  "mcpServers": {
    "prune": { "command": "python3", "args": ["app.py", "--mcp"] }
  }
}
```

将 `./ai-outputs` 换成实际输出目录。体验演示时保持服务运行，另开终端使用它打印的绝对路径。

```sh
python3 app.py --describe
python3 app.py --format agent-md --fast
python3 app.py --artifacts ./ai-outputs --age 7 --format agent-md
```

跨会话 Review 先用 `--sessions --review` 核对待授权范围。**仅在明确同意后**，将 `KEY` 换成获准的会话键：

```sh
python3 app.py --sessions --review --read-transcripts --session-key KEY --format agent-md
```

可选 AI 语义评审：先查可用引擎，再对已获读取授权的会话核对发送目标。以下以已安装模型的 Ollama 为例。第二条命令未授权发送，返回 `ai_consent_required`（退出码 3）；展示 `ai_target`、会话清单和 `ai_consent_prompt`，仅在另获明确同意后对同一目标和范围追加 `--ai-consent-send`。

```sh
python3 app.py --ai-backends --format agent-md
python3 app.py --sessions --review --session-key KEY --read-transcripts --ai-provider ollama --format agent
```

- `--ai-provider none` 为默认值；`auto` 优先选有模型的 Ollama / LM Studio，再选已配置的 API、已安装的 AI CLI。指定本地服务用 `ollama`、`lmstudio`；指定 CLI 用 `claude`、`codex`、`gemini`、`kimi`、`dsh`。本机 CLI 也可能联网；脱敏摘要仍可能含业务信息。
- 内置 API：`deepseek`、`openai`、`moonshot`、`gemini_api` 对应 `DEEPSEEK_API_KEY`、`OPENAI_API_KEY`、`MOONSHOT_API_KEY`、`GEMINI_API_KEY`。自定义 OpenAI 兼容接口用 `--ai-provider api`，通过 `PRUNE_AI_BASE_URL`、`PRUNE_AI_MODEL`、`PRUNE_AI_API_KEY` 配置。可用 `--ai-base-url`、`--ai-model` 指定地址和模型。CLI 和 MCP 不接受密钥参数。
- 环境密钥只用于默认或已配置的同源接口（协议、主机、端口相同）。**自定义接口请配套设置 `PRUNE_AI_BASE_URL`**；若未设置，`PRUNE_AI_API_KEY` 将用于显式指定的自定义地址，务必先核对目标。

## 安全设计

1. **优先回收。** 回收失败绝不静默改为永久删除；清空回收站或废纸篓后才释放空间。
2. **不穿越链接。** 不跟随符号链接或目录联接，不沿链接处理目标内容。
3. **复核新版。** 回收同族旧版前再次核验保留版本，缺失或变化就拦截。
4. **先授权，再读取。** 跨会话读取需明确同意，识别出的常见密钥自动替换为 `[REDACTED]`。
5. **逐次确认。** Agent 清理统一走一次性 `plan_id + confirm_token`；缓存和会话计划检测到相关软件运行时默认阻断。

---

<details>
<summary><strong>完整识别清单（28 类 AI 工具 · 193 条规则）</strong></summary>

| 工具或类别 | `--tool` | 规则 | 主要识别内容 |
| --- | --- | ---: | --- |
| Claude Code | `claude_code` | 14 | 会话、文件与 Shell 快照、MCP 日志、下载、计划、旧版本 |
| Claude 桌面版 | `claude_desktop` | 9 | 浏览器缓存、Cowork 镜像、沙盒缓存、安装包 |
| Codex | `codex` | 15 | 会话与归档、快照、建议、迁移、听写、附件、工作树、旧运行环境 |
| ChatGPT 桌面版 | `chatgpt` | 1 | Windows 应用包内的浏览器缓存 |
| Cursor | `cursor` | 8 | 编辑器缓存、历史、扩展和插件任务 |
| Windsurf | `windsurf` | 8 | 同上 |
| Trae / Trae CN / TRAE SOLO | `trae` | 34 | 四套编辑器目录、系统缓存与 Agent 回退快照 |
| DeepSeek Harness (DSH) | `dsh` | 6 | 运行缓存、日志、崩溃、旧运行环境、会话附件与会话记录 |
| Kimi | `kimi` | 5 | 桌面版/Kimi Code/WebBridge 缓存、更新缓存、日志、崩溃与会话 |
| WorkBuddy | `workbuddy` | 5 | WorkBuddy/CodeBuddy 缓存、日志、崩溃、临时与会话（不碰 `~/WorkBuddy`） |
| 豆包 Work | `doubao_work` | 5 | 豆包 Work 与桌面版缓存、日志、崩溃、临时与会话 |
| Kiro | `kiro` | 8 | 编辑器缓存、历史、扩展和插件任务 |
| Qoder | `qoder` | 8 | 同上 |
| Antigravity | `antigravity` | 14 | 编辑器、会话草稿、修订、临时媒体、操作录像 |
| Gemini CLI | `gemini` | 1 | 项目临时数据 |
| VS Code | `vscode` | 8 | 编辑器缓存、历史、扩展和插件任务 |
| Zed | `zed` | 2 | 编辑器缓存、日志 |
| Cherry Studio | `cherry_studio` | 2 | 浏览器缓存、日志 |
| Chatbox | `chatbox` | 2 | 浏览器缓存、日志 |
| GitHub Copilot | `copilot` | 2 | CLI 会话、日志 |
| OpenCode | `opencode` | 4 | 代码快照、日志、桌面缓存、自动安装的依赖 |
| 其他 AI 工具 | `other_ai` | 5 | Continue 索引与会话、Aider 缓存、Qwen Code 临时数据 |
| Ollama | `ollama` | 5 | 本地模型、日志、更新与界面缓存 |
| LM Studio | `lmstudio` | 3 | 本地模型、服务日志、浏览器缓存 |
| 模型缓存 | `model_hub` | 7 | Hugging Face、PyTorch、ModelScope、Triton、vLLM、MLX 等 |
| MCP / 依赖缓存 | `dev_cache` | 11 | npx、npm、uv、pip、pnpm、bun、conda、浏览器旧版等 |
| 崩溃转储 | `system` | 1 | AI 应用崩溃转储 |
| 未识别目录 | `unknown` | 0 | 按目录名与大小动态发现，仅展示 |

[规则源表](aicleaner/rules.py) 中，1 级为可再生缓存等安全项，2 级含旧版本与回退快照，3 级含模型、工作树及会话。**4 级保留项和 5 级未识别项只展示。** 首次扫描只预选可清理的 1 级项。

**内置产物规则** · 在「按类型 → 中间与旧版产物」查看。

| 工具 | 规则 ID · 默认天数 | 边界 |
| --- | --- | --- |
| Antigravity | `ag_brain_sys` 7、`ag_brain_scratch` 14、`ag_artifact_revs` 7 | 仅会话内日志、草稿、证据和数字修订；保留主文档，不碰顶层 scratch 项目 |
| Codex | `cx_intermediate` 14、`cx_artifacts` 30、`cx_plans` 30 | 建议、迁移、听写、可视化、附件和计划，重要内容先另存 |
| Claude Code | `cc_downloads` 14、`cc_plans` 30 | 下载残留与计划草稿 |
| DeepSeek Harness | `dsh_attachments` 30 | 会话附件，先确认无需留存 |

**会话关联**

- Antigravity 识别 `brain/<ID>`；Claude Code 按项目和会话 ID 关联历史与待办；Codex 只关联能唯一匹配的差异与 Shell 快照。
- DSH 识别 `~/.dsh/sessions` 下的会话，支持 `.jsonl.zstd` 压缩记录。
- Kimi 识别 `~/.kimi-code/sessions` 和 `~/.kimi/sessions` 下的会话，支持会话目录和 `agents/<代理>` 下的 `wire.jsonl`。
- WorkBuddy / CodeBuddy 和豆包 Work 支持平铺的会话文件，也支持按会话 ID 或「项目 / 会话 ID」组织的目录。
- TRAE SOLO / TRAE SOLO CN 等编辑器内的 Cline、Roo Code、Kilo Code 按扩展和任务 ID 关联检查点。

</details>

<details>
<summary><strong>完整 CLI 参数、筛选与退出码参考</strong></summary>

| 入口 | 参数及行为 |
| --- | --- |
| 启动 | `-h` / `--help`、`--version`；`--browser` 用浏览器，`--serve` 只开本地服务，`--port 0` 自动选端口 |
| 隔离 | `--fake-root DIR` 或 `AICLEAN_FAKE_ROOT` 把用户目录映射到 `DIR/home`、回收站映射到 `DIR/Trash`。默认模拟 Windows 布局，`AICLEAN_FAKE_PLATFORM` 可设为 `windows`、`macos`、`linux` |
| 输出 | `--report` 文本报告，`--json` 保留原报告结构；`--format` 选 `text`、`json`、`agent`（结构化 JSON）、`agent-md`；`--describe` 输出接口清单，`--mcp` 走 stdio |
| 过滤 | `--tool KEY`、`--priority 1…5`、`--rule ID[:DAYS]` 可重复，同类取并集、不同类取交集；`--exclude-tool`、`--exclude-rule` 排除例外 |
| 检视 | `--inspect ID` 给出影响与精确预览；`--fast` 跳过未识别目录；`--min-size` 按总量筛选，支持字节或 KB、MB、GB、TB |
| 展示 | `--verbose` 展开 Agent 样本；`--limit` 默认 Agent 20、目录和会话各 30、Review 15，0 不限。展示上限不限制清理范围 |
| 缓存 | `--clean` 默认仅预览，可显式加 `--dry-run`。未指定规则或级别时只选 1 级。时间阈值依次取规则后缀、`--age DAYS`、规则默认值；0 不限 |
| 目录 | `--artifacts DIR`，`--kind` 可选 `old_version`、`backup`、`intermediate`；重复 `--select REL_PATH` 精选扫描返回的相对路径 |
| 会话 | `--sessions` 只列元数据，`--age` 为最少未活动天数；`--review` 评估重要性，按 `--session-key KEY` 精选，可重复；`--read-transcripts` 仅授权本次读取 |
| 会话范围 | `--current-session ID` 或 `AICLEAN_CURRENT_SESSION` 只能填真实当前 ID。计划默认 `--scope intermediates`；仅经明确要求才用包含聊天记录的 `--scope all` |
| 计划 | `--save-plan` 保存一次性计划；`--mode recycle` 默认回收，`--mode delete` 永久删除，须另行明确授权 |
| 执行 | 确认后才用 `--apply PLAN_ID --confirm TOKEN`。先退出目标软件；`--allow-running` 仅在单独授权后用于计划执行 |

**只预览，不执行：**

```sh
python3 app.py --inspect cx_logs --age 30 --format agent-md
python3 app.py --clean --rule cx_logs:30 --save-plan --format agent
python3 app.py --artifacts ./ai-outputs --select report_v1.md --save-plan --format agent
python3 app.py --sessions --session-key KEY --save-plan --format agent
```

- **目录**默认向下 6 层、至少 7 天，日志至少 3 天，补丁至少 7 天。拒绝系统目录、主目录和链接根，跳过版本库元数据、依赖和虚拟环境。`--kind` 可重复；保存计划不允许非零 `--limit`。**省略 `--select` 会纳入全部匹配项。** 自定义目录无法推断写入进程，请先停止写入。
- **会话**遇 `consent_required`，先展示 `pending_consent_sessions` 和 `consent_prompt`，只对同意的范围重试。遇 `permission_required`，按 `grant_hint` 核实系统权限。大文件取首尾各 128 KiB；Zstandard 压缩日志只抽样头部，缺少 `compression.zstd` 时按元数据评估。摘要和报告仍可能包含项目名、用户路径或业务信息。
- **会话计划**必须指定键，不接受列表过滤条件。两种范围都保护最终成果、记忆、受保护文件和 Codex 数据库。权限与评分均不替代清理确认。
- **执行边界**：计划有效期 30 分钟，仅消费一次；执行前重算目标，变化时按计划类型拒绝执行或拦截对应项。兼容入口 `--clean --yes` 与 Web 内置规则弹窗为直接确认，不使用计划令牌。回执中 `trashed_bytes` 与 `freed_bytes` 分别表示移入回收站和实际释放量。

**退出码** · `0` 成功 · `1` 部分失败或拦截 · `2` 参数错误 · `3` 需授权、计划无效或过期、运行阻断或系统操作失败。

</details>

<details>
<summary><strong>跨平台适配、MCP 11 工具清单与测试打包</strong></summary>

| 平台 | 识别位置 | 默认去向 | 进程 / 打开位置 |
| --- | --- | --- | --- |
| Windows | 用户目录、AppData、应用沙盒 | 系统回收站 | tasklist / 资源管理器 |
| macOS | 用户目录、Library 下的 Application Support、Caches、Logs | 废纸篓 | ps / Finder |
| Linux | 用户目录、XDG 配置和缓存 | FreeDesktop 回收站 | ps / xdg-open |

**MCP Stdio** · `python3 app.py --mcp`，标准输出只写协议结果。

| 范围 | 工具 |
| --- | --- |
| 缓存 | `scan_ai_caches` · `inspect_cache_rule` · `plan_cache_clean` |
| 目录 | `scan_stale_artifacts` · `plan_artifact_clean` |
| 会话 | `list_all_sessions` · `detect_ai_reviewers` · `review_session_transcripts` · `plan_session_clean` |
| 复查与执行 | `check_running_ai_tools` · `apply_cache_clean` |

目录计划用 `rel_paths`，会话计划用 `session_keys`。跨会话读取先请求授权，再传 `consent_read_transcripts: true`。可选 `ai_provider`、`ai_model`、`ai_base_url`，仅在另获发送授权后传 `consent_send_to_ai: true`。三类计划均须展示范围、体积和风险，获得明确确认后才能执行。

**本地 HTTP** · 只监听 `127.0.0.1`。目录审计 `/api/artifacts/{scan,clean}` 与会话审计 `/api/sessions/{list,review,clean}` 均使用 POST，校验 Host、X-Token 并共享忙锁。`GET /api/sessions/ai-backends` 同样校验 Host、X-Token。Web Review 缺少读取或所需的 AI 发送授权返回 403。导出文件为 `prune-report.md`、`prune-report.json`；复制 ASCII 报告保留当前筛选与勾选，不包含本机路径。

**开发验证** · Python 测试使用临时目录与回环 HTTP，不需要真实用户数据。

```sh
python3 -W default -m unittest discover -s tests -v
node --check web/app.js
git diff --check
git diff --check main..HEAD
```

Windows 下用 `build.bat` 安装打包工具 PyInstaller 和可选桌面组件 pywebview，生成 `dist\Prune.exe`。Python 包名仍为 `aicleaner`，入口仍为 `app.py`。

</details>

---

<p align="center"><sub>Prune · AI 空间修剪　/　开源项目 · 欢迎提交规则与测试　/　v2.0.0</sub></p>
