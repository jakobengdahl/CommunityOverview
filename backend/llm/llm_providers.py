"""
LLM Provider abstraction layer for supporting multiple AI backends.
Supports both Claude (Anthropic) and OpenAI APIs.
"""

from abc import ABC, abstractmethod
from concurrent.futures import Future
from contextvars import copy_context
from threading import Event, Thread
from time import monotonic
from typing import Any, Dict, List, Optional
import json
import logging
import os
from backend.runtime.extensions import get_runtime_extensions, runtime_context

logger = logging.getLogger(__name__)

DEFAULT_MAX_TOKENS = 16000
DEFAULT_CHAT_MAX_ROUNDS = 64
DEFAULT_LLM_TIMEOUT_SECONDS = 600
MAX_LLM_TIMEOUT_SECONDS = 86400


def positive_int_setting(name: str, default: int, maximum: Optional[int] = None) -> int:
    """Read a positive integer setting, falling back on invalid input."""
    value = os.getenv(name, "").strip()
    if not value:
        return default
    try:
        limit = int(value)
        if limit > 0 and (maximum is None or limit <= maximum):
            return limit
    except ValueError:
        pass
    logger.warning("Ignoring invalid %s; using %d", name, default)
    return default


def _provider_call(create, *, deadline_seconds=None, retry_client=None, **kwargs):
    """Bound the whole SDK call, including reads and internal retries.

    SDK timeouts only bound individual network operations. A daemon worker lets
    the caller recover even when an endpoint keeps dribbling response bytes.
    The worker only obtains a model response; a late response cannot run tools.
    """
    if deadline_seconds is None:
        return create(**kwargs)
    timeout = deadline_seconds
    deadline = monotonic() + timeout
    cancelled = Event()

    def complete():
        # SDK retries are disabled on this call's client. Keep its retry policy,
        # but make backoff interruptible and check the deadline before each try.
        retries = retry_client.max_retries if retry_client is not None else 0
        for attempt in range(retries + 1):
            if cancelled.is_set() or monotonic() >= deadline:
                raise TimeoutError(f"LLM call exceeded {timeout:g} seconds")
            try:
                return create(**kwargs)
            except Exception as exc:
                from openai import APIConnectionError as OpenAIConnectionError
                from openai import APIStatusError as OpenAIStatusError
                from anthropic import APIConnectionError as ClaudeConnectionError
                from anthropic import APIStatusError as ClaudeStatusError
                from types import SimpleNamespace

                if not isinstance(
                    exc,
                    (
                        OpenAIConnectionError,
                        ClaudeConnectionError,
                        OpenAIStatusError,
                        ClaudeStatusError,
                    ),
                ):
                    raise
                if cancelled.is_set() or monotonic() >= deadline:
                    raise TimeoutError(
                        f"LLM call exceeded {timeout:g} seconds"
                    ) from exc
                response = getattr(exc, "response", None)
                if attempt == retries or (
                    response is not None and not retry_client._should_retry(response)
                ):
                    raise
                delay = retry_client._calculate_retry_timeout(
                    retries - attempt,
                    SimpleNamespace(get_max_retries=lambda default: default),
                    response.headers if response is not None else None,
                )
                cancelled.wait(min(delay, max(0, deadline - monotonic())))

    result = Future()
    context = copy_context()

    def invoke():
        try:
            result.set_result(context.run(complete))
        except BaseException as exc:
            result.set_exception(exc)

    Thread(target=invoke, daemon=True, name="llm-provider-call").start()
    try:
        return result.result(timeout=timeout)
    except TimeoutError as exc:
        if result.done() and result.exception() is exc:
            raise
        cancelled.set()
        raise TimeoutError(f"LLM call exceeded {timeout:g} seconds") from exc


def _completion_client(client, timeout_seconds, timeout_type):
    if timeout_seconds is None:
        return client
    # The deadline worker owns retries so SDK backoff cannot outlive the call.
    # Use the SDK export: newer SDKs use httpx2.Timeout, older ones httpx.Timeout.
    return client.with_options(
        timeout=timeout_type(timeout_seconds, connect=5.0), max_retries=0
    )


# The anthropic SDK refuses a non-streaming request it expects to run over 10
# minutes, which it estimates as max_tokens / 128,000 of an hour.
_CLAUDE_NONSTREAMING_MAX_TOKENS = 21_333

TOOL_CALLS_NOT_RUN_MESSAGE = (
    "The AI model's reply hit the token limit, so the actions it requested were "
    "not run. Any results from earlier steps are kept. Try a smaller request, or "
    "raise the limit with LLM_MAX_TOKENS or the model profile's max_tokens option."
)


def resolve_max_tokens(options: Optional[Dict[str, Any]] = None) -> int:
    """Completion token limit: profile option, then LLM_MAX_TOKENS, then the default.

    An invalid or non-positive value falls back to the default with a warning.
    """
    option = options.get("max_tokens") if isinstance(options, dict) else None
    if option is None:
        source = "LLM_MAX_TOKENS"
        value = os.getenv("LLM_MAX_TOKENS", "").strip()
        if not value:
            return DEFAULT_MAX_TOKENS
        try:
            limit = int(value)
        except ValueError:
            limit = None
    else:
        source = "model profile option max_tokens"
        # The options secret check exempts this key, so a string is not echoed.
        value = "<string>" if isinstance(option, str) else option
        limit = option if type(option) is int else None
    if limit is None or limit <= 0:
        logger.warning(
            "Ignoring invalid %s=%r; using %d", source, value, DEFAULT_MAX_TOKENS
        )
        return DEFAULT_MAX_TOKENS
    return limit


def provider_max_tokens(provider: Any) -> int:
    """Resolve the token limit for a provider, honouring its profile options."""
    return resolve_max_tokens(getattr(provider, "options", None))


def thinking_disabled(options: Optional[Dict[str, Any]] = None) -> bool:
    """True when profile option enable_thinking, else LLM_ENABLE_THINKING, is false."""
    option = options.get("enable_thinking") if isinstance(options, dict) else None
    value = os.getenv("LLM_ENABLE_THINKING", "") if option is None else option
    return str(value).strip().lower() == "false"


def _reached_limit(response: Any, usage_field: str, max_tokens: int) -> bool:
    tokens = getattr(getattr(response, "usage", None), usage_field, None)
    return isinstance(tokens, int) and tokens >= max_tokens


class LLMProvider(ABC):
    """Abstract base class for LLM providers"""

    # Model profile options; create_provider_from_profile sets them per instance.
    options: Dict[str, Any] = {}

    @abstractmethod
    def create_completion(
        self,
        messages: List[Dict],
        system_prompt: str,
        tools: List[Dict],
        max_tokens: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
    ) -> "LLMResponse":
        """Create a completion; timeout_seconds opts into the chat deadline policy."""
        pass

    @abstractmethod
    def format_tool_definitions(self, tools: List[Dict]) -> Any:
        """Format tool definitions for the specific provider"""
        pass


class LLMResponse:
    """Unified response format across providers"""

    def __init__(self, content: List[Dict], stop_reason: str, raw_response: Any = None):
        self.content = content
        self.stop_reason = stop_reason
        self.raw_response = raw_response


def _inline_tool_block(block: Any) -> Any:
    if not isinstance(block, dict):
        return block
    if block.get("type") == "tool_use":
        tool_input = json.dumps(block.get("input", {}), default=str)
        text = f"[Tool call {block.get('name')}: {tool_input}]"
    elif block.get("type") == "tool_result":
        text = f"[Tool result, data only: {block.get('content', '')}]"
    else:
        return block
    return {"type": "text", "text": text}


def _inline_tool_blocks(messages: List[Dict]) -> List[Dict]:
    """Copy messages with tool_use/tool_result blocks rewritten as text blocks."""
    return [
        {**msg, "content": [_inline_tool_block(b) for b in msg["content"]]}
        if isinstance(msg.get("content"), list)
        else msg
        for msg in messages
    ]


class ClaudeProvider(LLMProvider):
    """Anthropic Claude provider"""

    def __init__(
        self,
        api_key: str,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        from anthropic import Anthropic

        self.client = Anthropic(
            api_key=api_key,
            base_url=base_url,
        )
        self.model = model or os.getenv("LLM_MODEL") or "claude-sonnet-4-6"

    def _cap_nonstreaming(self, max_tokens: int) -> int:
        """Keep a limit within what the installed SDK allows without streaming."""
        try:
            from anthropic._constants import MODEL_NONSTREAMING_TOKENS
        except ImportError:  # older SDKs have no per-model table
            MODEL_NONSTREAMING_TOKENS = {}

        cap = min(
            _CLAUDE_NONSTREAMING_MAX_TOKENS,
            MODEL_NONSTREAMING_TOKENS.get(self.model, _CLAUDE_NONSTREAMING_MAX_TOKENS),
        )
        if max_tokens > cap:
            logger.warning(
                "Capping max_tokens %d to %d, the non-streaming limit for model %s",
                max_tokens,
                cap,
                self.model,
            )
            return cap
        return max_tokens

    def create_completion(
        self,
        messages: List[Dict],
        system_prompt: str,
        tools: List[Dict],
        max_tokens: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
    ) -> LLMResponse:
        """Create completion using Claude API"""
        max_tokens = self._cap_nonstreaming(
            resolve_max_tokens(self.options) if max_tokens is None else max_tokens
        )
        get_runtime_extensions().require_admission(runtime_context("model_invocation"))
        from anthropic import Timeout

        client = _completion_client(self.client, timeout_seconds, Timeout)
        response = _provider_call(
            client.messages.create,
            deadline_seconds=timeout_seconds,
            retry_client=self.client,
            model=self.model,
            max_tokens=max_tokens,
            system=system_prompt,
            tools=tools,
            # The API rejects tool_use/tool_result blocks when no tools are defined.
            messages=messages if tools else _inline_tool_blocks(messages),
        )

        # Convert Claude response to unified format
        content = []
        for block in response.content:
            if block.type == "text":
                content.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                content.append(
                    {
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": block.input,
                    }
                )

        # Compatible endpoints may end a batch at the limit with another stop
        # reason, and the agent loop runs tool calls whatever the stop reason.
        stop_reason = response.stop_reason
        if any(block["type"] == "tool_use" for block in content) and _reached_limit(
            response, "output_tokens", max_tokens
        ):
            stop_reason = "max_tokens"

        return LLMResponse(
            content=content, stop_reason=stop_reason, raw_response=response
        )

    def format_tool_definitions(self, tools: List[Dict]) -> List[Dict]:
        """Claude uses the tool definitions as-is"""
        return tools


class OpenAIProvider(LLMProvider):
    """OpenAI provider — also works with any OpenAI-compatible API (Ollama, vLLM, Azure OpenAI, etc.)"""

    def __init__(
        self,
        api_key: str,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        from openai import OpenAI

        # None = use SDK default (api.openai.com), unless overridden by caller
        # or OPENAI_BASE_URL (legacy env-var configuration).
        resolved_base_url = base_url or os.getenv("OPENAI_BASE_URL")
        self.client = OpenAI(
            api_key=api_key,
            base_url=resolved_base_url,
        )
        # Same precedence as backend/agents/config.py: LLM_MODEL, then OPENAI_MODEL.
        self.model = (
            model or os.getenv("LLM_MODEL") or os.getenv("OPENAI_MODEL") or "gpt-4o"
        )
        self._tool_calling = os.getenv("OPENAI_TOOL_CALLING", "true").lower() != "false"

    def create_completion(
        self,
        messages: List[Dict],
        system_prompt: str,
        tools: List[Dict],
        max_tokens: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
    ) -> LLMResponse:
        """Create completion using OpenAI API"""
        if max_tokens is None:
            max_tokens = resolve_max_tokens(self.options)

        # Convert messages to OpenAI format
        openai_messages = self._convert_messages_to_openai(messages, system_prompt)

        # Format tools for OpenAI (skip if tool calling is disabled for this endpoint)
        openai_tools = self.format_tool_definitions(tools) if self._tool_calling else []

        extra = (
            {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
            if thinking_disabled(self.options)
            else {}
        )
        get_runtime_extensions().require_admission(runtime_context("model_invocation"))
        from openai import Timeout

        client = _completion_client(self.client, timeout_seconds, Timeout)
        response = _provider_call(
            client.chat.completions.create,
            deadline_seconds=timeout_seconds,
            retry_client=self.client,
            model=self.model,
            max_tokens=max_tokens,
            messages=openai_messages,
            tools=openai_tools if openai_tools else None,
            tool_choice="auto" if openai_tools else None,
            **extra,
        )

        # Convert OpenAI response to unified format
        message = response.choices[0].message
        content = []
        finish_reason = response.choices[0].finish_reason

        # Some servers still say finish_reason=tool_calls when a batch stops at
        # the limit. Its arguments may be cut off, so they are never parsed and
        # stop_reason tells callers not to run the calls.
        cut_off = bool(message.tool_calls) and (
            finish_reason == "length"
            or _reached_limit(response, "completion_tokens", max_tokens)
        )

        # Add text content if present
        if message.content:
            content.append({"type": "text", "text": message.content})

        # Add tool calls if present
        if message.tool_calls:
            for tool_call in message.tool_calls:
                content.append(
                    {
                        "type": "tool_use",
                        "id": tool_call.id,
                        "name": tool_call.function.name,
                        "input": {}
                        if cut_off
                        else self._parse_tool_arguments(tool_call.function.arguments),
                    }
                )

        # Map finish_reason to stop_reason
        stop_reason = (
            "max_tokens" if cut_off else self._map_finish_reason(finish_reason)
        )

        return LLMResponse(
            content=content, stop_reason=stop_reason, raw_response=response
        )

    def format_tool_definitions(self, tools: List[Dict]) -> List[Dict]:
        """Convert Claude tool format to OpenAI function calling format"""
        if not tools:
            return []

        openai_tools = []
        for tool in tools:
            openai_tool = {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["input_schema"],
                },
            }
            openai_tools.append(openai_tool)

        return openai_tools

    def _convert_messages_to_openai(
        self, messages: List[Dict], system_prompt: str
    ) -> List[Dict]:
        """Convert Claude message format to OpenAI format"""
        openai_messages = []

        # Add system prompt as first message
        if system_prompt:
            openai_messages.append({"role": "system", "content": system_prompt})

        for msg in messages:
            role = msg.get("role")
            content = msg.get("content")

            if role == "user":
                # Handle both string content and array of content blocks
                if isinstance(content, str):
                    openai_messages.append({"role": "user", "content": content})
                elif isinstance(content, list):
                    # Tool messages must directly follow the assistant message
                    # holding the tool_calls, so a user turn mixing tool_result
                    # and text blocks emits all tool messages first, then the
                    # text as one user message.
                    text_parts = []
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        if block.get("type") == "tool_result":
                            openai_messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": block.get("tool_use_id"),
                                    "content": block.get("content", ""),
                                }
                            )
                        elif block.get("type") == "text":
                            text_parts.append(block.get("text", ""))
                    if text_parts:
                        openai_messages.append(
                            {"role": "user", "content": "\n".join(text_parts)}
                        )

            elif role == "assistant":
                # Handle assistant messages with tool calls
                if isinstance(content, list):
                    text_parts = []
                    tool_calls = []

                    for block in content:
                        if isinstance(block, dict):
                            if block.get("type") == "text":
                                text_parts.append(block.get("text", ""))
                            elif block.get("type") == "tool_use":
                                tool_calls.append(
                                    {
                                        "id": block.get("id"),
                                        "type": "function",
                                        "function": {
                                            "name": block.get("name"),
                                            "arguments": json.dumps(
                                                block.get("input", {})
                                            ),
                                        },
                                    }
                                )

                    msg_dict = {"role": "assistant"}
                    if text_parts:
                        msg_dict["content"] = "\n".join(text_parts)
                    if tool_calls:
                        msg_dict["tool_calls"] = tool_calls

                    openai_messages.append(msg_dict)
                elif isinstance(content, str):
                    openai_messages.append({"role": "assistant", "content": content})

        return openai_messages

    @staticmethod
    def _parse_tool_arguments(arguments: Optional[str]) -> Any:
        # Some OpenAI-compatible servers send "" or "null" for no-argument
        # tools, and dispatch reads the input as a dict, so those become {}.
        # Any other JSON is returned as parsed (dispatch reports a non-object as
        # a tool error); malformed JSON still raises.
        if arguments is None or not arguments.strip():
            return {}
        parsed = json.loads(arguments)
        return {} if parsed is None else parsed

    def _map_finish_reason(self, finish_reason: str) -> str:
        """Map OpenAI finish_reason to Claude stop_reason"""
        mapping = {
            "stop": "end_turn",
            "tool_calls": "tool_use",
            "length": "max_tokens",
            "content_filter": "end_turn",
        }
        return mapping.get(finish_reason, "end_turn")


_JSON_TYPE_NAMES = {
    list: "array",
    str: "string",
    bool: "boolean",
    int: "number",
    float: "number",
    type(None): "null",
}


def tool_input_type_error(tool_name: Optional[str], tool_input: Any) -> Optional[str]:
    """Return an error message when a tool call's input is not a JSON object.

    A provider can hand back arguments that are valid JSON but not an object
    ("[]", "5", "false"). Every dispatcher checks this before running a tool so
    that call fails on its own with a clear message instead of crashing the turn
    or running with coerced arguments; returns None for a dict input.
    """
    if isinstance(tool_input, dict):
        return None
    got = _JSON_TYPE_NAMES.get(type(tool_input), type(tool_input).__name__)
    return (
        f"Tool '{tool_name}' was not run: its arguments must be a JSON object, "
        f"got {got}."
    )


def get_llm_availability() -> Dict[str, Any]:
    """
    Inspect configured API keys and return whether an LLM provider is available.

    No network calls are made; this only reads environment variables.

    Provider resolution order (mirrors chat_logic.py):
      1. LLM_PROVIDER env var if explicitly set
      2. Auto-detect: prefer openai if OPENAI_API_KEY is present, else claude

    Returns:
        Dict with keys:
        - available (bool): True if the active provider has an API key configured
        - provider (str): The active provider type ('claude' or 'openai')
        - has_anthropic_key (bool)
        - has_openai_key (bool)
    """
    explicit_provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()

    if explicit_provider in ("openai", "claude"):
        provider_type = explicit_provider
    else:
        # Auto-detect: prefer OpenAI when its key is present (e.g. SSPCloud)
        provider_type = "openai" if openai_key else "claude"

    if provider_type == "openai":
        available = bool(openai_key)
    else:
        available = bool(anthropic_key)

    return {
        "available": available,
        "provider": provider_type,
        "has_anthropic_key": bool(anthropic_key),
        "has_openai_key": bool(openai_key),
    }


def create_provider(
    api_key: str,
    provider_type: Optional[str] = None,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
) -> LLMProvider:
    """
    Factory function to create the appropriate LLM provider.

    Args:
        api_key: API key for the provider
        provider_type: 'claude' or 'openai'. If None, uses LLM_PROVIDER env var (defaults to 'claude')
        model: Optional explicit model name (overrides provider default / env var)
        base_url: Optional explicit endpoint (overrides OPENAI_BASE_URL for 'openai')

    Returns:
        LLMProvider instance

    OpenAI-compatible APIs (Ollama, vLLM, Azure OpenAI, etc.) use provider_type='openai'
    with base_url (or the OPENAI_BASE_URL env var) pointing at the custom endpoint.
    """
    if provider_type is None:
        provider_type = os.getenv("LLM_PROVIDER", "claude").lower()

    if provider_type == "openai":
        return OpenAIProvider(api_key, model=model, base_url=base_url)
    elif provider_type == "claude":
        return ClaudeProvider(api_key, model=model, base_url=base_url)
    else:
        raise ValueError(
            f"Unknown provider type: {provider_type}. Supported: 'claude', 'openai'"
        )
