# 上游同步追踪

## 当前状态

- 个人仓库：`https://github.com/someone97421/open-webui-CK.git`，唯一远端 `origin`；当前分支 `main`。
- 上游临时地址：`https://github.com/open-webui/open-webui.git`，目标分支 `main`；不配置常驻上游远端。
- 初始分叉基线 `c38885a1a737da4968f157092f304f3b5481d0bf`（0.13.0）。最后正式合入与最后核对目标均为 `8f8ff29b4c6e869049ccc915b2d73ab5ff3f03d4`（`v0.14.3` 后的 `main`，含 Pyodide 锁文件更新），双父合并节点 `39ad8fdc86edb98edb45b778ec8503e7a2d411a0`。
- 合并前 HEAD `0984e66e528291c31dff144678a538f6c2a2148d`；上次正式合入 `f8e9e6cef585b4bb83029d717ac4bef47ddb2a28`（0.14.0，合并节点 `c36a83d0ae1c6ae540f32ce6829b71375e3a548c`），也是本轮基点。上游独有 545 个提交，本地独有 80 个提交。
- 2026-12-26 复查 `main` 无新增提交。已从上述已合入版本补接连接搜索筛选、按需供应商目录、头像、模型候选、侧栏分区拖动与统一置顶；保留多协议原始索引、项目独立分区及默认活动排序。覆盖 12 月 13 日关于连接目录和侧栏重排的暂缓记录，不改变合并基点。
- 2026-12-29 复查 `main` 仍为 `8f8ff29b4c`。另核对 `dev` 的 `e4a1d2bf5d6fc438b96acadafdd7cde4a63b5d34`，仅提前吸收下列补丁，**不作为正式合入点**。

## 2026-12-29 已吸收改动（dev 选取，非整分支合并）

基于 CK `3a12dde6e34b0ef3cc5672baeafc02f4d4e53808`。下次同步仍从上方正式基点比较，按实际差异核对这些改动及其后续修复，不重复套用。

| 范围 | 上游提交 | 吸收与适配 |
| --- | --- | --- |
| 长对话与界面 | `d4bf420011`、`7583c4cf32`、`30c25aba69`、`1efdf2c32d`、`055048fe2a` | 按选区监听、多模型复用、滚动与预览节流、折叠思考、次级标签和评论按需加载、服务端原位追加默认开启。沿用 CK 流事件、分屏和排队 |
| 历史与续聊 | `965e000707`、`4eefb2c310`、`729994a0c3`、`c9a7bac302`、`82b0bc811c`、`0a7f32df97` | 元数据按需读取，保留项目移动锁、归档、删除与副本语义；只回放待摘要前缀，工具间压缩仅在出站请求补用户轮。兼容旧消息、思考计时和非流式出口过滤，不改 WS 续接、媒体及重试预算 |
| 模型、检索及调度 | `b74d8bfbba`、`282085b207`、`954b532833`、`3384f77e04`、`808002741a`、`af7cdec624` | Messages 透传免预计数、Gemini 编辑仅精简新增元数据、目录头像转 PNG、混合检索返回原文、重排超时及 Tiktoken 编码、空闲调度减负 |
| 工具、MCP 与 Terminal | `6d7d8de749`、`173c76a8f5`、`cbd08a426b`、`00832cefb9`、`6bfbbfa225`、`db03de33fd`、`b4e68e0dce`、`575e412cba`、`e24586323c` | 工具中文与分词缓存、证书复用、OAuth 刷新与原回调重注册、按可用定义调用、共享历史按作者解析 Skill、附件写入刷新。保留挂载覆盖、签名工作区和未保存内容保护 |
| 交付物与画布 | `8dc584d720`、`c01b53cbb5`、`3603b423d0`、`7c0fa43700`（部分） | 交付物工具字段与错误、可视化加载事件、共享设置检查及助手视图过滤。文件 ID 按路径段编码，保留旧 ID。CK 无机器文件关联写回；若接入 `CanvasBoard.svelte` 的关联保存，须同时复核 `utils/canvases.py` 的本人、画布、机器和路径匹配 |
| 代理与流 | `c60692df4c`、`5e527bf7f7`、`3db0937301`、`699473e85c`（部分） | 过滤站点级响应头、缓存 SVG 沙箱、文件处理状态持续检查；仅关闭 Uvicorn 默认逐帧压缩，保留环境覆盖和原流缓冲设置 |

本轮未引入 `db80296d4d` 跨主机重定向限制、`cbe68542d7` 本地模型延迟加载、`876c8da6ab` Python 3.13 及依赖升级、其他认证策略或历次暂缓的大型入口。正式版发布后复查中转、云端依赖与浏览器会话。无新增迁移。

## 2026-12-23 吸收与适配（0.14.3）

| 范围 | 本地结果 |
| --- | --- |
| 聊天与工具 | 吸收工具活动、后台命令、子代理等待、Skill 按需加载、长会话与流式优化。保留 CK 工具审批、补充输入、逐条排队、重试、分支缓存与原生媒体回放；Responses 转换保留显式缓存标记 |
| 资源与记忆 | 接入 Artifacts、画布、笔记链接与历史、资源库、向量查看器；不替代工作区。文件夹只限定记忆范围，不共享个人内容；不改变已有向量维度 |
| 认证 | 浏览器改用 HttpOnly Cookie、同源续期及 HTTPS 浏览器绑定。插件和终端按会话及权限复核，不读取 localStorage JWT。升级后需复查局域网 HTTP、反代 HTTPS 的原始协议头、插件侧栏、登录续期和撤销 |
| Terminal | 配套 `open-terminal-ck` 0.19.4（上游 `bb4ebff96d1dd9627476f4df1f081ad017de6305`，合并 `c5f6b55d78dfea181daf31266ec9959a550a6576`）。沿用签名工作区与逐请求归属校验，适配 Machine 上下文、Git、资源监控、后台命令、路径点击及显式运行 Shell |
| 镜像 | 默认 `USE_LOCAL_INFERENCE=false`，从 `requirements-cloud.lock` 安装，保留 Chroma、文件解析和外部 API。完整构建用 `--build-arg USE_LOCAL_INFERENCE=true`；默认仍关闭，管理员在文档页切换，显式环境变量 `ENABLE_LOCAL_MODEL_INFERENCE` 锁定；内置 Ollama 仅显式锁定开启时自启。排行榜复用全局嵌入。重建先用固定短文本探测，不保证后续批次原子回滚 |

本轮暂缓来源 `8f8ff29b4c6e869049ccc915b2d73ab5ff3f03d4`，复查条件如下：

- `routers/runtimes.py`、`utils/runtimes/`、`RuntimeModelsModal.svelte`：本机模型安装、权重与进程管理不符合云端默认策略。`routers/audio/` 不恢复 STT、TTS、通话，除非单独确认需求。
- `utils/agents/`、`utils/tether.py`、`utils/machines/{local,ssh,tunnel}.py`、`routers/{sessions,mcp}.py`：只接入浏览器会话管理；编码代理、Tether、设备授权、宿主机与 SSH 执行、独立 MCP 服务、跨会话机器共享需先满足签名隔离、归属和审批。聊天 MCP 保留。
- `main.py`、`utils/subagents.py` 继续不接第二套用户消息队列，待可统一交付回执后复查。`models/memories.py`、`routers/memories.py`、`utils/memory.py` 不把私有记忆改成共享，待有显式共享与旧记录隔离方案后复查。
- 继续沿用 CK 站点、个人手动发布、禁用遥测和自动版本检查的配置。旧暂缓项仍按下表与历次记录复查。

**数据库升级**：`3b7e1c9a5f20` → `b475faffe76a`（原 `auth.active` 转用户归档）→ `99c4f364b9c2`（笔记）→ `c4a9e2f71b36`（画布）→ `e3b7a1c95d24`（交付物）→ `7d2f4b9c1e60`（置顶）→ `a8c3e5f2d917`（Nonce）。先停写并备份数据库、向量库与持久化卷，在副本验证六项迁移和身份、历史、附件、记忆及签名工作区再统一部署。回退须恢复旧数据及配套镜像，不能只换镜像。

交叉复核后统一由工作区身份模块签发用户头，长连接按原会话复查。Chroma 记忆重建先写独立集合再换名，失败计数单独返回；不等同于数据库事务，文件和知识库仍需备份。本轮仅静态审查及补充离线回归用例；未运行测试、完整类型检查、构建、迁移或部署。

## 2026-12-13 吸收与适配（0.14.0）

交叉审查修复：上传漏事件时查询处理状态；共享历史图片按原作者解析；首轮失败保留补充输入并清理流式资源。项目任务新建聊天显式跳转，建聊、复制和任务移动在写事务内复核项目状态。自动化换目录不沿用旧聊天，项目脚本使用绑定 Terminal 的 v2 身份。项目删除先执行数据库写入，再清理外部向量并提交，两种存储不保证原子回滚。

| 范围 | 本地结果 |
| --- | --- |
| 聊天 | 采用 Runs、System Model、流式恢复和长会话优化；补充输入沿用 `/api/tasks/{运行号}/input` 及回执，内部使用 `run_id`，历史兼容 `task_id`。保留逐条排队、重试预算、缓存回放、原生协议和媒体、分组挂载、会话参数与通用 chip。工具输出默认不截断 |
| 项目 | 接入概览、任务、个人记忆与 Git 面板更新；沿用 Terminal 签名和独立工作区，项目删除在工作区清理成功后同事务清理任务与记忆记录。归档项目不接受任务写入 |
| 自动化与协作 | 接入触发器、脚本动作、到期时间、团队、日历及新事件名。自动化不打断正在回复的聊天。保留个人界面、遥测禁用和手动镜像发布 |
| 兼容 | 后台生成原 `/api/v1/tasks` 改为 `/api/v1/system_model`，项目任务使用 `/api/v1/tasks`。外部调用需同步更新 Runs、事件名、内置工具名和自动化 `data.action` / `data.triggers`；检查自定义 Python 工具异步兼容。旧 `.doc`、`.ppt` 需转新版格式或外部解析器；Her 主题随上游移除 |

本轮暂缓来源 `f8e9e6cef585b4bb83029d717ac4bef47ddb2a28`。复查后继续排除下表的编码代理、Tether、设备授权、SSH、宿主机执行、公开模板和服务端队列，不恢复语音通话。`utils/machines/tunnel.py`、`routers/mcp.py` 及 `main.py` 新独立 MCP 服务暂缓，待可沿用本地身份与工具审批再接入；聊天 MCP 连接器保留。`Sidebar/Folders/OpenDirectoryModal.svelte`、`chat/MachineSessionsModal.svelte`、`chat/Placeholder/FolderPlaceholder.svelte` 中无绑定会话的机器浏览、跨会话管理及文件直取，待支持签名和文件交接后再接入。连接目录搜索和侧栏重排未整体采用，后续复查 `AddConnectionModal.svelte`、`layout/Sidebar.svelte` 与多协议、项目菜单兼容性。

新增 9 个 Alembic 迁移：`5e7a2c9d4b13` → `c4e1a7f9b2d3` → `68fed817af47` → `7a0951ce0fe5` → `59d393357c0c` → `96798982c779` → `b7e4c2a9d1f3` → `d8f2a6c41e7b` → `8c91f49f5dfb` → `3b7e1c9a5f20`。站点用户 API Key 改为不可逆摘要，旧 Key 可用但不能再查明文，新 Key 只展示一次；不改模型供应商密钥。部署前停写并备份数据库与持久化卷，先用副本验证，再统一更新全部实例，不混用新旧版本。回退须恢复升级前备份和原镜像。

本轮只做静态检查：冲突与暂存差异、Python 3.12 语法及内部导入、Ruff 未定义名称、迁移头、Svelte 和 TypeScript 语法、JSON/TOML 与关键接口。不是完整类型检查；未执行回归测试、构建、服务、迁移或部署。

## 2026-11-29 吸收与适配（0.13.5）

| 范围 | 吸收与本地适配 |
| --- | --- |
| 聊天历史 | 从旧聊天 JSON 批量迁移到 `chat_message`，回填缺失的续聊输出数据。保留 Anthropic 思考签名、Responses 加密推理、工具调用配对、项目首附件和空会话事务内保护 |
| 聊天运行 | 保留本地逐条排队、补充交付确认、按聊天模型和参数、思考级别及轮次有限重试。继续关闭上游服务端队列入口 |
| Machine | 采用 `/api/v1/machines` 和 `machines.connections`，保留现有 Terminal 配置与签名协议，适配项目绑定、真实聊天身份、文件上传和代理。浏览器扩展继续走 `/api/v1/browser/` |
| 设置与发布 | 保留个人站点显示配置、录音便笺全局开关、附件及 RAG 兼容默认、关闭遥测和自动版本检查、个人镜像及发布规则 |

本轮暂缓来源为 `926f826eaef6179c092a936eede6c7363e425975`。编码代理与 Tether 见 `utils/agents/`、`utils/tether.py`、`routers/sessions.py` 和 `main.py`。SSH、宿主机执行和公开机器模板见 `utils/machines/` 与 `routers/machines.py`。上游排队见 `main.py` 和 `utils/subagents.py`。普通文件夹初始 cwd 继续由本地工作区策略管理。复查条件见下节对应条目。

本轮 Alembic 链为 `9f6c2a8d1b43` → `c4e1a7d93b20`（Machine 授权改名）→ `b7d4f1a2c960`（资源标签和笔记文件夹）→ `d2f86c0b41ae`（文件夹视图）→ `5e7a2c9d4b13`（聊天历史拆表）。升级前停止写入，备份数据库及持久化数据，在副本上验证历史、分支、附件和工具续聊。统一升级 WebUI 实例。旧镜像回退以恢复升级前备份为准。

静态验证覆盖 Python 语法与内部导入、Svelte 结构、TypeScript 语法、JSON、Alembic 唯一头节点和暂存区差异。轻量前端检查仍报告原有的 Ollama API `dict` 类型问题。未运行正式类型检查、测试、构建、服务或数据库迁移。

## 2026-11-23 吸收与适配（0.13.4）

| 范围 | 吸收与本地适配 |
| --- | --- |
| 标签页与侧边对话 | 页面（笔记、频道、工作区、自动化、日历、游乐场、主页）以标签页打开；侧边对话改为复用主 Chat。本地会话模型／参数／附件覆盖／输入开关的保存恢复移入 `Chat.svelte` 与 `Tabs/ChatTab.svelte`，删除 `ChatTabs/SideChat.svelte`；工作区页面逻辑移入 `workspace/*/Create*`、`Edit*` 组件，路由改为薄封装 |
| 文件夹 | 聊天看板、自定义状态、标签颜色、文件夹自动化与知识区、普通文件夹分享；项目文件夹保留归档只读、归属、AGENTS.md、默认 Skill／工具／模型与工作区删除流程，后端状态接口拒绝已归档项目 |
| Terminal | 吸收 Terminals 0.4.0 模板编排（`template:` 终端、实例管理）、Files 路径跳转与 Markdown 大纲、终端标签命名；所有 Open Terminal 请求仍经 `terminal_identity_headers` 签名和项目绑定校验；旧 Terminal contexts 随上游删除 |
| 生成与工具 | 多图像连接、视频生成、可视化内置工具（默认关闭）、`+` 菜单按来源分组、失败工具调用标签、超时工具错误说明 |
| 性能与修复 | 长代码块流式卡顿、PDF 大文件预览、Redis 模型列表、头像与知识库导出、压缩摘要保持、vLLM/Ollama 工具调用、OAuth 会话保持、MCP 大响应等 |
| 管理与构建 | 管理员设置保存前改动确认（含站点名与 LOGO）；Docker 依赖改用带哈希的 `backend/requirements*.lock`，改 `requirements.txt` 后须运行 `backend/update-locks.sh`；版本 0.13.4；CI 保持本地手动静态检查，CHANGELOG 保持个人版格式 |
| 本地修复 | 补上 `middleware.py` 中 `current_usage` 的外层绑定（上次提交 `6936da1e7` 因 `nonlocal` 无绑定导致后端无法加载） |

## 2026-11-14 吸收与适配

来源均为目标 `b0e6098e940942281d9c83f3529ea117287a3a22` 相对上述基点的增量，合并前已逐项评估。

| 范围 | 吸收与本地适配 |
| --- | --- |
| 聊天面板与文件 | 多分组标签、文件树与 Git 展示、Excel/Markdown 编辑预览、语音笔记、快捷打开；保留工具文件正文交付、图片预览、HTML 与 Range 代理身份；保存/上传前固定真实聊天 ID，并校验账号、聊天和连接未变化 |
| 聊天工作视图 | 按用户＋聊天私有保存面板状态，保留项目归属和共享会话访问边界；删除聊天时同步清理视图 |
| 工具与历史 | 合并工具调用批次、隐藏工具结果缓存、Skill 预加载、压缩与工具检索修复；原生 Messages 按本次隐藏预加载调用 ID 转为内部用户上下文，避免无签名工具回放关闭首轮思考；保留 Anthropic 思考签名、Responses 加密推理回传及 raw 历史工具配对 |
| 附件与检索 | 吸收全文阈值、解析器和检索兼容修复；旧模型未显式设置 file_context 时继续预加载附件；保留 RAG_TOP_K/RERANKER=3、CHUNK_SIZE=1000，示例配置同步；已保存设置优先 |
| 工具权限 | 吸收 Auto 审批与引擎配置，默认关闭；原手动/完整权限模式继续可用，未启用评分接口，不新增默认外发 |
| Terminal | 系统信息、前台进程、WebGL 终端与输出流控、Git issue/PR 搜索、流式上传与连接中断处理；保留 v2 按次签名、管理员声明、真实 chat_id 首包、只读依赖与项目工作区调度 |
| 通知与常规修复 | 通知音效、通知跳转、频道索引/消息优化、模型缓存、后台任务和检索修复；桌面已有查询、截图附件、通话事件继续保留 |
| 构建与仓库身份 | 版本升至 0.13.3；吸收前端安装跳过 CUDA 二进制等修复，保留个人 README、关闭版本检查/遥测策略、本地镜像和个人手动 Docker Hub 发布；不引入上游通用发布流程 |

## 暂缓及兼容策略

**以下来源已进入祖先链。Git 不会自动重新引入主动排除的代码，后续同步必须按来源和路径人工复查。**

| 来源完整哈希 | 功能与路径 | 原因、复查条件 |
| --- | --- | --- |
| 初始入口 `6ef26be296c80afe695fe3871b025384dd507102`，最终状态 `0666e59d26a4d056e0bacee41742486badd71cf8` | `backend/open_webui/utils/agents/`（含新增 `session.py`）；`main.py` 模型发现和聊天分发；`routers/audio/realtime.py`、`routers/automations.py` `/models`、`utils/automations.py` 终端校验与初始目录；`routers/chats.py` `ensure_chat_selections`；前端自动化编辑页编码代理模型与 Terminal 选择 | 编码代理未完成本地 workspace_worker、owner＋project 与签名身份适配，不提供入口；`folderStates.ts` 的代理模型发现函数保留但后端 `/api/models` 不处理 terminal 参数，返回为空。待凭据、续聊、附件、取消和项目删除清理纳入统一工作区网关后复查 |
| 初始入口 `404d27a36eed45359a56082500b8970ba6ad58aa`，最终状态 `0666e59d26a4d056e0bacee41742486badd71cf8` | `utils/tether.py`、`routers/tether.py`、`routers/sessions.py`、新增 `utils/mcp/tether.py`；`src/lib/utils/tether.ts`、设备授权页面 | 不注册路由。上游调用点（`openai.py` Tether 模型、`tools.py` Tether 工具服务器、`tasks.py`/`actions.py` `add_tether_model`、`mcp/client.py`）保留，由 `utils/terminal_client.py` 空实现兜底（无连接、`RelayClient` 不可达）。上游 0.13.4 同时移除了用户直连（Direct Connections），本地跟随移除，用户自建模型／工具服务器／终端需改由管理员配置。待明确设备接入需求后复查 |
| `0666e59d26a4d056e0bacee41742486badd71cf8`（“Queued messages steer replies”） | `main.py` `queue_user_message` 分支；`middleware.py` 工具循环和 `background_tasks_handler` 的 `has_queued_message` 分支；前端 `res.queued` 与服务端 pending 列表 | 与本地 `task_inputs` 逐条排队、补充输入及交付确认冲突，保留本地实现；`subagents.py` 中上游排队函数保留未调用。复查条件：评估是否以上游服务端排队替换本地实现 |
| `0666e59d26a4d056e0bacee41742486badd71cf8` | `utils/terminals.py` `get_folder_terminal_defaults`、`initialize_terminal_directory`；`main.py` 新会话文件夹默认终端与初始目录 | 与项目工作区 cwd 管理冲突，继续不接入；普通文件夹的默认终端设置仅前端保存。待项目与普通文件夹终端策略统一后复查 |
| `6f4c7f893580f29dd56d05201e9a73bbd7535cc8`，最终状态 `b0e6098e940942281d9c83f3529ea117287a3a22` | `backend/open_webui/utils/tool_permissions.py`、`config.py`、管理员聊天设置 | 代码已吸收，Auto 审批保持关闭；评分模式会发送工具参数与近期用户消息，需用户主动配置和开启后才使用。下次复查默认值及历史兼容 |
| `b0e6098e940942281d9c83f3529ea117287a3a22` | `utils/tools.py`、`config.py`、`.env.example`、`Models/Capabilities.svelte` | 不采用上游旧模型默认关闭附件预加载及 RAG 10/1024 的默认行为；保留本地兼容默认，待明确调整需求或所有模型已显式配置后复查 |
| `b0e6098e940942281d9c83f3529ea117287a3a22` | `.github/workflows/docker.yaml`、`issue-label.yaml`、`release*.yml` | 不采用上游发布与社区流程；保留个人现有 docker-publish.yml 与手动基础验证，不触发 CI |

## 数据迁移与部署影响

0.13.3 新增 Alembic 链为 `8bc7e5a902d1`（auth_session）→ `6a23bd107e54`（chat_view_state）→ `9f6c2a8d1b43`（频道查找索引），前序为 `e42c8f710a36`；auth_session 表保留但暂不由设备授权入口写入。Terminal 普通 pip 安装的 Notebook 依赖改为 notebooks extra，详见 Terminal 仓库同步记录。

0.13.4 上游没有新增 Alembic 迁移；文件夹聊天状态等新数据写入现有 JSON 字段。首次启动 0.13.4 会把旧图像生成环境变量配置转换为图像连接，此后 `IMAGE_GENERATION_ENGINE` 等环境变量不再读取（`ENABLE_PERSISTENT_CONFIG` 关闭时除外）。

本轮没有启动后端或执行迁移。升级前停止写入并备份数据库及持久化数据卷；回退时恢复升级前备份后启动旧镜像，不把仅回退镜像当作数据库回退。新迁移及运行行为尚未实机验证。

## 实际验证

- 冲突索引为空；暂存区 `git diff --check` 通过。
- 后端：全部 Python 文件 `compile()`（本机 3.9 不支持 `match` 语法的两个上游文件除外）；`ruff` F821/F823/F811 检查；自写脚本核对 `open_webui.*` 内部导入名均存在。
- 前端：冲突标记、UTF-8/LF、`$lib` 与相对导入路径及命名导出核对；子代理做了 Svelte 结构与脚本语法检查。
- 独立静态审查覆盖中间件重试、终端身份、侧边对话与排队定制。
- 未执行测试、构建、svelte-check、服务、依赖安装、数据库迁移、CI 或镜像构建。

## 同步历史

| 日期 | 上游目标完整哈希 | 方式 | 本地节点与核验 |
| --- | --- | --- | --- |
| 2026-11-03 | `c38885a1a737da4968f157092f304f3b5481d0bf` | 初始分叉导入 | 基线，无个人同步合并节点 |
| 2026-11-14 | `b0e6098e940942281d9c83f3529ea117287a3a22` | 非快进真实合并 | `9d8b8ef11c8b4edbac8d99463c0fc69367db5022`；双父节点与目标祖先关系核验通过 |
| 2026-11-23 | `0666e59d26a4d056e0bacee41742486badd71cf8` | 非快进真实合并 | `e852a746753dd6f694c7652dffccc74d8bfc9514`；双父节点与目标祖先关系核验通过 |
| 2026-11-29 | `926f826eaef6179c092a936eede6c7363e425975` | 非快进真实合并 | `259cdbae43237e7c6e5f9ebcab56ebb4a92ee18a`，双父节点与目标祖先关系核验通过 |
| 2026-12-13 | `f8e9e6cef585b4bb83029d717ac4bef47ddb2a28` | 非快进真实合并 | `c36a83d0ae1c6ae540f32ce6829b71375e3a548c`，双父节点与目标祖先关系核验通过 |

遵循根目录 `AGENTS.md` 的固定同步流程。只有真实合并完成才更新最后正式合入；合并节点以随后文档提交补录，避免自引用。
