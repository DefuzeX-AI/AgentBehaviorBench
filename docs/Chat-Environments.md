# Frozen environments for chat

`agentbench chat AGENT` and `agentbench chat AGENT --view` use the same environment.
The selected entry in the local registry decides which version to run. A pinned entry
works even if its ordinary Agent directory is missing. An entry without a pin follows
the existing source preparation and Docker build process.

## Capture a tested worker

Run one Agent per invocation from the ABB project root. A case JSON contains
`agent_id`, `case_id` and a nonempty `turns` array of strings. Use repeated
`--material PATH` options to stage inputs. The local run uses the registered
unit and configured model. Each turn can incur provider charges.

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
Check custom host files and sample fixtures before distributing a new Agent.

Outputs live under `experiments/frozen/ARCH/AGENT/RUN_ID/`. Inspect the
artifacts for credentials and redistribution rights. Upload the package,
image and license notices together to the architecture's
dataset. Keep `reference.json`, the local registry and cache receipts local.
Set the remote pin in the main registry using the returned commit and
`zip_sha256`. Add a sibling table for `linux/arm64` when available.

```toml
[agents.chat_bundle.platforms."linux/amd64"]
huggingface_url = "https://huggingface.co/datasets/AgentBehaviorBench/agent-environments-amd64/resolve/COMMIT/chat/AGENT.zip"
sha256 = "<ZIP SHA-256>"
```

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
