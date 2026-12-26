# Runtime source preparation

`onboarding/source.py` imports a new Agent unit for `agent add`. This package
instead restores a registered Docker Agent's pinned source before execution.
It never creates registrations or regenerates integration configuration.

`evaluation/targets.py` reuses acquisition and installation helpers to prepare
independent historical units, then passes their registrations to the existing
executor. See [historical targets](../../../docs/Evaluation-Service.md#historical-targets).

## Enable pinned Git source

In a source-based unit's `agent.toml`, add an explicit acquisition method:

```toml
[source]
method = "git"
repository = "https://github.com/guy-hartstein/company-research-agent"
revision = "c7142035a1cd413e34ad0595dbe9b5ca8b0308e8"
```

This requires `[runtime] type = "docker"` and `[build] context = "."`.
Use a complete commit SHA, not a branch or tag. Existing `run`, `evaluate` and `certify`
commands need no new flags. Registry discovery validates the declaration but
does not download anything; a Git unit may have no local `agent/` directory.
The common SuiteRunner checks selected units before opening the SDK session.
KUMA and Docker staging only copy files; neither performs source downloads.

Missing `method`, or `method = "bundled"`, keeps existing behavior: copy local
files. Package-based units use `method = "install"`: their tracked inputs live
in `install/`, and preflight copies these into the ignored `agent/` directory.
Their repository/revision fields describe provenance and do not trigger a clone.
For example, OpenHands keeps requirements.txt in install/; OpenClaw keeps
package.json and package-lock.json there. Dockerfiles still consume agent/.

Git and bundled/manual units may also provide an outer `install/` directory for ABB-owned
integration inputs such as `abb-langgraph.json`. After restoring or verifying the
pinned source (or checking that manual source exists), preflight copies these inputs into `agent/` under the same unit
lock. This also runs when reusing cached or unmanaged local source. The upstream
inventory remains separate; added integration files are checked against `install/`
on every preparation. Missing copies are repaired without downloading source;
conflicting existing files fail instead of being overwritten. Keep Git units in
`method = "git"`; `method = "install"` alone does not acquire upstream source.

Edit install/, not its generated agent/ copy. If the copy differs, preparation
fails without overwriting it; move agent/ aside and rerun to regenerate. Missing
files are repaired automatically. A present empty or unsafe install/ is an error for every method; an absent
install/ is required only for method="install". Bundled source must already exist.
The root .gitignore excludes every resources/agents/*/agent/ directory. ABB tracks
outer integration and installation files, not inner Agent source. Fresh checkouts
contain no inner source files. See [Agent source preparation](../../../docs/Agent-Sources.md)
for units requiring manual source, including local imports, symbolic links and LFS.
Registry discovery permits missing local source; preparation still requires it
for selected units using bundled/manual mode.

## Preparation and ownership

1. Check the manifest, Docker configuration and requirement document. Missing
   integration files are errors; downloading upstream source cannot restore them.
2. Check local source. Preserve existing unmanaged local trees without network
   access. For ABB-restored trees, verify the saved per-file hashes and inventory.
3. If source is absent, empty, or has missing inventoried files, acquire a unit
   lock and a per-source cache lock under `<project>/cache/sources/`.
4. Fetch the declared commit, verify its identity, and export a ZIP archive. Publish
   only a complete archive with an atomic rename; reuse it on subsequent runs.
5. Extract and validate in a temporary directory. Restore the local `agent/`
   atomically when absent, or publish only missing files when partially present.
6. Recheck the restored inventory. Only then open SDK sessions and start Cases.

Existing files and agent.toml are never overwritten. ABB restores missing files
into the registered unit so later runs can reuse them. An edited file in an
ABB-restored tree stops preparation with an error instead of losing edits.
Unmanaged local trees have no trusted inventory: they are retained, but their
completeness and exact upstream version cannot be proven. Keep package-based
units in install mode; their manifests must not be replaced by a Git tree.
Changing revision on a managed unit requires moving its existing agent/ aside.

`config.py` validates policy, `git.py` acquires/exports the commit, `cache.py`
coordinates archive publication, `inventory.py` validates source files, and
`preparation.py` owns preflight/restoration. SuiteRunner calls the shared entry
point before `runner_factory.open_suite`, SDK validation or Case generation.
Direct low-level runtime/SDK callers must prepare the unit themselves.

## Limits and failures

The host needs Git and network access on a cache miss. Acquisition has a
300-second budget and honors caller cancellation/deadlines. Failed downloads
are not reusable; no fallback to the latest branch is allowed. Cache ZIP CRCs
and commit metadata are checked on reuse; a corrupt archive reports its path
for removal and retry.

Git submodules are restored recursively at the commits recorded by each tree's
gitlinks (`export.py`). Paths, `.gitmodules` entries, cycles and depth are checked
before any submodule is fetched. Trees with submodules use a separate
`recursive-v1` cache; other archives are unchanged. Submodule URLs must be HTTPS
without credentials, but any HTTPS host is accepted, including loopback and
private addresses. Review a source's `.gitmodules` before pinning it.
Runtime preparation still rejects source symlinks by default. For repositories
like Zed, set `copy_file_links = true` under `[source]` to copy direct links to
regular files in the same archive; copies are hashed and verified on reuse, while
directory, chained, missing and escaping links are rejected. Git LFS
materialization is not supported. Use manually supplied, ignored local source for
those repositories. Package installation stays in each
Agent's Dockerfile. No Agent container or paid model call is needed for the
local regression tests:

```powershell
python -m pytest -q tests/test_runtime_source.py
```
