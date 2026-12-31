# Offline preparation for ECS acceptance

Use a disposable test stack. The two suites have 26 cases: 11 sandbox,
1 proxy, 8 live Supabase and 6 SQL migrations. A blocked download belongs
in the environment report. Keep the candidate unchanged.

## Prepare the image on a connected host

Use the sandbox tag from `.github/workflows/ci.yml`. In a successful
`environment` run, download `mysql-image.json` from the
`environment-acceptance` artifact. It records the pulled repository
digest, the selected platform manifest and the local image ID separately.
The repository digest can identify a multi-platform index. The local
image ID can differ from the platform manifest. Compare like with like.

For a Linux x86-64 target, use an isolated Docker host with the same
platform. If the artifact is missing, establish the expected digest from
a trusted registry or approved mirror before transfer. Do not guess it
from a tag or reuse an older run's digest without checking.

```bash
set -eu
umask 077
docker pull --platform linux/amd64 mysql:8.4.13 > mysql-pull.log
digest=$(awk '/^Digest: sha256:[0-9a-f]+$/ { print $2 }' mysql-pull.log)
test -n "$digest"
python3 .github/scripts/mysql_image.py mysql:8.4.13 --pull-digest "$digest" > mysql-image.json
```

Verify the platform and manifest against the trusted record. If the tag
has moved, investigate before proceeding. For a mirror, use its full
repository name with the **verified platform digest** and compare the
image configuration and layer digests with that manifest before assigning
the expected tag in the isolated daemon. Never substitute `latest`.

```bash
docker image save -o mysql.tar mysql:8.4.13
sha256sum mysql.tar mysql-image.json > image.sha256
```

Transfer over an authenticated channel. Protect the checksum file and
verify it independently. On the target, first check whether the tag
already exists. If it points to a different image, use another isolated
daemon. Do not overwrite a shared tag.

```bash
sha256sum -c image.sha256
docker image load -i mysql.tar
docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Id}}' mysql:8.4.13
```

Check the OS and architecture. If the target uses a different image
store, verify the imported configuration and layers against the saved
platform manifest instead of assuming local IDs match. Check the running
sandbox's SQL version. Keep only sanitized image metadata as evidence.

## Verify original blobs without network access

An imported archive can have a different local ID and repository digests.
For a disconnected host, retain the original registry index, its platform
manifest and the original, compressed OCI blobs from the trusted download.
A Docker save archive alone may not contain these exact bytes.

Obtain the expected index digest independently for the chosen tag and
platform. Set `TRUSTED_INDEX` to that full `sha256:...` value. The blob
directory must contain the configuration and each layer as a regular file
named by the 64 hexadecimal digits of its digest.

```bash
python3 .github/scripts/mysql_image.py mysql:8.4.13 \
  --platform linux/amd64 --expected-index "$TRUSTED_INDEX" \
  --index index.json --manifest platform-manifest.json \
  --blobs blobs/sha256 > mysql-image.tmp
mv mysql-image.tmp mysql-image.json
```

With `set -e`, a mismatch stops the command sequence before the rename.
The `offline-oci` result proves the supplied bytes match the trusted index.
Verify the local import and SQL version separately. The `online-pull` path
uses the receipt from the current pull and resolves the immutable index and
platform digests. A timeout leaves the registry result unknown. The CI job
records a warning and retains the test results when metadata is unavailable.

## Prepare the dependency cache

Use the same OS, CPU, Python minor version and ABI as the target when
possible. For Linux x86-64 and CPython 3.11, set `WHEEL` to the exact
verified candidate wheel in the release bundle. Use a fresh empty cache.

```bash
mkdir -m 700 wheelhouse
python3 -m pip download --only-binary=:all: --dest wheelhouse \
  --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 \
  --python-version 311 --implementation cp --abi cp311 \
  "$WHEEL" pytest pytest-timeout Pillow 'cryptography>=41' \
  'psycopg[binary]>=3.1' 'PyMySQL[rsa]>=1.1.1'
# The application is installed only from the original verified bundle.
rm "wheelhouse/$(basename "$WHEEL")"
(cd wheelhouse && sha256sum *.whl > SHA256SUMS)
```

On a Mac use `shasum -a 256` instead of `sha256sum`. If no compatible
binary exists, prepare on a matching Linux host. Preserve the project's
dependency constraints. The wheel count can change between runs.

On the ECS host, verify the original ZIP, its inner checksums and its
distribution manifest before using the wheel. If unzip is unavailable,
use `python3 -m zipfile -e "$ZIP" "$RUN"` with a fresh private directory.
Verify the transferred wheelhouse against the trusted checksums.

```bash
(cd wheelhouse && sha256sum -c SHA256SUMS)
python3 -m venv "$RUN/venv"
PY="$RUN/venv/bin/python3"
"$PY" -m pip install --no-index --find-links="$PWD/wheelhouse" \
  "$WHEEL" pytest pytest-timeout Pillow 'cryptography>=41' \
  'psycopg[binary]>=3.1' 'PyMySQL[rsa]>=1.1.1'
"$PY" -m pip check
```

## Run and reconcile

Copy the matching tests and `scripts/mysql_sandbox.py` to an isolated
directory outside the checkout. Check that the imported package is in
the venv's site-packages and matches the candidate wheel. Run the two
groups separately with `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` and
`python3 -m pytest -p pytest_timeout` in the venv.

1. Run `test_sandbox_environment.py` and `test_proxy_tls_environment.py`
   with `GOLIVE_TEST_DOCKER=1`, `--timeout=300 -o junit_family=legacy`
   and `--junitxml=environment-results.xml`.
2. Supply the four [Supabase test settings](../docs/backend-validation.md),
   `GOLIVE_PG_DSN` and `GOLIVE_MYSQL_DSN` only to the second group.
   Verify that the migration PostgreSQL database is separate from
   Supabase. Run `test_supabase_live.py` and `test_sql_backend_migration.py`
   with `--timeout=60 --junitxml=supabase-results.xml`.

Check both exit codes and run `.github/scripts/check_acceptance.py`
with `environment` or `supabase` followed by its JUnit path. Retain the
candidate SHA, platform manifest, dependency hashes and sanitized results.
Never include environment dumps, DSNs, keys or raw credential files.

For setup failures the fixture drops the two tables after a confirmed
transaction and removes a bucket only after confirmed creation. A timeout
can leave the result unknown. Inspect the exact generated name against
the test stack's baseline before cleanup. Never bulk-delete by prefix.
After any run, verify tables, policies, buckets, objects, containers,
volumes and ports against the baseline, including after forced exits.
