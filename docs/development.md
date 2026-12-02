# Development

See [architecture](architecture.md) before changing ownership, routing, or
network code. The project targets Python 3.12+, uses Pydantic v2 and asyncio,
and configures strict Pyright and Ruff in `pyproject.toml`.

## Environment

From the repository root:

```bash
uv sync --dev
uv run python --version
```

`uv.lock` records the dependency resolution. To use an existing lock without
updating it, use `uv sync --dev --frozen`. Optional compressor dependencies can
be installed with `uv sync --dev --extra snappy --extra zstd`.

An alternative using a virtual environment and the declared development group
(requires a pip version supporting `--group`):

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e . --group dev
```

Use the project's declared dependencies; do not add a new test/type-check tool
just to run a local check. The commands below use `uv run`; the equivalent
commands work directly inside an activated development environment.

## Tests without MongoDB

```bash
uv run pytest tests/unit tests/functional -q
```

- `tests/unit/api`: API, cursor and session behavior with injected executors.
- `tests/unit/execution`: composition, routing and command preparation.
- `tests/unit/topology`: server selection, read preferences, and one-shot discovery.
- `tests/unit/network`: transport, codec, authentication and pool lifecycle.
- `tests/unit/models`, `configuration`, `schema`: validation and pure helpers.
- `tests/functional`: actual wire exchanges against local asyncio TCP servers.

Functional tests do not need MongoDB but do require permission to open local
listening sockets. pytest-asyncio uses `asyncio_mode="auto"`; async pytest
tests do not need individual asyncio markers.

Run the complete suite with live integration explicitly disabled:

```bash
KOVER_RUN_INTEGRATION=0 uv run pytest tests -q
```

Integration tests should report skips, not silently connect to a developer's
database. Run a focused group while investigating a failure:

```bash
uv run pytest tests/unit/topology/test_selector.py -q --tb=short
uv run pytest tests/unit/network/test_pool.py -v --tb=long
uv run pytest tests/unit/execution/test_bootstrap.py -q
```

## Integration tests

Use an isolated, disposable MongoDB deployment. These tests create and drop
databases/collections and may perform administrative operations; do not point
them at production or a shared database.

```bash
export KOVER_RUN_INTEGRATION=1
export MONGO_HOST=127.0.0.1
export MONGO_PORT=27017
# If authentication is enabled, set both using your secret source:
# MONGO_USER, MONGO_PASSWORD
export MONGO_AUTH_DB=admin

uv run pytest tests/integration/test_schema.py -q
uv run pytest tests/integration -v
```

The suite reads `MONGO_HOST`, `MONGO_PORT`, and optional credentials via
`AuthCredentials.from_env()`. It does not consume `MONGODB_URI`; the new
read-preference example does, separately. To use a sharded cluster, point
`MONGO_HOST` and `MONGO_PORT` at a `mongos` router.

Choose a deployment supporting the features under test. Transactions need a
replica set or appropriate sharded cluster; the MongoDB `bulkWrite` command
needs MongoDB 8.0+. Advertised replica-set member addresses must resolve from
the test process. A reachable seed with unreachable advertised members can
still fail server selection. Do not change routing expectations just to make
a standalone deployment pass replica-set-only scenarios.

### WiredTiger file descriptors

On a MongoDB 8.2 replica set, `dropDatabase` can succeed and the database can
disappear from `listDatabases` while WiredTiger still has the collection and
index `.wt` files open. Physical removal of these drop-pending files waits
for both the oldest timestamp (the snapshot history window is 300 seconds by
default) and a sufficiently recent checkpoint. Rapid test runs can exhaust
`mongod`'s `nofile` limit before the server can reclaim these files. In that case,
`Too many open files` in the server log can be followed by `WT_PANIC`, even
when the socket count is stable and no test databases remain.

Give the **test server process** enough descriptors. On Linux, for a local
disposable replica set (use a fresh data directory):

```bash
test_dbpath=$(mktemp -d)
prlimit --nofile=64000:64000 -- mongod --dbpath "$test_dbpath" \
  --bind_ip 127.0.0.1 --port 37017 --replSet kover-test
```

Initialize the replica set in a separate shell, then run the tests on that port:

```bash
mongosh 'mongodb://127.0.0.1:37017/?directConnection=true' --eval \
  'rs.initiate({_id:"kover-test",members:[{_id:0,host:"127.0.0.1:37017"}]})'
KOVER_RUN_INTEGRATION=1 MONGO_HOST=127.0.0.1 MONGO_PORT=37017 \
  uv run pytest tests/integration -q
```

Verify the effective limit in `/proc/<mongod-pid>/limits`; raising the limit
of the pytest shell does not change an already running server. To diagnose
growth, compare the socket
count, the `.wt` targets in `/proc/<mongod-pid>/fd`, and the remaining
`kover_test_*` and `schema_generator_*` databases across runs on the same PID.

For a **throwaway server only**, append
`--setParameter minSnapshotHistoryWindowInSeconds=0 --syncdelay 1` to the
`mongod` command to shorten the history window and checkpoint interval for
rapid repeated runs. Do not use those settings on shared or production servers
or when testing snapshot history behavior.

## Linting, typing, syntax

```bash
uv run ruff check kover tests examples
uv run pyright kover tests examples
git diff --check
```

Ruff selects all rules with project-specific exceptions. Follow existing
Google-style docstrings, double quotes, and the 79-character Python line limit.
Pyright uses strict checking. Check the files you touch first, then broader
groups; distinguish pre-existing failures from regressions.

Use `ruff format --check` on changed Python files when checking formatting;
review changes before running a formatter across the entire repository.

## Adding a regression test

1. Reproduce the failure with a focused test and inspect the full traceback.
2. Choose the narrowest boundary: pure policy, injected executor/discovery,
   local wire server, or a real MongoDB integration test.
3. Use `AsyncMock` for awaited operations and `autospec`/protocol specs where
   practical. Assert meaningful arguments, including timeouts passed through
   composition, not obsolete call signatures.
4. For concurrency tests, synchronize with events instead of arbitrary sleeps.
   Clear reused events between phases; otherwise a wait can succeed before the
   new task actually enters its factory. Bound waits and cancel/await pending
   tasks in cleanup so a failure cannot hang the suite.
5. Check cancellation **and** ordinary exception paths release reserved pool
   capacity. Cleanup must not replace the failure being investigated.
6. Run the new test and neighboring tests, then lint/type-check changed files.

Do not add `input()`, interactive debuggers, or live-database dependencies to
unit tests. Avoid broad refactors while fixing a lifecycle regression. Tests
should verify the correct contract, not make production code emit the wrong
exception merely to satisfy a race-dependent assertion.

## Running examples

Run examples as modules from the repository root:

```bash
uv run python -m examples.read_preferences
```

The read-preference example only reads data and accepts host/port/auth variables
or `MONGODB_URI`. Use a replica set with secondaries to observe all modes.
Its explicit configuration uses a three-second selection timeout; with a URI,
set `serverSelectionTimeoutMS=3000` to keep unavailable-secondary demonstrations
short. Other examples may write or delete data: inspect them before running.

## Publishing a release

### One-time Trusted Publishing setup

1. In the GitHub repository settings, create an Actions environment named
   `pypi`. Restrict deployments to **tags** matching `v*`; optionally require
   approval by a maintainer. Protect release tags with a repository ruleset
   so only authorized maintainers can create or change them.
2. On [PyPI](https://pypi.org/manage/project/kover/settings/publishing/), open
   the `kover` project's **Publishing** settings and add a GitHub Actions
   Trusted Publisher with these values:

   | Field | Value |
   | --- | --- |
   | Owner | `megawattka` |
   | Repository | `kover` |
   | Workflow filename | `release.yml` |
   | Environment name | `pypi` |

   No PyPI API token or GitHub secret is needed; the publish job uses OIDC.

### Tag and push a version

1. Set the same version (without `v`) in `pyproject.toml` and
   `kover/__version__.py`. Commit the bump. For example, use
   `uv version 3.5.1` to update `pyproject.toml`, then update
   `kover/__version__.py` and commit both files. If both files already have
   the desired version, no extra version commit is needed.
2. Push `master` and wait for CI. Tag the tested commit that contains
   `.github/workflows/release.yml`, then push just that tag:

   ```bash
   git switch master
   git push origin master
   # After CI passes, with HEAD still at the tested commit:
   version=$(uv version --short)
   git tag -a "v${version}" -m "Release v${version}"
   git push origin "refs/tags/v${version}"
   ```

   Use `vX.Y.Z` for stable releases or, for example, `v3.6.0rc1` for a
   prerelease (use `3.6.0rc1` in both version files). Do not use `git push
   --tags`: it can push unrelated local tags.
3. Watch the **Release** workflow in GitHub Actions. It checks the tag and
   version, runs unit/functional tests, Ruff and Pyright, and builds a wheel
   and sdist. It uploads both to PyPI, then attaches the same files to a
   GitHub Release with generated notes.

If the GitHub Release job fails after PyPI succeeds, rerun only failed jobs
to avoid trying to republish already uploaded files. Do not move a published
tag or try to overwrite a PyPI release; publish a new version for fixes.

## Documentation changes

Keep this directory, the [README](../README.md), and runnable examples aligned
with the actual API. Document limitations as well as features: SDAM does not
retry or replay application commands, direct connections remain fixed to one
server, and transaction options are currently stored locally but not applied
to commands.

Validate Python snippets for syntax, check relative Markdown links, and execute
examples against a disposable deployment when available. Do not claim real
secondary/failover coverage from a standalone run or from mocks alone.