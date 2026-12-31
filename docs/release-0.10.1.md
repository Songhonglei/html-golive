# OpenGoLive 0.10.1 · Publish recovery / 发布恢复

## Check an interrupted publish

Save a fresh non-secret request ID before the first attempt. If the command exits
without a receipt, query the same publishing host and HOME.

```sh
id="$(python3 -c 'import uuid; print(uuid.uuid4())')"
printf '%s\n' "$id" > publish-request.txt
golive publish report.html --slug report --request-id "$id" --json
golive status --request-id "$(cat publish-request.txt)" --json
```

- For `committed`, keep the original receipt. Verify the live URL separately.
- For `interrupted_before_commit`, retry the original command with its exact
  inputs and ID. A first publication still uses its original creation options.
- For `unknown`, preserve files, grants and records. Follow the supplied
  recovery instructions. An older registration without proof cannot be
  claimed by slug.

An incomplete private site stays out of the directory. Its page and data
remain closed even if an unexpected file appears. Readers can still open
unrelated pages while registration is paused. During a permission change,
reads wait for the policy write. If the access store is unreadable, the
server refuses access.

This patch also keeps the details button visible on narrow screens and
reports private setup failures consistently in preflight and publish results.

## 中文说明

首次发布和更新都可提前保存请求 ID。命令中断后，在同一实例查询原 ID。
已提交时取回原回执。确认未提交且返回 `interrupted_before_commit` 时，
用原文件、原参数和原 ID 重试。首次创建不要改用 `--update`。
结果为 `unknown` 时保留现场，按 `next_step` 核对权限和数据归属。

私有站点登记期间，公开手册仍可访问。未完成的站点不出现在公开目录，
意外出现的 HTML 也不能提前开放页面和数据。管理端在窄窗口下可以直接打开详情。
预检和正式发布会给出一致的配置错误与处理建议。

## Upgrade / 升级

Back up the entire HOME, external data, group state and configuration before
upgrading. Install the matching CLI and Skill, restart the service, then check
`golive --version`, `golive doctor --json` and a known page. Keep protected
traffic disabled before downgrading to any version that cannot enforce its ACL.

升级前备份 HOME、外部数据、团队组与配置。同步更新 CLI 和 Skill，重启服务后
核对版本、原链接、权限与业务记录。降级到不支持现有权限的版本前先关闭受保护站点的外部访问。

[Team setup](release-0.10.0.md) · [Agent recovery](agents.md#recover-a-publication-after-the-cli-exits-without-output) · [私有站点](private-sites.zh-CN.md) · [Mac 复验](verify-mac.zh-CN.md)
