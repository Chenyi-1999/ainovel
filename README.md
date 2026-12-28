# 纸间 · AI 小说工作台

输入几句话，自动生成大纲、世界观、人物、写作风格、分卷、副本、小情节和伏笔。可以只看计划、试写一章或在后台连续写作。支持逐章修改、复制、TXT / Markdown 导出、预算暂停和断点恢复。详细用法及模拟验收见 [长篇自动写作](docs/LONGFORM.md)。

## 下载预构建镜像

Linux amd64 新装可使用 [GitHub 发行版](https://github.com/Chenyi-1999/ainovel/releases) 或 [Gitee 发行版](https://gitee.com/star1999/ainovel/releases)。按 [镜像安装说明](deploy/release/README.md) 下载并校验应用镜像、部署包和 Compose 文件。数据库和 Redis 镜像需单独拉取。

## 私有部署

推荐使用 SSH 转发访问单用户工作台。在新 Linux 目录中准备 Python 3、Docker Engine 和支持 `!override` 的 Docker Compose 2.24.4 或更新版本。以下命令供全新部署，在项目根目录运行。已有实例请保留原配置和数据卷，先查看本文的升级说明。

```sh
set -eu
umask 077
test ! -e .env
install -d -m 700 .secrets
python3 -c 'import getpass; print(getpass.getpass("工作台登录密码（至少 16 位） "))' | python3 scripts/setup_env.py --web-provider --password-stdin
printf '%s\n' 'COMPOSE_FILE=compose.yaml:compose.private.yaml' 'COMPOSE_PROJECT_NAME=ainovel-serial' "AINOVEL_TAG=serial-$(git rev-parse --short HEAD)" >> .env
docker compose build api web
uid=$(docker run --rm --network none "ainovel-api:serial-$(git rev-parse --short HEAD)" id -u)
gid=$(docker run --rm --network none "ainovel-api:serial-$(git rev-parse --short HEAD)" id -g)
install -d -m 700 -o "$uid" -g "$gid" .secrets/provider
docker compose up -d --no-build --wait --wait-timeout 180
docker compose ps
```

在自己的电脑运行 `ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:18110:127.0.0.1:18110 你的SSH别名`，打开 <http://127.0.0.1:18110/>，用刚才设定的密码登录。端口占用时先核对本地服务，不要在来源未知的页面填写密钥。该部署将容器 8081 端口仅映射到服务器回环地址。不要将它或后端端口直接发布到公网。数据库和 Redis 不公开端口。

在「模型设置」中选择获准的 HTTPS 接口，填写新密钥及可用的文本模型。内置选项为 DeepSeek、OpenAI、火山方舟、阿里云百炼兼容接口。模型目录读取只用于查看候选模型，按「保存接口与密钥」才会落盘。「测试当前接口」会向供应商发一次可能计费的短请求。服务器端的 `.secrets/provider/provider.json` 为只允许服务用户读取和写入的明文文件，Worker 挂载为只读。请限制宿主机权限，保护 `.env` 与该目录。

## 写作流程

1. 新建小说并输入几句话，选「创建并规划长篇」。
2. 在「长篇连载」选择新增字数、每章参考字数和文风。初次用新模型建议先试写一章，核对规划、字数、语气和账单后再继续。
3. 选择「连续写到目标」并确认预算可在后台逐章写作。100 万字、每章 2,000 字约 500 章，按正常流程约 2,566 次模型调用。服务支持按次数限额和估算金额暂停，供应商端另设硬预算。
4. 在正文区阅读、编辑、复制或导出。生成内容先存为草稿。机器笔记供自动衔接，正式记忆仍由作者核对原句并采纳。暂停期间改稿后需按新资料刷新。
5. 也可按原方式生成普通大纲、手动生成章节、局部改写、审稿和定稿。连载计划未结束时直接编辑现有大纲，可避免覆盖本轮分卷和伏笔。

模型质量、输出长度与实际费用由所接入服务决定。生成时只组装必要的大纲、近期摘要和相关记忆，不发送整本小说。当前检索使用关键词与实体过滤；数据库镜像包含 pgvector，语义向量索引待配置嵌入模型后扩展。

提示词库按用途分类，题材另用标签，支持全局/当前小说范围、变量预览、历史修订、恢复和 JSON 导入预检/导出。保留7条原创模板，当前实例另收录MuMu的36条原提示词与Lite的7组完整预设（66个组成块）：16组有当前任务适配版，27组保留原文参考，不混入Skill或任务选择器。来源、版本、原文、参数和哈希均可查看，并可全选复制；内容包不随公开源码分发，生成及导入见 `docs/REFERENCE_PROMPTS.md`。选择模板后，任务冻结该版本，重试不会使用后来修改的正文。

Skill 是已有五种创作任务的操作入口，展示输入、步骤、产物和模型调用上限；不会安装软件或执行任意代码。提示词与 Skill 分栏。伏笔记录计划和追加式进展事件；关系图与实体/关系列表共用数据，可引用已审核记忆，并按章节过滤。图谱由作者维护。长篇连载按相关性取用有效记忆与少量作者伏笔，并单独维护自动伏笔。

记忆、关系与伏笔保留来源章节、正文版本及原句；修改旧事实后显示失效或待复核，历史证据可查看。旧版迁移的记忆不会被捏造证据：标为历史待复核，重新提取并采纳后再参与正文事实检索。人物知情字段采用保守筛选，尚不是完整的视角推理系统。整体设计见 `docs/ARCHITECTURE.md`。

后台任务按书串行运行。手动批量最多 20 章，长篇连载一轮最多 2,000 章。修改章节会使本章及后续正式记忆失效，应按顺序重新确认。崩溃任务租约最长约 10 分钟后恢复；停止任务不能撤回已经发送给供应商的请求，但会丢弃尚未保存的结果。

手动章节生成按正文排除空白后的 Unicode 字符计数，含标点、数字、字母，不含标题；目标允许偏差 ±10%。每章按约800字规划1–8个连续叙事分节，逐节生成时按已产出的实际字数重新分配剩余预算，可以在同一场景继续。仅拼接正文，不添加分节标签。最终一次审稿按实测篇幅整体替换需要扩压的分节；仍不达标则报错、不保存本章，批量任务已保存章节保留，重试只处理未完成章节。审稿修订越界而初稿合格时保留初稿并说明。每次尝试最多 ceil(目标字数/800)+1 次模型调用：4800字最多7次，6000字最多9次，20章最多180次；页面按当前设置显示上限，重试和崩溃恢复可能额外调用并计费。每次调用前校验取消及执行者并续租，完整章节仅在最终校验后事务保存。已有章节不自动重写，手动编辑与改写提案不套用生成字数约束；模型可能未按篇幅要求完成，不承诺每次生成成功。

普通写作上下文包限制 24,000 字符，连载上下文最多 23,000 字符，完整模型请求限制 48,000 字符；这些是字符上限，不是精确 token 配额。手动导入过长章节须拆分后再做模型审稿或记忆提取。暂不包含 EPUB、多用户、GPU 本地模型、自动账单核对及硬性费用预算。

如果模型供应商返回 `unauthorized_client_error`、验证网页、401 或 403，应由供应商确认普通 API 调用权限或更换兼容接口。应用不会伪装成其他客户端来绕过供应商限制。使用私有部署时请先暂停任务，在模型设置中为新接口重新输入密钥。仅使用环境变量的旧部署仍须修改 `.env` 并重建 API 与 Worker 容器。

### 可选的旧版 AgentRouter 客户端通道

自动连载工作台使用 HTTP 接口，无需另装 CLI。以下配置仅用于原有的专用部署。

该网关的官方使用文档提供 Claude Code 接入方式。服务已增加可选的真实 Claude Code 通道，启用以下专用 Docker 配置时会安装官方客户端；普通 API 部署保持轻量。

```dotenv
LLM_TRANSPORT=claude_cli
LLM_BASE_URL=https://agentrouter.org/v1
LLM_MODEL=deepseek-v4-flash
```

```sh
docker compose -f compose.yaml -f compose.cli.yaml up -d --build
```

该通道使用 Anthropic 协议，按平台支持列表选择 Claude、GLM 或 DeepSeek 模型。普通 OpenAI 通道仍保留为 `LLM_TRANSPORT=http`。客户端调用禁用工具、MCP、技能和 Hooks，每次使用独立临时目录，通过标准输入传入文本；密钥只在子进程环境中。输出 token 上限沿用写作任务，调用超时默认 180 秒，允许配置 `CLAUDE_CLI_TIMEOUT=1..240`。客户端通道不支持创作温度参数，模型候选列表来自配置，不能视为实时可用列表。

还需确保服务器能访问主网关。若所在网络无法访问，可在私密 `.env` 中配置自己获准使用的稳定 `HTTPS_PROXY`，并设置 `NO_PROXY=localhost,127.0.0.1,db,redis`。不应依赖固定短 TTL 的网关 IP，也不应把依赖个人电脑在线的临时测试桥接当作长期云部署。

### 火山方舟直接 API

普通模型 API 使用 `LLM_BASE_URL=https://ark.cn-beijing.volces.com/api/v3`，`LLM_TRANSPORT=http`，并填入账号已开通的 Model ID 或 Endpoint ID。模型目录包含尚未开通的模型，列表成功不代表账号有推理权限。收到 `ModelNotOpen` 时，请在方舟控制台开通相应模型，或使用已开通的 ID。服务使用 `max_completion_tokens` 控制完整输出预算；豆包 Seed 模型默认关闭深度思考，避免为小说正文生成额外思考内容。

## 数据与维护

正文、章节历史、记忆、任务和调用用量保存在 PostgreSQL；Redis 保存队列状态。备份不包含模型密钥，请另行安全保存 `.env` 和私有部署的供应商配置文件。

```sh
sh scripts/backup.sh
# 恢复会替换当前小说数据库，先备份，停止进行中的任务后运行：
sh scripts/restore.sh backups/ainovel-TIMESTAMP.dump
```

请勿运行 `docker compose down -v`，它会删除数据卷。普通更新使用 `docker compose up -d --build`。现存数据库升级需要显式迁移，不能仅用建表替代迁移。升级前备份并处理完活动任务，停止 API/Worker 后运行新镜像的迁移，再启动：

```sh
docker compose stop api worker
docker compose run --rm --no-deps api python -m app.migrations --apply
docker compose up -d --no-build
```

API/Worker 启动只检查现存库版本；不在启动时自动升级旧库。全新空库可以初始化。回滚镜像不能撤回新数据语义，必要时使用升级前的一致性数据库备份与对应源码，保留当前数据后再恢复。

## 安全

单用户工作台，登录会话使用 HttpOnly Cookie；模型密钥不会返回网页。公网访问建议配置 HTTPS。开发测试和截图不得包含 API Key。日志及错误提示只输出经过处理的错误信息。

## 开发

后端代码位于 `backend/`，前端位于 `frontend/`，部署配置为 `compose.yaml`。API 路由见后端源码及 [架构说明](docs/ARCHITECTURE.md)，线上默认关闭交互式文档。

```sh
pip install -r backend/requirements-dev.txt
python -m pytest backend/tests -q
cd frontend
pnpm install --frozen-lockfile
node --test tests/*.test.mjs
pnpm build
```

`scripts/verify_postgres.py` 仅在独立的 `ainovel_verify` 数据库运行模拟模型流程与真实数据库并发验证，不调用付费模型，也不触碰正式小说数据。
