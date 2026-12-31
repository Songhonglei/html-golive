# OpenGoLive roadmap

[中文版](roadmap.zh-CN.md) · [0.10.0 release](release-0.10.0.md) · [Acceptance results](team-publishing-results.zh-CN.md)

[0.10.1](release-0.10.1.md) covers interrupted publishing, pending access and narrow admin panels.

## Delivered in 0.10.0

| Milestone | Shipped | Evidence |
| --- | --- | --- |
| M1 | Consistent model bindings, rollback, security rules and read-only preflight | [#25](https://github.com/Songhonglei/html-golive/pull/25) |
| M2 | OIDC private sites and per-site data grants | [#26](https://github.com/Songhonglei/html-golive/pull/26) |
| M3 | Agent checkout, comparison, version conflicts and receipts | [#27](https://github.com/Songhonglei/html-golive/pull/27) |
| M4 | Isolated previews, exact promotion and reconciliation | [#28](https://github.com/Songhonglei/html-golive/pull/28) |

## Next checks

1. Repeat fresh installation and upgrade on another Mac. Verify the CLI, active service, Skill and restored data.
2. Verify OIDC sign-in, revocation, cache isolation and callback routing on the target enterprise gateway.
3. Evaluate PostgreSQL and MySQL previews only after isolation, concurrency and recovery tests. Keep private remote storage and cross-host coordination under separate review.

[Original design](team-publishing-plan.zh-CN.md) · [Test plan](team-publishing-acceptance.zh-CN.md)

## Historical record through 0.9.8

The following priorities and delivery gates describe earlier releases. Their milestone numbers predate the team publishing plan above.

### Status and evidence

- Diagnostics, CLI, full acceptance and REL-01 lifecycle protection were merged via [PR #7](https://github.com/Songhonglei/html-golive/pull/7) as `c0c54cbf4c97f694a8c59e2044aacacce7cb5782`; runtime baseline: `3af077b`.
- All eight CI checks passed at the runtime baseline; 1182 local tests passed. Earlier independent f2d8254 diagnostic acceptance passed 46 CLI checks and 125 regressions; REL-01 added 16 CLI commands and 143 focused regressions. These checks do not replace 0.9.8 artifact/upgrade acceptance.
- A 16-stage MySQL/Chrome full-acceptance run has passed. Docker and controlled local TLS/proxy paths now have evidence; external remote TLS/enterprise proxies remain unverified. Passing PostgreSQL/Supabase CI does not imply every manual acceptance scenario has run.
- P3 passed independent acceptance for same-host shared login and public wölkli WebDAV. The owned remote collection was confirmed removed. See the [0.9.8 stage summary](stage-summary-0.9.8.md).
- This plan tracks execution: REL-01/REL-02 and REL-03 candidate artifacts are complete. REL-04 candidate installation, upgrade and code rollback passed; the historical accepted artifact has an ID-restore limitation (#11); the DATA-01 source fix has independent acceptance and the remaining P1 CI and installed checks are recorded. Official publication and business deployment are outside this execution. See the [candidate checklist](release-0.9.8.md).

### Implemented; awaiting release delivery

Do not schedule these as new feature work. Carry them into version, installation and upgrade acceptance.

| Capability | Current state | Remaining delivery |
| --- | --- | --- |
| context/doctor port precedence, record PID/HOME identity, drift reporting | Implemented and independently accepted | Candidate version alignment and release-artifact regression |
| Admin test defaults to the running backend; labelled button/result and safe target | Implemented; real MySQL/Chrome accepted | Repeat against installed release artifact |
| MySQL location; separate application-table/model counts | Implemented | Artifact acceptance; scale work remains DATA-02 |
| CLI sort, page controls, JSON mutations, db init help | Implemented | Script compatibility and error-code regression |
| SSL/proxy/MySQL diagnostics; isolated MySQL helper | Implemented; native sandbox lifecycle accepted | Environment coverage under ENV-01/ENV-02 |
| verify --full, browser/SQL/restart evidence and private reports | Implemented; local SQLite/MySQL passed | Artifact acceptance; broader matrix under QA-01 |

### Complete backlog

P0 gates the next release. P1 addresses data and automation reliability. P2 follows demonstrated collaboration demand. P3 first-slice development and independent acceptance are complete for the tested environments. Other NAS targets and cross-host environments have separate acceptance gates. “Pending” is neither an implementation promise nor a declaration of a discovered fault.

| ID | Priority | Work and user benefit | Status / dependencies | Acceptance criteria |
| --- | --- | --- | --- | --- |
| REL-01 | P0 | Protect service identity boundaries in stop/restart/start; avoid affecting unrelated processes or reusing wrong settings | Complete; all eight CI checks passed and code merged, [#8](https://github.com/Songhonglei/html-golive/issues/8) | Reproduce reused PIDs, PID/HOME mismatch and missing health with isolated processes; establish reliable identity before signals; define and test behavior when identity cannot be confirmed |
| REL-02 | P0 | Review and merge PR #7 so users receive accepted fixes | Complete; PR #7 merged | Required CI and independent acceptance pass on final code; no known release blocker; retain review/evidence |
| REL-03 | P0 | Align release versions, docs and artifacts; avoid different code under the same version | Candidate complete; standard CI artifacts and installed acceptance recorded, [#9](https://github.com/Songhonglei/html-golive/issues/9) | Package/CLI/health/Skill/changelog versions agree; build wheel, sdist and Skill distribution; artifact origin and checksums traceable |
| REL-04 | P0 | Accept clean install, upgrade and basic rollback from candidate and official sources | Candidate install/upgrade/code rollback passed; export/import regenerates IDs (#11); official-source acceptance awaits publication | Install outside checkout in a fresh environment; independent CLI and MySQL/Chrome full acceptance; upgrade from old release, confirm running code/data and rollback boundaries; repeat after separately authorized publication |
| DATA-01 | P1 | Exercise backup, restore and migration to protect pages and business data | First slice accepted; complete large/empty-model exports added; [DATA-01](validation-data01.md) / [P1](validation-p1-remaining.md); full-instance boundaries remain | Restore into fresh HOME/dedicated DB; compare pages, row counts/content hashes and critical settings; exercise damaged archives, conflicts, failure/interruption; document exclusions, credentials and external resources |
| OPS-01 | P1 | Upgrade/restart/failure-recovery runbook; reduce user and Agent troubleshooting | First slice and failure runbook complete: uncertain writes, large backups, Docker/TLS recovery; [runbook](recovery.md) | Isolated rehearsal of backup, version-drift detection, failed-restart diagnosis, recovery and cleanup; commands match actual version and preserve business resources |
| AUTO-01 | P1 | Stabilize Agent/CLI contracts and failure paths | Implemented; local parser/config, timeout/disconnect/interruption, conflict/retry and redaction passed; CI/installed acceptance complete; [P1](validation-p1-remaining.md) | Verify exit codes, JSON fields/error codes, repeated runs, timeouts and lost connections; no credential leaks; scripts can decide outcomes without parsing human prose |
| DATA-02 | P1 | Accurate, scalable aggregation/search/sorting/pagination | Implemented; 12,050 rows passed SQLite/live PostgreSQL/MySQL; eight real Supabase CI scenarios and six migration pairs passed; [baseline](validation-p1-remaining.md) | Datasets exceed existing 10,000-row aggregation and 2,000-row search bounds; push aggregation/filtering into DB where possible; never present truncated results as complete; stable pagination and measured query/resource baselines |
| ENV-01 | P1 | Accept Docker MySQL sandbox and failure cleanup; reduce setup friction | Docker 8.4.13 lifecycle, identity, restart persistence, failures and volume cleanup passed locally; Linux dedicated CI passed; [P1](validation-p1-remaining.md) | start/stop/cleanup, retries, port conflicts, missing daemon/image failures covered; private credentials, no secret output; preserve existing containers/volumes; claims match coverage |
| ENV-02 | P1 | Accept remote MySQL TLS and proxy paths; explain connection failures | Controlled local MySQL TLS identity/CA and HTTP/HTTPS CONNECT proxy/timeout passed; external TLS/enterprise proxy remains unverified; [P1](validation-p1-remaining.md) | Valid cert passes; wrong hostname/untrusted CA fail; proxy inheritance/timeouts explained; never disable certificate verification; distinguish from local-DB success |
| QA-01 | P1 | Complete coverage matrix and boundaries for four backends | Per-backend matrix, performance/allocation baseline and reproduction commands recorded; real-backend CI and outside-checkout/Chrome receipts recorded; untested scope explicit; [P1](validation-p1-remaining.md) | Separate contracts, real browser, SQL/server evidence, restart and migration; label each backend/scenario passed/failed/skipped/unverified; supported failures cannot silently downgrade to overall success |
| COLLAB-01 | P2 | Detect editing conflicts; prevent users/Agents overwriting one another | Started on confirmed team demand; local conditional saves, conflict comparison and regression coverage implemented; see [collaboration](collaboration.md) for scope and validation | Version/hash supplied with save; stale writes return explicit conflict and preserve saved content; reload/compare path; two editors and Agent retries covered |
| AUTH-01 | P2 | Group-based site permissions; reduce per-user administration | Started on confirmed team demand; local groups, viewer/maintainer grants, revocation and transactional audit implemented; individual roles preserved; see [collaboration](collaboration.md) | Define personal/group precedence, inheritance and revocation; deny unauthorized requests; prompt revocation and complete audit; identity-source and migration design |
| SCALE-01 | P3 | Shared sessions and inventory of local state dependencies | Same-host shared login and authorization passed independent browser acceptance. Local state dependencies are documented in [scope](shared-state.md) / [validation](validation-p3.md); cross-host HA deferred | Confirm dual-instance/load-balancing need; inventory sessions, keys, files, configuration, caches and jobs; login/logout/revocation consistent across two instances; single-instance users require no added infrastructure |
| STORE-01 | P3 | WebDAV adapter; reuse NAS/Nextcloud/company storage | Public wölkli Cloud FREE lifecycle and cleanup passed independent acceptance. Other targets require separate validation. [Scope](webdav.md) / [validation](validation-p3.md) | Confirm NAS/WebDAV use case and endpoint; publish/read/delete, timeouts, auth and cleanup pass storage contracts; shared page files with server-only credentials; document separate DB/session/backup responsibilities |

REL-01 was reproduced and fixed: stop at ce7b3aa terminated this run's unrelated Python sleeper in a fresh HOME. PID/HOME checks now guard stop, escalation and startup; restart aborts after failed stop and invalid/replaced records are preserved. Independent CLI acceptance and all 16 real MySQL/Chrome stages passed. See [REL-01 validation](validation-rel01.md). Only newly created test resources were controlled; existing acceptance services/databases were not modified.

### Milestone order

| Milestone | Scope | Entry condition | Deliverable / exit gate |
| --- | --- | --- | --- |
| M0: deliver fixes | REL-01 → REL-02 → REL-03 → REL-04 | Traceable implementation and acceptance | Review, final CI and install/upgrade acceptance complete; official-source checks follow authorized release. Review the final 0.9.8 publication scope and select its artifacts |
| M1: single-instance reliability | DATA-01 + OPS-01 → AUTO-01; ENV-01/ENV-02/QA-01 as environments become available | User authorized P1 development before publication; keep publication separate; isolated resources/evidence directories ready | Repeatable recovery drills, Agent failure paths and environment matrix; missing environment remains unverified |
| M2: growing datasets | DATA-02; continue QA-01 | Dataset/performance baseline and measurable targets | Correct large-data aggregation/search/pagination; measured improvements; preserve CLI/page contracts |
| M3: team collaboration | COLLAB-01, then AUTH-01 when justified | Demonstrated multi-editor or team-permission need | No silent overwrite; explicit permission rules, audit and regression evidence; release number decided separately |
| M4: first P3 slice | SCALE-01 / STORE-01 | User authorized development/validation with isolated processes and WebDAV | Same-host sharing and wölkli WebDAV passed independent acceptance. Cross-host HA and other NAS or Nextcloud services require target validation |

Do not invent dates or effort estimates before capacity and environments are confirmed. Split work into issues/PRs before implementation, recording dependencies, acceptance cases, evidence paths and actual coverage. Update task status after delivery; reprioritization must explain user benefit and displaced work.

### Boundaries

- Single-instance Agent publishing, clear diagnosis, recovery and accurate data come first. Shared sessions have little benefit for local CLI/static-token users and must not introduce mandatory shared infrastructure.
- WebDAV adapts page-file storage; it does not automatically provide hosting, shared login, group permissions, database backup or availability guarantees.
- Docker and controlled TLS/proxy checks have evidence; external networks, enterprise proxies and production-scale loads remain separate acceptance boundaries.
- Existing security scanning, permissions and redaction remain release regression requirements. Updating this plan does not authorize merges, publication or deployment.

References: [Full acceptance](acceptance.md) · [Historical validation](validation-2026-10-21.md) · [Backup/restore/migration manual](manual.md) · [Upgrading](upgrading.md)
