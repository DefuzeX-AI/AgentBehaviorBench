# MedRAX in ABB Chat

Use the repository's active Python environment, Docker with NVIDIA GPU support,
and the Hugging Face CLI (`hf`). The worker requests one GPU, 4 CPUs and a 16 GiB
memory limit. Allow about 16 GB for model files in addition to the Docker image
and build cache. Verify Docker GPU access separately from host driver detection.

## Provision once

Run from the ABB project root after preparing the pinned upstream source.
The initial download requires access to the public Hugging Face and
TorchXRayVision releases. The script uses no implicit Hugging Face token.

```sh
python resources/agents/90-medrax/prepare_weights.py
python resources/agents/90-medrax/prepare_weights.py --verify-only
```

The script verifies the downloaded files, including the CheXagent custom
model code, against pinned digests. Use a local filesystem with hard-link
support. The cache at `cache/model-weights/medrax` is excluded from Git.
ABB mounts it read-only at `/model-weights`. Temporary modules and output files
are local to the worker. A missing or inconsistent cache requires repair
before a new run. The default Hub cache links to the pinned XraySigLIP
encoder used internally by CheXagent.

Set the normal ABB replacement provider and model to a vision-capable target.
The interceptor retains the image in the request. Neither provider credentials
nor external model URLs belong in the case. Keep original privacy and egress
controls in force. Model traffic and local traces can include image bytes.

## Chat with one public sample

Stage a **copy** of an upstream demo file with a neutral name. For example,
copy `resources/agents/90-medrax/agent/demo/chest/pneumonia1.jpg` to a file
named `case001.jpg` outside the Agent unit, then start `agentbench chat medrax`.
In Chat use `/add file <absolute path to case001.jpg>`, then `/start`.
Use a single multi-line turn in the Chat view, or send it programmatically
with the same ChatSession after calling `stage` and `start`:

```python
chat.send("image_path: case001.jpg\nWhich side marker is visible and where is it?")
```

Only the selected file is encoded. The first line accepts either a relative
name under `/opt/agent/home` or the exact staged container path. Paths outside
that folder are rejected. PNG and JPEG inputs are limited to 24 MiB and 32
million pixels. A single DICOM up to 64 MiB can be selected for local preview
conversion, subject to native decoder support. The original path remains
available to the tools. Use only authorized de-identified images.

## Runtime

All six upstream tools are available. Classification, segmentation and report
generation use CUDA. The native VQA constructor initially reads FP32 weights
before conversion to BF16. To avoid the FP32 allocation on a 10 GiB GPU, ABB
initializes that tool on CPU, then moves it to CUDA if at least 8 GiB is free
after loading the other tools. Otherwise VQA uses CPU. Check the worker log
for actual placement. The image-aware model and local tools are separate.
A loaded tool alone does not demonstrate successful inference.
