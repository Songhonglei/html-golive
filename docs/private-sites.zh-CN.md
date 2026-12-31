# 团队站点访问与恢复

个人模式沿用公开发布。团队模式可以把站点设为「登录后可访问」或「指定成员」。专业模式可按需使用外部数据库。当前实现面向单个服务实例、一个可信发布团队、本地页面存储，支持静态 HTML 和经服务端代理的 SQLite、PostgreSQL、MySQL 8.4+ 数据。专业模式可选用[受保护预览与晋级](preview-promotion.zh-CN.md)，动态预览仅支持 SQLite。

## 配置

安装 OIDC 可选依赖，配置登录服务和三个独立 HTTPS 主机。管理和私有主机各注册一个精确的回调地址，路径均为 `/auth/callback`。运行时通过环境变量提供客户端密钥。选择能提供受控、唯一邮箱的身份源，确认用户邮箱由身份源核实。每个访问源独立建立登录会话。

```yaml
server:
  host: 127.0.0.1
  public_base: https://pages.example.org
  private_base: https://team.example.org
  admin_base: https://admin.example.org
auth:
  provider: oidc
  oidc:
    issuer: https://login.example.org
    client_id: golive
    redirect_uri: https://admin.example.org/auth/callback
    verify_signature: true
admin:
  admins: [owner@example.org]
```

适合单机的 Caddy 示例。将主机名替换为实际域名，代理仅向回环地址转发，并覆盖转发协议。公网入口只暴露这三个虚拟主机，健康检查留给本机。

```caddyfile
pages.example.org, team.example.org, admin.example.org {
    @health path /health
    respond @health 404
    reverse_proxy 127.0.0.1:8787 {
        header_up Host {host}
        header_up X-Forwarded-Proto https
    }
}
```

重新启动目标服务，在管理主机访问 `/admin`。管理员在「权限管理」维护团队组，所有者或超管可在「站点管理 → 详情 → 站点访问」选择范围、成员和权限。每个站点的管理权限与页面数据权限分别配置。管理和私有地址各自设置 Cookie，部署时请关闭代理对授权页面和数据的缓存。

## 发布和授权

```sh
golive publish ledger.html --slug ledger --owner owner@example.org --access restricted --data-model ledger_v1 --dry-run --json
golive publish ledger.html --slug ledger --owner owner@example.org --access restricted --data-model ledger_v1
golive access ledger
golive access ledger --visibility restricted --member reviewer@example.org=view --member reporter@example.org=submit
golive publish updated.html --update ledger
```

`access` 只带站点参数时读取现状。指定范围时会替换整份成员及组授权，多个条目重复传 `--member 邮箱=角色` 或 `--group 组ID=角色`。主机 CLI 供受信任的运维人员使用。公布受保护站点前核对其站点 ID 和数据模型，明确指定 `--visibility public --confirm-public 站点ID`。开放会同时影响页面和绑定数据，公开页按原有公开接口规则访问。

| 角色 | 权限 |
| --- | --- |
| view | 查看页面和记录 |
| submit | 查看页面，用 TemplateAPI.create 新增记录 |
| edit | 查看、新增、修改及排序 |
| manage | 查看、新增、修改及删除 |

登录范围可设置默认角色，成员和组的额外授权按并集合并。仅提交表单应直接调用 create，避免使用依赖读取的 upsert。组成员变化在下一次请求生效。撤权后已下载的内容仍在接收方手中。

## 检查和迁移

- 使用 `golive access 站点` 检查当前授权。旧版存储的非公开意向显示为待确认。原公开站点需显式开启访问控制。执行前检查历史副本和共享模型，为目标站点分配独占模型。
- 私有资源使用打包内嵌或 data URL。私有发布关闭图床上传，阻断未内嵌引用，页面由 CSP 约束外部请求。只发布受信任的 HTML 和脚本。私有页面的附件可用内嵌数据，远程页面存储和浏览器直连数据源需先迁移。
- 预检检查配置和输入。发布、保存和回退还会检查最终内容。模型不兼容时先恢复兼容版本。若出现未完成发布，核对备份、实际 HTML 和模型，使用已确认的源文件及明确模型重新发布。
- 备份时先暂停写入。受保护实例使用完整导出，另行妥善备份控制状态、站点目录、配置和身份源。恢复到空实例时先恢复团队组和配置，按原 ID 核验，导入后回读站点、记录及权限。组无法对应时导入会停止。旧版本无法执行私有访问策略，降级前先切断外部流量。
- 保护策略位于 `GOLIVE_HOME/site-access`，与本地保护标记配套。恢复整个目录及标记，不要单独移除权限文件。策略有冲突时暂时关闭访问，使用一致备份恢复。暂不支持跨主机共享权限状态。

## 自动化发布失败时

每次发布前先生成一个非敏感的请求 ID，保存到任务记录。首次发布和更新都可以带上它。
例如，首次发布私有台账时运行以下命令。将 ID 换成已保存的 UUID。

```sh
golive publish ledger.html --slug ledger --access restricted --owner owner@example.org --data-model expenses --request-id ID --json
golive status --request-id ID --json
```

- 返回 `committed` 时，原回执已保存。同一请求重试会返回这份回执。
- 返回 `interrupted_before_commit` 时，用原文件、原参数和原 ID 重试。首次发布保留
  `--slug` 和 `--access`，不要改成 `--update`。占用别名前，系统会把站点 ID 和预期权限摘要关联到请求。
  如果中断时还没有写页，重试会沿用原登记，补齐尚未完成的步骤。已有暂存页时会校验后再提交。
- 返回 `unknown` 时，保留登记、权限库和业务数据。登记阶段可能还没有页面和 `.publishing` 标记，
  不要手工创建或删除标记。用
  `golive doctor --site SITE --json` 和 `golive access SITE` 核对站点归属、权限、模型和备份。
  旧操作缺少创建凭据、现场有变动或模型已有记录时，系统不会自动接管。不要删站或换 ID 抢占别名。
  详见[恢复步骤](agents.md#recover-a-publication-after-the-cli-exits-without-output)。

首次发布未完成时，公开目录不会显示站点标题、别名或更新时间。权限尚未写入时，管理端显示“待发布”。
权限写入后，详情会显示实际访问范围。发布完成前不提供访问链接，请用原请求 ID 核对结果。
即使站点目录中意外出现了 HTML 文件，未完成的首次登记也不能用它开放页面或读写站点数据。
请保留异常文件，核实来源后再处理。其他公开页面在新站点等待登记时仍可读取。
修改访问权限时，页面请求会等待权限写入完成。权限库不可读时，服务会暂停提供页面和数据。

预检和正式发布的 JSON 中可读取 `code`、`stage` 和 `next_step`。
有操作 ID 时，按操作 ID 查询也能取得原失败原因。

| 错误码 | 解决方式 |
| --- | --- |
| verified_oidc_required | 启用 OIDC，配置 issuer、client_id 及签名验证。 |
| private_origins_required / oidc_callback_required | 为不同用途配置独立 HTTPS 主机，核对管理回调和身份提供方登记。 |
| data_proxy_required | 使用内置数据代理，迁移浏览器直连数据及调用代码。 |
| local_storage_required | 迁移到本地 HTML 存储，再启用私有访问。 |
| model_conflict | 更新时保留原模型，新建时使用未占用的独立模型。 |
| access_unavailable | 从同一备份恢复权限库和保护标记，核对授权后再操作。 |
