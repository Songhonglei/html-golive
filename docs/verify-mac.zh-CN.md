# 在另一台 Mac 验证 OpenGoLive 0.10.0

需要 Python 3.9 或更高版本、Google Chrome 和可访问 PyPI 的网络。使用新的终端，避免继承已有实例的 `GOLIVE_*` 配置。以下命令在临时目录验证官方 PyPI 包和同版 Skill，使用本地 SQLite，不接入正式站点。

```sh
work="$(mktemp -d)" && cd "$work"
python3 -m venv .venv
source .venv/bin/activate
export GOLIVE_HOME="$work/home"
python3 -m pip install --index-url https://pypi.org/simple 'html-golive[image,verify]==0.10.0'
golive --version
golive context --json
mkdir -p "$work/skills"
golive skill install --target "$work/skills"
grep '^version:' "$work/skills/html-golive/SKILL.md"
golive verify --full --browser-channel chrome --json --report-dir "$work/acceptance"
open "$work/acceptance/report.md"
```

核对 CLI 和 Skill 版本均为 0.10.0，HOME 指向临时目录，数据后端为 SQLite。完整验收应为 `ok: true`，16 步全部通过。检查浏览器截图、SQL 回读、重启持久化和清理结果。缺少 Chrome 时可安装 Playwright Chromium，再省略 `--browser-channel chrome`。报告目录不能复用，重试时换一个新目录。

## 再试一次协作更新

```sh
printf '<h1>First</h1>' > index.html
golive publish index.html --slug report --json
golive link report --json
golive checkout report --project review --json
printf '<h1>Second</h1>' > index.html
golive diff index.html --json
golive publish index.html --linked --dry-run --json
golive publish index.html --linked --json
golive publish review/index.html --linked --project review --json
```

最后一条应返回非零退出码和 `baseline_conflict`，保留新页面。可用 `golive serve --host 127.0.0.1 --port 18787` 在前台启动，打开 [本机示例](http://127.0.0.1:18787/report) 核对标题为 Second，完成后按 Ctrl+C 停止。

以上验证覆盖本机安装、浏览器与并发写入。若需复核登录和预览，请另按[私有站点](private-sites.zh-CN.md)和[预览与发布](preview-promotion.zh-CN.md)配置独立 HTTPS 主机与 OIDC。分享报告前请移除主机名、用户目录及敏感数据。
