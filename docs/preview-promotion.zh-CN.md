# 专业模式下的预览与发布

已有站点可以先生成受保护的预览链接。验收人员只操作候选的测试数据。点「发布此版本」后，原站点沿用当前地址、权限、模型和生产记录，切换到已验收的 HTML。需要回退时，使用站点快照恢复页面。

## 适用范围

| 项目 | 要求 |
| --- | --- |
| 运行方式 | 单个受信任的发布团队，单实例，自托管，本地页面存储 |
| 页面 | 静态 HTML，或通过内置 TemplateAPI 使用 SQLite 的动态页。资源内嵌，保留原站点的模型集合 |
| 预览权限 | 所有者、超管、维护者和选定的验收组可以打开页面、管理测试数据。站点的普通访问授权不会自动授予预览权限 |
| 发布权限 | 所有者或超管。主机 CLI 是受信任的运维入口 |
| 暂不支持 | 远端页面存储、面向外部服务的页面、动态页使用 PostgreSQL、MySQL 或浏览器直连 Supabase |

各版本使用合成数据验收。不要在预览里填入生产数据。管理页接收单个 HTML 文件，CLI 也可打包目录。强规则会阻断发布，弱规则会提示。生成及晋级按实例安全配置执行扫描，启用 AI 复核时可能调用模型。预检不会调用 AI 或上传图片。

## 配置

按[团队站点配置](private-sites.zh-CN.md)启用验签的 OIDC 和三个独立 HTTPS 主机。为预览另配一个 HTTPS 主机，不能与管理、公开或私有主机共用域名。示例配置保留已有服务设置。

```yaml
server:
  public_base: https://pages.example.org
  private_base: https://team.example.org
  admin_base: https://admin.example.org
  preview_base: https://review.example.org
```

将预览主机加入同一个反向代理，保留原始 Host，覆盖转发协议，禁用代理缓存。在身份提供方的同一客户端里增加精确回调 `https://review.example.org/auth/callback`。保持主回调指向管理主机。重启后用独立会话检查登录回跳和撤权。没有配置预览主机时，原发布路径继续可用。

## 管理页

1. 在「站点管理 → 详情 → 预览与发布」选择 HTML 文件和验收组，点「生成预览」。默认仅站点管理人员可用。替换成功后原预览链接失效。
2. 点「打开预览」，将预览链接交给验收人员。确认目标页面、样例提交、权限和扫描提醒。预览的测试库从空库开始。
3. 所有者或超管核对目标地址和指纹，点「发布此版本」并确认。候选链接随后失效。若线上内容或策略已变，先重新创建、验收候选。
4. 不准备上线时点「放弃预览」。该操作会永久删除该候选的测试数据和暂存 HTML。生产站点不受影响。

## 主机 CLI

```sh
golive stage ledger updated.html --group GROUP_ID --dry-run --json
golive stage ledger updated.html --group GROUP_ID --expect BASELINE --json
golive candidate ledger --json
golive promote ledger CANDIDATE_ID --dry-run --json
golive promote ledger CANDIDATE_ID --json
golive status OPERATION_ID --json
golive candidate ledger CANDIDATE_ID --json
```

- 将 `BASELINE` 换成创建预检返回的 `baseline`。保留创建回执中的 `candidate_id` 和 `artifact_sha256`。不需要验收组时省略 `--group GROUP_ID`。浏览器登录之后仍需通过该候选的授权检查。
- `golive preview` 沿用本机调试流程。受保护候选使用 `stage`，用 `promote` 原样晋级。晋级不读取本地源文件。指纹比较使用落盘的最终 HTML，服务端按请求处理私有数据路由和编辑器版本标记。
- 每个站点同时只保留一个活动候选。按 ID 查询可区分 `active`、`replaced`、`published` 和 `discarded`。已发布的同一 ID 重试只返回原回执，即使后来页面已回退。当前线上内容需要另行核对。
- 替换与晋级关闭旧链接，保留历史数据供核对。执行 `golive discard ledger CANDIDATE_ID --json` 清理指定候选的暂存 HTML 和测试库。历史状态与回执保留。仅回退页面时，使用 `golive rollback ledger --dry-run` 查看快照，再用 `golive rollback ledger --snapshot TIMESTAMP` 确认恢复。

## 对账与恢复

站点写锁覆盖校验、保存和切换。清单、绑定、候选状态和发布回执使用同一个本地 SQLite 事务。预览状态和操作记录在实例的 `registry.db` 中，测试库在 `preview-data` 中。单独导出生产站点不包含预览工作区。需要保留验收现场时，停写后备份完整实例和组控制状态。

| 情况 | 处理 |
| --- | --- |
| `baseline_conflict`、`candidate_inactive` | 重新获取站点和当前候选，合并变更后重新验收 |
| `artifact_conflict`、`scan_blocked` | 停止晋级，检查原文件及生效的扫描规则，重新生成预览 |
| `write_state=unknown` | 先按操作 ID 查询。若只有提交后的访问标记尚未清理，查询会核对操作、清单版本、内容哈希和访问约束，再完成该次激活 |
| 仍为 `pending` 或页面不可用 | 暂停写入，核对回执、快照、实际 HTML 和授权。保留标记，从一致备份恢复，或按团队站点恢复流程重新发布已确认版本 |

使用实例内部的回执不能证明企业网关或真实浏览器已可访问。上线后应以目标用户身份核对实际页面和数据权限。
