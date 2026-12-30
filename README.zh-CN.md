# html-golive

[![CI](https://github.com/Songhonglei/html-golive/actions/workflows/ci.yml/badge.svg)](https://github.com/Songhonglei/html-golive/actions)
[![PyPI](https://img.shields.io/pypi/v/html-golive)](https://pypi.org/project/html-golive/)
[![Python](https://img.shields.io/pypi/pyversions/html-golive)](https://pypi.org/project/html-golive/)
[![License: MIT](https://img.shields.io/github/license/Songhonglei/html-golive)](https://github.com/Songhonglei/html-golive/blob/main/LICENSE)

**把 HTML 发布到自己的服务器。** 一个人可以分享报告，团队可以指定谁能查看台账、提交记录或维护页面。

**0.10.0 新增** · 私有站点、Agent 协作和受保护预览。用独立测试数据验收改版，发布时沿用验收过的 HTML，保留正式地址、权限和数据。

[版本说明](https://github.com/Songhonglei/html-golive/blob/main/docs/release-0.10.0.md) · [另一台 Mac 复验](https://github.com/Songhonglei/html-golive/blob/main/docs/verify-mac.zh-CN.md) · [Agent 使用指南](https://github.com/Songhonglei/html-golive/blob/main/docs/agents.md) · [路线图](https://github.com/Songhonglei/html-golive/blob/main/docs/roadmap.zh-CN.md) · [English](README.md)

### 在本机发布一份报告

在 Python 3.9+ 虚拟环境中，进入 `report.html` 所在目录，依次执行下面三条命令。

```bash
python3 -m pip install html-golive==0.10.0
golive publish report.html --slug q3
golive serve start --host 127.0.0.1
```

<p align="center">
  <img src="https://raw.githubusercontent.com/Songhonglei/html-golive/main/docs/assets/demo.svg?v=0.10.0" alt="用 html-golive 0.10.0 发布报告、启动本机服务并读取页面" width="760">
</p>

打开 [报告](http://localhost:8787/q3) 或 [管理后台](http://localhost:8787/admin)。这里仅允许本机访问。用完后运行 `golive serve stop`。

---

## 目录

- [为什么选 html-golive](#为什么选-html-golive)
- [快速开始](#快速开始)
- [团队发布](#团队发布)
- [升级](#升级)
- [功能](#功能)
- [架构](#架构)
- [配置](#配置)
- [数据层](#数据层给静态页面一个数据库)
- [安全扫描](#安全扫描)
- [Docker](#docker)
- [路线图](#路线图)

> 📖 **完整用户手册**：[docs/manual.md](https://github.com/Songhonglei/html-golive/blob/main/docs/manual.md)（英文）—— 按任务组织
> 的全功能指南：发布、在线编辑、权限、数据、安全、身份登录、迁移、FAQ。

![管理后台 —— 浅色主题](https://raw.githubusercontent.com/Songhonglei/html-golive/main/docs/assets/admin-workspace/light.png)

<details>
<summary>深色主题</summary>

![管理后台 —— 深色主题](https://raw.githubusercontent.com/Songhonglei/html-golive/main/docs/assets/admin-workspace/dark.png)

</details>

<sub>内置管理后台 `/admin`：站点、数据、权限、统计、审计日志、身份认证、
数据后端、安全扫描、全局参数 —— 支持亮/暗主题、中英双语（右上角切换）。</sub>

## 为什么选 html-golive

- **报告更新，链接不变。** 第一次发布时指定路径。下一次用 `golive publish report.html --update q3` 更新原站点。
- **表单可以保存数据。** 通过 `window.TemplateAPI` 读写记录，默认使用本机 SQLite。可以只允许填表人提交，限制他们查看历史记录。
- **改版可以先试用。** 在配置好独立预览主机后，给验收组发预览链接。静态页和 SQLite 动态页支持按候选版本发布。
- **页面可以回退。** 本地存储默认保留最近 10 个快照。回退恢复页面，保留当前权限和业务记录。

## 快速开始

### 1 · 安装

```bash
pip install html-golive              # 核心
pip install 'html-golive[oidc]'      # + SSO / OpenID Connect 登录
pip install 'html-golive[image]'     # + 图片压缩（Pillow）
pip install 'html-golive[s3]'        # + S3 兼容后端（boto3）
pip install 'html-golive[postgres]' # + 自托管 Postgres（psycopg3）
pip install 'html-golive[mysql]'    # + MySQL 8.4+（PyMySQL）
```

### 2 · 发布

```bash
golive publish index.html --name Demo --slug demo
golive publish ./my-project/ --slug app      # 目录 → 打包为单 HTML
golive publish site.zip                      # zip / tar.gz 同样支持
golive publish page.html --style apple       # 套用 19 种 CSS 风格之一
```

### 3 · 启动服务

```bash
golive serve --port 8787          # 前台运行，Ctrl+C 停止
# → http://<你的主机>:8787/demo

golive serve start                # 或者放到后台跑
golive serve status               # pid、端口、版本
golive serve logs -f
golive serve stop
```

### 日常命令

```bash
golive list                                  # 所有已发布站点
golive publish new.html --update demo        # 覆盖更新
golive rollback demo --dry-run               # 查看快照，确认后 --yes
golive preview draft.html                    # 热更新预览 + 风格面板
golive clone https://example.com --save-only # 克隆公网页面
golive styles                                # 查看 19 种 CSS 风格
golive doctor                                # 一屏环境体检
golive serve status                          # 服务在跑吗？是哪个版本？
golive skill install                         # 让 AI agent 学会正确使用 golive

# v0.3 —— 在线编辑与水印
golive publish page.html --enable-editor --owner you@example.com
golive maintainer add demo teammate@example.com
golive publish page.html --watermark "内部资料"
```

### 在线编辑（v0.3）

```bash
export GOLIVE_EDITOR_TOKEN=$(openssl rand -hex 16)
golive publish report.html --slug q3 --enable-editor --owner you@example.com
golive serve
# 打开 http://localhost:8787/q3?editor_token=<token>&editor_user=you@example.com
# 点右下角 ✏️ → 直接改文字 → 💾 保存（自动先打快照）
```

保存走与发布完全相同的安全扫描管线，只有站点 owner 和 maintainer
能改，每次覆盖前自动生成回滚快照。配置 `auth.provider: oidc` 后，
编辑器直接认登录会话，无需 token 参数。

### SSO 快速上手（v0.8.0）

一行 yaml 接上 OpenID Connect 登录——Google / Keycloak / Authentik /
Auth0 或任意带 discovery 文档的 IdP：

```yaml
auth:
  provider: oidc
  oidc:
    preset: google          # 或 auth0 / okta / azure / keycloak / authentik
    client_id: your-client-id
    redirect_uri: https://pages.example.com/auth/callback
```

生产环境通过 `GOLIVE_OIDC_CLIENT_SECRET` 设置 client secret，通过
`GOLIVE_COOKIE_SECRET` 设置会话 cookie 签名密钥。v0.8.0 起，每个
`id_token` 都会根据 IdP 公开的签名密钥验签（iss/aud/exp/nonce 全部
校验，`alg: none` 直接拒绝），需安装 `pip install 'html-golive[oidc]'`。

> **登录 ≠ 管理权限。** 登录只是证明"你是谁"，不等于有管理权限。
> 超管邮箱需单独配置：
> ```yaml
> admin:
>   admins: [alice@corp.example]
> ```
> 常见错误：把 `admins:` 写在顶层——那样不生效。详见
> [手册 §16](https://github.com/Songhonglei/html-golive/blob/main/docs/manual.md#16-identity--login)。

## 团队发布

在发布主机上使用 CLI。站点默认公开，私有站点需要本地页面存储、验签的 OIDC 和独立 HTTPS 域名。页面及数据的访问授权与站点维护权限分开设置。

| 使用方式 | 适用场景 | 数据支持 |
| --- | --- | --- |
| 个人模式 | 发布公开报告 | 默认 SQLite |
| 团队模式 | 指定成员查看、提交、编辑或管理数据 | SQLite、PostgreSQL、MySQL 8.4+ |
| 专业模式 | 独立预览域名、验收后原样发布 | 静态页或 SQLite 动态页 |

![预览发布与站点访问授权](https://raw.githubusercontent.com/Songhonglei/html-golive/main/docs/assets/admin-workspace/team-zh.png)

为已有站点创建预览，用测试数据验收后，按候选 ID 发布。

```sh
golive access ledger
golive stage ledger updated.html --dry-run --json
golive stage ledger updated.html --expect BASELINE --json
golive promote ledger CANDIDATE_ID --json
```

将 BASELINE 换成预检返回的基线。打开预览核对内容，再把确认过的候选 ID 填入最后一条命令。单文件本机调试仍用 `preview`。多个 Agent 可通过 `link`、`checkout`、`diff` 和 `publish --linked` 避免相互覆盖，结果不确定时用 `status 操作ID` 对账。

[私有站点配置](https://github.com/Songhonglei/html-golive/blob/main/docs/private-sites.zh-CN.md) · [预览与晋级](https://github.com/Songhonglei/html-golive/blob/main/docs/preview-promotion.zh-CN.md) · [四后端指南](https://github.com/Songhonglei/html-golive/blob/main/docs/backend-validation.md)

## 升级

```bash
pip install -U html-golive
golive serve restart     # 已在跑的服务不重启就还是旧代码
golive doctor            # 确认 CLI 版本与运行中服务版本一致
```

两个最容易踩的坑：

- **升级代码不会升级正在运行的服务。** 重启它，然后用 `golive doctor`
  确认两个版本对上了。
- **v0.7.0 之前 clone 的仓库 `git pull` 会失败。** 那次发布 force push
  重写了 `main` 的历史。恢复命令见下面的文档（现在 `main` 已禁止
  force push）。

📖 **[docs/upgrading.md](https://github.com/Songhonglei/html-golive/blob/main/docs/upgrading.md)** —— PyPI / pipx / git 三条升级
路径、v0.7.0 历史重写的恢复步骤（有无本地改动两种）、0.6→0.7 数据层默认
改为 SQLite 的行为变化，以及如何回退。

## 功能

**发布与内容**
- 单 HTML / 目录 / zip / tar.gz 发布，资源自动打包
- 19 种内置 CSS 美化风格（`--style`，`GOLIVE_FONT_CDN_BASE`
  自定义字体源）
- 图片压缩（`--compress`）+ 可插拔图床（`GOLIVE_UPLOADER_CMD`
  命令模板，或原生 S3 上传器）
- 网页克隆（`golive clone <url>`），支持静态快照模式

**运维**
- 短域名保留字 + 占用双重校验
- 每站点 10 份快照回滚
- 内置静态服务，带 JSON API 与健康检查端点
- 热更新实时预览 + 风格切换面板
- `golive doctor` 一屏报告：CLI 与运行中服务的版本比对、三层后端的
  路径与规模、skill 安装状态、审计日志
- 后台服务管理：`golive serve start|status|stop|restart|logs`

**数据与后端** *(v0.2；SQLite 数据层 v0.7)*
- `window.TemplateAPI` / `window.SupabaseAPI` 注入——静态页面零服务端
  代码获得真实数据库
- 三层后端各自独立切换：
  - **storage**（站点 HTML）：`local`（默认）/ `s3` / `supabase`
  - **registry**（站点元信息）：`sqlite`（默认）/ `postgres` / `mysql` / `supabase`
  - **data**（TemplateAPI 数据行）：`sqlite`（默认）/ `postgres` / `mysql` /
    `supabase` / `none`
  默认三层全本地——SQLite 文件落在 `GOLIVE_HOME` 下，无需注册任何服务；
  需要多机共享时，一个 Supabase 项目可以同时承载三层。
- `golive migrate-check` —— 从其他 golive 部署迁移页面
- Docker Compose 部署（含可选 MinIO profile）

**编辑、身份与水印** *(v0.3；签名验签 OIDC v0.8)*
- 浏览器在线编辑器（`publish --enable-editor`）：contenteditable 文字
  编辑，保存 API 复跑完整安全管线、覆盖前先打快照、owner/maintainer
  权限控制（`golive maintainer add/remove/list`）
- 页面水印（`--watermark [文本]`）：canvas 平铺身份水印——OIDC 用户 /
  静态文本 / 页面 meta 标签三选一；可选访问上报 webhook；
  `GOLIVE_WATERMARK_OFF=1` 全局禁用
- **签名验签 OIDC 登录**（v0.8.0）：`auth.provider: oidc`，支持
  Google / Keycloak / Authentik 等任意带 discovery 文档的 IdP；PKCE
  + 签名会话 cookie；每个 `id_token` 都校验 IdP 签名密钥
  （iss/aud/exp/nonce，`alg: none` 拒绝）；内置常见 IdP 预设；
  管理 API 与编辑器 API 均认会话
- 可选 **LLM 安全复核**：弱命中送任意 OpenAI 兼容端点二次判定
  （`security.llm.*`），失败保守降级，支持 `strict_mode` 硬门槛

**运营管理门户** *(v0.5；配置入库 v0.8)*
- `/admin` Web 管理门户：站点列表/搜索、基本信息编辑、maintainer 与
  owner 移交管理、快照回滚、输入 slug 确认删除——按角色隔离
  （owner / maintainer / 超管，超管名单来自 `admin.admins` 或
  `GOLIVE_ADMINS`）；超管另有统计看板与审计日志页；全部操作
  也可通过 `/api/admin/*` JSON API 脚本化调用
- **9 页管理后台**（v0.8.0）：身份、数据后端、安全、全局参数——
  全部通过 Web UI 配置，**配置入库**：设置保存到注册表，重启后
  生效，无需手编 yaml

**AI agent skill** *(v0.7)*
- `golive skill install` 把随包分发的 AgentSkill 装进 agent 的 skills
  目录（自动探测位置）：教它先探测环境再动手、按 slug 更新而不是重复
  发布、正确接入 `TemplateAPI`，并明确区分「本地自部署 CLI」与任何同名
  的托管服务
- skill 打在 wheel 里，离线可装；`golive skill status` 提示版本漂移

**安全**
- 每次发布凭证/隐私信息扫描（YAML 可扩展规则）
- 拦截信息足以定位是哪个凭证，但不重印它；`redact_mode: strict` 连
  host/库名一起不打印，适合拦截记录会进共享 CI 日志的场景 *(v0.9)*
- 每次发布记 manifest，`golive doctor --site` 可发现页面在 golive
  之外被改过 *(v0.9)*
- 服务端与压缩包解压均做路径穿越防护
- 管理 API token 保护（`GOLIVE_TOKEN`）

## 架构

```
┌────────────── golive core（纯逻辑） ──────────────────────┐
│ 打包 / 图片压缩 / CSS 风格 / 克隆 / 预览 /                │
│ 安全扫描 / 短域名校验                                     │
└──────┬──────────────────┬──────────────────┬──────────────┘
  StorageBackend    RegistryBackend     DataBackend
  站点 HTML/资源     站点元信息          TemplateAPI/SupabaseAPI
       │                  │                  │
  local-fs / s3 /    sqlite / postgres / mysql /   sqlite（本地文件）/
  supabase storage   supabase             postgres / supabase（PostgREST）/ none
       │
  AuthProvider: none（默认）/ token（GOLIVE_TOKEN）/ oidc（通用 OIDC）
```

所有数据存放在 `GOLIVE_HOME`（默认 `~/.golive/`）：

```
~/.golive/
├── sites/<site_id>/index.html   已发布内容
├── backups/<site_id>/           回滚快照（最多 10 份）
├── registry.db                  SQLite 注册表 + 可管理超管名单
├── data.db                      SQLite 数据层（TemplateAPI 数据行）
├── audit.log                    管理操作审计流水
├── logs/                        运行日志
└── cache/                       风格备份等缓存
```

默认后端下，以上 SQLite 文件与目录就是全部持久化——不依赖任何外部服务。
使用 `TemplateAPI` 的页面通过 `golive serve` 的 `/api/data` 端点读写
`data.db`，因此页面必须由服务端访问，直接以 `file://` 打开无效。
详见 [docs/data-layer.md](https://github.com/Songhonglei/html-golive/blob/main/docs/data-layer.md)。

## 配置

团队使用可参考[私有站点配置、授权与恢复](docs/private-sites.zh-CN.md)。

零配置即可使用。两层配置，**环境变量永远覆盖 yaml**：

### golive.yaml（后端选型）

查找顺序：`--config <path>` → `$GOLIVE_CONFIG` → `./golive.yaml` →
`$GOLIVE_HOME/golive.yaml`。完整注释样例：
[golive.example.yaml](https://github.com/Songhonglei/html-golive/blob/main/golive.example.yaml) · 后端组合实例：
[docs/backends.md](https://github.com/Songhonglei/html-golive/blob/main/docs/backends.md)

### 环境变量

| 变量 | 用途 |
|---|---|
| `GOLIVE_HOME` | 数据目录（默认 `~/.golive/`） |
| `GOLIVE_TOKEN` | 保护 `/api/sites`（Bearer 或 `X-Golive-Token`） |
| `GOLIVE_EDITOR_TOKEN` | 在线编辑器保存令牌（未设则回落 `GOLIVE_TOKEN`） |
| `GOLIVE_WATERMARK_TEXT` / `GOLIVE_WATERMARK_OFF` | 水印文本 / 全局禁用开关 |
| `GOLIVE_OIDC_CLIENT_SECRET` / `GOLIVE_COOKIE_SECRET` | OIDC client secret / 会话 cookie HMAC 密钥 |
| `GOLIVE_LLM_BASE_URL` / `GOLIVE_LLM_MODEL` / `GOLIVE_LLM_API_KEY` | LLM 安全复核端点 |
| `GOLIVE_FONT_CDN_BASE` | 替换 `fonts.googleapis.com` 为自有字体镜像 |
| `GOLIVE_UPLOADER_CMD` | 图片上传命令模板（`mytool up {file}`） |
| `GOLIVE_SUPABASE_URL` / `_ANON_KEY` / `_SERVICE_KEY` | Supabase 后端 |
| `GOLIVE_S3_AK` / `GOLIVE_S3_SK` | S3 兼容后端 |
| `FIRECRAWL_API_KEY` | `golive clone` 重 JS 页面的可选降级通道 |

### 网络行为

默认的本地文件和 SQLite 配置可在本机运行。启用 OIDC、外部数据库、远端存储、图床或 AI 复核后，相关操作会连接你配置的服务。发布预检不上传图片，也不调用 AI，但可能检查数据库连接。

`golive clone` 会访问目标网址，`golive preview` 首次运行会尝试下载 Tailwind 缓存。页面自身的外部资源和注入样式中的字体也可能发起网络请求。可用 `GOLIVE_FONT_CDN_BASE` 配置字体镜像。

## 数据层：给静态页面一个数据库

无需写任何服务端代码。默认用 SQLite，开箱即用；不够用时再换成你自己的
PostgreSQL 或 Supabase 项目：

```bash
golive publish app.html --data-model myapp_v1   # sqlite：零配置
golive serve
```

页面里直接调用：

```js
// 命名空间化记录存储
await TemplateAPI.upsert({ name: 'vote:alice', content: {n: 1} });
const { total, list } = await TemplateAPI.listAll();

// 或直连表操作
const { rows } = await SupabaseAPI.query('feedback', { limit: 50 });
```

四种后端，两种形态：

| 后端 | 形态 | 配置 |
|---|---|---|
| `sqlite` | 服务端代理 | 无需配置——默认 |
| `postgres` | 服务端代理 | `pip install 'html-golive[postgres]'` + `GOLIVE_PG_DSN` |
| `mysql` | 服务端代理 | `pip install 'html-golive[mysql]'` + `GOLIVE_MYSQL_DSN`（MySQL 8.4+） |
| `supabase` | 页面直连 | Supabase 项目 + anon key |

**服务端代理**型（sqlite、postgres、mysql）由服务端持有数据库连接，页面调用
golive 自己的 `/api/data`，凭据和 Postgres DSN 都不会进入浏览器。
**页面直连**型（supabase）把 anon key 嵌进 HTML，因此必须配置 RLS。

API 签名是**稳定契约**——在任何 golive 部署上开发的页面，换个部署零改
动可跑。完整指南（含 RLS 安全须知）：[docs/data-layer.md](https://github.com/Songhonglei/html-golive/blob/main/docs/data-layer.md)。

> **说明**：未配置 data backend 时 `--data-model` 发布依然成功——页面
> 注入的是 stub API，调用时报清晰的"data backend 未配置"错误（发布时
> 也会打印警告提示）。

从其他部署迁移页面？先跑 `golive migrate-check page.html`，它会报告
所有部署专属引用（[迁移指南](https://github.com/Songhonglei/html-golive/blob/main/docs/migrate-from-intranet.md)）。

## 安全扫描

每次发布都按内置规则扫描——API key、私钥、数据库连接串、个人信息等。
强特征命中直接阻断发布；弱特征命中仅告警——还可以选配任意 OpenAI 兼容
LLM 做语义二次判定（`security.llm.base_url`，OpenAI / Azure / Ollama /
自建网关均可）。未配置时维持纯规则判定；`strict_mode: true` 则"没有 AI
复核不发布"。可用自己的 YAML 扩展规则，内容提示可用 `--skip-content-scan` 静音；强凭证命中始终拦截。
详见 [docs/security.md](https://github.com/Songhonglei/html-golive/blob/main/docs/security.md)

## Docker

```bash
docker compose up -d golive                 # golive serve 跑在 :8787
docker compose --profile minio up -d        # 加本地 S3（图床用）
```

## 路线图

0.10.0 已交付 M1–M4，覆盖发布预检、私有站点、Agent 协作和隔离预览。下一步验证另一台 Mac、企业 OIDC 和反向代理。更多预览数据库需先通过隔离与回退验收。

[完整路线图](https://github.com/Songhonglei/html-golive/blob/main/docs/roadmap.zh-CN.md) · [34 项验收结果](https://github.com/Songhonglei/html-golive/blob/main/docs/team-publishing-results.zh-CN.md)

## 参与贡献

欢迎提 issue 和 PR——开发环境搭建、代码约定、以及怎样算一份好的缺陷报告，
都写在 [CONTRIBUTING.md](https://github.com/Songhonglei/html-golive/blob/main/CONTRIBUTING.md) 里。整套测试离线即可运行，不需要
任何云账号：

```bash
pip install -e '.[image,dev]'
python -m pytest tests/ -q
```

## 许可证

[MIT](https://github.com/Songhonglei/html-golive/blob/main/LICENSE) © 2026 Songhonglei

---

English documentation: [README.md](https://github.com/Songhonglei/html-golive/blob/main/README.md).

[四种数据库后端的配置与验收](https://github.com/Songhonglei/html-golive/blob/main/docs/backend-validation.md)。
