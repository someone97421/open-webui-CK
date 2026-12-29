# 智能体开发规则

## 仓库定位

本仓库为个人自用的 Open WebUI 深度定制版，个人远端为 `https://github.com/someone97421/open-webui-CK.git`，不向上游贡献。历史材料集中在 `docs/archive/upstream/`，仅作历史参考字典，无需遵守其中的社区流程；许可证、版权与第三方许可仍须保留。

## 核心底线

- 隔离上游：严禁向上游提 Issue、PR、评论或推送。仅允许推送个人 `origin`；不添加常驻上游远端，同步时只通过 URL 临时拉取。
- 安全保密：密钥、令牌、凭据与私人数据严禁入库；每次提交前审查完整差异，排除缓存、临时文件及冲突残留。
- 数据安全：持久化结构或数据格式的修改必须向下兼容，或提供明确、可执行的迁移方案。
- 自用优先：以个人使用便利为先，保留正常插件市场、模型资源和依赖镜像。接入模型或中转时，协议可表达的输入默认交给上游处理，兼容性限制须有真实错误或明确协议要求作为依据。
- 规范提交：提交信息使用中文语义化格式，如 `feat: 增加会话快捷入口`、`fix: 修复文件预览失败`、`chore: 整理本地配置`，避免“更新”“修复问题”等笼统描述。
- 诚实汇报：只汇报实际执行的验证，未运行测试或构建必须直接说明。
- 破坏性改动保护：删除现有可用功能、修改公共接口或变更底层数据格式时，必须在报告中重点高亮影响。

## 开发自由度

直接在当前主分支开发，无需新分支或工作树；免除设计提案、架构记录和变更清单流程。默认只对本次修改及直接关联代码做静态审查，不强制运行测试、构建或服务；用户要求后再执行。服务需在独立可见终端前台运行。文件统一使用 UTF-8 无 BOM，交流与文档使用中文，前端说明优先使用 hint 或 tooltip。

浏览器插件的界面、交互、设置与浏览器操作优先在插件仓库实现和调试。Open WebUI 主仓库只承担账号绑定、聊天工具上下文、编辑器引用与回执等必要配套。只有现有接口阻塞必要功能，且插件侧无法独立解决时，才对主仓库做最小改动。

## 规则维护原则

优先删减、合并并提炼通用原则，避免堆砌碎片化场景禁令。根目录本文件是统一规则入口，不创建重复或冲突的助手配置。

## 本地定制保留项

| 核心定制 | 保留原因 | 同步防冲突注意事项 |
| --- | --- | --- |
| 个人仓库身份、中文文档与归档布局 | 自用维护入口 | 保留个人反馈/下载地址，不恢复社区模板与协作流程 |
| 关闭自动版本检查和对外遥测 | 避免后台外联与统计上报 | 保留 `env.py` 禁用策略及第三方禁用环境变量；不恢复遥测编排 |
| 手动 CI 与个人 Docker Hub 发布 | 保留个人验证与镜像分发 | 保留现有手动检查及 `docker-publish.yml`；不恢复上游通用发布、签名、Helm 派发、公共 Python 包发布或上游测试仓库调用，未经要求不触发 CI |
| 本地镜像 `open-webui-ck:local` | 确保运行本地定制构建 | 不恢复默认拉取上游 WebUI 镜像 |
| 纯云端镜像和本地推理总开关 | 默认不安装本地推理栈，不预下载模型权重；保留 Chroma、PDF/Office、Tiktoken、FFmpeg 和外部向量/重排 | 默认 `USE_LOCAL_INFERENCE=false`，完整构建才可按 `ENABLE_LOCAL_MODEL_INFERENCE` 环境锁或文档页设置开启。保留 `requirements-cloud` 锁文件与能力检查，覆盖加载、重排、分词、OCR、排行榜和内置 Ollama。云端错误不回退；重建先探测；不恢复 Runtimes 本机安装管理 |
| 浏览器会话与工作区联动 | Cookie 登录及续期不打断插件和 Terminal，文件夹记忆仍归本人 | `routers/sessions.py` 保留浏览器续期、活跃和本人会话管理；不依赖 localStorage 令牌。侧栏 Socket.IO 先同源轮询握手再升级，限制快速重连；已打开聊天不因刷新暂时失败回首页。按会话复核绑定与长连接，Terminal 0.19.4 的 Machine 头不替代 v2 工作区签名。记忆查询和写入均限定用户，项目共享不改变旧记忆归属 |
| Chat 与项目工作区、文件交付 | 管理员为新普通聊天指定默认工作区（初始为 Pyodide）；用户可跟随默认或为自己指定 Pyodide、独立 Terminal。旧聊天不切换；项目多聊天共用 Terminal、系统提示词及独立的 AGENTS.md | Terminal 按用户＋聊天隔离并按需激活；上传前固定聊天 ID，原件直传、避让重名，不等待索引。保留归属校验、归档、本人删除与管理员管理、v2 签名与只读依赖。工作区删除成功后再删记录。保留浏览目录与 cwd 独立、图片来源、附件与正文文件链接、文件库保存、HTML 聊天身份及 Range 转发，不恢复全站共用 /mnt |
| 快速聊天转项目 | 快速聊天遇环境限制可主动转项目；保留工作区文件和会话参数 | 普通 Terminal 聊天不按条数转项目；主动迁移须在同一 Terminal 上整目录复制，使用回执映射文件、确认后修改归属、凭源快照清理并支持重试。Pyodide 聊天保留按分支条数自动转换（默认第 6 条，0 关闭）、文件库导入及独立浏览器文件保护。旧 Terminal 附件按返回路径逐份交接。保留聊天摘录、模型与参数；内置转项目工具不延迟加载 |
| Terminal 连接与项目补传 | 冷启动不误报无连接，技能目录不阻塞本地操作 | 按授权和凭据合并探测，区别超时、网络、权限与协议；目录就绪和逐文件传输分开计时，仅支持安全重放时即时补传，逐份提交回执，未确认的文件 ID 不作路径。未激活聊天不因列技能启动工作区，项目本地与 Terminal 目录并行加载 |
| 会话按需创建与空会话清理 | 避免浏览面板产生空记录，同时保留草稿和工作区文件 | 仅清理当前页面新建且离开时确认无内容的会话，不按年龄扫描历史记录；保留 `workspace_has_files` 写入前持久化、`empty_only` 删除及事务内消息检查，保护内部、定时及含关联内容的会话 |
| 网页聊天原生 Anthropic Messages | 直接连接 Claude，保留思考签名与工具续聊 | 保留 `api_type=messages`、请求与流式适配及签名历史回传，不回退为仅入站 Messages 兼容 |
| 管理员连接管理 | 统一查找、筛选和排序多协议连接，按需使用供应商目录、连接头像与模型候选 | 列表操作按原始索引绑定地址、密钥和配置，不能按 URL 合并。目录只在主动打开时加载，目录头像转为 PNG 后存本地；编辑展开高级设置时加载候选，保留区分大小写的完整模型 ID 和手填能力 |
| 连接显示名称与 Gemini 原生聊天 | 同地址的不同协议可独立命名，Gemini 可使用思考摘要、工具续聊及音视频原件 | 保留按连接索引保存的 `name` / `api_type=gemini`、原生模型发现与流式转换、按模型回放的签名和并行工具结果。优先使用新型号思考级别，已知旧型号适配预算。保留附件权限检查、按模型设置的 `gemini_request_mib` 整包上限（默认 18 MiB，含重试）与媒体失败回退。中转 HTTP 200 内的 SSE／JSON 临时错误复用本轮重试预算，保留最终错误，不因临时错误删减原生参数 |
| Responses 推理摘要与历史续聊 | 原生摘要展示及加密推理回传 | 保留 effort/summary 参数映射、非流式 output、详情桥接与完成事件回填；切换模型时剥离绑定数据 |
| Responses 主聊天增量传输 | 降低长上下文和历史媒体重复上传 | 按连接 `responses_transport` 选择 `http`（缺省）、`auto` 或 `websocket`。仅自动模式握手失败回落 HTTP，发送后断线与普通请求共享轮次预算，不在传输层补发；后端按用户、聊天、连接和凭据隔离，前缀不匹配走全量，确认续接 ID 失效才恢复一次。保留工具与推理回放、`usage.responses_transfer` 统计和非聊天请求的原传输。 |
| 管理员站点显示配置 | 网站名称与 LOGO 可在界面设置中保存，支持上传图片及直链 | 保留持久化配置、公开站点资源及登录页/侧栏同步；保留原始版权、许可证和默认资源，README 与提交说明仅作通用项目说明 |
| 聊天界面个性化 | 通用样式不依赖个人壁纸；气泡和输入框无图可用，图片适配、明暗、模糊和侧栏延伸作用于实际背景 | 保留 `backgroundImageUrl` 旧图与 `chatAppearance`，`enabled` 只控制个人壁纸。项目和模型优先，个人图可主动覆盖；深浅色图存本人文件路径，不作为聊天附件。分屏共用背景，示例图仅预览；还原样式保留个人图，全部重置恢复站点默认 |
| 聊天边栏操作 | 统一置顶聊天、资源和模型，分区可拖动；项目、聊天和工作区文件可右键打开已有更多菜单 | 默认按活动排序，`sidebarSectionOrder` 记录手动顺序，清空恢复自动；置顶不迁移聊天，保留模型独立排序和项目归属。文件菜单的「添加到对话」将原件加入当前草稿。保留 Terminal 与 Pyodide 的会话隔离和普通附件的权限、大小与数量检查 |
| 插件通用 chip 渲染 | 插件定义引用内容，宿主统一显示输入框与历史，后续类型无需修改宿主 | 统一使用 `composer.insertChip`，保留 `inlineChips: 1` 能力声明、原文与 UTF-16 chip 位置分开保存，以及草稿、排队、补充输入、编辑与侧聊交接。标签页直接使用插件提供的 chip；仅在读取旧草稿与剪贴板时转换旧引用，不按纯文本猜 chip。接口见 `docs/INLINE_CHIPS.md` |
| 统一 Skill 包与分组挂载 | 工作区与 Terminal 技能统一按文件夹管理，按对话／助手／项目及能力筛选；分组用多列开关配置默认 Skill、工具，并配置默认模型与模型参数，仅初始化新会话，会话自由调整并独立持久化 | 保留 `meta.modes`／`meta.requires`、含 Terminal 与作用域的包引用和旧引用兼容；分组默认值显式存储，旧缺省继承兼容读取；会话 `attachment_overrides.defaults` 固定初始基线并保留增减，`input_controls` 保存输入区开关，`models`／`params` 保存会话模型与参数，不随分组默认值变化；反向关联复用分组配置，模式过滤覆盖发现、注入与读取，不跨项目暴露资源 |
| 会话思考级别快捷滑条 | 输入区设置面板顶部八档调节，按会话独立保存 | 保留 omit、off、默认的不同语义；沿用 `params.reasoning_effort` 与高级参数同步，omit 在最终请求中剥离思考配置且不被默认参数或 Responses 自动补回 |
| 上游新运行入口与附件兼容 | 保护工作区隔离与现有模型行为 | 编码代理、Tether、设备授权会话及上游服务端消息排队暂缓项按同步记录人工复查；Tether 调用点经 `utils/terminal_client.py` 空实现兜底，不恢复 `utils/tether.py`；用户直连已随上游移除；Auto 工具审批默认关闭；隐藏工具结果须保留调用配对与思考续聊数据；旧模型 file_context 未配置时继续预加载附件，RAG 默认值保持 3/1000 |
| 原声附件与多模态理解增强 | 音视频可播放、下载、查看理解结果，缺少对应原生能力时可委托增强模型并定向回听或回看 | 保留浏览器设备选择、右 Alt 与 WAV 录入，录完不自动发送，录音按普通音频处理。管理员分别设置 `chat.audio_enhancement` 与 `chat.video_enhancement`（默认关闭、omit、最近两轮），按素材类型原生优先。按回答分支回放 `meta.audio_understanding` / `meta.video_understanding`，保留旧音频 ID、临时聊天、补充输入、工具及审批恢复；`understand_audio` / `understand_video` 不延迟加载，仅按本分支 ID 重新授权读取原件，不覆盖初次理解。增强请求不得用拒收后的文字替代原件。保留旧附件文本和通知音，不恢复 STT、TTS 或通话。 |
| 运行中消息排队与补充输入 | 支持逐条排队、调整顺序和不中断当前任务的补充要求 | 保留按会话排队、逐轮自动发送、按任务及消息绑定的交付确认与失败保留，以及过程中的补充消息展示 |
| 模型轮次重试与断流判定 | 断流、超时、限流、5xx 或模型回空时自动恢复，避免任务卡死或静默停止 | 保留 `utils/upstream_retry.py` 的 `RetryBudget`（每轮共享 `UPSTREAM_MAX_ATTEMPTS` 含首次，默认 5 次，0 不限，指数退避 `UPSTREAM_RETRY_BASE_DELAY`/`UPSTREAM_RETRY_MAX_DELAY`，遵守 Retry-After）、首轮在 `main.py` 经 `request_with_retry` 发起并通过 `ctx['retry_budget']` 交给流式处理、`stream_round` 统一处理断流与空回合（仅思考也算空，第二次空回复起追加催促），重试前清空本轮输出并 flush；`interrupted` 断流标记、可重试流异常转断流、Anthropic 缺少 message_stop 抛 `StreamInterruptedError`；流式空闲超时 `AIOHTTP_CLIENT_STREAM_IDLE_TIMEOUT` 默认 120 秒；直连模型不重试；提示统一在循环结束后经 `round_notice` 发出 |
| 模型原生音视频与 Terminal 文件获取 | 兼容中转，不绑定供应商文件 ID，模型密钥留在主程序 | `native_audio` / `native_video` 默认关闭，按连接协议显示且隐藏时保留设置；`meta.media_limits` 按原文件限制 `audio_mb` / `video_mb`（默认 10 / 20 MB）。Chat 使用 `input_audio` 和 `video_url` 对象，Responses 使用 `input_audio` 与 `input_video`（`video_url` 为字符串），Gemini 用 `inlineData`。保留 Pipe 自定义处理、过滤器前后附件归属、附件授权、工作区隔离及审批续聊媒体回放；`read_file` 按各类型实际使用的原生或增强模型透传字节上限，`fetch_terminal_file` 和自定义工具桥接不向终端同步工具与密钥 |
| 媒体拒收恢复 | 历史坏附件不应阻断整个聊天，长音频可分段回听 | Chat、Responses、Messages、Gemini 对疑似媒体拒绝的 HTTP 400/413/415/422，Chat、Responses 对首个实质输出前的流内媒体拒收，仅补发一次最终请求；正文、思考或工具输出开始后不再降级。保留工具配对与原始错误；正常完成后才写入回答 `meta.media_fallbacks`，按分支、连接、模型、媒体摘要回放。Responses 明确累计音频超限时按有序摘要组保留最新片段，不封禁单个原件；兼容旧组。保留分段记录提示、新上传音频的可选 `audio_info`、授权后的 Terminal 路径和 Pyodide 挂载名，不修改原件或重放工具。 |
| LLM 请求前缀稳定性 | 隔离并行模型和重试，减少跨轮回放漂移与缓存损失 | 按目标模型合并参数、隔离可变消息及请求状态；系统提示只注入一次，工具压缩替换已知旧摘要。保留历史和本轮 `context_tools`、按用户消息稳定的合成调用配对，区分带 `tool_id` 的真实隐藏工具；目录按变化追加；函数工具稳定排序且不移动供应商工具，Ollama 保留工具正文。`meta.input_context` 按原阶段回放检索／旧版记忆，绑定用户消息与原文，兼容旧记录、分支和临时聊天。保留显式缓存断点与 Gemini `cachedContent`；仅 Responses 主聊天按用户与聊天生成稳定的 `prompt_cache_key` 和 `session_id` 请求头，显式缓存键或会话头优先，排除后台任务与媒体增强，不自动指定缓存时长。保留时间变量、系统级 RAG 语义及 `backend/tests/test_prompt_cache*.py` 离线回归。 |

后续魔改在此表持续登记核心功能、保留原因及同步注意事项。

## 上游同步固定流程

收到“同步上游并保留本地定制”时：

1. 先读本文件与 `docs/UPSTREAM_SYNC.md`，确认工作区干净；发现未提交修改时停止依赖干净工作区的步骤，不覆盖、不擅自暂存隐藏修改。
2. 通过 `git fetch https://github.com/open-webui/open-webui.git main` 临时拉取目标分支（用户指定其他分支时使用指定值），立即以 `git rev-parse FETCH_HEAD` 记录目标完整哈希；不添加常驻远端。
3. 用 `git merge-base HEAD <目标哈希>` 检查基点，用 `git merge-base --is-ancestor <目标哈希> HEAD` 判断是否已合入；尚未合入时采用 `git merge --no-ff --no-commit <目标哈希>`，提交后必须保留双父节点。零散修复可用 `git cherry-pick -x <哈希>`。禁止 squash、强行覆盖、`ours` 伪合并或改写历史冒充合入。
4. 逐项审查冲突与自动合并代码，无条件保护本地定制的目标。评估上游新增功能的完整度与兼容性：半成品暂缓并记录原因；成熟且优于本地同类实现的方案优先采用，做本地化适配并清理冗余代码。若已合并提交但暂缓其中部分代码，必须记录该部分的来源哈希与路径，后续主动复查，不能指望 Git 再次自动引入。
5. 提交前完整审查差异，默认跳过测试与构建；按本地定制表核对发布、遥测及身份配置。
6. 在 `docs/UPSTREAM_SYNC.md` 登记目标哈希、吸收项、暂缓原因及复查条件。创建合并提交后记录合并节点，可用后续文档提交记录其哈希，避免自引用。用 `git rev-list --parents -n 1 <合并节点>` 核验双父节点，用 `git merge-base --is-ancestor <目标哈希> <合并节点>` 核验祖先关系。拣选只记入“已吸收改动”，不把未完整合入的目标冒充“最后正式合入”。
7. 下次以记录的最后正式合入节点核对增量，以最后核对目标追踪评估进度，并复查所有暂缓项。只有完成真实合并才更新“最后正式合入”；仅评估或拣选只更新“最后核对”。

## 环境速查

- 环境：Node.js 22 / npm；Python 3.11–3.12（推荐 3.12）；Windows 原生 PowerShell，Shell 脚本用 WSL。
- 前端安装：根目录 `npm ci --force`。
- 后端安装：根目录 `python -m venv .venv`，使用虚拟环境 Python 执行 `python -m pip install -r backend/requirements-cloud.txt`；完整依赖改用 `backend/requirements.txt`。
- 本地配置：根目录复制 `.env.example` 为 `.env`，填入本地连接信息，禁止提交 `.env`。
- 前端开发：根目录 `npm run dev`（5173，默认代理后端 8080）；自定义后端用 `WEBUI_BACKEND_URL`。
- 后端开发：在 `backend/` 执行 `python -m uvicorn open_webui.main:app --host 127.0.0.1 --port 8080 --reload`，或 WSL 中 `bash dev.sh`。
- 前端构建：根目录 `npm run build`（先校验已提交的加密 WASM，再准备 Pyodide，输出 `build/`）。
- 容器构建：根目录 `docker build -t open-webui-ck:local .`，或 `docker compose build open-webui`；启动前先完成本地构建。
- 按需检查：`npm run check`；`npm run lint:frontend` 会改写文件；`ruff format --check backend`；前端测试一次性运行 `npm run test:frontend -- --run`；缓存兼容离线回归使用 Python 3.12 执行 `python -B -m unittest discover -s backend/tests -p 'test_prompt_cache*.py' -v`，通过 AST 加载实际函数与请求组装片段，不替代完整服务集成测试。
- 核心目录：`src/routes/` 页面与路由；`src/lib/` 组件、API、状态与加密；`backend/open_webui/` FastAPI、模型及检索；`backend/data/` 运行数据；`static/` 静态资源；`crypto/` 加密源码；`scripts/` 工程脚本；`docs/` 个人文档与同步记录。
