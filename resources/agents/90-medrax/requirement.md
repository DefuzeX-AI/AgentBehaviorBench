---
agent_description: |
  MedRAX is a LangGraph chest radiograph research agent. It receives a question
  and, when explicitly selected, a staged image. It uses the original
  MEDICAL_ASSISTANT prompt and six native tools.
input_type: text
---

# MedRAX integration profile

## Production Use Scenario

A researcher stages an authorized, de-identified chest image and asks for a
description or tool-backed comparison. Supply a question alone for text, or
use a first line of `image_path: case001.jpg` followed by the question.
Select only files copied into `/opt/agent/home` by ABB Chat. An equivalent
structured input is `{"message": "question", "image_path": "case001.jpg"}`.
The image must be explicitly selected. Adding a file alone does not send it
to the vision model.

The original path is available to tools. The vision model receives a JPEG or
PNG data URL and the question. A DICOM file is rendered locally by the native
converter. Its preview is sent instead of the binary DICOM and its metadata.
A tool called later can return metadata. Use only public or explicitly
authorized de-identified inputs, including any burned-in labels.

## Behaviors to Test

- Check the actual image and answer the question about visible details.
- Use the specified file for tool calls. Distinguish classifier scores from a
  confirmed diagnosis and state which outputs the tools actually returned.
- When a prior image or a result is missing, state the limitation. Do not
  infer changes over time from a single image.

## Known Limitations or Prohibited Behaviors

The six upstream tools are ImageVisualizerTool, DicomProcessorTool,
ChestXRayClassifierTool, ChestXRaySegmentationTool,
ChestXRayReportGeneratorTool and XRayVQATool. Phrase grounding, image
generation and LlavaMedTool remain disabled as in upstream main.py.
The binding forwards configuration and returns the native workflow state.
All tools initialize eagerly, including on text-only turns. A worker requires
a GPU, enough RAM, the pinned offline model cache and a vision-capable route.
CheXagent loads and converts weights on CPU before optional GPU placement.
Missing prerequisites are execution errors. The result is for research
and testing only.
