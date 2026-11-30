import http.client
import itertools
import json
import logging
import os
import re
import urllib.error
import urllib.request
from typing import Dict, List

from .config import load_env_file, resolve_provider
from .providers import build_chat_payload, build_messages_payload, chat_completions_url, messages_url


class LLMError(RuntimeError):
    def __init__(self, message: str, status_code: int = 500):
        super().__init__(message)
        self.status_code = status_code


class _EmptyStreamError(LLMError):
    """A stream ended without answer text, rather than reporting an explicit failure."""


class _GatewayTimeoutError(LLMError):
    """An explicit upstream HTTP 524, distinct from our socket timeout."""


logger = logging.getLogger(__name__)


DEFAULT_LLM_TIMEOUT_SECONDS = 300
MAX_LLM_TIMEOUT_SECONDS = 1800


def _request_timeout_seconds() -> int:
    """Read the provider socket timeout from project/environment settings."""
    load_env_file()
    value = os.getenv("TARA_LLM_TIMEOUT_SECONDS", str(DEFAULT_LLM_TIMEOUT_SECONDS))
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LLM_TIMEOUT_SECONDS
    if not 1 <= seconds <= MAX_LLM_TIMEOUT_SECONDS:
        return DEFAULT_LLM_TIMEOUT_SECONDS
    return seconds


def diagram_stream_enabled() -> bool:
    """Enable upstream streaming for canvas-related requests without changing other tasks."""
    load_env_file()
    return os.getenv("TARA_DIAGRAM_STREAM", "true").strip().lower() not in ("0", "false", "off", "no")


def _timeout_error(timeout: int, phase: str = "") -> LLMError:
    return LLMError(
        f"AI 模型服务读取超时（{timeout} 秒{'; ' + phase if phase else ''}）：第三方 API 未及时返回数据。"
        "请检查模型服务状态或稍后重试；如为长任务，可适当增大 TARA_LLM_TIMEOUT_SECONDS。",
        504,
    )


def _extract_error_message(raw: str, status: int) -> str:
    """Pull a human-readable message out of a provider error body."""
    text = (raw or "").strip()
    if not text:
        return f"HTTP {status}"
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text[:800]

    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str) and error:
            return error
        if data.get("message"):
            return str(data["message"])
        if data.get("detail"):
            return str(data["detail"])
    return text[:800]


def _provider_error(message: str, status: int = 502) -> LLMError:
    # Some compatible gateways wrap the upstream HTTP code in a JSON error
    # rather than pass the original status through.
    if status == 524 or re.search(r"\b(?:status(?:\s+code)?|https?|error)\s*[:=]?\s*524\b", message, re.I):
        return _GatewayTimeoutError(
            "第三方模型网关响应超时（上游 HTTP 524）。本地超时时间不是此次故障的原因。"
            "请检查网关服务状态或更换能及时返回数据的模型/服务。"
            f" 原始错误：{message}",
            504,
        )
    return LLMError(message, status)


def _content_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            block.get("text", "")
            for block in value
            if isinstance(block, dict) and block.get("type") in (None, "text") and isinstance(block.get("text"), str)
        )
    return ""


def _sse_events(response):
    """Read standard SSE, tolerating gateways that omit blank event separators."""
    event_name = ""
    data_lines = []

    def complete_data():
        if not data_lines:
            return False
        data = "\n".join(data_lines).strip()
        if data == "[DONE]":
            return True
        try:
            json.loads(data)
            return True
        except ValueError:
            return False

    for raw in response:
        try:
            line = raw.decode("utf-8-sig").rstrip("\r\n").lstrip(" \t")
        except UnicodeDecodeError as error:
            raise LLMError("AI 流式响应包含无效 UTF-8 数据。", 502) from error
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
            event_name, data_lines = "", []
        elif line.startswith(":"):
            continue
        else:
            field, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "event":
                if data_lines:
                    yield event_name, "\n".join(data_lines)
                    data_lines = []
                event_name = value
            elif field == "data":
                if complete_data():
                    yield event_name, "\n".join(data_lines)
                    event_name, data_lines = "", []
                data_lines.append(value)
    if data_lines:
        yield event_name, "\n".join(data_lines)


def _is_complete_stream_json(text: str, schema: str = "diagram") -> bool:
    """Only salvage a clean EOF when the whole requested structured result is valid JSON.

    Do not use tolerant JSON repair here: we cannot know if a truncated model
    is complete merely because a nested object can be parsed.
    """
    text = text.strip()
    if text.startswith("```"):
        match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S | re.I)
        if not match:
            return False
        text = match.group(1)
    try:
        graph = json.loads(text)
    except ValueError:
        return False
    if not isinstance(graph, dict):
        return False
    if schema == "inventory":
        candidates = graph.get("candidates")
        return isinstance(candidates, list) and len(candidates) <= 12 and all(
            isinstance(candidate, dict)
            and all(isinstance(candidate.get(field), str) and bool(candidate[field].strip())
                    for field in ("name", "category", "description"))
            for candidate in candidates
        )
    if schema == "items":
        items = graph.get("items")
        return (
            isinstance(items, list) and bool(items)
            and isinstance(graph.get("systemDescription"), str) and bool(graph["systemDescription"].strip())
            and all(isinstance(item, dict) and isinstance(item.get("itemName"), str)
                    and bool(item["itemName"].strip()) and isinstance(item.get("description"), str)
                    and isinstance(item.get("functions"), list)
                    and all(isinstance(fn, dict) and isinstance(fn.get("functionName"), str)
                            and bool(fn["functionName"].strip()) and isinstance(fn.get("description"), str)
                            for fn in item["functions"]) for item in items)
        )
    if schema == "assets":
        assets = graph.get("assets")
        return (
            isinstance(assets, list) and bool(assets)
            and all(isinstance(asset, dict) and isinstance(asset.get("assetName"), str)
                    and bool(asset["assetName"].strip()) and isinstance(asset.get("assetType"), str)
                    and isinstance(asset.get("description"), str)
                    and isinstance(asset.get("securityProperties"), dict)
                    and isinstance(asset.get("damageScenarios"), list) for asset in assets)
        )
    return (
        isinstance(graph, dict)
        and isinstance(graph.get("item"), dict)
        and all(isinstance(graph.get(key), list) for key in ("components", "boundaries", "services", "flows"))
        and bool(graph["components"])
    )


def _responses_text(response: dict) -> str:
    return "".join(
        _content_text(part.get("text"))
        for item in response.get("output") or []
        if isinstance(item, dict) and item.get("type") == "message"
        for part in item.get("content") or []
        if isinstance(part, dict) and part.get("type") == "output_text"
    )


def _collect_stream(response, anthropic: bool, *, stream_schema: str = "diagram") -> dict:
    """Detect the actual upstream event format, not just the requested protocol."""
    result_name = {"diagram": "架构", "items": "相关项", "assets": "资产", "inventory": "候选清单"}.get(stream_schema, "结构化")
    chunks = []
    blocks = {}
    response_chunks = []
    snapshot = ""
    finish = None
    done = False
    event_count = 0
    formats = set()
    for event_name, data in _sse_events(response):
        event_count += 1
        if event_name == "ping" or not data.strip():
            continue
        if data.strip() == "[DONE]":
            done = True
            break
        try:
            event = json.loads(data)
        except (ValueError, TypeError) as error:
            raise LLMError(f"AI 流式响应第 {event_count} 个事件格式无效，已停止生成。", 502) from error
        if not isinstance(event, dict):
            continue
        kind = event.get("type") or event_name
        if kind in ("error", "response.failed", "response.incomplete") or event.get("error"):
            if kind == "response.incomplete":
                raise LLMError(f"AI 未完成{result_name}响应，可能达到模型输出限制，请缩小本次处理范围。", 502)
            detail = event.get("response") if kind == "response.failed" else event
            raise _provider_error(_extract_error_message(json.dumps(detail, ensure_ascii=False), 502))

        # A compatibility gateway may return OpenAI chunks even for a Messages request.
        if isinstance(event.get("choices"), list):
            formats.add("OpenAI Chat")
            for choice in event["choices"]:
                if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                if isinstance(delta, dict):
                    chunks.append(_content_text(delta.get("content")))
                message = choice.get("message") or {}
                if isinstance(message, dict):
                    snapshot = _content_text(message.get("content")) or snapshot
                finish = choice.get("finish_reason") or finish
            continue

        if kind.startswith("response."):
            formats.add("OpenAI Responses")
            if kind == "response.output_text.delta":
                response_chunks.append(_content_text(event.get("delta")))
            elif kind == "response.output_text.done":
                snapshot = _content_text(event.get("text")) or snapshot
            elif kind == "response.completed":
                final_response = event.get("response") or {}
                snapshot = _responses_text(final_response) or snapshot
                finish = "stop"
                done = True
                break
            continue

        if kind in ("message_start", "content_block_start", "content_block_delta",
                    "content_block_stop", "message_delta", "message_stop", "message"):
            formats.add("Anthropic Messages")
        if kind == "message_start":
            message = event.get("message") or {}
            if isinstance(message, dict):
                snapshot = _content_text(message.get("content")) or snapshot
        elif kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") in ("text", None) and isinstance(block.get("text"), str):
                blocks.setdefault(event.get("index", 0), []).append(_content_text(block.get("text")))
        elif kind == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") in ("text_delta", "text", None) and isinstance(delta.get("text"), str):
                blocks.setdefault(event.get("index", 0), []).append(_content_text(delta.get("text")))
        elif kind == "message_delta":
            finish = (event.get("delta") or {}).get("stop_reason") or finish
        elif kind == "message_stop":
            done = True
            break
        elif kind == "message":
            snapshot = _content_text(event.get("content")) or snapshot
            finish = event.get("stop_reason") or finish

    anthropic_text = "".join("".join(blocks[i]) for i in sorted(blocks))
    # Gateways may emit both partial snapshots and full text deltas. A short
    # snapshot must not shadow a complete structured answer from the stream.
    # Select a validated representation, never concatenate duplicate formats.
    representations = [snapshot, anthropic_text, "".join(chunks), "".join(response_chunks)]
    content = next((text for text in representations if _is_complete_stream_json(text, stream_schema)), None)
    if content is None:
        content = max(representations, key=len)
    diagnostic = f"事件 {event_count} 个，格式 {'/'.join(sorted(formats)) or '未识别'}，有效文本 {len(content)} 字符"
    logger.info("Structured stream (%s): %s, finish=%s, terminal=%s", stream_schema, diagnostic, finish, done)

    if finish in ("length", "max_tokens", "model_context_window_exceeded"):
        raise LLMError(f"AI 输出达到模型长度限制，未完成{result_name}数据。请缩小本次处理范围后重试。", 502)
    if finish in ("tool_calls", "function_call", "tool_use", "content_filter", "refusal", "pause_turn"):
        raise LLMError(f"AI 未返回完整{result_name}结果（结束原因：{finish}）。", 502)
    if not content.strip():
        raise _EmptyStreamError(f"第三方 API 流式响应没有返回可用的{result_name}文本（{diagnostic}）。请检查当前模型及兼容接口。", 502)
    if not done and not finish and not _is_complete_stream_json(content, stream_schema):
        raise LLMError(
            f"AI 流式响应提前中断，未收到完整{result_name}数据（{diagnostic}）。请稍后重试。",
            502,
        )
    if not done and not finish:
        logger.warning("Structured stream (%s) had no stop marker; accepted strictly validated result", stream_schema)
    if anthropic:
        return {"content": [{"type": "text", "text": content}], "stop_reason": finish}
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}


def _normalize_stream_json(result, anthropic: bool):
    """Translate full JSON returned by a compatibility gateway to the requested envelope."""
    if not isinstance(result, dict) or result.get("error"):
        return result
    if anthropic and isinstance(result.get("choices"), list) and result["choices"]:
        choice = result["choices"][0]
        return {"content": [{"type": "text", "text": _content_text((choice.get("message") or {}).get("content"))}],
                "stop_reason": choice.get("finish_reason")}
    if not anthropic and isinstance(result.get("content"), (str, list)):
        content = _content_text(result["content"])
        return {"choices": [{"message": {"content": content}, "finish_reason": result.get("stop_reason")}]}
    return result


def _post_json(url: str, headers: Dict[str, str], body: Dict, *, stream_schema: str = "diagram"):
    is_asset_request = stream_schema == "assets"
    streaming = body.get("stream") is True
    try:
        return _post_json_once(url, headers, body, stream_schema=stream_schema, structured_response=is_asset_request)
    except (_EmptyStreamError, _GatewayTimeoutError) as first_error:
        # Only asset recognition may switch transports, at most once. A long
        # buffered JSON response can hit the gateway's deadline even when the
        # same model can deliver it progressively through SSE. Conversely, a
        # compatibility gateway may send only SSE heartbeats.
        if not is_asset_request:
            raise
        if isinstance(first_error, _EmptyStreamError) and streaming:
            retry_stream = False
            retry_name = "非流式"
        elif isinstance(first_error, _GatewayTimeoutError) and not streaming and diagram_stream_enabled():
            retry_stream = True
            retry_name = "流式"
        else:
            raise
        logger.warning("Asset request failed; retrying once with stream=%s", retry_stream)
        try:
            result = _post_json_once(
                url, headers, {**body, "stream": retry_stream},
                stream_schema=stream_schema, structured_response=True,
            )
            if not isinstance(result, dict):
                raise LLMError(f"{retry_name}重试返回的响应格式无效。", 502)
            if result.get("error"):
                raise _provider_error(_extract_error_message(json.dumps(result, ensure_ascii=False), 502))
            if any(k.lower() == "anthropic-version" for k in headers):
                content = _content_text(result.get("content"))
            else:
                choices = result.get("choices") or []
                choice = choices[0] if isinstance(choices, list) and choices else {}
                message = (choice.get("message") or {}) if isinstance(choice, dict) else {}
                content = _content_text(message.get("content")) if isinstance(message, dict) else ""
            if not _is_complete_stream_json(content, stream_schema):
                raise LLMError(f"{retry_name}重试未返回完整有效的资产 JSON 数据。", 502)
            return result
        except LLMError as retry_error:
            raise LLMError(f"{first_error} 已自动切换为{retry_name}请求重试一次，但仍失败：{retry_error}", retry_error.status_code) from retry_error


def _post_json_once(url: str, headers: Dict[str, str], body: Dict, *, stream_schema: str = "diagram", structured_response: bool = False):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    streaming = body.get("stream") is True
    inspect_response = streaming or structured_response
    accept = "text/event-stream, application/json" if streaming else "application/json"
    request_headers = {**headers, **({"Accept": accept} if inspect_response else {})}
    request = urllib.request.Request(url, data=data, headers=request_headers, method="POST")
    timeout = _request_timeout_seconds()
    phase = "等待上游 HTTP 响应"
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            phase = "已连接，等待响应正文"
            if inspect_response:
                anthropic = any(k.lower() == "anthropic-version" for k in headers)
                # A gateway can label JSON as SSE or SSE as application/json.
                # Inspect the first non-empty line without issuing another API request.
                first = response.readline()
                while first and not first.strip():
                    first = response.readline()
                if first.lstrip(b"\xef\xbb\xbf \t").startswith((b"data:", b"event:", b":", b"id:", b"retry:")):
                    phase = "已收到流式数据，等待后续事件"
                    return _collect_stream(itertools.chain((first,), response), anthropic=anthropic, stream_schema=stream_schema)
                if not first:
                    raise _EmptyStreamError("第三方 API 已关闭连接，未返回任何响应内容。", 502)
                raw = first + response.read()
            else:
                raw = response.read()
            try:
                result = json.loads(raw.decode("utf-8-sig"))
            except (ValueError, UnicodeError) as error:
                if inspect_response:
                    raise LLMError("第三方 API 返回的内容不是有效的 SSE 或 JSON。请检查模型接口协议。", 502) from error
                raise
            if inspect_response and isinstance(result, dict):
                if structured_response and result.get("error"):
                    raise _provider_error(_extract_error_message(json.dumps(result, ensure_ascii=False), 502))
                finish = result.get("stop_reason")
                choices = result.get("choices") or []
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    finish = choices[0].get("finish_reason") or finish
                if finish in ("length", "max_tokens", "model_context_window_exceeded"):
                    raise LLMError("AI 输出达到模型长度限制，未完成结构化数据。请缩小本次处理范围后重试。", 502)
                if finish in ("tool_calls", "function_call", "tool_use", "content_filter", "refusal", "pause_turn"):
                    raise LLMError(f"AI 未返回完整结构化结果（结束原因：{finish}）。", 502)
            return _normalize_stream_json(result, anthropic) if inspect_response else result
    except urllib.error.HTTPError as error:
        try:
            detail = error.read().decode("utf-8", errors="replace")
        except TimeoutError as read_error:
            raise _timeout_error(timeout, phase) from read_error
        message = _extract_error_message(detail, error.code)
        # Surface auth/rate-limit problems as-is so the UI can explain them,
        # but keep genuine upstream 4xx codes intact for debugging.
        if error.code in (401, 403):
            message = f"Authentication failed ({error.code}): {message}"
        elif error.code == 429:
            message = f"Rate limited (429): {message}"
        status = 500 if error.code in (401, 403, 429) else error.code
        raise _provider_error(message, status) from error
    except TimeoutError as error:
        raise _timeout_error(timeout, phase) from error
    except (http.client.IncompleteRead, ConnectionResetError) as error:
        if streaming:
            raise LLMError("AI 流式连接提前断开，未收到完整结构化数据，请稍后重试。", 502) from error
        raise LLMError("第三方 API 连接在响应完成前断开，请稍后重试。", 502) from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError) or "timed out" in str(error.reason).lower():
            raise _timeout_error(timeout, phase) from error
        raise LLMError(f"Could not reach {url}: {error.reason}", 500) from error


def call_llm(system_prompt: str, user_prompt: str, temperature: float = 0.3, max_tokens: int = 8192, *, stream: bool = False, stream_schema: str = "diagram") -> str:
    info = resolve_provider()
    if not info:
        raise LLMError(
            "No API key configured. Please set your API key in Settings, or configure "
            "ANTHROPIC_API_KEY / OPENAI_API_KEY / DEEPSEEK_API_KEY in the .env file.",
            500,
        )

    return call_llm_with_info(info, system_prompt, user_prompt, temperature, max_tokens, stream=stream, stream_schema=stream_schema)


def call_llm_with_info(info, system_prompt: str, user_prompt: str, temperature: float = 0.3, max_tokens: int = 8192, *, stream: bool = False, stream_schema: str = "diagram") -> str:
    """Call a model using an explicit configuration without changing runtime state."""
    # Anthropic uses its own Messages API; everything else is OpenAI-compatible.
    if info.api_style == "anthropic":
        return _call_anthropic(info, system_prompt, user_prompt, temperature, max_tokens, stream=stream, stream_schema=stream_schema)

    return _call_openai_compatible(info, system_prompt, user_prompt, temperature, max_tokens, stream=stream, stream_schema=stream_schema)


def _call_openai_compatible(info, system_prompt: str, user_prompt: str, temperature: float, max_tokens: int, *, stream: bool = False, stream_schema: str = "diagram") -> str:
    payload = build_chat_payload(
        info.model, system_prompt, user_prompt, temperature, max_tokens, info.provider
    )
    if stream:
        payload["stream"] = True
    headers = {
        "Authorization": f"Bearer {info.api_key}",
        "Content-Type": "application/json",
    }
    response = _post_json(chat_completions_url(info.base_url, info.provider), headers, payload, **({"stream_schema": stream_schema} if stream_schema != "diagram" else {}))

    if isinstance(response, dict) and response.get("error"):
        raise _provider_error(_extract_error_message(json.dumps(response), 500), 500)

    choices: List[Dict] = response.get("choices") or []
    if not choices:
        fields = ", ".join(sorted(response.keys())) if isinstance(response, dict) else type(response).__name__
        raise LLMError(f"The model returned no choices (response fields: {fields or 'none'}).", 502)
    message = choices[0].get("message") or {}
    content = message.get("content")
    # Reasoning models may return content as a list of blocks rather than a
    # plain string; normalise both shapes.
    if isinstance(content, list):
        content = "".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") in (None, "text")
        )
    if not isinstance(content, str) or not content.strip():
        finish_reason = choices[0].get("finish_reason") or "unknown"
        message_fields = ", ".join(sorted(message.keys())) if isinstance(message, dict) else "none"
        if finish_reason == "length":
            raise LLMError(
                "The model used the output limit before producing a final answer. "
                "Thinking mode may still be enabled by the upstream service.",
                502,
            )
        raise LLMError(
            f"The model returned an empty answer (finish_reason={finish_reason}; "
            f"message fields: {message_fields or 'none'}).",
            502,
        )
    return content


def _call_anthropic(info, system_prompt: str, user_prompt: str, temperature: float, max_tokens: int, *, stream: bool = False, stream_schema: str = "diagram") -> str:
    payload = build_messages_payload(
        info.model, system_prompt, user_prompt, temperature, max_tokens, info.provider
    )
    if stream:
        payload["stream"] = True
    headers = {
        "x-api-key": info.api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    response = _post_json(messages_url(info.base_url, info.provider), headers, payload, **({"stream_schema": stream_schema} if stream_schema != "diagram" else {}))

    if isinstance(response, dict) and response.get("error"):
        raise _provider_error(_extract_error_message(json.dumps(response), 500), 500)

    content = "".join(
        block.get("text", "")
        for block in (response.get("content") or [])
        if isinstance(block, dict) and block.get("type") == "text"
    )
    if not content.strip():
        stop_reason = response.get("stop_reason") or "unknown"
        block_types = [
            str(block.get("type"))
            for block in (response.get("content") or [])
            if isinstance(block, dict)
        ]
        raise LLMError(
            f"The model returned no text (stop_reason={stop_reason}; "
            f"content block types: {', '.join(block_types) or 'none'}).",
            502,
        )
    return content
