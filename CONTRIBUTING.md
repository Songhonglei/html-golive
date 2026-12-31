# Contributing to html-golive

Thanks for taking the time to contribute! This project is small, so the
process is deliberately lightweight.

## Getting set up

```bash
git clone https://github.com/Songhonglei/html-golive.git
cd html-golive
pip install -e '.[image,dev]'
python -m pytest tests/ -q          # 232 tests, should be all green
```

Everything runs on the Python standard library by default — no database
or cloud account is needed for local development. Optional extras pull
in Pillow (`image`) and boto3 (`s3`).

Try the tool against itself:

```bash
export GOLIVE_HOME=/tmp/golive-dev
golive publish README.md --slug dev-test   # or any .html file
golive serve                               # visit /admin
```

## Offline acceptance

For the 26 Docker, proxy, Supabase and SQL migration checks, see the
[offline acceptance guide](.github/offline-acceptance.md). Prepare the
target platform's dependency wheels and verify the MySQL manifest before
transferring an image to a network-restricted host.

## Making a change

1. **Open an issue first** for anything beyond a typo fix — it saves you
   from writing code that doesn't fit the design.
2. Keep the change focused. One concern per pull request.
3. **Add tests.** Every behaviour change needs a test that fails before
   your fix and passes after it. See `tests/` for the existing patterns
   — `tests/fake_postgrest.py` gives you a real HTTP data backend to
   test against without any cloud dependency.
4. Run the full suite before pushing: `python -m pytest tests/ -q`.
5. CI checks local links, static assets and both landing pages on each change.
   Documentation-only changes stop there. Code, installer, packaged Skill,
   configuration and mixed changes run the full matrix, including macOS,
   all database integrations and installation from the built wheel.
6. A newer commit supersedes older CI on the same PR or main. Pages and
   manual publication run separately. Only an unassigned macOS job with
   explicit hosted capacity annotations can retry automatically (up to
   twice on the current same-repository head). Inspect actual test failures
   directly. Use a successful full run with distributions for publishing.

## Code conventions

- **Python 3.9 compatible.** Every module starts with
  `from __future__ import annotations` so modern type syntax works on
  older interpreters. CI will catch you if you forget.
- **No new runtime dependencies** without discussion. The core install
  is stdlib-only on purpose — it's what makes `pip install html-golive`
  work anywhere, including airgapped hosts.
- **Escape everything you inject.** Values that end up inside a
  `<script>` block go through `golive/inject/_escape.py`
  (`json_for_script` / `safe_comment`); values rendered into the admin
  portal go through the front-end `esc()` helper. There are tests that
  fire XSS payloads at both paths.
- **Fail open on telemetry, fail closed on permissions.** Audit-log
  writes must never break a request; permission checks must run before
  anything else (403 before 400).
- Keep the admin portal self-contained — no external CDN, no frontend
  framework. It has to work on a machine with no internet access.

## Documentation

`docs/index.html` (English) and `docs/index.zh.html` (Chinese) are the
project landing pages published via GitHub Pages. They share the same CSS
and JavaScript — a test asserts those stay byte-identical — but the prose
is maintained by hand. **If you change copy on one page, change it on the
other in the same pull request.**

## Reporting bugs

Include the golive version (`golive --version` or `pip show
html-golive`), your Python version, which backends you configured
(local / Supabase / S3), and what you expected versus what happened.
Redact tokens and internal hostnames before pasting logs.

## Scanner rules and the corpus

If the credential scanner missed something, or blocked a page it should not
have, the most useful contribution is a **sample page**:

```
tests/corpus/must_block/<what_it_covers>.html    # must be refused
tests/corpus/must_pass/<what_it_covers>.html     # must publish cleanly
```

`tests/test_scanner_corpus.py` walks these directories, so a new file is a
new test case — nothing else to wire up. Run it with:

```bash
python3 -m pytest tests/test_scanner_corpus.py -v
```

Two rules for the samples:

- **Assemble secrets from fragments** (`'sk-' + '0123…'`) and use obviously
  fake values, so the repository never carries a literal credential. Never
  paste a real key, even a revoked one.
- **False positives count.** A scanner that cries wolf gets routed around,
  and that habit is what lets a real secret through later. A `must_pass`
  sample is as valuable as a `must_block` one.

See [docs/security.md](docs/security.md#regression-corpus) for the full
format.

## Security issues

Please don't open a public issue for a vulnerability. Email the
maintainer or use GitHub's private security advisory feature instead.

A missed credential shape is a normal bug, not a vulnerability — open an
issue with a `must_block` sample. Use the private channel for anything that
lets someone reach data or run code they should not.

## License

By contributing you agree that your contributions are licensed under the
MIT License, same as the rest of the project.
