"""
UI Backend REST API - Endpoints for chat and document upload.

This module provides FastAPI endpoints for:
- /chat: Process chat messages with LLM and graph tools
- /upload: Upload and analyze documents

All graph mutations go through ChatService -> GraphService.
This module does NOT create graph objects directly.

Every route that reaches the graph binds the caller's request authorization
(as the REST and MCP surfaces do), so the assistant's tool calls are
authorized as the caller rather than as an anonymous request.
"""

import logging
import os
import functools
import asyncio
import json
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Request
from starlette.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from backend.runtime.content_logging import content_logging, is_tainted, mark_tainted
from backend.runtime.authorization import use_request_authorization

from .chat_logic import run_chat_off_event_loop, report_chat_progress
from .chat_service import ChatService
from .document_service import DocumentService

logger = logging.getLogger(__name__)


def _chat_logging_boundary(method):
    @functools.wraps(method)
    async def wrapped(*args, **kwargs):
        tainted = False
        try:
            with content_logging() as state:
                try:
                    return await method(*args, **kwargs)
                finally:
                    tainted = state["tainted"]
        finally:
            if tainted:
                mark_tainted()

    return wrapped


def _log_chat_exception(message, exc):
    if is_tainted():
        logger.error("%s: %s", message, type(exc).__name__)
    else:
        logger.exception(message)


CHAT_KEEPALIVE_SECONDS = 15

# ==================== Request/Response Models ====================


class ChatMessage(BaseModel):
    """A single chat message."""

    role: str = Field(..., description="Message role: 'user' or 'assistant'")
    content: Any = Field(..., description="Message content (string or content blocks)")


class ChatRequest(BaseModel):
    """Request body for /chat endpoint."""

    messages: List[ChatMessage] = Field(..., description="Conversation history")
    api_key: Optional[str] = Field(None, description="Optional API key override")
    provider: Optional[str] = Field(
        None, description="Optional provider: 'claude' or 'openai'"
    )
    model_profile_id: Optional[str] = Field(
        None,
        description=(
            "Optional model profile id to use for this request (see "
            "backend/config/model_profiles.py). Only applied when model profiles "
            "are configured and selection is enabled; ignored otherwise."
        ),
    )
    federation_depth: Optional[int] = Field(
        None, ge=1, le=9, description="Optional federated search depth"
    )
    expert_agent_id: Optional[str] = Field(
        None,
        description="Optional expert agent ID — injects the agent's persona and skills into the system prompt",
    )
    skills_context: Optional[str] = Field(
        None,
        description=(
            "Temporary skill instructions from Skill nodes selected in the visualization"
            " — injected as extra system context for this request only"
        ),
    )
    collection_short_name: Optional[str] = Field(
        None,
        pattern=r"^[a-z0-9][a-z0-9-]{0,98}[a-z0-9]$|^[a-z0-9]$",
        description="AKC short name — server resolves prompt server-side",
    )
    visible_node_ids: Optional[List[str]] = Field(
        None,
        description="IDs of nodes currently displayed in the browser canvas",
    )
    selected_node_ids: Optional[List[str]] = Field(
        None,
        description="IDs of nodes the user has selected in the canvas",
    )
    visualization_session_id: Optional[str] = Field(
        None,
        min_length=1,
        max_length=256,
        description="The session the browser canvas shows; the assistant's "
        "layout and annotation tools act in it",
    )
    suggest_fixes: bool = Field(
        False,
        description="The message lists content warnings to suggest fixes for; "
        "the turn can only read, or stage changes in a staged session",
    )
    conversation_id: Optional[str] = Field(None, min_length=1, max_length=256)
    conversation_state: Optional[str] = Field(
        None,
        max_length=4096,
        description="Signed state from the previous response; without a valid "
        "clean one a continued conversation starts tainted",
    )

    @field_validator("visible_node_ids", "selected_node_ids", mode="before")
    @classmethod
    def _validate_node_id_list(cls, v: object) -> object:
        if v is None:
            return v
        if not isinstance(v, list):
            raise ValueError("must be a list")
        # Cap list size, reject non-strings, cap per-item length
        v = v[:5000]
        return [item[:256] for item in v if isinstance(item, str)]


class SimpleChatRequest(BaseModel):
    """Simplified chat request with just a message."""

    message: str = Field(..., description="User's message")
    conversation_id: Optional[str] = Field(
        None, description="Optional conversation ID for context"
    )
    api_key: Optional[str] = Field(None, description="Optional API key override")
    provider: Optional[str] = Field(
        None, description="Optional provider: 'claude' or 'openai'"
    )
    model_profile_id: Optional[str] = Field(
        None, description="Optional model profile id to use for this request"
    )
    federation_depth: Optional[int] = Field(
        None, ge=1, le=9, description="Optional federated search depth"
    )
    expert_agent_id: Optional[str] = Field(None, description="Optional expert agent ID")


class ChatResponse(BaseModel):
    """Response from /chat endpoint."""

    content: str = Field(..., description="LLM response text")
    toolUsed: Optional[str] = Field(None, description="Name of tool used (if any)")
    toolResult: Optional[Any] = Field(None, description="Result from tool (if any)")
    pending_actions: List[Dict[str, Any]] = Field(default_factory=list)
    conversation_state: Optional[str] = Field(
        None, description="Signed state to send with the next request"
    )
    conversation_id: Optional[str] = Field(
        None, description="Conversation identity to send with the next request"
    )
    untrusted_content_used: bool = Field(
        False, description="Attachment file content was in this turn"
    )


class ConfirmActionRequest(BaseModel):
    model_config = {"extra": "forbid"}

    conversation_id: str = Field(..., min_length=1, max_length=256)
    token: str = Field(..., min_length=1, max_length=256)


class UploadResponse(BaseModel):
    """Response from /upload endpoint."""

    success: bool
    filename: Optional[str] = None
    text: Optional[str] = None
    char_count: Optional[int] = None
    word_count: Optional[int] = None
    error: Optional[str] = None
    chat_response: Optional[ChatResponse] = None


class AgentStringencyRequest(BaseModel):
    """Request for /agent-stringency endpoint."""

    task_prompt: str = Field(..., min_length=1, max_length=20000)


class ProposeNodesRequest(BaseModel):
    """Request for /propose-nodes endpoint."""

    text: str = Field(..., description="Text to extract nodes from")
    node_type: Optional[str] = Field(
        None, description="Optional node type to focus on (Actor, Initiative, etc.)"
    )
    communities: Optional[List[str]] = Field(
        None, description="Optional communities to associate with nodes"
    )
    api_key: Optional[str] = Field(None, description="Optional API key override")
    provider: Optional[str] = Field(
        None, description="Optional provider: 'claude' or 'openai'"
    )
    model_profile_id: Optional[str] = Field(
        None, description="Optional model profile id to use for this request"
    )
    federation_depth: Optional[int] = Field(
        None, ge=1, le=9, description="Optional federated search depth"
    )


# ==================== Router Factory ====================


def create_ui_router(
    chat_service: ChatService, document_service: Optional[DocumentService] = None
) -> APIRouter:
    """
    Create the UI backend router with chat and upload endpoints.

    Args:
        chat_service: ChatService instance for handling chat
        document_service: Optional DocumentService for file uploads

    Returns:
        Configured APIRouter
    """
    router = APIRouter(tags=["UI Backend"])

    # Create document service if not provided
    if document_service is None:
        document_service = DocumentService()

    # ==================== Chat Endpoints ====================

    @router.post("/chat", response_model=ChatResponse)
    @_chat_logging_boundary
    async def chat(request: ChatRequest, http_request: Request) -> ChatResponse:
        """
        Process a chat message with the LLM.

        The LLM may use graph tools to answer queries or modify the graph.
        All graph operations go through GraphService.

        Args:
            request: Chat request with messages and optional config

        Returns:
            LLM response with any tool results
        """
        try:
            # Convert messages to dict format
            messages = [msg.model_dump() for msg in request.messages]

            with use_request_authorization(
                headers=http_request.headers,
                authenticated_principal=http_request.scope.get(
                    "communityoverview.authenticated_principal"
                ),
            ):
                result = await run_chat_off_event_loop(
                    chat_service.process_message,
                    messages=messages,
                    api_key=request.api_key,
                    provider=request.provider,
                    model_profile_id=request.model_profile_id,
                    federation_depth=request.federation_depth,
                    expert_agent_id=request.expert_agent_id,
                    skills_context=request.skills_context,
                    collection_short_name=request.collection_short_name,
                    visible_node_ids=request.visible_node_ids,
                    selected_node_ids=request.selected_node_ids,
                    visualization_session_id=request.visualization_session_id,
                    suggest_fixes=request.suggest_fixes,
                    conversation_state=request.conversation_state,
                    conversation_id=request.conversation_id,
                )

            return ChatResponse(
                content=result.get("content", ""),
                toolUsed=result.get("toolUsed"),
                toolResult=result.get("toolResult"),
                pending_actions=result.get("pending_actions", []),
                conversation_state=result.get("conversation_state"),
                conversation_id=result.get("conversation_id"),
                untrusted_content_used=bool(result.get("untrusted_content_used")),
            )
        except Exception as exc:
            _log_chat_exception("Error in /chat endpoint", exc)
            raise HTTPException(status_code=500, detail="Internal server error")

    @router.post("/chat/confirm")
    @_chat_logging_boundary
    async def confirm_action(request: ConfirmActionRequest, http_request: Request):
        try:
            with use_request_authorization(
                headers=http_request.headers,
                authenticated_principal=http_request.scope.get(
                    "communityoverview.authenticated_principal"
                ),
            ):
                return await run_chat_off_event_loop(
                    chat_service.confirm_action,
                    token=request.token,
                    conversation_id=request.conversation_id,
                )
        except Exception as exc:
            _log_chat_exception("Error in /chat/confirm endpoint", exc)
            raise HTTPException(status_code=500, detail="Internal server error")

    @router.post("/chat/confirm/status")
    async def confirm_status(request: ConfirmActionRequest):
        return {
            "held": chat_service.pending_action_held(
                token=request.token, conversation_id=request.conversation_id
            )
        }

    # Retain disconnected workers until completion, matching non-streaming chats.
    running_chats = set()

    @router.post("/chat/stream")
    @_chat_logging_boundary
    async def chat_stream(request: ChatRequest, http_request: Request):
        async def events():
            queue = asyncio.Queue()
            connected = True

            def emit(step):
                if connected:
                    queue.put_nowait(step)

            @_chat_logging_boundary
            async def produce():
                try:
                    with report_chat_progress(emit):
                        result = await chat(request, http_request)
                    emit(
                        {
                            "kind": "chat_finished",
                            "response": result.model_dump(mode="json"),
                        }
                    )
                except HTTPException as exc:
                    # HTTP headers are already sent so carry the ordinary
                    # endpoint's status and body in the terminal stream event.
                    emit(
                        {
                            "kind": "error",
                            "status": exc.status_code,
                            "response": {"detail": exc.detail},
                        }
                    )
                except Exception as exc:
                    _log_chat_exception("Error encoding /chat/stream response", exc)
                    emit(
                        {
                            "kind": "error",
                            "status": 500,
                            "response": {"detail": "Internal server error"},
                        }
                    )
                finally:
                    emit(None)

            task = asyncio.create_task(produce())
            running_chats.add(task)
            task.add_done_callback(running_chats.discard)
            try:
                yield ": connected\n\n"
                while True:
                    try:
                        step = await asyncio.wait_for(
                            queue.get(), timeout=CHAT_KEEPALIVE_SECONDS
                        )
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if step is None:
                        break
                    yield f"data: {json.dumps(step)}\n\n"
            finally:
                connected = False

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/chat/simple", response_model=ChatResponse)
    @_chat_logging_boundary
    async def chat_simple(
        request: SimpleChatRequest, http_request: Request
    ) -> ChatResponse:
        """
        Simplified chat endpoint for single messages.

        This endpoint is easier to use for simple queries.
        For conversation context, use the full /chat endpoint.

        Args:
            request: Simple chat request with message

        Returns:
            LLM response with any tool results
        """
        try:
            with use_request_authorization(
                headers=http_request.headers,
                authenticated_principal=http_request.scope.get(
                    "communityoverview.authenticated_principal"
                ),
            ):
                result = await run_chat_off_event_loop(
                    chat_service.process_chat_request,
                    user_message=request.message,
                    api_key=request.api_key,
                    provider=request.provider,
                    model_profile_id=request.model_profile_id,
                    federation_depth=request.federation_depth,
                    expert_agent_id=request.expert_agent_id,
                )

            return ChatResponse(
                content=result.get("content", ""),
                toolUsed=result.get("toolUsed"),
                toolResult=result.get("toolResult"),
                pending_actions=result.get("pending_actions", []),
                conversation_state=result.get("conversation_state"),
                conversation_id=result.get("conversation_id"),
                untrusted_content_used=bool(result.get("untrusted_content_used")),
            )
        except Exception as exc:
            _log_chat_exception("Error in /chat/simple endpoint", exc)
            raise HTTPException(status_code=500, detail="Internal server error")

    @router.post("/agent-stringency")
    async def suggest_agent_stringency(
        request: AgentStringencyRequest,
    ) -> Dict[str, str]:
        """Suggest a stringency level and a prompt addition for an agent's task.

        Reads and writes nothing in the graph; the user decides in the agent
        dialog whether to use the suggestion.
        """
        try:
            return await run_chat_off_event_loop(
                chat_service.suggest_agent_stringency,
                task_prompt=request.task_prompt,
            )
        except Exception as exc:
            _log_chat_exception("Error in /agent-stringency endpoint", exc)
            raise HTTPException(status_code=502, detail="No suggestion available")

    @router.post("/propose-nodes")
    async def propose_nodes_from_text(
        request: ProposeNodesRequest, http_request: Request
    ) -> Dict[str, Any]:
        """
        Extract and propose nodes from text using LLM analysis.

        This endpoint:
        1. Uses LLM to identify entities in the text
        2. Checks for similar existing nodes in the graph
        3. Returns proposed nodes for user confirmation

        The nodes are NOT added automatically - they require explicit
        confirmation via the /chat endpoint or add_nodes API.

        Args:
            request: Text and optional configuration

        Returns:
            Proposed nodes with similarity information
        """
        try:
            with use_request_authorization(
                headers=http_request.headers,
                authenticated_principal=http_request.scope.get(
                    "communityoverview.authenticated_principal"
                ),
            ):
                result = await run_chat_off_event_loop(
                    chat_service.propose_nodes_from_text,
                    text=request.text,
                    node_type=request.node_type,
                    communities=request.communities,
                    api_key=request.api_key,
                    provider=request.provider,
                    model_profile_id=request.model_profile_id,
                    federation_depth=request.federation_depth,
                )
            return result
        except Exception:
            logger.exception("Error in /propose-nodes endpoint")
            raise HTTPException(status_code=500, detail="Internal server error")

    # ==================== Upload Endpoints ====================

    @router.post("/upload", response_model=UploadResponse)
    @_chat_logging_boundary
    async def upload_document(
        http_request: Request,
        file: UploadFile = File(...),
        message: Optional[str] = Form(None),
        analyze: bool = Form(True),
        api_key: Optional[str] = Form(None),
        provider: Optional[str] = Form(None),
        model_profile_id: Optional[str] = Form(None),
    ) -> UploadResponse:
        """
        Upload and optionally analyze a document.

        Supported formats: PDF, Word (.docx, .doc), Text (.txt)

        The document text is extracted and can optionally be sent
        to the LLM for analysis. Any graph modifications requested
        by the LLM go through GraphService.

        Args:
            file: The uploaded file
            message: Optional message/question about the document
            analyze: Whether to analyze with LLM (default True)
            api_key: Optional API key override
            provider: Optional LLM provider

        Returns:
            Extracted text and optional LLM analysis
        """
        try:
            # Read file content
            content = await file.read()

            # Process the upload and extract text
            result = await document_service.process_upload(
                file_content=content, filename=file.filename or "unknown"
            )

            if not result["success"]:
                return UploadResponse(
                    success=False,
                    error=result.get("error"),
                    filename=result.get("filename"),
                )

            response = UploadResponse(
                success=True,
                filename=result.get("filename"),
                text=result.get("text"),
                char_count=result.get("char_count"),
                word_count=result.get("word_count"),
            )

            # Optionally analyze with LLM
            if analyze and result.get("text"):
                user_message = (
                    message
                    or "Please analyze this document and summarize its main points."
                )

                with use_request_authorization(
                    headers=http_request.headers,
                    authenticated_principal=http_request.scope.get(
                        "communityoverview.authenticated_principal"
                    ),
                ):
                    chat_result = await run_chat_off_event_loop(
                        chat_service.process_chat_request,
                        user_message=user_message,
                        document_context=result["text"],
                        api_key=api_key,
                        provider=provider,
                        model_profile_id=model_profile_id,
                    )

                response.chat_response = ChatResponse(
                    content=chat_result.get("content", ""),
                    toolUsed=chat_result.get("toolUsed"),
                    toolResult=chat_result.get("toolResult"),
                    pending_actions=chat_result.get("pending_actions", []),
                    conversation_state=chat_result.get("conversation_state"),
                    conversation_id=chat_result.get("conversation_id"),
                    untrusted_content_used=bool(
                        chat_result.get("untrusted_content_used")
                    ),
                )

            return response

        except Exception as exc:
            _log_chat_exception("Error in /upload endpoint", exc)
            raise HTTPException(status_code=500, detail="Internal server error")

    @router.post("/upload/extract")
    async def extract_only(file: UploadFile = File(...)) -> Dict[str, Any]:
        """
        Extract text from a document without LLM analysis.

        Use this endpoint when you only need the extracted text
        and want to handle analysis separately.

        Args:
            file: The uploaded file

        Returns:
            Extracted text and metadata
        """
        try:
            content = await file.read()

            result = await document_service.process_upload(
                file_content=content, filename=file.filename or "unknown"
            )

            return result

        except Exception:
            logger.exception("Error in /upload/extract endpoint")
            raise HTTPException(status_code=500, detail="Internal server error")

    # ==================== Capabilities Endpoint ====================

    @router.get("/capabilities")
    async def get_ui_capabilities(
        http_request: Request, session_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Return UI feature availability based on runtime configuration.

        Called by the frontend during startup to decide which features to show.
        Reports LLM availability so the chat panel can be hidden when no API
        keys are configured, and the public (non-secret) model profile list so
        the chat UI can preselect the default profile and offer a selector when
        more than one enabled profile exists. ``staged_sessions`` and
        ``session_write_mode_default`` say whether a session can be created
        staged here, so the UI offers the choice only where the backend would
        accept it (docs/SESSION_OVERLAY_CONTRACT.md §5, §17).

        ``auth_active`` says whether the instance or a trusted front layer
        authenticates users, ``admin`` whether the authorization hook grants
        this request the ``admin`` action, ``sign_in_url`` where the
        built-in form login lives (null when there is none), and
        ``export_requires_admin`` whether whole-graph export also needs that
        admin action (EXPORT_REQUIRES_ADMIN) or read access alone.
        """
        from backend.api_host.middleware import (
            AUTHENTICATED_PRINCIPAL_SCOPE_KEY,
            compute_auth_active,
        )
        from backend.llm.llm_providers import get_llm_availability
        from backend.config import config_loader
        from backend.runtime.authorization import (
            GRAPH_ACTION_ADMIN,
            GRAPH_ACTION_MUTATE,
        )
        from backend.service.access import evaluate_graph_access

        llm = get_llm_availability()
        state = http_request.app.state
        write_modes = getattr(state, "write_modes", None)
        config = getattr(state, "config", None)
        graph_service = getattr(state, "graph_service", None)
        admin = False
        can_write = False
        if graph_service is not None:
            with use_request_authorization(
                headers=http_request.headers,
                authenticated_principal=http_request.scope.get(
                    AUTHENTICATED_PRINCIPAL_SCOPE_KEY
                ),
            ):
                can_write = evaluate_graph_access(
                    graph_service.authorization_hook,
                    action=GRAPH_ACTION_MUTATE,
                    target="add_nodes",
                    session_id=session_id,
                ).allowed
                admin = evaluate_graph_access(
                    graph_service.authorization_hook,
                    action=GRAPH_ACTION_ADMIN,
                    target="admin_settings",
                ).allowed
        # Each mode that authenticates the web UI counts: the built-in
        # middleware on every endpoint (AUTH_ENABLED with a password or bearer
        # token); the Cloud Run + IAP mode (MCP_BASIC_AUTH without
        # AUTH_ENABLED), where IAP guards the UI and /auth/logout clears the
        # IAP cookie; a trusted front layer; or an external logout target.
        auth_active = config is not None and (
            (config.auth_enabled and compute_auth_active(config))
            or (config.mcp_basic_auth and not config.auth_enabled)
            or config.trust_front_layer_actor
            or bool(os.environ.get("LOGOUT_REDIRECT_URL"))
        )
        form_login = (
            config is not None
            and config.auth_enabled
            and bool(config.auth_username and config.auth_password)
        )
        return {
            "auth_active": bool(auth_active),
            "admin": admin,
            "can_write": can_write,
            "sign_in_url": "/auth/login" if form_login else None,
            "export_requires_admin": bool(
                getattr(graph_service, "export_requires_admin", False)
            ),
            "llm_available": llm["available"],
            "llm_provider": llm["provider"],
            "model_profiles": config_loader.get_model_profiles_public(),
            "staged_sessions": bool(write_modes and write_modes.supports_staged),
            "session_write_mode_default": (
                write_modes.default_mode if write_modes else "direct"
            ),
        }

    # ==================== Info Endpoints ====================

    @router.get("/info")
    async def get_info(http_request: Request) -> Dict[str, Any]:
        """
        Get information about the UI backend configuration.

        Returns:
            Provider info, available tools, and graph stats
        """
        with use_request_authorization(
            headers=http_request.headers,
            authenticated_principal=http_request.scope.get(
                "communityoverview.authenticated_principal"
            ),
        ):
            return chat_service.get_system_info()

    @router.get("/supported-formats")
    async def get_supported_formats() -> Dict[str, Any]:
        """
        Get supported document formats for upload.

        Returns:
            List of supported file extensions
        """
        return {
            "formats": list(document_service.SUPPORTED_EXTENSIONS),
            "max_size_mb": document_service.MAX_FILE_SIZE / 1024 / 1024,
        }

    return router
