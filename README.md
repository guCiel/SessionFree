<div align="center">

# sessionfree

**中文** | [English](./README.en.md)

</div>

跨 Agent 会话历史共享工具：读取本机某个 AI 编码 Agent 的 session 历史，
**原封不动**转换为另一个 Agent 的 session 格式，迁移后在目标 Agent 里加载并
（视 agent 而定）继续使用（resume）这段对话。各目标的续话实测状态见下方表格。

支持 Agent：`hermes` / `dsh` / `codex` / `pi` / `openclaw` / `claude`（Claude Code）

此外还提供**会话沉淀（distill）**：从会话历史里提炼出可复用、值得长期沉淀的
知识（修复 / 命令 / 踩坑 / 决策 / 偏好），存成结构化 JSON，并可渲染或写回
agent 记忆。详见下方「会话沉淀」。

纯 Python 实现，无硬性第三方依赖（读取/写入 dsh 的 zstd 会话时需
`zstandard` 包或系统 `zstd` 命令）。

## 安装

macOS Homebrew 的 Python 有 PEP 668（externally-managed）保护，不能直接
`pip install` 到系统环境，用下面两种方式之一：

```bash
# 方式一：venv（推荐，开发期改代码即时生效）
python3 -m venv ~/.venvs/sessionfree
source ~/.venvs/sessionfree/bin/activate
pip install -e .            # 安装 sfree 命令
pip install zstandard       # 可选：dsh 会话是 zstd 压缩的

# 方式二：pipx（全局命令，无需激活环境）
brew install pipx
pipx ensurepath
pipx install --editable .
```

不安装也可直接使用：

```bash
python3 -m sessionfree.cli <子命令>
```

## 快速上手

```bash
# 1. 查看各 agent 有多少会话
sfree list

# 2. 看某个会话内容
sfree show dsh <session-id>
sfree show hermes <session-id> --md

# 3. 迁移：dsh 的会话 → hermes（一步到位）
sfree migrate dsh <session-id> --to hermes --as-id my_first_import

# 4. 迁移到文件型 agent（claude / codex / pi / dsh / openclaw）
sfree migrate hermes <session-id> --to claude --cwd /path/to/project
sfree migrate pi <session-id> --to codex

# 5. 批量迁移：路径下的会话全部迁移
sfree migrate dsh --all --to hermes --filter-cwd /path/to/project
sfree migrate hermes --all --to claude --filter-cwd /path/to/project --days 30 --max 10 --dry-run
sfree migrate pi --all --to json --out ./exports            # 批量导出明文 JSON

# 6. 导出为明文 JSON（任何 agent 都可以）
sfree convert dsh <session-id> --to json --out ./exports
sfree migrate hermes <session-id> --to json --out ./exports   # 一步导出到目录

# 7. 指定源文件路径（不加 --file 时自动用默认位置）
sfree migrate dsh --file /path/to/session.v3.jsonl.zstd --to hermes
sfree convert pi --file /path/to/session.jsonl --to json --out ./exports
sfree migrate hermes <session-id> --file /path/to/state.db --to claude   # hermes 是数据库，仍需会话 id
```

导出的是 `sessionfree.json.v1` 格式：UTF-8、pretty-printed、无损，
包含每条消息的内容块、工具调用、时间戳、模型与 token 统计，可直接阅读、
存档或喂给其他工具（如 `sfree import json ./exports --out ./dir` 可复制到任意目录）。

迁移完成后，在目标 agent 里 resume 即可。各目标的续话入口与**实测状态**：

| 目标 | 继续方式 | 实测状态 |
|---|---|---|
| dsh | `dsh` 工作区会话列表 | ✅ 迁移 + 续话端到端跑通 |
| hermes | `hermes` 会话列表（或 `hermes --resume <id>`） | ✅ 迁移 + 续话端到端跑通 |
| codex | `codex exec resume <id> "..."`（非交互）或 `codex resume` | ✅ 会话被加载并进入续话；续话需 codex 有有效 API key |
| pi | `pi --continue` / `pi -p -c` | ✅ 会话被加载；续话需 pi 对应 provider 已登录 |
| claude | `claude --resume` | ⚠️ 会话文件已生成且格式正确，但 `claude --resume` 暂未识别迁入的会话（会话发现机制待适配） |
| openclaw | 需先 `openclaw doctor --fix` 把 legacy 文件导入 SQLite | 未实测续话 |

> 续话测试结论：**dsh、hermes 已真实验证可续话**（迁移的历史 + 新一轮对话，模型正常回复）。**codex、pi 的会话能被目标 agent 正确加载并进入续话流程**，只是未配置各自的 API key / 登录而没走完 LLM——属环境问题，非迁移缺陷。**claude 续话入口暂未打通**，待适配其会话发现机制。

> ⚠️ **迁移到 dsh 前请先关闭正在运行的 dsh**。dsh 运行时在内存里维护会话事件的 seq 计数器；此时从外部覆盖它的 session 文件，dsh 下一轮会 flush 出 seq 不连续的日志，导致 `corrupt session log: seq gap`。sfree 已内置检测：发现 3080 端口有 dsh 在监听会拒绝写入。正确流程：**关闭 dsh → sfree migrate → 重新打开 dsh**。

## 命令

```
sfree list [agent] [--days N]                 # 列出会话（可只看 N 天内的）
sfree show <agent> <session-id> [--json|--md] # 查看会话内容
sfree convert <src> <session-id> --to <dst> [--out DIR]
sfree import <dst> <artifact-dir> [--dry-run]
sfree migrate <src> <session-id> --to <dst>   # convert + import 一步完成
sfree distill <agent> [<session-id>|--all] [--llm]  # 从会话历史提炼可复用知识
sfree render <agent> [--store PATH] [--out FILE]    # 渲染成知识块
sfree land hermes [--write]                   # 落进 hermes 记忆（默认预览）
```

`--to` 目标除 6 个 agent 外，还支持 `json`：把任意 agent 的会话导出为
明文 JSON（`sessionfree.json.v1`，无损、UTF-8、pretty-printed）。

通用选项：

- `--file <path>` 指定源会话文件路径，跳过默认位置扫描（dsh 的 `.zstd`、pi/claude/codex 的 `.jsonl`、hermes 的 `state.db` 均可；hermes 是整库文件，仍需 `session-id`）
- `--as-id <id>` 指定新会话 ID（默认随机 UUID；批量时自动忽略）
- `--cwd <dir>` 覆盖工作目录（hermes 会话不记录 cwd，迁移到文件型 agent 时常需要）
- `--title <t>` 覆盖标题
- `--model <m>` 覆盖模型名
- `--dry-run` 只打印将要写入的位置，不实际写入
- `--agent <id>` openclaw 目标 agent id（默认 `main`）
- `--include-plugin-messages` dsh 源：保留每轮注入的运行时上下文（sandbox/approval 策略）消息

批量选项（配合 `--all`）：

- `--filter-cwd <path>` 只迁移 cwd 以该路径开头的会话（hermes 会话无 cwd 时需配合 `--cwd` 目标设置）
- `--days N` 只迁移最近 N 天内更新的会话
- `--max N` 最多迁移 N 个
- `--out DIR` json 目标：批量明文导出的输出目录

批量迁移会逐会话转换、一次性安装到目标（hermes 走一次官方批量导入，
文件型 agent 一次写入全部文件），单个失败不影响其他会话，结尾汇总报告。

## 会话沉淀(distill)

除了把会话在 agent 之间搬运,sessionfree 还能从会话历史里**提炼出可复用、值得长期沉淀的知识**,存成结构化 JSON,并可渲染成知识块或写回 agent 的记忆。

和"搬运"互补:`migrate` 做的是无损格式转换;`distill` 做的是**提纯**——丢掉一次性闲聊和中间过程,只留下 bug 修复、命令、踩坑、决策、偏好这类软知识。

### 流程(规则 + 程序精筛 + LLM,hybrid)

```
会话 IR ──rules──▶ 候选 ──reduce──▶ 干净候选 ──scorer(启发式/LLM)──▶ distill 条目
                                                                        │
                                        DistillStore ◀──merge(去重 + 冲突归并)──┘
```

- **rules**(高召回):从 IR 定位 5 类信号——命令 / 修复 / 踩坑 / 决策 / 偏好。只定位,不理解。
- **reduce**(纯程序、零成本):丢掉一次性脚本、工具输出噪音、会话内临时指令、探查命令,并按签名去近重。把候选量砍一个数量级。
- **scorer**(可插拔):
  - `HeuristicScorer`(默认,离线)——机械填充字段,快但不做judgment。
  - `LLMScorer`——调模型判"是否可复用"、重写标题/摘要、语义归一主题。候选**全局分批 + 并发**,不按会话零散调用。
- **merge**:fingerprint 去重(幂等)+ 按 subject/stance 做冲突归并(见下)。

### 命令

```bash
# 1. 蒸馏单个会话 → JSON
sfree distill hermes <session-id> --store ~/.sessionfree/hermes.distill.json

# 2. 蒸馏全部会话(可过滤);默认开启 reduce 精筛
sfree distill hermes --all --days 30 --max 50
sfree distill hermes --all --filter-cwd /path/to/project

# 3. 启用 LLM 精选(先配置,见下)。--rebuild 重建、--concurrency 并发
sfree distill hermes --all --llm --rebuild --concurrency 8

# 4. 生成 LLM 配置模板
sfree distill --init-config

# 5. 把 active 条目渲染成 agent 中立的 Markdown 知识块
sfree render hermes
sfree render hermes --min-score 0.7 --type decision --type pitfall --out knowledge.md

# 6. 落进 hermes 记忆(默认只预览,--write 才写,自动备份)
sfree land hermes            # 预览将要写入/移除什么
sfree land hermes --write    # 实际写入 ~/.hermes/memories/
```

`distill` 常用选项:

- `--llm [provider]` 启用 LLM 精选,可指定 provider(默认用配置里的 `active`)
- `--concurrency N` LLM 批次并发数(默认 6)
- `--rebuild` 忽略 cursor 重新处理该会话,并替换其旧条目(靠 fingerprint 保持幂等)
- `--min-score N` 丢掉复用价值分低于 N 的条目
- `--no-reduce` 跳过程序精筛(保留全部原始候选)
- `--filter-cwd / --days / --max` 批量过滤
- `--store <path>` 指定 store 路径(默认 `~/.sessionfree/<agent>.distill.json`)

### LLM 配置

`sfree distill --init-config` 在 `~/.sessionfree/distill.config.json` 生成模板,内置多家 provider 预设,选一个填参数即可:

```json
{
  "active": "ollama",
  "batch_size": 20,
  "concurrency": 6,
  "providers": {
    "openai-compatible": {"kind": "openai", "base_url": "https://your-endpoint/v1", "api_key": "${env:LLM_API_KEY}", "model": "your-model"},
    "deepseek": {"kind": "openai", "base_url": "https://api.deepseek.com/v1", "api_key": "", "model": "deepseek-chat"},
    "ollama":   {"kind": "openai", "base_url": "http://localhost:11434/v1", "api_key": "ollama", "model": "qwen2.5"},
    "custom-cmd": {"kind": "cmd", "command": "your-scorer --model x"}
  }
}
```

- `kind: openai`——调用 OpenAI 兼容的 `/chat/completions`(OpenAI、DeepSeek、Moonshot、Ollama、vLLM 等)。
- `kind: cmd`——把候选批量 JSON 从 stdin 喂给外部命令,读回打分 JSON(完全解耦,不绑供应商)。
- `${env:VAR}` 可引用环境变量,密钥不必写进文件。
- 建议用**非推理的快模型**(推理模型会在打分上浪费大量 token、拖慢单批延迟)。

### 增量与幂等

- **cursor(水位线)**:每个会话记住处理到的最后一条 message id,下次只处理更新的消息。
- **fingerprint**:每个信号按 `会话 + 类型 + 触发消息 id` 算指纹;重复处理不会产生重复条目,整个 distill 幂等。
- `--rebuild` 清掉该会话的 cursor 和旧条目后重算,并自动修复跨会话的 supersede 引用。

### 冲突归并(观点会变)

同一 `subject` 的对立观点(如先"A 不好"、后"A 好")不覆盖删除,而是:

- 新的标 `active`、旧的标 `superseded`,并记录 `supersedes` / `superseded_by` 链;
- 查询/渲染默认只看 `active`(当前有效),历史可顺链追溯;
- 场景不同(condition 不同)则两条都保留,不算冲突;
- 无法判定时标 `needs_confirmation`,不偷偷选一个。

### 产出格式

`sessionfree.distill.v1`:每个条目含人读字段(`title/summary/why/how_to_apply`)+ 机器字段(`type/score/subject/stance/status/supersedes/evidence/fingerprint`),`evidence` 可回溯到原始会话与消息 id。

## 支持的会话存储格式

| Agent | 存储位置 | 格式 |
|---|---|---|
| claude | `~/.claude/projects/<cwd编码>/*.jsonl` | JSONL（`user`/`assistant`/`system` 条目） |
| codex | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` + `~/.codex/session_index.jsonl` | JSONL（`session_meta`/`event_msg`/`response_item`） |
| dsh | `~/.dsh/sessions/<cwd编码>/<sid>/session.v3.jsonl.zstd` + `~/.dsh/storages/workspace.json` | zstd 压缩 JSONL 事件流 |
| hermes | `~/.hermes/state.db`（SQLite `sessions`/`messages` 表，含 profiles） | SQLite |
| openclaw | `~/.openclaw/agents/<id>/agent/openclaw-agent.sqlite`（新）/ `sessions/sessions.json` + transcripts（legacy） | SQLite / JSON |
| pi | `~/.pi/agent/sessions/<cwd编码>/<时间戳>_<sid>.jsonl` + `pi-web-session-index.json` | JSONL 事件流 |

其中：
- **hermes 导入**调用 hermes 官方 `SessionDB.import_sessions`，
  由 hermes 自己完成建库/计数/全文索引，安全且与原生会话一致。
- **openclaw 写入 legacy 格式**（`sessions.json` + 转录 JSONL），
  官方迁移路径是 `openclaw doctor --fix`，会自动导入 SQLite。
- **dsh 写入** canonical 的 `session.v3.jsonl.zstd` 事件流，并同步
  `workspace.json` 注册表与 `session_projcache` 摘要，dsh 可直接列出。

> 注意：各 agent 的存储路径以 `~` 开头是惯例示例，实际会通过 `Path.home()`
> 等标准方式解析，不硬编码任何用户目录。

## 转换保真度

- 用户/助手/工具/系统消息、文本、思考/推理内容（reasoning）、工具调用与工具结果、
  时间戳、模型名、usage/token 统计都会尽力保留。
- 各 agent 特有的运行时注入内容（如 dsh 每轮注入的 sandbox 策略快照、Claude 的
  attachment/mode 条目）默认不迁移，避免污染目标会话。
- 目标格式中不支持的内容类型会被降级为纯文本（如 `[tool_use: name(args)]`）；
  dsh 格式没有独立的 tool 角色，工具结果会并入 `user/message` 事件，属格式映射而非内容丢失。

## 目录结构

```
sessionfree/
  model.py      # 统一中间表示（IR）：Session / Message / Block
  common.py     # 路径编码、时间戳、zstd、jsonl 工具
  readers/      # 各 agent 读取器（claude/codex/dsh/hermes/openclaw/pi）
  writers/      # 各 agent 转换器（render + install 两步）
  distill/      # 会话沉淀：从历史提炼可复用知识
    rules.py      # 规则粗筛，定位 5 类候选
    reduce.py     # 程序精筛，丢噪音 + 去近重
    scorer.py     # 打分器：HeuristicScorer / LLMScorer（可插拔、并发）
    schema.py     # sessionfree.distill.v1 数据模型 + 冲突归并
    pipeline.py   # 编排 + 增量 cursor + 幂等
    render.py     # active 条目 → agent 中立知识块
    targets.py    # 落地：写入 hermes 记忆（对账 + 备份）
    config.py     # LLM provider 配置
  cli.py        # 命令行入口
```

## 工作原理

```
源 agent 存储 ──reader──▶ IR (Session/Message/Block) ──writer.render──▶ 目标格式文件
                                                                        │
                                              目标 agent 存储 ◀──writer.install──┘
                                              （文件型直接落盘；hermes 调官方 import API）
```

IR 保留内容块级别信息（text/thinking/reasoning/tool_use/tool_result），
转换只做格式映射，不改变对话内容。

## License

[MIT](./LICENSE)