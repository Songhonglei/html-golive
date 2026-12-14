---
name: html-golive
slug: html-golive
displayName: html-golive
description: Use when publishing, updating or rolling back self-hosted HTML sites with the local golive CLI, or configuring data storage and site access.
version: 0.9.8
license: MIT
homepage: https://github.com/Songhonglei/html-golive
---

# html-golive

This Skill targets html-golive 0.9.8. Install the matching CLI from PyPI with `python -m pip install "html-golive==0.9.8"`, and keep the running service and installed Skill on the same version. Use the matching 0.9.8 release assets for manual Skill installation.

## Scope and prerequisites

Use only the self-hosted `golive` CLI. If `golive --help` does not list a
needed command, stop and check the installation. Never substitute another
publishing service.

Before the first action in a session, activate the project's virtual
environment if applicable and run:

```bash
golive --version
echo "$GOLIVE_HOME"
golive doctor
golive list
```

Resolve diagnostic failures before making changes. Use `golive context`
to confirm the effective home directory, service and backends. For setup
or a version mismatch, see [installation and checks](references/workflow-details.md#setup).

## Choose the relevant workflow

- [Publish, update, roll back or preview](references/workflow-details.md#sites).
  Use `golive publish` for a file, directory or archive. For an existing
  site, verify its slug or ID and use `--update`. To preview a file
  without publishing, use `golive preview`.
- [Add persistent data](references/workflow-details.md#pages).
  Serve the page with `golive serve`. Set `--data-model` to select the
  namespace and wait for `templateapi:ready` before calling `TemplateAPI`.
  See the [data layer](references/data-layer.md) for API details.
- [Configure storage](references/workflow-details.md#storage).
  Keep `sqlite` unless the user needs `postgres`, `mysql` or `supabase`.
  For MySQL 8.4+, follow the [MySQL setup guide](references/mysql.md).
- [Manage access](references/workflow-details.md#access).
  Check the owner and maintainer roles before changing permissions.
- [Troubleshoot](references/workflow-details.md#troubleshooting).
  Check the [CLI reference](references/cli.md) for commands and options.

## Action boundaries

- Confirm the target and plan before overwriting a live site. For
  `golive rollback`, show the `--dry-run` snapshot list before confirming
  which snapshot to restore.
- For a local check, specify the loopback address and a port explicitly.
  Use `--host 0.0.0.0` only on explicit request. Explain network exposure
  and recommend `GOLIVE_TOKEN` or OIDC.
- Never use `--skip-content-scan` unless explicitly requested. Credential
  findings cannot be waived. Ask the user to remove or replace the
  sensitive value without repeating it.
- Report the actual CLI result and URL. If a write is uncertain, inspect
  the site before retrying.
