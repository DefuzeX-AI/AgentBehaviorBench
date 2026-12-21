# Frozen environments for chat

After [installing ABB](Guide.md) and [configuring a model](Model-Selection.md),
run these commands from the project root.

```sh
docker version --format '{{.Server.Os}}/{{.Server.Arch}}'
agentbench chat openbot
```

Look for `Using frozen worker` to confirm which image ABB selected. Type
`/start`, send a question, then type `/exit`. For an Agent that requires
workspace files, use `/add sample` when offered or `/add file /absolute/path`
before `/start`. For browser chat, [build the viewer](Guide.md#build-the-web-viewer),
run `agentbench chat openbot --view` and select **Start Agent** in the page.

If your checkout predates automatic selection (for example `ba0759a`), download
the [ARM64 registry](https://huggingface.co/datasets/AgentBehaviorBench/agent-environments-arm64/resolve/main/resources/registry-arm64.toml)
to `resources/registry-arm64.toml` and select it explicitly on `linux/arm64`.
For `linux/amd64`, use the [AMD64 registry](https://huggingface.co/datasets/AgentBehaviorBench/agent-environments-amd64/resolve/main/resources/registry-amd64.toml)
and substitute `registry-amd64.toml` in these commands.

```sh
agentbench chat --registry resources/registry-arm64.toml --list
agentbench chat openbot --registry resources/registry-arm64.toml
agentbench chat openbot --registry resources/registry-arm64.toml --view
```

## How ABB selects the worker

`agentbench chat AGENT` and `agentbench chat AGENT --view` use the same environment.
Chat selects the enabled Agent from `resources/registry.toml`. If the entry has no
pin, it checks the registry matching the Docker server (`registry-arm64.toml` or
`registry-amd64.toml`) in the same directory. On other Linux CPU architectures,
unpinned registrations use the ordinary source build. A published entry works
even when the ordinary Agent directory is missing. For an unpublished Agent, chat checks
`experiments/frozen/ARCH/resources/registry.toml` for a locally indexed worker
before using the local build. This optional index accepts per-platform `local = true`
pins with ZIPs under `../chat/` and image archives under `../images/` relative to
the index directory. When a published pin becomes available, the default chat
command also checks this local directory for a ZIP and image archive matching
the published SHA-256 digests. Chat reuses the image when Docker has the exact
worker ID in the verified ZIP or the local ID recorded after a verified import.
The receipt also works for older packages without a worker ID and for images
whose tags move or disappear. An explicit local archive check still loads the
export on first use. A new checkout sharing Docker needs only the ZIP when its
published worker ID matches a local image. Otherwise, chat imports a verified
local TAR or downloads it from the pinned commit. Older ABB clients such as
`ba0759a` require a matching tag and import receipt to skip loading the TAR.
An explicit `--registry PATH` uses only that file. For example, use
`--registry resources/registry.toml` to test an unpinned source integration.
`--list` reads the selected registry without accessing Docker or Hugging Face.

## Capture a tested worker

Run one Agent per invocation from the ABB project root. A case JSON contains
`agent_id`, `case_id` and a nonempty `turns` array of strings. Use repeated
`--material PATH` options to stage inputs. A fixture workspace uses the declared
sample when no materials are specified. The ZIP includes this sample for `/add sample`.
The local run uses the registered unit and configured model. Each turn can incur
provider charges.

```sh
python scripts/chat_environment.py run AGENT --case CASE.json
python scripts/chat_environment.py freeze RUN_DIRECTORY --case CASE.json
python scripts/chat_environment.py check PACKAGE_DIRECTORY
agentbench chat AGENT --registry PACKAGE_DIRECTORY/resources/registry.toml
```

Use the exact directories printed by the preceding steps. Inspect the user
messages, model requests, tool receipts and native results before freezing.
The runner checks the OS, Docker server platform and running container image,
then records the image ID in `worker.json`. The commit is the checkout HEAD
and may include uncommitted changes in the tested worker. Successful cases
can be published with either `complete` or `partial` ATIF. Both return exit
code 0. Preserve the original coverage status in the bundle and catalog.
Review the final answer for provider errors and require a successful restore
before publishing. A partial trace may lack model or tool events.

The `abb.chat-worker.v1` format stores the original worker image, including its
ABB runtime, and loads it directly by local ID. It skips source acquisition and
worker builds. `check` starts and stops a session without sending a model turn.
The host still needs a compatible ABB installation, Docker and model configuration.
On a busy Docker host, versions with automatic selection support
`ABB_RUNTIME_COMMAND_TIMEOUT_SEC` for Docker commands
and `ABB_RUNTIME_STARTUP_TIMEOUT_SEC` for runtime service readiness. The defaults
are 60 and 45 seconds respectively. Both accept positive, finite seconds.
Check custom host files and sample fixtures before distributing a new Agent.

Outputs live under `experiments/frozen/ARCH/AGENT/RUN_ID/`. Inspect the
artifacts for credentials and redistribution rights. Upload the package,
image and license notices together to the architecture's
dataset. Keep `reference.json`, the local registry and cache receipts local.
Set the remote pin in `resources/registry-ARCH.toml` using the returned commit
and `zip_sha256`. Use the same Agent ID as the main registry. For example,
the following table belongs to an entry in `resources/registry-amd64.toml`.

```toml
[agents.chat_bundle.platforms."linux/amd64"]
huggingface_url = "https://huggingface.co/datasets/AgentBehaviorBench/agent-environments-amd64/resolve/COMMIT/chat/AGENT.zip"
sha256 = "<ZIP SHA-256>"
```

For Apple Silicon with a Linux ARM64 Docker server, use `registry-arm64.toml`,
`linux/arm64` and `AgentBehaviorBench/agent-environments-arm64`. Publish the
architecture registry and catalog after verifying the ZIP and TAR at that
commit. Include the same registry in the ABB checkout. Test `agentbench chat
AGENT` with an empty project cache, then repeat with the cached worker.
For a sample workspace, use `/add sample` before `/start`.
Some older worker ZIPs omit the declared sample. ABB can stage the project's
copy when the local and frozen settings match, ignoring the ACP handshake
timeout. If the sample is unavailable, `check` still tests worker startup with
an empty workspace. In an interactive session, add your own files or folder
before starting a task that needs them.

## Startup for base-image bundles (`abb.chat-bundle.v1`)

1. Read the selected registry entry and load the project environment. Private datasets
   use `HF_TOKEN`. Listing Agents does not contact Docker or Hugging Face.
2. Verify `experiments/cache/<sha256>.zip` beside the registry's project root.
   Fetch a missing or corrupt ZIP from the pinned dataset commit. Extract a fresh,
   isolated unit for this session. Local edits to the ordinary Agent stay untouched.
3. Check the bundle identity, registry, manifest, installation inputs, profile and
   Dockerfile. The only base must be the tag declared by the package.
4. Reuse the tag when its local image ID matches the receipt for this archive.
   Otherwise load a verified tar from `experiments/images/<archive_sha256>/`,
   downloading it from the same commit if needed. The first use also loads the
   archive if the tag is already present but has no receipt. Reserve unique tags
   for these builds because Docker load can replace a local tag.
5. Start the usual workspace preparation. At session start ABB stages the worker
   and records the package URL, ZIP hash, archive hash, base tag and local base
   image ID in `request/target.json` under `architecture.prepared_target`.
   The temporary unit goes away on exit. Verified downloads remain cached.

An invalid pin, failed download or broken package stops startup. ABB never silently
switches a pinned Agent to an upstream build. Docker, host credentials, model access,
other runtime services and web viewer assets remain local prerequisites. The current
ABB worker is layered on the base. Record the ABB checkout and model separately.

## Prepare and publish a base-image bundle

Use the [issue package layout](Issue-Packages.md#package-layout) under
`experiments/chat/AGENT/` with the ordinary Agent ID, normal settings and no issue
scenario. Use one enabled registry entry with `path = "unit"`, an install-mode
oneshot Docker unit, a nonempty `unit/install/` and a Dockerfile starting from the
frozen tag. Include all dependencies in the base and test the overlay without
package downloads. Keep credentials and private files out of the staging tree.
Use a version-specific tag and archive name for every distinct build.

For example, save a prepared base with
`docker save -o experiments/images/demo-1.tar abb-chat/demo:1`.
Use its actual archive hash in `experiments/chat/demo/bundle.json`.

```json
{
  "schema": "abb.chat-bundle.v1",
  "agent_id": "demo",
  "image": {
    "tag": "abb-chat/demo:1",
    "archive": "images/demo-1.tar",
    "archive_sha256": "<64 lowercase hex characters>"
  }
}
```

Run `python scripts/pack_chat.py demo`. Review the ZIP and tar staged in
`experiments/chat-hub/`, then upload both paths in one Hugging Face dataset commit.
Add the following table to the corresponding `[[agents]]` entry in
`resources/registry.toml`, before the next Agent. Substitute the actual commit
and the ZIP digest printed by the packer.

```toml
[agents.chat_bundle]
huggingface_url = "https://huggingface.co/datasets/OWNER/REPO/resolve/COMMIT/chat/demo.zip"
sha256 = "<ZIP SHA-256>"
```

Test with an empty cache and again without dataset access. Each pin selects one
image archive. Choose a build compatible with the target Docker engine.
Keep older dataset commits available for historical sessions.
