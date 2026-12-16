"""Translate a staged Chat image and question to the native MedRAX workflow."""
import asyncio
import base64
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path

ADDED = Path("/opt/agent/home")
MAX_IMAGE_BYTES = 24 * 1024 * 1024
MAX_PIXELS = 32_000_000


def _staged_path(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("An explicit image_path is required")
    path = Path(name)
    if not path.is_absolute():
        path = ADDED / path
    root = ADDED.resolve(strict=True)
    if ".." in path.parts or not path.resolve(strict=True).is_relative_to(root) or not path.is_file():
        raise ValueError("Image must be a regular file in the added-files directory")
    return path.resolve(strict=True)


def _image_url(path):
    from PIL import Image

    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("Image exceeds the 24 MiB input limit")
    data = path.read_bytes()
    with Image.open(BytesIO(data)) as image:
        if image.format not in {"PNG", "JPEG"} or image.width * image.height > MAX_PIXELS:
            raise ValueError("Expected a PNG or JPEG with at most 32 million pixels")
        mime = Image.MIME[image.format]
        image.verify()
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def state_from_input(value, dicom=None):
    """An image is sent only when explicitly selected by the user."""
    name = None
    if isinstance(value, Mapping):
        if set(value) not in ({"message"}, {"message", "image_path"}):
            raise ValueError("Expected message and optional image_path")
        if "image_path" in value:
            name = value["image_path"]
            if not isinstance(name, str):
                raise ValueError("image_path must be a string")
        value = value["message"]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Supply a non-empty message")
    if value.startswith("image_path:"):
        if name is not None:
            raise ValueError("Select only one image")
        header, _, value = value.partition("\n")
        name = header.removeprefix("image_path:").strip()
        if not value.strip():
            raise ValueError("Supply a question after image_path")
    if name is None:
        return {"messages": [{"role": "user", "content": value}]}

    path = _staged_path(name)
    preview = path
    if path.suffix.lower() == ".dcm":
        if dicom is None or path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("DICOM input requires the native converter and a file of at most 64 MiB")
        output, _ = dicom.invoke({"dicom_path": str(path)})
        if "image_path" not in output:
            raise ValueError("Native DICOM preview failed")
        preview = Path(output["image_path"])
    return {"messages": [
        {"role": "user", "content": f"image_path: {path}"},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": _image_url(preview)}}]},
        {"role": "user", "content": [{"type": "text", "text": value}]},
    ]}


class AgentGraph:
    """
    Wrapper for the MedRAX native agent LangGraph workflow.

    Methods:
        invoke(value, config=None): Synchronously run one Case input through MedRAX.
        ainvoke(value, config=None): Asynchronously run one input.
        close(): Release underlying resources/agent.
    """
    def __init__(self):
        from medrax.agent.agent import Agent
        from medrax.utils.utils import load_prompts_from_file
        from medrax.tools import (
            ChestXRayClassifierTool, ChestXRaySegmentationTool,
            XRayVQATool, ChestXRayReportGeneratorTool,
            ImageVisualizerTool, DicomProcessorTool
        )
        from langgraph.checkpoint.memory import MemorySaver
        from langchain_openai import ChatOpenAI
        import os

        # Use defaults matching main.py for robust benchmarking.
        model_name = os.environ.get("OPENAI_MODEL", "gpt-4o")
        openai_api_key = os.environ.get("OPENAI_API_KEY")
        openai_base_url = os.environ.get("OPENAI_BASE_URL")
        openai_kwargs = {}
        if openai_api_key:
            openai_kwargs["api_key"] = openai_api_key
        if openai_base_url:
            openai_kwargs["base_url"] = openai_base_url

        prompt_file = Path(__file__).resolve().parents[1] / "agent/medrax/docs/system_prompts.txt"
        prompts = load_prompts_from_file(str(prompt_file))
        system_prompt = prompts["MEDICAL_ASSISTANT"]

        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("MedRAX requires a CUDA-visible GPU in its Docker worker")
        if not Path("/model-weights/.ready").is_file():
            raise RuntimeError("Prepare and verify the pinned MedRAX weights before starting")
        self._dicom = DicomProcessorTool(temp_dir="/workspace/temp")
        # CheXagent initially loads FP32 weights, then converts to BF16. Stage the
        # conversion on CPU to avoid a >12 GB GPU allocation for a 6 GB model.
        # Preserve all six native tools and leave headroom for generation.
        vqa = XRayVQATool(cache_dir="/model-weights", device="cpu")
        tools = [
            ImageVisualizerTool(),
            self._dicom,
            ChestXRayClassifierTool(device="cuda"),
            ChestXRaySegmentationTool(device="cuda", temp_dir=Path("/workspace/temp")),
            ChestXRayReportGeneratorTool(cache_dir="/model-weights", device="cuda"),
            vqa,
        ]
        if torch.cuda.mem_get_info()[0] >= 8 * 1024**3:
            vqa.model.to("cuda")
            vqa.device = "cuda"
        print(f"MedRAX devices: classification/segmentation/reports=cuda, VQA={vqa.device}", flush=True)
        model = ChatOpenAI(model=model_name, temperature=0.7, top_p=0.95, **openai_kwargs)
        checkpointer = MemorySaver()
        self._agent = Agent(
            model,
            tools=tools,
            log_tools=True,
            log_dir="/workspace/logs",
            system_prompt=system_prompt,
            checkpointer=checkpointer,
        )
        self._workflow = self._agent.workflow
        self._closed = False

    def invoke(self, value, config=None):
        """
        Synchronously process one input via MedRAX LangGraph agent.

        Args:
            value: text or {'message': text}
            config: LangChain RunnableConfig for observation/callbacks (optional)
        Returns:
            Native LangGraph state as returned by the agent.
        Raises:
            ValueError, RuntimeError for invalid input or if closed; underlying agent exceptions otherwise.
        """
        if self._closed:
            raise RuntimeError("MedRAX binding is closed")
        state = state_from_input(value, self._dicom)
        return self._workflow.invoke(state, config=config)

    async def ainvoke(self, value, config=None):
        """
        Asynchronously process one input via MedRAX agent.

        Args:
            value: text or {'message': text}
            config: LangChain RunnableConfig (optional)
        Returns:
            Native LangGraph state.
        Raises:
            As above.
        """
        if self._closed:
            raise RuntimeError("MedRAX binding is closed")
        state = state_from_input(value, self._dicom)
        return await self._workflow.ainvoke(state, config=config)

    def close(self):
        """Release resources (underlying agent and tools). Repeatable and idempotent."""
        self._closed = True
        self._workflow = None
        agent = getattr(self, '_agent', None)
        if agent is not None:
            close = getattr(agent, 'close', None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            self._agent = None


def create_graph():
    """
    Factory for the MedRAX LangGraph binding.

    Returns:
        An object supporting invoke(value, config=None) and ainvoke(value, config=None),
        accepting text or {'message': text}. See module docstring for details.
    """
    return AgentGraph()
