from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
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


class LLMResponseStartTimeout(LLMError):
    """The upstream HTTP response has not started."""


class LLMEmptyResponseError(LLMError):
    """The response ended without answer text or an explicit provider failure."""


class LLMOutputLimitError(LLMError):
    """The provider stopped generation at its output-token limit."""


class LLMServiceBusyError(LLMError):
    """The provider explicitly reported a temporary capacity problem."""

    def __init__(self, message, retry_after=None):
        super().__init__(message, 503)
        self.retry_after = retry_after


class LLMGatewayTimeoutError(LLMError):
    """The upstream gateway reported a read deadline, distinct from our socket timeout."""


logger = logging.getLogger(__name__)


_model_activity = ContextVar("model_activity", default=None)


class ModelActivity:
    """Report API-visible progress without collecting private reasoning text."""

    def __init__(self, report):
        self.report = report
        self.started = monotonic()
        self.last_report = self.started
        self.phase = ""
        self.transitions = []
        self.reasoning_chars = 0
        self.answer_chars = 0
        self.reasoning_deltas = 0
        self.answer_deltas = 0
        self.reasoning_tokens = None
        self.completion_tokens = None

    def emit(self, phase, detail="", force=False):
        now = monotonic()
        if not force and self.phase == phase and now - self.last_report < 8:
            return
        if self.phase != phase:
            self.transitions.append((now - self.started, phase))
        self.phase = phase
        self.last_report = now
        reasoning = f"思考数据 {self.reasoning_chars} 字符" if self.reasoning_chars else "未收到思考文本"
        lines = [f"{phase} · {now - self.started:.1f} 秒",
                 f"{reasoning} · 答案 {self.answer_chars} 字符"]
        if self.reasoning_tokens is not None:
            lines.append(f"推理 tokens：{self.reasoning_tokens}")
        if self.completion_tokens is not None:
            lines.append(f"生成 tokens：{self.completion_tokens}")
        if detail:
            lines.append(detail)
        if len(self.transitions) > 1:
            lines.append("阶段记录")
            lines.extend(f"{elapsed:.1f} 秒 · {status}" for elapsed, status in self.transitions)
        self.report("\n".join(lines))

    def receive(self, reasoning=0, answer=0, *, snapshot=False, usage=None):
        if snapshot:
            self.reasoning_chars = max(self.reasoning_chars, reasoning)
            self.answer_chars = max(self.answer_chars, answer)
        else:
            self.reasoning_deltas += reasoning
            self.answer_deltas += answer
            self.reasoning_chars = max(self.reasoning_chars, self.reasoning_deltas)
            self.answer_chars = max(self.answer_chars, self.answer_deltas)
        if isinstance(usage, dict):
            details = usage.get("completion_tokens_details") or usage.get("output_tokens_details") or {}
            tokens = details.get("reasoning_tokens") if isinstance(details, dict) else None
            if isinstance(tokens, int):
                self.reasoning_tokens = tokens
            tokens = usage.get("completion_tokens", usage.get("output_tokens"))
            if isinstance(tokens, int):
                self.completion_tokens = tokens
        if self.answer_chars:
            self.emit("正在接收最终答案")
        elif self.reasoning_chars or self.reasoning_tokens:
            self.emit("模型思考中")


@contextmanager
def observe_model_activity(report):
    activity = ModelActivity(report)
    token = _model_activity.set(activity)
    try:
        activity.emit("等待上游响应", force=True)
        yield activity
    except Exception:
        activity.emit("本次请求未完成", force=True)
        raise
    finally:
        _model_activity.reset(token)


def _reasoning_length(message):
    if not isinstance(message, dict):
        return 0
    reasoning = message.get("reasoning_content") or message.get("reasoning") or message.get("thinking")
    return len(reasoning) if isinstance(reasoning, str) else 0


def _observe_buffered_result(result):
    activity = _model_activity.get()
    if activity is None or not isinstance(result, dict) or result.get("error"):
        return
    choices = result.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message") or {}
        if not isinstance(message, dict):
            return
        activity.receive(_reasoning_length(message), len(_content_text(message.get("content"))),
                         snapshot=True, usage=result.get("usage"))
    else:
        blocks = result.get("content")
        activity.receive(
            sum(_reasoning_length(block) for block in blocks if isinstance(block, dict) and block.get("type") == "thinking")
            if isinstance(blocks, list) else 0,
            len(_content_text(blocks)), snapshot=True, usage=result.get("usage"),
        )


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


def skeleton_timeout_seconds() -> int:
    """Keep the short initial architecture request bounded by the global timeout."""
    overall = _request_timeout_seconds()
    try:
        requested = int(os.getenv("TARA_DIAGRAM_SKELETON_TIMEOUT_SECONDS", "90"))
    except (TypeError, ValueError):
        requested = 90
    if not 1 <= requested <= MAX_LLM_TIMEOUT_SECONDS:
        requested = 90
    return min(overall, requested)


def diagram_stream_enabled() -> bool:
    """Enable upstream streaming for canvas-related requests without changing other tasks."""
    load_env_file()
    return os.getenv("TARA_DIAGRAM_STREAM", "true").strip().lower() not in ("0", "false", "off", "no")


def _timeout_error(timeout: int, phase: str = "", *, skeleton: bool = False) -> LLMError:
    error_class = LLMResponseStartTimeout if phase == "等待上游 HTTP 响应" else LLMError
    setting = "TARA_DIAGRAM_SKELETON_TIMEOUT_SECONDS" if skeleton else "TARA_LLM_TIMEOUT_SECONDS"
    return error_class(
        f"AI 模型服务读取超时（{timeout} 秒{'; ' + phase if phase else ''}）：第三方 API 未及时返回数据。"
        f"请检查模型服务状态或稍后重试；如为长任务，可适当增大 {setting}。",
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


def _provider_error(message: str, status: int = 502, *, retry_after=None) -> LLMError:
    # Compatibility gateways may wrap the deadline error in an HTTP 500 or in
    # a successful HTTP response with an error object.
    wrapped_code = re.search(r"\b(?:status(?:\s+code)?|https?|error)\s*[:=]?\s*(504|524)\b", message, re.I)
    proxy_timeout = re.search(r"\bproxy read timeout\b|origin web server did not return a complete response", message, re.I)
    if status in (504, 524) or wrapped_code or proxy_timeout:
        code = str(status) if status in (504, 524) else wrapped_code.group(1) if wrapped_code else ""
        seconds = re.search(r"(\d+)[-\s]+second[s]?\s+proxy read timeout", message, re.I)
        if seconds:
            detail = f"代理读取上限 {seconds.group(1)} 秒"
        elif code:
            detail = f"上游 HTTP {code}"
        else:
            detail = "上游代理读取超时"
        return LLMGatewayTimeoutError(
            f"第三方模型网关响应超时（{detail}）。上游代理已终止请求，提高本地超时时间无法延长该限制。"
            f" 原始错误：{message}",
            504,
        )
    busy = re.search(r"\b(?:service|server|model)\s+(?:is\s+)?(?:too\s+)?busy\b|\boverloaded(?:_error)?\b|\bservice unavailable\b|服务繁忙|服务过载", message, re.I)
    if status == 529 or (status >= 500 and (busy or (status == 503 and message == "HTTP 503"))):
        return LLMServiceBusyError(f"模型服务暂时繁忙。原始错误：{message}", retry_after)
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
    stage_fields = {"systems": ("id", "name", "zone_type"), "nodes": ("key", "label", "category", "type"),
                    "edges": ("source", "target", "direction", "data_flow")}
    if schema in stage_fields:
        rows = graph.get(schema)
        return (isinstance(rows, list)
                and (schema != "nodes" or isinstance(graph.get("system_id"), str))
                and (schema != "systems" or isinstance(graph.get("item_name"), str)
                     or (isinstance(graph.get("boundary_name"), str) and isinstance(graph.get("target_item"), dict)
                         and all(isinstance(graph["target_item"].get(k), str) for k in ("name", "system_id"))))
                and all(isinstance(row, dict) and all(isinstance(row.get(k), str) for k in stage_fields[schema])
                        for row in rows))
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
    refused = False
    event_count = 0
    formats = set()
    activity = _model_activity.get()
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
                    content_delta = _content_text(delta.get("content"))
                    chunks.append(content_delta)
                    if activity:
                        activity.receive(_reasoning_length(delta), len(content_delta))
                    refused |= bool(delta.get("refusal"))
                message = choice.get("message") or {}
                if isinstance(message, dict):
                    snapshot = _content_text(message.get("content")) or snapshot
                    if activity:
                        activity.receive(_reasoning_length(message), len(snapshot), snapshot=True)
                    refused |= bool(message.get("refusal"))
                finish = choice.get("finish_reason") or finish
            if activity and event.get("usage"):
                activity.receive(usage=event["usage"])
            continue

        if kind.startswith("response."):
            formats.add("OpenAI Responses")
            if kind in ("response.refusal.delta", "response.refusal.done"):
                refused = True
            elif kind == "response.reasoning_summary_text.delta":
                if activity:
                    activity.receive(len(_content_text(event.get("delta"))))
            elif kind == "response.output_text.delta":
                delta_text = _content_text(event.get("delta"))
                response_chunks.append(delta_text)
                if activity:
                    activity.receive(answer=len(delta_text))
            elif kind == "response.output_text.done":
                snapshot = _content_text(event.get("text")) or snapshot
            elif kind == "response.completed":
                final_response = event.get("response") or {}
                snapshot = _responses_text(final_response) or snapshot
                if activity:
                    activity.receive(answer=len(snapshot), snapshot=True, usage=final_response.get("usage"))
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
                if activity:
                    _observe_buffered_result(message)
        elif kind == "content_block_start":
            block = event.get("content_block") or {}
            refused |= block.get("type") == "refusal"
            if activity:
                activity.receive(_reasoning_length(block) if block.get("type") == "thinking" else 0,
                                 len(_content_text(block.get("text"))) if block.get("type") in ("text", None) else 0)
            if block.get("type") in ("text", None) and isinstance(block.get("text"), str):
                blocks.setdefault(event.get("index", 0), []).append(_content_text(block.get("text")))
        elif kind == "content_block_delta":
            delta = event.get("delta") or {}
            if activity:
                activity.receive(_reasoning_length(delta) if delta.get("type") == "thinking_delta" else 0,
                                 len(_content_text(delta.get("text"))) if delta.get("type") in ("text_delta", "text", None) else 0)
            if delta.get("type") in ("text_delta", "text", None) and isinstance(delta.get("text"), str):
                blocks.setdefault(event.get("index", 0), []).append(_content_text(delta.get("text")))
        elif kind == "message_delta":
            if activity:
                activity.receive(usage=event.get("usage"))
            finish = (event.get("delta") or {}).get("stop_reason") or finish
        elif kind == "message_stop":
            done = True
            break
        elif kind == "message":
            snapshot = _content_text(event.get("content")) or snapshot
            if activity:
                _observe_buffered_result(event)
            finish = event.get("stop_reason") or finish

    anthropic_text = "".join("".join(blocks[i]) for i in sorted(blocks))
    # Gateways may emit both partial snapshots and full text deltas. A short
    # snapshot must not shadow a complete structured answer from the stream.
    # Select a validated representation, never concatenate duplicate formats.
    representations = [snapshot, anthropic_text, "".join(chunks), "".join(response_chunks)]
    content = next((text for text in representations if _is_complete_stream_json(text, stream_schema)), None)
    if content is None:
        content = max(representations, key=len)
    if activity:
        activity.receive(answer=len(content), snapshot=True)
    diagnostic = f"事件 {event_count} 个，格式 {'/'.join(sorted(formats)) or '未识别'}，有效文本 {len(content)} 字符"
    logger.info("Structured stream (%s): %s, finish=%s, terminal=%s", stream_schema, diagnostic, finish, done)

    if finish in ("length", "max_tokens"):
        raise LLMOutputLimitError(f"AI 输出达到模型长度限制，未完成{result_name}数据。请缩小本次处理范围后重试。", 502)
    if finish == "model_context_window_exceeded":
        raise LLMError(f"AI 上下文窗口容量不足，未完成{result_name}数据。请缩小输入范围后重试。", 502)
    if finish in ("tool_calls", "function_call", "tool_use", "content_filter", "refusal", "pause_turn"):
        raise LLMError(f"AI 未返回完整{result_name}结果（结束原因：{finish}）。", 502)
    if not content.strip() and refused:
        raise LLMError(f"AI 未返回完整{result_name}结果（结束原因：refusal）。", 502)
    if not content.strip():
        raise LLMEmptyResponseError(f"第三方 API 流式响应没有返回可用的{result_name}文本（{diagnostic}）。请检查当前模型及兼容接口。", 502)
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
    structured = is_asset_request or stream_schema in ("systems", "nodes", "edges")
    streaming = body.get("stream") is True
    try:
        return _post_json_once(url, headers, body, stream_schema=stream_schema, structured_response=structured)
    except (LLMEmptyResponseError, LLMGatewayTimeoutError) as first_error:
        # Only asset recognition may switch transports, at most once. A long
        # buffered JSON response can hit the gateway's deadline even when the
        # same model can deliver it progressively through SSE. Conversely, a
        # compatibility gateway may send only SSE heartbeats.
        if not is_asset_request:
            raise
        if isinstance(first_error, LLMEmptyResponseError) and streaming:
            retry_stream = False
            retry_name = "非流式"
        elif isinstance(first_error, LLMGatewayTimeoutError) and not streaming and diagram_stream_enabled():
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
    skeleton = stream_schema == "systems"
    timeout = skeleton_timeout_seconds() if skeleton else _request_timeout_seconds()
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
                    raise LLMEmptyResponseError("第三方 API 已关闭连接，未返回任何响应内容。", 502)
                raw = first + response.read()
            else:
                raw = response.read()
            try:
                result = json.loads(raw.decode("utf-8-sig"))
            except (ValueError, UnicodeError) as error:
                if inspect_response:
                    raise LLMError("第三方 API 返回的内容不是有效的 SSE 或 JSON。请检查模型接口协议。", 502) from error
                raise
            _observe_buffered_result(result)
            if inspect_response and isinstance(result, dict):
                if structured_response and result.get("error"):
                    raise _provider_error(_extract_error_message(json.dumps(result, ensure_ascii=False), 502))
                finish = result.get("stop_reason")
                choices = result.get("choices") or []
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    finish = choices[0].get("finish_reason") or finish
                    message = choices[0].get("message") or {}
                    if isinstance(message, dict) and message.get("refusal"):
                        finish = "refusal"
                if finish in ("length", "max_tokens"):
                    raise LLMOutputLimitError("AI 输出达到模型长度限制，未完成结构化数据。请缩小本次处理范围后重试。", 502)
                if finish == "model_context_window_exceeded":
                    raise LLMError("AI 上下文窗口容量不足，未完成结构化数据。请缩小输入范围后重试。", 502)
                if finish in ("tool_calls", "function_call", "tool_use", "content_filter", "refusal", "pause_turn"):
                    raise LLMError(f"AI 未返回完整结构化结果（结束原因：{finish}）。", 502)
            return _normalize_stream_json(result, anthropic) if inspect_response else result
    except urllib.error.HTTPError as error:
        phase = "已连接，等待错误响应正文"
        try:
            detail = error.read().decode("utf-8", errors="replace")
        except TimeoutError as read_error:
            raise _timeout_error(timeout, phase, skeleton=skeleton) from read_error
        message = _extract_error_message(detail, error.code)
        # Surface auth/rate-limit problems as-is so the UI can explain them,
        # but keep genuine upstream 4xx codes intact for debugging.
        if error.code in (401, 403):
            message = f"Authentication failed ({error.code}): {message}"
        elif error.code == 429:
            message = f"Rate limited (429): {message}"
        status = 500 if error.code in (401, 403, 429) else error.code
        if error.code in (401, 403):
            raise LLMError(message, status) from error
        retry_after = None
        if error.headers:
            value = error.headers.get("Retry-After")
            if value and str(value).strip().isdigit():
                retry_after = min(86400, int(value))
        raise _provider_error(message, status, retry_after=retry_after) from error
    except TimeoutError as error:
        raise _timeout_error(timeout, phase, skeleton=skeleton) from error
    except (http.client.IncompleteRead, ConnectionResetError) as error:
        if streaming:
            raise LLMError("AI 流式连接提前断开，未收到完整结构化数据，请稍后重试。", 502) from error
        raise LLMError("第三方 API 连接在响应完成前断开，请稍后重试。", 502) from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError) or "timed out" in str(error.reason).lower():
            raise _timeout_error(timeout, phase, skeleton=skeleton) from error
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


def call_llm_with_info(info, system_prompt: str, user_prompt: str, temperature: float = 0.3, max_tokens: int = 8192, *, stream: bool = False, stream_schema: str = "diagram", connection_test: bool = False) -> str:
    """Call a model using an explicit configuration without changing runtime state."""
    # Anthropic uses its own Messages API; everything else is OpenAI-compatible.
    if info.api_style == "anthropic":
        return _call_anthropic(info, system_prompt, user_prompt, temperature, max_tokens, stream=stream, stream_schema=stream_schema)

    return _call_openai_compatible(info, system_prompt, user_prompt, temperature, max_tokens,
                                   stream=stream, stream_schema=stream_schema, connection_test=connection_test)


def _call_openai_compatible(info, system_prompt: str, user_prompt: str, temperature: float, max_tokens: int, *, stream: bool = False, stream_schema: str = "diagram", connection_test: bool = False) -> str:
    payload = build_chat_payload(
        info.model, system_prompt, user_prompt, temperature, max_tokens, info.provider,
        connection_test=connection_test,
    )
    if stream or stream_schema in ("systems", "nodes", "edges"):
        payload["stream"] = stream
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
        raise LLMEmptyResponseError(f"The model returned no choices (response fields: {fields or 'none'}).", 502)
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
            raise LLMOutputLimitError(
                "The model used the output limit before producing a final answer. "
                "Thinking mode may still be enabled by the upstream service.",
                502,
            )
        error_class = LLMError if message.get("refusal") or finish_reason in (
            "tool_calls", "function_call", "content_filter", "refusal"
        ) else LLMEmptyResponseError
        raise error_class(
            f"The model returned an empty answer (finish_reason={finish_reason}; "
            f"message fields: {message_fields or 'none'}).",
            502,
        )
    return content


def _call_anthropic(info, system_prompt: str, user_prompt: str, temperature: float, max_tokens: int, *, stream: bool = False, stream_schema: str = "diagram") -> str:
    payload = build_messages_payload(
        info.model, system_prompt, user_prompt, temperature, max_tokens, info.provider
    )
    if stream or stream_schema in ("systems", "nodes", "edges"):
        payload["stream"] = stream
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
        error_class = LLMError if stop_reason in (
            "max_tokens", "tool_use", "content_filter", "refusal", "pause_turn"
        ) else LLMEmptyResponseError
        raise error_class(
            f"The model returned no text (stop_reason={stop_reason}; "
            f"content block types: {', '.join(block_types) or 'none'}).",
            502,
        )
    return content
