"""Built-in provider registry.

Every provider exposes an OpenAI-compatible REST surface, so one adapter (base
URL plus a bearer key) reaches all of them. Patterns are compiled once at
construction and only used as a fallback when prefix and live-index routing miss.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Pattern


CAPABILITIES = (
    "chat",
    "completion",
    "reasoning",
    "embedding",
    "rerank",
    "transcription",
    "translation",
    "speech",
    "vision",
    "image_generation",
    "image_editing",
    "moderation",
    "tool_calling",
    "planning",
    "video_understanding",
    "video_generation",
)


@dataclass(frozen=True)
class Capability:
    path: str | None = None
    models: tuple[str, ...] = ()


@dataclass
class Provider:
    id: str
    name: str
    base_url: str
    models_path: str | None = "/models"
    env: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    auth: str = "bearer"  # "bearer" | "token" | "key" | "x-api-key" | "xi-api-key" | "header:<name>" | "query:<param>" | "aws-sigv4"
    signup: str = ""
    notes: str = ""
    strip_assistant_reasoning: bool = False
    max_request_tokens: int | None = None
    request_limit_note: str = ""
    transcription_path: str | None = None
    transcription_models: tuple[str, ...] = ()
    capabilities: dict[str, Capability] = field(default_factory=dict)
    extra_headers: dict[str, str] = field(default_factory=dict)
    adapter: str | None = None
    _rx: list[Pattern[str]] = field(default_factory=list, init=False, repr=False, compare=False)
    _transcription_rx: list[Pattern[str]] = field(default_factory=list, init=False, repr=False, compare=False)
    _cap_rx: dict[str, list[Pattern[str]]] = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._rx = [re.compile(p, re.IGNORECASE) for p in self.patterns]
        caps = dict(self.capabilities)
        if (self.transcription_path or self.transcription_models) and "transcription" not in caps:
            caps["transcription"] = Capability(self.transcription_path, self.transcription_models)
        elif "transcription" in caps:
            tcap = caps["transcription"]
            if self.transcription_path is None:
                self.transcription_path = tcap.path
            if not self.transcription_models:
                self.transcription_models = tcap.models
        self.capabilities = caps
        self._transcription_rx = [re.compile(p, re.IGNORECASE) for p in self.transcription_models]
        self._cap_rx = {
            name: [re.compile(p, re.IGNORECASE) for p in cap.models]
            for name, cap in self.capabilities.items()
        }

    def matches(self, model: str) -> bool:
        return any(rx.search(model) for rx in self._rx)

    def capability(self, name: str) -> Capability | None:
        return self.capabilities.get(name)

    def capability_path(self, name: str, default: str | None = None) -> str | None:
        cap = self.capabilities.get(name)
        return cap.path if cap and cap.path else default

    def matches_capability(self, name: str, model: str) -> bool:
        if name not in self.capabilities:
            return False
        return any(rx.fullmatch(model) for rx in self._cap_rx.get(name, ()))

    def matches_transcription(self, model: str) -> bool:
        return bool(self.transcription_path) and any(rx.fullmatch(model) for rx in self._transcription_rx)

    def resolve_base_url(self) -> str:
        url = self.base_url
        if "{account_id}" in url:
            account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
            if not account_id:
                raise ValueError(f"CLOUDFLARE_ACCOUNT_ID is required for {self.name}.")
            url = url.replace("{account_id}", account_id)
        if "{region}" in url:
            region = (os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1").strip()
            url = url.replace("{region}", region)
        return url

    def auth_headers(self, secret: str) -> dict[str, str]:
        headers = dict(self.extra_headers)
        if self.auth == "bearer":
            headers["Authorization"] = f"Bearer {secret}"
        elif self.auth == "token":
            headers["Authorization"] = f"Token {secret}"
        elif self.auth == "key":
            headers["Authorization"] = f"Key {secret}"
        elif self.auth in ("x-api-key", "xi-api-key"):
            headers[self.auth] = secret
        elif self.auth.startswith("header:"):
            headers[self.auth.split(":", 1)[1]] = secret
        return headers

    def auth_params(self, secret: str) -> dict[str, str]:
        if self.auth.startswith("query:"):
            return {self.auth.split(":", 1)[1]: secret}
        return {}

    def sanitize_messages(self, body: dict) -> None:
        """Drop reasoning fields from assistant messages when upstream rejects them.

        Groq returns HTTP 400 for `reasoning_content`/`reasoning` on input, which
        breaks clients that replay a model's reasoning on the next tool turn.
        Providers that accept reasoning leave the request untouched.
        """
        if not self.strip_assistant_reasoning:
            return
        messages = body.get("messages")
        if not isinstance(messages, list):
            return
        for message in messages:
            if isinstance(message, dict) and message.get("role") == "assistant":
                message.pop("reasoning_content", None)
                message.pop("reasoning", None)


# Patterns only claim models a provider unambiguously owns. Shared open-weight
# names (llama, qwen, deepseek) are resolved at runtime via the live index.
BUILTIN: dict[str, Provider] = {
    p.id: p
    for p in (
        Provider(
            id="gemini",
            name="Google Gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            env=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
            patterns=(r"^gemini[-/]", r"^gemma[-/]?", r"^learnlm", r"^text-embedding-00"),
            signup="https://aistudio.google.com/apikey",
            capabilities={
                "chat": Capability(models=(
                    r"gemini-1\.5-(?:pro|flash)(?:-8b)?(?:-\d+)?",
                    r"gemini-2\.0-flash(?:-lite)?(?:-\d+)?",
                    r"gemini-2\.5-(?:pro|flash)(?:-lite)?(?:-[\w-]+)?",
                    r"gemini-3\.\d+-(?:pro|flash)(?:-lite)?(?:-[\w-]+)?",
                    r"(?:models/)?gemini-flash-latest",
                    r"gemma-(?:2|3)-[\w.-]+",
                )),
                "reasoning": Capability(models=(
                    r"gemini-2\.5-(?:pro|flash)(?:-[\w-]+)?",
                    r"gemini-3\.\d+-(?:pro|flash)(?:-lite)?(?:-[\w-]+)?",
                    r"gemini-2\.0-flash-thinking-exp.*",
                )),
                "vision": Capability(models=(
                    r"gemini-1\.5-(?:pro|flash)(?:-8b)?(?:-\d+)?",
                    r"gemini-2\.0-flash(?:-lite)?(?:-\d+)?",
                    r"gemini-2\.5-(?:pro|flash)(?:-lite)?(?:-[\w-]+)?",
                    r"gemini-3\.\d+-(?:pro|flash)(?:-lite)?(?:-[\w-]+)?",
                    r"(?:models/)?gemini-flash-latest",
                    r"gemma-3-(?:4b|12b|27b)-it",
                )),
                "tool_calling": Capability(models=(
                    r"gemini-1\.5-(?:pro|flash)(?:-8b)?(?:-\d+)?",
                    r"gemini-2\.0-flash(?:-lite)?(?:-\d+)?",
                    r"gemini-2\.5-(?:pro|flash)(?:-lite)?(?:-[\w-]+)?",
                    r"gemini-3\.\d+-(?:pro|flash)(?:-lite)?(?:-[\w-]+)?",
                )),
                "planning": Capability(models=(
                    r"gemini-2\.5-(?:pro|flash)(?:-[\w-]+)?",
                    r"gemini-3\.\d+-(?:pro|flash)(?:-[\w-]+)?",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"text-embedding-004",
                    r"gemini-embedding-001",
                )),
                "image_generation": Capability(path="/images/generations", models=(
                    r"imagen-3\.0-generate-\d+",
                    r"imagen-4\.0-generate-\d+",
                )),
            },
        ),
        Provider(
            id="groq",
            name="Groq",
            base_url="https://api.groq.com/openai/v1",
            env=("GROQ_API_KEY",),
            patterns=(r"versatile$", r"instant$", r"^whisper-large", r"^groq/", r"^gpt-oss", r"^openai/gpt-oss"),
            signup="https://console.groq.com/keys",
            strip_assistant_reasoning=True,
            max_request_tokens=8000,
            request_limit_note="on_demand",
            transcription_path="/audio/transcriptions",
            transcription_models=(r"whisper-large-v3(?:-turbo)?",),
            capabilities={
                "chat": Capability(models=(
                    r"llama-3\.3-70b-versatile",
                    r"llama-3\.1-8b-instant",
                    r"llama3-(?:8b|70b)-8192",
                    r"meta-llama/llama-4-(?:scout|maverick)-17b-16e-instruct",
                    r"qwen/qwen3-32b",
                    r"qwen-qwq-32b",
                    r"deepseek-r1-distill-llama-70b",
                    r"openai/gpt-oss-(?:20b|120b)",
                    r"gpt-oss-(?:20b|120b)",
                )),
                "reasoning": Capability(models=(
                    r"qwen/qwen3-32b",
                    r"qwen-qwq-32b",
                    r"deepseek-r1-distill-llama-70b",
                    r"openai/gpt-oss-(?:20b|120b)",
                    r"gpt-oss-(?:20b|120b)",
                )),
                "vision": Capability(models=(
                    r"meta-llama/llama-4-(?:scout|maverick)-17b-16e-instruct",
                    r"llama-3\.2-(?:11b|90b)-vision-preview",
                )),
                "tool_calling": Capability(models=(
                    r"llama-3\.3-70b-versatile",
                    r"llama-3\.1-8b-instant",
                    r"meta-llama/llama-4-(?:scout|maverick)-17b-16e-instruct",
                    r"qwen/qwen3-32b",
                    r"openai/gpt-oss-(?:20b|120b)",
                )),
                "transcription": Capability(path="/audio/transcriptions", models=(
                    r"whisper-large-v3(?:-turbo)?",
                )),
                "translation": Capability(path="/audio/translations", models=(
                    r"whisper-large-v3",
                )),
            },
        ),
        Provider(
            id="cerebras",
            name="Cerebras",
            base_url="https://api.cerebras.ai/v1",
            env=("CEREBRAS_API_KEY",),
            patterns=(r"^llama3\.1-", r"^llama-3\.3-70b$", r"^cerebras/"),
            signup="https://cloud.cerebras.ai",
            capabilities={
                "chat": Capability(models=(
                    r"llama3\.1-8b",
                    r"llama-3\.3-70b",
                    r"qwen-3-32b",
                    r"qwen-3-235b-a22b",
                    r"deepseek-r1-distill-llama-70b",
                )),
                "reasoning": Capability(models=(
                    r"qwen-3-32b",
                    r"qwen-3-235b-a22b",
                    r"deepseek-r1-distill-llama-70b",
                )),
                "tool_calling": Capability(models=(
                    r"llama3\.1-8b",
                    r"llama-3\.3-70b",
                    r"qwen-3-32b",
                )),
            },
        ),
        Provider(
            id="nvidia",
            name="NVIDIA NIM",
            base_url="https://integrate.api.nvidia.com/v1",
            env=("NVIDIA_API_KEY", "NVIDIA_NIM_API_KEY"),
            patterns=(r"^nvidia/", r"nemotron"),
            signup="https://build.nvidia.com",
            notes="Models are org-namespaced, e.g. meta/llama-3.3-70b-instruct.",
            capabilities={
                "chat": Capability(models=(
                    r"nvidia/llama-3\.1-nemotron-70b-instruct",
                    r"nvidia/llama-3\.3-nemotron-super-49b-v1",
                    r"nvidia/nemotron-3\.5-lightning-30b-a3b",
                    r"nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
                    r"nvidia/nemotron-3\.5-super-vl-120b-a12b",
                    r"meta/llama-3\.3-70b-instruct",
                    r"meta/llama-3\.1-(?:8b|70b|405b)-instruct",
                    r"deepseek-ai/deepseek-r1",
                )),
                "reasoning": Capability(models=(
                    r"nvidia/llama-3\.3-nemotron-super-49b-v1",
                    r"nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
                    r"deepseek-ai/deepseek-r1",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"nvidia/nv-embedqa-e5-v5",
                    r"nvidia/llama-3\.2-nv-embedqa-1b-v2",
                    r"nvidia/nemotron-3\.5-embed-(?:1b|8b)",
                    r"baai/bge-m3",
                )),
                "rerank": Capability(path="/ranking", models=(
                    r"nvidia/nv-rerankqa-mistral-4b-v3",
                    r"nvidia/llama-3\.2-nv-rerankqa-1b-v2",
                )),
                "vision": Capability(models=(
                    r"nvidia/nemotron-nano-12b-v2-vl",
                    r"nvidia/nemotron-3\.5-super-vl-120b-a12b",
                    r"meta/llama-3\.2-(?:11b|90b)-vision-instruct",
                )),
                "tool_calling": Capability(models=(
                    r"nvidia/llama-3\.1-nemotron-70b-instruct",
                    r"meta/llama-3\.3-70b-instruct",
                )),
            },
        ),
        Provider(
            id="github",
            name="GitHub Models",
            base_url="https://models.github.ai/inference",
            models_path="/catalog/models",
            env=("GITHUB_TOKEN", "GITHUB_MODELS_TOKEN"),
            patterns=(r"^github/",),
            signup="https://github.com/settings/personal-access-tokens",
            notes="Use a fine-grained PAT with the models:read permission.",
            capabilities={
                "chat": Capability(models=(
                    r"openai/gpt-4o(?:-mini)?",
                    r"openai/gpt-4\.1(?:-mini|-nano)?",
                    r"openai/o[134](?:-mini)?",
                    r"meta/llama-3\.3-70b-instruct",
                )),
                "reasoning": Capability(models=(
                    r"openai/o[134](?:-mini)?",
                )),
                "vision": Capability(models=(
                    r"openai/gpt-4o(?:-mini)?",
                    r"openai/gpt-4\.1(?:-mini|-nano)?",
                )),
                "tool_calling": Capability(models=(
                    r"openai/gpt-4o(?:-mini)?",
                    r"openai/gpt-4\.1(?:-mini|-nano)?",
                    r"meta/llama-3\.3-70b-instruct",
                )),
            },
        ),
        Provider(
            id="cohere",
            name="Cohere",
            base_url="https://api.cohere.ai/compatibility/v1",
            env=("COHERE_API_KEY", "CO_API_KEY"),
            patterns=(r"^command", r"^embed-", r"^rerank", r"^cohere/"),
            signup="https://dashboard.cohere.com/api-keys",
            capabilities={
                "chat": Capability(models=(
                    r"command-a-03-2025",
                    r"command-r-plus(?:-\d{2}-\d{4})?",
                    r"command-r(?:-\d{2}-\d{4})?",
                    r"command-light",
                    r"c4ai-aya-vision-(?:8b|32b)",
                )),
                "vision": Capability(models=(
                    r"c4ai-aya-vision-(?:8b|32b)",
                )),
                "tool_calling": Capability(models=(
                    r"command-a-03-2025",
                    r"command-r-plus(?:-\d{2}-\d{4})?",
                    r"command-r(?:-\d{2}-\d{4})?",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"embed-english-v3\.0",
                    r"embed-multilingual-v3\.0",
                    r"embed-english-light-v3\.0",
                    r"embed-multilingual-light-v3\.0",
                    r"embed-v4\.0",
                )),
                "rerank": Capability(path="/rerank", models=(
                    r"rerank-v3\.5",
                    r"rerank-english-v3\.0",
                    r"rerank-multilingual-v3\.0",
                )),
            },
        ),
        Provider(
            id="openrouter",
            name="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            env=("OPENROUTER_API_KEY",),
            patterns=(r"^openrouter/",),
            signup="https://openrouter.ai/keys",
            transcription_path="/audio/transcriptions",
            capabilities={
                "transcription": Capability(path="/audio/transcriptions", models=()),
            },
        ),
        Provider(
            id="together",
            name="Together AI",
            base_url="https://api.together.xyz/v1",
            env=("TOGETHER_API_KEY",),
            patterns=(r"^together/",),
            signup="https://api.together.ai/settings/api-keys",
            capabilities={
                "chat": Capability(models=(
                    r"meta-llama/Llama-3\.3-70B-Instruct-Turbo",
                    r"meta-llama/Meta-Llama-3\.1-(?:8B|70B|405B)-Instruct-Turbo",
                    r"Qwen/Qwen2\.5-72B-Instruct-Turbo",
                    r"deepseek-ai/DeepSeek-R1",
                    r"deepseek-ai/DeepSeek-V3",
                )),
                "reasoning": Capability(models=(
                    r"deepseek-ai/DeepSeek-R1",
                    r"Qwen/QwQ-32B",
                )),
                "vision": Capability(models=(
                    r"meta-llama/Llama-3\.2-(?:11B|90B)-Vision-Instruct-Turbo",
                    r"Qwen/Qwen2\.5-VL-72B-Instruct",
                )),
                "tool_calling": Capability(models=(
                    r"meta-llama/Llama-3\.3-70B-Instruct-Turbo",
                    r"meta-llama/Meta-Llama-3\.1-(?:8B|70B|405B)-Instruct-Turbo",
                    r"Qwen/Qwen2\.5-72B-Instruct-Turbo",
                    r"deepseek-ai/DeepSeek-V3",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"togethercomputer/m2-bert-80M-8k-retrieval",
                    r"BAAI/bge-large-en-v1\.5",
                )),
                "image_generation": Capability(path="/images/generations", models=(
                    r"black-forest-labs/FLUX\.1-(?:schnell|dev|pro)(?:-Free)?",
                    r"black-forest-labs/FLUX\.1\.1-pro",
                )),
            },
        ),
        Provider(
            id="mistral",
            name="Mistral AI",
            base_url="https://api.mistral.ai/v1",
            env=("MISTRAL_API_KEY",),
            patterns=(r"^mistral", r"^codestral", r"^ministral", r"^pixtral", r"^magistral"),
            signup="https://console.mistral.ai/api-keys",
            transcription_path="/audio/transcriptions",
            transcription_models=(r"voxtral-(?:mini|small)-(?:latest|\d{4}|transcribe-(?!realtime)[\w-]+)",),
            capabilities={
                "chat": Capability(models=(
                    r"mistral-(?:large|medium|small)-latest",
                    r"ministral-(?:3b|8b)-latest",
                    r"codestral-latest",
                    r"pixtral-large-(?:latest|\d{4})",
                    r"pixtral-12b-(?:latest|\d{4})",
                    r"magistral-(?:medium|small)-(?:latest|\d{4})",
                )),
                "reasoning": Capability(models=(
                    r"magistral-(?:medium|small)-(?:latest|\d{4})",
                )),
                "vision": Capability(models=(
                    r"pixtral-large-(?:latest|\d{4})",
                    r"pixtral-12b-(?:latest|\d{4})",
                    r"mistral-small-(?:latest|2503)",
                )),
                "tool_calling": Capability(models=(
                    r"mistral-(?:large|medium|small)-latest",
                    r"ministral-(?:3b|8b)-latest",
                    r"codestral-latest",
                    r"pixtral-large-(?:latest|\d{4})",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"mistral-embed",
                )),
                "moderation": Capability(path="/moderations", models=(
                    r"mistral-moderation-latest",
                )),
                "transcription": Capability(path="/audio/transcriptions", models=(
                    r"voxtral-(?:mini|small)-(?:latest|\d{4}|transcribe-(?!realtime)[\w-]+)",
                )),
            },
        ),
        Provider(
            id="deepseek",
            name="DeepSeek",
            base_url="https://api.deepseek.com/v1",
            env=("DEEPSEEK_API_KEY",),
            patterns=(r"^deepseek-chat$", r"^deepseek-reasoner$"),
            signup="https://platform.deepseek.com/api_keys",
            capabilities={
                "chat": Capability(models=(r"deepseek-chat", r"deepseek-reasoner")),
                "reasoning": Capability(models=(r"deepseek-reasoner",)),
                "tool_calling": Capability(models=(r"deepseek-chat",)),
                "planning": Capability(models=(r"deepseek-reasoner",)),
            },
        ),
        Provider(
            id="xai",
            name="xAI Grok",
            base_url="https://api.x.ai/v1",
            env=("XAI_API_KEY",),
            patterns=(r"^grok",),
            signup="https://console.x.ai",
            capabilities={
                "chat": Capability(models=(
                    r"grok-3(?:-mini)?(?:-fast)?(?:-beta)?",
                    r"grok-2(?:-\d{4})?",
                    r"grok-2-vision(?:-\d{4})?",
                )),
                "reasoning": Capability(models=(
                    r"grok-3-mini(?:-fast)?(?:-beta)?",
                )),
                "vision": Capability(models=(
                    r"grok-2-vision(?:-\d{4})?",
                )),
                "tool_calling": Capability(models=(
                    r"grok-3(?:-mini)?(?:-fast)?(?:-beta)?",
                    r"grok-2(?:-\d{4})?",
                )),
                "image_generation": Capability(path="/images/generations", models=(
                    r"grok-2-image(?:-\d{4})?",
                )),
            },
        ),
        Provider(
            id="sambanova",
            name="SambaNova",
            base_url="https://api.sambanova.ai/v1",
            env=("SAMBANOVA_API_KEY",),
            patterns=(r"^sambanova/",),
            signup="https://cloud.sambanova.ai/apis",
            capabilities={
                "chat": Capability(models=(
                    r"Meta-Llama-3\.3-70B-Instruct",
                    r"Meta-Llama-3\.1-(?:8B|70B|405B)-Instruct",
                    r"DeepSeek-R1",
                    r"DeepSeek-V3-0324",
                    r"Qwen3-32B",
                )),
                "reasoning": Capability(models=(
                    r"DeepSeek-R1",
                    r"Qwen3-32B",
                )),
                "vision": Capability(models=(
                    r"Llama-3\.2-(?:11B|90B)-Vision-Instruct",
                )),
                "tool_calling": Capability(models=(
                    r"Meta-Llama-3\.3-70B-Instruct",
                    r"Meta-Llama-3\.1-(?:8B|70B|405B)-Instruct",
                )),
            },
        ),
        Provider(
            id="anthropic",
            name="Anthropic",
            base_url="https://api.anthropic.com/v1",
            env=("ANTHROPIC_API_KEY",),
            patterns=(r"^claude", r"^anthropic/"),
            auth="x-api-key",
            signup="https://console.anthropic.com/settings/keys",
            notes="Uses Anthropic's OpenAI-compatible endpoint.",
            capabilities={
                "chat": Capability(models=(
                    r"claude-(?:opus|sonnet|haiku)-4(?:-\d+)*",
                    r"claude-3-(?:5|7)-(?:sonnet|haiku)(?:-\d{8})?",
                    r"claude-3-opus(?:-\d{8})?",
                )),
                "reasoning": Capability(models=(
                    r"claude-(?:opus|sonnet)-4(?:-\d+)*",
                    r"claude-3-7-sonnet(?:-\d{8})?",
                )),
                "vision": Capability(models=(
                    r"claude-(?:opus|sonnet|haiku)-4(?:-\d+)*",
                    r"claude-3-(?:5|7)-(?:sonnet|haiku)(?:-\d{8})?",
                    r"claude-3-opus(?:-\d{8})?",
                )),
                "tool_calling": Capability(models=(
                    r"claude-(?:opus|sonnet|haiku)-4(?:-\d+)*",
                    r"claude-3-(?:5|7)-(?:sonnet|haiku)(?:-\d{8})?",
                    r"claude-3-opus(?:-\d{8})?",
                )),
                "planning": Capability(models=(
                    r"claude-(?:opus|sonnet)-4(?:-\d+)*",
                )),
            },
        ),
        Provider(
            id="openai",
            name="OpenAI",
            base_url="https://api.openai.com/v1",
            env=("OPENAI_API_KEY",),
            patterns=(r"^gpt-", r"^o[0-9]", r"^chatgpt", r"^dall-e", r"^text-embedding-3"),
            signup="https://platform.openai.com/api-keys",
            transcription_path="/audio/transcriptions",
            transcription_models=(r"whisper-1", r"gpt(?:-4o(?:-mini)?)?-transcribe(?:-[\w-]+)?"),
            capabilities={
                "chat": Capability(models=(
                    r"gpt-5(?:-mini|-nano|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4\.1(?:-mini|-nano)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4o(?:-mini)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4-turbo(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-3\.5-turbo(?:-\d{4})?",
                    r"chatgpt-4o-latest",
                    r"o1(?:-(?:mini|preview|pro))?(?:-\d{4}-\d{2}-\d{2})?",
                    r"o3(?:-mini|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"o4-mini(?:-\d{4}-\d{2}-\d{2})?",
                )),
                "completion": Capability(models=(
                    r"gpt-3\.5-turbo-instruct",
                    r"davinci-002",
                    r"babbage-002",
                )),
                "reasoning": Capability(models=(
                    r"o1(?:-(?:mini|preview|pro))?(?:-\d{4}-\d{2}-\d{2})?",
                    r"o3(?:-mini|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"o4-mini(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-5(?:-mini|-nano|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                )),
                "vision": Capability(models=(
                    r"gpt-5(?:-mini|-nano|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4\.1(?:-mini|-nano)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4o(?:-mini)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4-turbo(?:-\d{4}-\d{2}-\d{2})?",
                    r"chatgpt-4o-latest",
                    r"o1(?:-\d{4}-\d{2}-\d{2})?",
                    r"o3(?:-mini)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"o4-mini(?:-\d{4}-\d{2}-\d{2})?",
                )),
                "tool_calling": Capability(models=(
                    r"gpt-5(?:-mini|-nano|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4\.1(?:-mini|-nano)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4o(?:-mini)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-4-turbo(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-3\.5-turbo(?:-\d{4})?",
                    r"o3(?:-mini|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"o4-mini(?:-\d{4}-\d{2}-\d{2})?",
                )),
                "planning": Capability(models=(
                    r"o1(?:-(?:mini|preview|pro))?(?:-\d{4}-\d{2}-\d{2})?",
                    r"o3(?:-mini|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                    r"o4-mini(?:-\d{4}-\d{2}-\d{2})?",
                    r"gpt-5(?:-mini|-nano|-pro)?(?:-\d{4}-\d{2}-\d{2})?",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"text-embedding-3-(?:small|large)",
                    r"text-embedding-ada-002",
                )),
                "transcription": Capability(path="/audio/transcriptions", models=(
                    r"whisper-1",
                    r"gpt(?:-4o(?:-mini)?)?-transcribe(?:-[\w-]+)?",
                )),
                "translation": Capability(path="/audio/translations", models=(
                    r"whisper-1",
                )),
                "speech": Capability(path="/audio/speech", models=(
                    r"tts-1(?:-hd)?",
                    r"gpt-4o-mini-tts",
                )),
                "image_generation": Capability(path="/images/generations", models=(
                    r"dall-e-2",
                    r"dall-e-3",
                    r"gpt-image-1(?:\.\d+)?",
                    r"gpt-image-2",
                )),
                "image_editing": Capability(path="/images/edits", models=(
                    r"dall-e-2",
                    r"gpt-image-1(?:\.\d+)?",
                    r"gpt-image-2",
                )),
                "moderation": Capability(path="/moderations", models=(
                    r"omni-moderation-(?:latest|\d{4}-\d{2}-\d{2})",
                    r"text-moderation-(?:latest|stable)",
                )),
            },
        ),
        Provider(
            id="ollama",
            name="Ollama (local)",
            base_url="http://localhost:11434/v1",
            env=("OLLAMA_HOST",),
            patterns=(r"^ollama/",),
            signup="https://ollama.com",
            notes="No key required for a default local install.",
        ),
        Provider(
            id="fireworks",
            name="Fireworks AI",
            base_url="https://api.fireworks.ai/inference/v1",
            env=("FIREWORKS_API_KEY",),
            patterns=(r"^accounts/fireworks/", r"^fireworks/"),
            signup="https://fireworks.ai/account/api-keys",
            capabilities={
                "chat": Capability(models=(
                    r"accounts/fireworks/models/llama-v3p3-70b-instruct",
                    r"accounts/fireworks/models/deepseek-r1",
                    r"accounts/fireworks/models/deepseek-v3",
                    r"accounts/fireworks/models/qwen2p5-72b-instruct",
                    r"accounts/fireworks/models/qwen3-235b-a22b",
                    r"accounts/fireworks/models/llama-v3p2-(?:11b|90b)-vision-instruct",
                    r"accounts/fireworks/models/qwen2p5-vl-32b-instruct",
                )),
                "reasoning": Capability(models=(
                    r"accounts/fireworks/models/deepseek-r1",
                    r"accounts/fireworks/models/qwen3-235b-a22b",
                )),
                "vision": Capability(models=(
                    r"accounts/fireworks/models/llama-v3p2-(?:11b|90b)-vision-instruct",
                    r"accounts/fireworks/models/qwen2p5-vl-32b-instruct",
                )),
                "tool_calling": Capability(models=(
                    r"accounts/fireworks/models/llama-v3p3-70b-instruct",
                    r"accounts/fireworks/models/deepseek-v3",
                    r"accounts/fireworks/models/qwen2p5-72b-instruct",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"nomic-ai/nomic-embed-text-v1\.5",
                    r"WhereIsAI/UAE-Large-V1",
                )),
            },
        ),
        Provider(
            id="deepinfra",
            name="DeepInfra",
            base_url="https://api.deepinfra.com/v1/openai",
            env=("DEEPINFRA_API_KEY", "DEEPINFRA_TOKEN"),
            patterns=(r"^deepinfra/",),
            signup="https://deepinfra.com/dash/api_keys",
            capabilities={
                "chat": Capability(models=(
                    r"meta-llama/Llama-3\.3-70B-Instruct",
                    r"meta-llama/Meta-Llama-3\.1-(?:8B|70B|405B)-Instruct",
                    r"deepseek-ai/DeepSeek-R1",
                    r"deepseek-ai/DeepSeek-V3",
                    r"Qwen/Qwen2\.5-72B-Instruct",
                )),
                "reasoning": Capability(models=(
                    r"deepseek-ai/DeepSeek-R1",
                    r"Qwen/QwQ-32B",
                )),
                "vision": Capability(models=(
                    r"meta-llama/Llama-3\.2-(?:11B|90B)-Vision-Instruct",
                    r"Qwen/Qwen2\.5-VL-72B-Instruct",
                )),
                "tool_calling": Capability(models=(
                    r"meta-llama/Llama-3\.3-70B-Instruct",
                    r"deepseek-ai/DeepSeek-V3",
                    r"Qwen/Qwen2\.5-72B-Instruct",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"BAAI/bge-large-en-v1\.5",
                    r"BAAI/bge-m3",
                    r"intfloat/e5-large-v2",
                )),
            },
        ),
        Provider(
            id="nebius",
            name="Nebius Token Factory",
            base_url="https://api.studio.nebius.com/v1",
            env=("NEBIUS_API_KEY",),
            patterns=(r"^nebius/",),
            signup="https://studio.nebius.com/settings/api-keys",
            capabilities={
                "chat": Capability(models=(
                    r"meta-llama/Llama-3\.3-70B-Instruct",
                    r"meta-llama/Meta-Llama-3\.1-(?:8B|70B|405B)-Instruct",
                    r"deepseek-ai/DeepSeek-R1",
                    r"deepseek-ai/DeepSeek-V3",
                    r"Qwen/Qwen2\.5-72B-Instruct",
                )),
                "reasoning": Capability(models=(
                    r"deepseek-ai/DeepSeek-R1",
                    r"Qwen/QwQ-32B",
                )),
                "vision": Capability(models=(
                    r"Qwen/Qwen2-VL-72B-Instruct",
                )),
                "tool_calling": Capability(models=(
                    r"meta-llama/Llama-3\.3-70B-Instruct",
                    r"deepseek-ai/DeepSeek-V3",
                    r"Qwen/Qwen2\.5-72B-Instruct",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"BAAI/bge-en-icl",
                    r"BAAI/bge-multilingual-gemma2",
                )),
            },
        ),
        Provider(
            id="huggingface",
            name="Hugging Face Inference Providers",
            base_url="https://router.huggingface.co/v1",
            env=("HF_TOKEN", "HUGGINGFACE_API_KEY"),
            patterns=(r"^huggingface/",),
            signup="https://huggingface.co/settings/tokens",
            notes="Uses runtime /models catalog discovery or explicit huggingface/ prefix.",
        ),
        Provider(
            id="cloudflare",
            name="Cloudflare Workers AI",
            base_url="https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
            models_path="/models/search",
            env=("CLOUDFLARE_API_TOKEN",),
            patterns=(r"^@cf/", r"^@hf/", r"^cloudflare/"),
            signup="https://dash.cloudflare.com/profile/api-tokens",
            notes="Requires CLOUDFLARE_ACCOUNT_ID in environment.",
            adapter="cloudflare",
            capabilities={
                "chat": Capability(models=(
                    r"@cf/meta/llama-3\.3-70b-instruct-fp8-fast",
                    r"@cf/meta/llama-3\.1-8b-instruct",
                    r"@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
                )),
                "reasoning": Capability(models=(
                    r"@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"@cf/baai/bge-base-en-v1\.5",
                    r"@cf/baai/bge-large-en-v1\.5",
                )),
            },
        ),
        Provider(
            id="bedrock",
            name="Amazon Bedrock",
            base_url="https://bedrock-runtime.{region}.amazonaws.com",
            models_path="/foundation-models",
            env=("AWS_ACCESS_KEY_ID",),
            patterns=(r"^bedrock/", r"^anthropic\.claude-", r"^amazon\.nova-", r"^meta\.llama3-"),
            auth="aws-sigv4",
            signup="https://console.aws.amazon.com/bedrock",
            notes="Requires AWS_REGION (default us-east-1) and secret as access_key:secret_key[:session_token].",
            adapter="bedrock",
            capabilities={
                "chat": Capability(models=(
                    r"anthropic\.claude-3-5-sonnet-20241022-v2:0",
                    r"anthropic\.claude-3-7-sonnet-20250219-v1:0",
                    r"amazon\.nova-(?:pro|lite|micro)-v1:0",
                    r"meta\.llama3-3-70b-instruct-v1:0",
                )),
                "reasoning": Capability(models=(
                    r"anthropic\.claude-3-7-sonnet-20250219-v1:0",
                )),
                "vision": Capability(models=(
                    r"anthropic\.claude-3-5-sonnet-20241022-v2:0",
                    r"anthropic\.claude-3-7-sonnet-20250219-v1:0",
                    r"amazon\.nova-(?:pro|lite)-v1:0",
                )),
                "tool_calling": Capability(models=(
                    r"anthropic\.claude-3-5-sonnet-20241022-v2:0",
                    r"anthropic\.claude-3-7-sonnet-20250219-v1:0",
                    r"amazon\.nova-(?:pro|lite)-v1:0",
                )),
            },
        ),
        Provider(
            id="minimax",
            name="MiniMax",
            base_url="https://api.minimax.io/v1",
            models_path=None,
            env=("MINIMAX_API_KEY",),
            patterns=(r"^MiniMax-", r"^minimax/"),
            signup="https://platform.minimax.io",
            capabilities={
                "chat": Capability(models=(r"MiniMax-Text-01", r"MiniMax-M1")),
                "reasoning": Capability(models=(r"MiniMax-M1",)),
                "tool_calling": Capability(models=(r"MiniMax-Text-01", r"MiniMax-M1")),
            },
        ),
        Provider(
            id="alibaba",
            name="Alibaba Cloud Model Studio",
            base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            env=("DASHSCOPE_API_KEY", "ALIBABA_API_KEY"),
            patterns=(r"^qwen-max", r"^qwen-plus", r"^qwen-turbo", r"^qwen-vl-", r"^qwq-", r"^alibaba/"),
            signup="https://modelstudio.console.alibabacloud.com",
            capabilities={
                "chat": Capability(models=(
                    r"qwen-max",
                    r"qwen-plus",
                    r"qwen-turbo",
                    r"qwen2\.5-(?:7b|14b|32b|72b)-instruct",
                    r"qwen3-(?:32b|235b-a22b)",
                    r"qwq-plus",
                    r"qwen-vl-(?:max|plus)",
                )),
                "reasoning": Capability(models=(
                    r"qwq-plus",
                    r"qwq-32b",
                    r"qwen3-(?:32b|235b-a22b)",
                )),
                "vision": Capability(models=(
                    r"qwen-vl-(?:max|plus)",
                    r"qwen2\.5-vl-(?:7b|32b|72b)-instruct",
                )),
                "tool_calling": Capability(models=(
                    r"qwen-max",
                    r"qwen-plus",
                    r"qwen-turbo",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"text-embedding-v3",
                    r"text-embedding-v4",
                )),
            },
        ),
        Provider(
            id="moonshot",
            name="Moonshot AI / Kimi",
            base_url="https://api.moonshot.ai/v1",
            env=("MOONSHOT_API_KEY",),
            patterns=(r"^moonshot-v1-", r"^kimi-", r"^moonshot/"),
            signup="https://platform.moonshot.ai/console/api-keys",
            capabilities={
                "chat": Capability(models=(
                    r"moonshot-v1-(?:8k|32k|128k)",
                    r"moonshot-v1-(?:8k|32k|128k)-vision-preview",
                    r"kimi-k2-(?:0711-preview|turbo-preview)",
                    r"kimi-thinking-preview",
                )),
                "reasoning": Capability(models=(r"kimi-thinking-preview",)),
                "vision": Capability(models=(r"moonshot-v1-(?:8k|32k|128k)-vision-preview",)),
                "tool_calling": Capability(models=(
                    r"moonshot-v1-(?:8k|32k|128k)",
                    r"kimi-k2-(?:0711-preview|turbo-preview)",
                )),
            },
        ),
        Provider(
            id="zai",
            name="Z.ai / GLM",
            base_url="https://api.z.ai/api/paas/v4",
            models_path=None,
            env=("ZAI_API_KEY", "ZHIPU_API_KEY"),
            patterns=(r"^glm-", r"^zai/"),
            signup="https://z.ai",
            capabilities={
                "chat": Capability(models=(
                    r"glm-4\.5(?:-air|-flash)?",
                    r"glm-4(?:-plus|-air|-flash)?",
                    r"glm-4v(?:-plus)?",
                    r"glm-z1-(?:air|flash|rumination)",
                )),
                "reasoning": Capability(models=(
                    r"glm-z1-(?:air|flash|rumination)",
                    r"glm-4\.5(?:-air)?",
                )),
                "vision": Capability(models=(r"glm-4v(?:-plus)?",)),
                "tool_calling": Capability(models=(
                    r"glm-4\.5(?:-air|-flash)?",
                    r"glm-4(?:-plus|-air|-flash)?",
                )),
                "embedding": Capability(path="/embeddings", models=(r"embedding-3", r"embedding-2")),
            },
        ),
        Provider(
            id="novita",
            name="Novita AI",
            base_url="https://api.novita.ai/v3/openai",
            env=("NOVITA_API_KEY",),
            patterns=(r"^novita/",),
            signup="https://novita.ai/settings/key-management",
            capabilities={
                "chat": Capability(models=(
                    r"meta-llama/llama-3\.3-70b-instruct",
                    r"meta-llama/llama-3\.1-(?:8b|70b)-instruct",
                    r"deepseek/deepseek-r1",
                    r"deepseek/deepseek-v3-0324",
                    r"qwen/qwen-2\.5-72b-instruct",
                )),
                "reasoning": Capability(models=(r"deepseek/deepseek-r1",)),
                "tool_calling": Capability(models=(
                    r"meta-llama/llama-3\.3-70b-instruct",
                    r"deepseek/deepseek-v3-0324",
                )),
            },
        ),
        Provider(
            id="hyperbolic",
            name="Hyperbolic",
            base_url="https://api.hyperbolic.xyz/v1",
            env=("HYPERBOLIC_API_KEY",),
            patterns=(r"^hyperbolic/",),
            signup="https://app.hyperbolic.xyz/settings",
            capabilities={
                "chat": Capability(models=(
                    r"meta-llama/Llama-3\.3-70B-Instruct",
                    r"meta-llama/Meta-Llama-3\.1-(?:8B|70B|405B)-Instruct",
                    r"deepseek-ai/DeepSeek-R1",
                    r"deepseek-ai/DeepSeek-V3",
                    r"Qwen/Qwen2\.5-72B-Instruct",
                    r"Qwen/Qwen2\.5-VL-72B-Instruct",
                )),
                "reasoning": Capability(models=(r"deepseek-ai/DeepSeek-R1", r"Qwen/QwQ-32B")),
                "vision": Capability(models=(r"Qwen/Qwen2\.5-VL-72B-Instruct",)),
            },
        ),
        Provider(
            id="baseten",
            name="Baseten",
            base_url="https://inference.baseten.co/v1",
            env=("BASETEN_API_KEY",),
            patterns=(r"^baseten/",),
            signup="https://app.baseten.co/settings/api_keys",
            capabilities={
                "chat": Capability(models=(
                    r"deepseek-ai/DeepSeek-R1",
                    r"deepseek-ai/DeepSeek-V3-0324",
                    r"meta-llama/Llama-3\.3-70B-Instruct",
                    r"Qwen/Qwen3-235B-A22B",
                )),
                "reasoning": Capability(models=(r"deepseek-ai/DeepSeek-R1", r"Qwen/Qwen3-235B-A22B")),
                "tool_calling": Capability(models=(
                    r"deepseek-ai/DeepSeek-V3-0324",
                    r"meta-llama/Llama-3\.3-70B-Instruct",
                )),
            },
        ),
        Provider(
            id="friendli",
            name="Friendli",
            base_url="https://api.friendli.ai/serverless/v1",
            env=("FRIENDLI_TOKEN", "FRIENDLI_API_KEY"),
            patterns=(r"^friendli/",),
            signup="https://suite.friendli.ai/user-settings/tokens",
            capabilities={
                "chat": Capability(models=(
                    r"meta-llama-3\.3-70b-instruct",
                    r"meta-llama-3\.1-(?:8b|70b)-instruct",
                    r"deepseek-r1",
                    r"qwen2\.5-72b-instruct",
                )),
                "reasoning": Capability(models=(r"deepseek-r1",)),
                "tool_calling": Capability(models=(r"meta-llama-3\.3-70b-instruct",)),
            },
        ),
        Provider(
            id="siliconflow",
            name="SiliconFlow",
            base_url="https://api.siliconflow.com/v1",
            env=("SILICONFLOW_API_KEY",),
            patterns=(r"^siliconflow/",),
            signup="https://cloud.siliconflow.com/account/ak",
            capabilities={
                "chat": Capability(models=(
                    r"deepseek-ai/DeepSeek-R1",
                    r"deepseek-ai/DeepSeek-V3",
                    r"Qwen/Qwen2\.5-72B-Instruct",
                    r"meta-llama/Llama-3\.3-70B-Instruct",
                )),
                "reasoning": Capability(models=(r"deepseek-ai/DeepSeek-R1", r"Qwen/QwQ-32B")),
                "vision": Capability(models=(r"Qwen/Qwen2\.5-VL-72B-Instruct",)),
                "tool_calling": Capability(models=(
                    r"deepseek-ai/DeepSeek-V3",
                    r"Qwen/Qwen2\.5-72B-Instruct",
                )),
                "embedding": Capability(path="/embeddings", models=(
                    r"BAAI/bge-large-en-v1\.5",
                    r"BAAI/bge-m3",
                )),
                "rerank": Capability(path="/rerank", models=(r"BAAI/bge-reranker-v2-m3",)),
            },
        ),
        Provider(
            id="perplexity",
            name="Perplexity AI",
            base_url="https://api.perplexity.ai",
            models_path=None,
            env=("PERPLEXITY_API_KEY", "PPLX_API_KEY"),
            patterns=(r"^sonar(?:-|$)", r"^r1-1776$", r"^perplexity/"),
            signup="https://www.perplexity.ai/settings/api",
            notes="Search-grounded chat and reasoning; does not support generic tool calling.",
            capabilities={
                "chat": Capability(path="/chat/completions", models=(
                    r"sonar",
                    r"sonar-pro",
                    r"sonar-reasoning",
                    r"sonar-reasoning-pro",
                    r"sonar-deep-research",
                    r"r1-1776",
                )),
                "reasoning": Capability(path="/chat/completions", models=(
                    r"sonar-reasoning",
                    r"sonar-reasoning-pro",
                    r"sonar-deep-research",
                    r"r1-1776",
                )),
            },
        ),
        Provider(
            id="elevenlabs",
            name="ElevenLabs",
            base_url="https://api.elevenlabs.io/v1",
            models_path="/models",
            env=("ELEVENLABS_API_KEY",),
            patterns=(r"^eleven_", r"^scribe_v1$", r"^elevenlabs/"),
            auth="xi-api-key",
            signup="https://elevenlabs.io/app/settings/api-keys",
            adapter="elevenlabs",
            capabilities={
                "speech": Capability(path="/text-to-speech", models=(
                    r"eleven_multilingual_v2",
                    r"eleven_flash_v2_5",
                    r"eleven_turbo_v2_5",
                    r"eleven_monolingual_v1",
                )),
                "transcription": Capability(path="/speech-to-text", models=(r"scribe_v1",)),
            },
        ),
        Provider(
            id="deepgram",
            name="Deepgram",
            base_url="https://api.deepgram.com/v1",
            models_path=None,
            env=("DEEPGRAM_API_KEY",),
            patterns=(r"^nova-(?:2|3)", r"^aura-", r"^deepgram/"),
            auth="token",
            signup="https://console.deepgram.com",
            adapter="deepgram",
            capabilities={
                "transcription": Capability(path="/listen", models=(
                    r"nova-3",
                    r"nova-2(?:-general)?",
                    r"enhanced",
                    r"base",
                )),
                "speech": Capability(path="/speak", models=(
                    r"aura-asteria-en",
                    r"aura-luna-en",
                    r"aura-2-thalia-en",
                )),
            },
        ),
        Provider(
            id="cartesia",
            name="Cartesia",
            base_url="https://api.cartesia.ai",
            models_path=None,
            env=("CARTESIA_API_KEY",),
            patterns=(r"^sonic-", r"^cartesia/"),
            auth="header:X-API-Key",
            extra_headers={"Cartesia-Version": "2024-11-13"},
            signup="https://play.cartesia.ai/keys",
            adapter="cartesia",
            capabilities={
                "speech": Capability(path="/tts/bytes", models=(
                    r"sonic-3(?:\.\d+)?",
                    r"sonic-preview",
                )),
            },
        ),
        Provider(
            id="fal",
            name="fal.ai",
            base_url="https://queue.fal.run",
            models_path=None,
            env=("FAL_KEY",),
            patterns=(r"^fal-ai/", r"^fal/"),
            auth="key",
            signup="https://fal.ai/dashboard/keys",
            adapter="fal",
            capabilities={
                "image_generation": Capability(path="/", models=(
                    r"fal-ai/flux/schnell",
                    r"fal-ai/flux/dev",
                    r"fal-ai/flux-pro/v1\.1",
                )),
                "video_generation": Capability(models=(
                    r"fal-ai/kling-video/v1\.6/standard/text-to-video",
                )),
            },
        ),
        Provider(
            id="replicate",
            name="Replicate",
            base_url="https://api.replicate.com/v1",
            models_path="/models",
            env=("REPLICATE_API_TOKEN",),
            patterns=(r"^replicate/",),
            signup="https://replicate.com/account/api-tokens",
            adapter="replicate",
            capabilities={
                "image_generation": Capability(path="/predictions", models=(
                    r"black-forest-labs/flux-schnell",
                    r"black-forest-labs/flux-dev",
                    r"black-forest-labs/flux-1\.1-pro",
                )),
            },
        ),
    )
}


def split_provider_prefix(model: str, known_ids: set[str]) -> tuple[str | None, str]:
    """Split a provider/model prefix when the head is a registered provider.

    Org-namespaced names like meta/llama-3.3-70b are left intact because meta is
    not a registered provider.
    """
    if "/" in model:
        head, tail = model.split("/", 1)
        if head.lower() in known_ids:
            return head.lower(), tail
    return None, model


def match_by_pattern(model: str, providers: dict[str, Provider]) -> str | None:
    for pid, prov in providers.items():
        if prov.matches(model):
            return pid
    return None
