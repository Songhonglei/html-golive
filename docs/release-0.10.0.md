# OpenGoLive 0.10.0 · Team publishing / 团队发布

[PyPI](https://pypi.org/project/html-golive/0.10.0/) · [Release files](https://github.com/Songhonglei/html-golive/releases/tag/v0.10.0) · [Mac 复验](verify-mac.zh-CN.md) · [34 项验收记录](team-publishing-results.zh-CN.md)

## What changes

A team can open a private ledger to selected members, review a revision against empty test data and put the exact reviewed HTML at the original address. Existing public pages remain public. Older visibility settings need explicit adoption after checking model ownership.

| Workflow | Setup | What to verify |
| --- | --- | --- |
| Personal | Local pages, SQLite | Publish a report, inspect its URL and restore a snapshot |
| Team | Local HTML, verified OIDC, separate HTTPS hosts for public, admin and private content | Read, submit, edit or manage data with site grants. Server-side data supports SQLite, PostgreSQL and MySQL 8.4+ |
| Professional | Add a separate HTTPS preview host and OIDC callback | Review static pages or SQLite apps using isolated test data. Promote HTML without moving test records |

The modes are setup guides. A private site requires self-contained resources and a trusted publishing team. Supabase browser access remains governed by project RLS. Remote HTML storage is outside the private and staged workflows.

## Install or upgrade

```sh
python3 -m pip install --upgrade 'html-golive==0.10.0'
golive --version
golive context --json
```

Keep the extras used by the installation, such as `html-golive[oidc,postgres]==0.10.0`. For an existing instance first back up its HOME, control state, configuration and external data. Restart the service using its original supervisor or `golive serve restart` for a CLI-managed instance. Check `golive doctor` and reinstall the matching Skill in the original target. Stop private traffic before any downgrade to a version that cannot enforce access policy.

## Private sites and review

On a single instance configure verified OIDC with a trusted email claim. Register `/auth/callback` for the admin, private and optional preview hosts. Preserve Host and HTTPS forwarding through the reverse proxy. Disable shared caches for authenticated pages and data.

```yaml
server:
  public_base: https://pages.example.org
  admin_base: https://admin.example.org
  private_base: https://team.example.org
  preview_base: https://review.example.org
auth:
  provider: oidc
  oidc:
    issuer: https://login.example.org
    client_id: golive
    redirect_uri: https://admin.example.org/auth/callback
    verify_signature: true
```

Supply the client secret through `GOLIVE_OIDC_CLIENT_SECRET`. Restart the instance. Use the host CLI for trusted operators only. In the site drawer set **Site access** separately from maintainer rights. Only the owner or a superadmin can promote from the admin UI.

```sh
golive publish ledger.html --slug ledger --owner owner@example.org --access restricted --data-model ledger_v1 --dry-run --json
golive publish ledger.html --slug ledger --owner owner@example.org --access restricted --data-model ledger_v1 --json
golive stage ledger updated.html --group GROUP_ID --dry-run --json
golive stage ledger updated.html --group GROUP_ID --expect BASELINE --json
golive candidate ledger --json
golive promote ledger CANDIDATE_ID --dry-run --json
golive promote ledger CANDIDATE_ID --json
golive status OPERATION_ID --json
```

Use a fresh model for a new private site. Replace the group placeholder with the review group's ID, or omit both group options. Use the stage preflight's baseline and the reviewed candidate's ID. Compare the stored artifact hashes before and after promotion. Check the actual page and data with the intended identity. Preflight skips uploads and AI calls. Committing can invoke configured AI review. A stale baseline requires review again. Discarding permanently removes the selected preview's test data.

[Agent collaboration](agents.md) · [Full acceptance](acceptance.md#optional-full-acceptance) · [Roadmap](roadmap.md)

## 中文说明

个人模式沿用本地文件与 SQLite。团队模式可指定访问成员和组，并独立设置查看、提交、编辑或管理数据的权限。专业模式可为静态页和 SQLite 动态页增加独立预览域名。验收数据从空库开始，发布后保留原站点地址、权限和正式记录。

升级前备份站点、控制状态、配置和外部数据。保留原有安装扩展，重启原服务并更新 Agent Skill。旧版非公开设置需逐站检查和启用。回退到不支持私有站点的旧版本前，先关闭受保护站点流量。

[团队站点部署](private-sites.zh-CN.md) · [预览、晋级与对账](preview-promotion.zh-CN.md) · [中文路线图](roadmap.zh-CN.md)

## Delivery checks

Documentation-only changes run the bilingual site, asset and link checks. Mixed or application changes retain the full CI suite. Newer CI runs supersede older ones on the same PR or main. Only a still-current job with clear macOS capacity evidence and no executed steps is eligible for up to two automatic retries. Publishing requires a successful CI artifact with matching hashes and versions. The [team test report](team-publishing-results.zh-CN.md) identifies the earlier integration build. Its hashes apply only to that build.
