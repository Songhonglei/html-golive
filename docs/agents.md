# Use html-golive with your agent

> These installation examples target 0.10.0. Keep the package, CLI, running service and bundled Skill on the same version. See [release scope and validation](release-0.10.0.md).

html-golive exposes the same CLI and bundled AgentSkill to different agents.
Choose an agent that can run local commands, and install the skill into a
directory that agent actually reads. The product is not tied to one client.

中文：使用支持本机命令执行的 Agent，并将随包 Skill 安装到它实际读取的目录。
发布、回滚、安全扫描、站点权限与四种数据库能力沿用同一套 CLI。

## Install the CLI and skill

Create a Python 3.9+ virtual environment in your project and activate it. Then:

```bash
python -m pip install 'html-golive==0.10.0'
golive --version
golive skill install --list-targets
golive skill install
golive skill status
```

The installer detects common project and user skill locations, including
Codex, Claude Code, Cursor and CodeBuddy / WorkBuddy conventions. Check its
reported destination. For another layout, pass your agent's actual **skills
parent directory** explicitly:

```text
golive skill install --target <your-agent-skills-directory>
```

The entry point is `<your-agent-skills-directory>/html-golive/SKILL.md`.
When installing manually, copy the whole skill directory, including
`references/`. If the entry links to `references/workflow-details.md`,
keep it with the matching entry. Earlier packages may include those
steps directly in `SKILL.md`.
Reload the project or task, then confirm the agent has read that skill and
its version matches the CLI. `skill status` checks files; the agent must
separately confirm it loaded them. To replace an old installed copy, add
`--force`; the installer backs up the previous copy.

## Give your agent a first task

Copy this request and replace the source file and slug:

```text
Use the installed html-golive skill to publish ./report.html as report.
Probe the installed CLI version, effective context, doctor output and existing
sites first. Use an isolated GOLIVE_HOME for a new test project and the same
Python environment for every command. If report already exists, update that
site rather than creating a duplicate.

Run the normal security scan; do not waive credential findings. Start a local
listener on 127.0.0.1 and an available port. Verify the resulting page in a real
browser, and return its URL, the /admin URL and the actual validation results.
If something cannot be verified, say which step remains pending.
```

The default setup uses local files and SQLite. Typical commands are:

```bash
golive context
golive doctor
golive list
golive publish report.html --slug report
golive serve start --host 127.0.0.1 --port 8787
golive verify --json
```

Run commands in the project environment with the same `GOLIVE_HOME` and
configuration. `verify` performs real HTTP and database probes, and cleans
up its temporary page and records. It does not replace a browser check.

## Add data or collaboration

- **Four databases:** [SQLite / PostgreSQL / MySQL / Supabase setup and acceptance](backend-validation.md).
- **MySQL:** install `html-golive[mysql]==0.10.0`, then follow the bundled [MySQL runbook](../golive/resources/skill/references/mysql.md). Its database configuration and acceptance steps apply across agents; adapt the skill installation directory to yours.
- **PostgreSQL:** install `html-golive[postgres]==0.10.0` and configure the dedicated server-side DSN as described in the backend guide.
- **Security:** [scanning, blocking rules and optional LLM review](security.md).
- **Collaboration:** [site owners, maintainers and management roles](manual.md#7-access-control), with [admin permissions and audit](manual.md#18-admin-portal).

Client-specific examples, such as [WorkBuddy with MySQL](workbuddy-mysql.md),
are optional adaptations of this workflow, not product requirements.

## Protected previews

Use `golive stage SITE FILE --dry-run --json` before creating a candidate.
For the reviewed artifact, use `golive promote SITE CANDIDATE_ID --json`.
Check the receipt with `golive status OPERATION_ID --json`. See the
[0.10.0 setup guide](release-0.10.0.md) for host, database and approval requirements.

## Conditional project publishing

Use the installed 0.10.0 CLI for these commands. They require
local HTML storage and access to the instance HOME. The normal one-shot
publish command still works without a project file.

```bash
golive publish index.html --slug report --json
golive link report --project . --json
golive diff index.html --project . --json
golive publish index.html --linked --dry-run --json
golive publish index.html --linked --json
golive checkout report --project review-copy --json
golive status OPERATION_ID --json
```

- Keep original sources in version control. Checkout writes the deployed
  artifact (including injected scripts) to a new index.html and refuses
  to overwrite it. The project file .golive.json stores only the stable
  site ID, artifact SHA-256 and last synced baseline. Keep it local.
- Diff compares local HTML or a bundle with uploads disabled to published
  HTML. Injected layers can differ. Use text mode locally for the unified
  diff. JSON contains only identities, hashes and change flags.
- Use --linked for each update. Two writers starting at the same baseline
  cannot both replace it. On baseline_conflict, compare the latest checkout,
  reconcile local work, then explicitly link again. Without a project file,
  pass the baseline from publish --update SITE --dry-run --json via
  publish FILE --update SITE --expect BASELINE --json. Change site metadata
  separately before linking. A plain --update without --expect does not
  assert the version of an earlier checkout.
- A receipt records the exact stored artifact, target URLs, data backend and
  access scope at commit time. It does not test external reachability. On
  write_state=unknown, query the operation ID. A pending operation has no
  confirmed result yet. Inspect the target and any incomplete publication
  marker before retrying. Keep the instance journal in registry.db.

## Recover a publication after the CLI exits without output

On the trusted publishing host, choose a fresh non-secret request ID for each
logical publication. Save it in the caller's job record **before** starting.
Use 1–96 ASCII letters, digits, dots, underscores or hyphens, starting with
a letter or digit. A UUID works. The key belongs to the current GOLIVE_HOME.

```sh
request_id="$(python3 -c 'import uuid; print(uuid.uuid4())')"
printf '%s\n' "$request_id" > publish-request.txt
golive publish report.html --update report --request-id "$request_id" --json
# After reconnecting, use the saved ID without needing the CLI's output.
golive status --request-id "$(cat publish-request.txt)" --json
```

- A committed operation returns its original receipt. Repeating the identical
  command with the same key returns that receipt without publishing again.
  A later change may have superseded that version. Verify the live page separately.
- For an update interrupted before the manifest transaction, status can
  restore the verified prior page using its matching snapshot.
- For a **first private publish**, include `--request-id` in the original
  creation command. Before taking a slug the CLI records the site ID and
  fingerprints of the expected site and grants. A stop before registration,
  after registration or after the initial grants can be retried in place.
  Status checks ownership, destination and publication history. Once the
  page is staged, it also verifies the marker and page digest. The page
  and private data API stay closed during recovery. If status reports
  `interrupted_before_commit`, rerun the exact creation command with the same
  ID. Keep `--slug` and `--access` and omit `--update`. The retry commits the
  page once, without duplicating the site, initial grants or backups.
- Pending first publications stay out of the directory. In the admin list
  and detail response, `publication_pending: true` means the site has no live
  link yet. Before grants are saved, `access_scope` is `pending`. After that,
  the scope reflects the saved grants even if activation is still pending.
  Use the original request ID to check the outcome. An unexpected HTML
  file cannot activate the page or its data API. Preserve that file for
  investigation. Unrelated pages remain readable during registration.
  Page reads still wait for an ACL change to finish and fail closed if
  the access store cannot be read.
- If the creation proof is missing (including older journals), the model
  already has rows or the evidence changed, preserve the site and grants.
  Check `golive doctor --site SITE --json` and `golive access SITE` against
  the original request. Investigate data ownership before restoring from a
  consistent backup. Never remove the marker to release a slug.
- A committed operation interrupted before activation can finish only after
  the operation marker, manifest version, HTML digest and access checks match.
  If the result stays `unknown`, preserve the marker and inspect the site and
  backup. Do not invent another ID to force a retry.
- Changing the source path, content, target or publication options under
  the same ID yields `request_conflict`. For a corrected, explicitly new
  publication use a new ID. Dry runs do not reserve IDs. Keep using
  `--linked` or `--expect` for protection against competing writers.
- Without a caller ID the original `golive status OPERATION_ID` contract
  remains available. A slug alone does not identify one particular update.
