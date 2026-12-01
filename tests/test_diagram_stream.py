import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from tara_core import llm
from tara_core.config import ProviderInfo
from tara_core.services import generate_diagram, generate_document_diagram, extract_item_definition_from_diagram, extract_item_definition, generate_assets


def sse(*events):
    return "".join(
        "data: " + (event if isinstance(event, str) else json.dumps(event, ensure_ascii=False)) + "\r\n\r\n"
        for event in events
    ).encode("utf-8")


class UpstreamResponse(io.BytesIO):
    def __init__(self, data, mime):
        super().__init__(data)
        self.headers = {"Content-Type": mime}


class StreamingResponse(UpstreamResponse):
    def __init__(self, data):
        super().__init__(data, "text/event-stream; charset=utf-8")

    def read(self, *args):
        raise AssertionError("Streaming response must be consumed incrementally")


class DiagramStreamTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()
        patch.object(llm, "load_env_file").start()
        self.urlopen = patch.object(llm.urllib.request, "urlopen").start()
        self.anthropic = ProviderInfo("anthropic", "test-model", "https://example.invalid", "test-key", "anthropic")
        self.openai = ProviderInfo("openai", "test-model", "https://example.invalid/v1", "test-key", "openai")

    def call(self, info=None):
        return llm.call_llm_with_info(info or self.anthropic, "Return JSON", "Describe a display device.", stream=True)

    def test_anthropic_stream_collects_text_only(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"type": "message_start"},
            {"type": "ping"},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "ignored"}},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": '{"name":'}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": '"display"}'}},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        ))
        self.assertEqual(json.loads(self.call()), {"name": "display"})
        request = self.urlopen.call_args.args[0]
        self.assertTrue(json.loads(request.data)["stream"])
        self.assertIn("text/event-stream", request.headers["Accept"])
        self.assertEqual(self.urlopen.call_count, 1)

    def test_openai_stream_collects_text_and_ignores_reasoning(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"choices": [{"index": 0, "delta": {"reasoning_content": "ignored"}}]},
            {"choices": [{"index": 0, "delta": {"content": '{"name":'}}]},
            {"choices": [{"index": 0, "delta": {"content": '"display"}'}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            "[DONE]",
        ))
        self.assertEqual(json.loads(self.call(self.openai)), {"name": "display"})

    def test_model_activity_reports_stream_progress_and_usage(self):
        updates = []
        result = '{"system_id":"S01","nodes":[]}'
        reasoning = "internal reasoning sample"
        self.urlopen.return_value = StreamingResponse(sse(
            {"choices": [{"delta": {"reasoning_content": reasoning}}]},
            {"choices": [{"delta": {"content": result}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}],
             "usage": {"completion_tokens": 24, "completion_tokens_details": {"reasoning_tokens": 12}}},
            "[DONE]",
        ))
        with llm.observe_model_activity(updates.append) as trace:
            actual = llm.call_llm_with_info(self.openai, "Return JSON", "Test.", stream=True, stream_schema="nodes")
            trace.emit("已完成结构化输出", force=True)
        self.assertEqual(actual, result)
        self.assertTrue(any("模型思考中" in update for update in updates))
        self.assertTrue(any("正在接收最终答案" in update for update in updates))
        self.assertIn(f"思考数据 {len(reasoning)} 字符", updates[-1])
        self.assertIn(f"答案 {len(result)} 字符", updates[-1])
        self.assertIn("推理 tokens：12", updates[-1])
        self.assertIn("生成 tokens：24", updates[-1])
        self.assertIn("阶段记录", updates[-1])
        self.assertNotIn(reasoning, "\n".join(updates))

    def test_model_activity_reports_buffered_result_without_inventing_live_events(self):
        updates = []
        result = '{"system_id":"S01","nodes":[]}'
        self.urlopen.return_value = UpstreamResponse(json.dumps({
            "choices": [{"message": {"content": result, "reasoning_content": "sample"}, "finish_reason": "stop"}],
            "usage": {"completion_tokens": 14, "completion_tokens_details": {"reasoning_tokens": 3}},
        }).encode(), "application/json")
        with llm.observe_model_activity(updates.append) as trace:
            actual = llm.call_llm_with_info(self.openai, "Return JSON", "Test.", stream_schema="nodes")
            trace.emit("已完成结构化输出", force=True)
        self.assertEqual(actual, result)
        self.assertIn("思考数据 6 字符", updates[-1])
        self.assertIn("推理 tokens：3", updates[-1])
        self.assertNotIn("模型思考中", "\n".join(updates))
        self.assertNotIn("sample", "\n".join(updates))

    def test_plain_json_from_compatible_gateway_still_works(self):
        self.urlopen.return_value = UpstreamResponse(
            json.dumps({"content": [{"type": "text", "text": '{"name":"display"}'}], "stop_reason": "end_turn"}).encode(),
            "application/json",
        )
        self.assertEqual(json.loads(self.call()), {"name": "display"})
        self.assertEqual(self.urlopen.call_count, 1)

    def test_gateway_stream_with_generic_content_type(self):
        self.urlopen.return_value = UpstreamResponse(sse(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": '{"name":"display"}'}},
            {"type": "message_stop"},
        ), "application/octet-stream")
        self.assertEqual(json.loads(self.call()), {"name": "display"})
        self.assertEqual(self.urlopen.call_count, 1)

    def test_stream_interrupted_before_completion(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": '{"name":'}},
        ))
        with self.assertRaises(llm.LLMError) as err:
            self.call()
        self.assertEqual(err.exception.status_code, 502)

    def test_messages_gateway_returning_chat_chunks(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"choices": [{"index": 0, "delta": {"content": '{"name":'}}]},
            {"choices": [{"index": 0, "delta": {"content": '"display"}'}}]},
            {"choices": [{"index": 0, "finish_reason": "stop"}]},
        ))
        self.assertEqual(json.loads(self.call()), {"name": "display"})

    def test_chat_gateway_returning_messages_events(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": '{"name":"display"}'}},
            {"type": "message_stop"},
        ))
        self.assertEqual(json.loads(self.call(self.openai)), {"name": "display"})

    def test_responses_api_events_from_gateway(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"type": "response.created"},
            {"type": "response.reasoning_summary_text.delta", "delta": "ignored"},
            {"type": "response.output_text.delta", "delta": '{"name":'},
            {"type": "response.output_text.delta", "delta": '"display"}'},
            {"type": "response.completed", "response": {"status": "completed"}},
        ))
        self.assertEqual(json.loads(self.call()), {"name": "display"})

    def test_missing_stop_marker_accepts_strict_complete_graph(self):
        graph = {"item": {"id": "item", "name": "Display"}, "components": [{"id": "display", "name": "Display"}],
                 "boundaries": [], "services": [], "flows": []}
        self.urlopen.return_value = StreamingResponse(sse(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": json.dumps(graph)}},
        ))
        self.assertEqual(json.loads(self.call()), graph)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_missing_stop_marker_rejects_partial_or_missing_graph_fields(self):
        for text in ('{"item":{},"components":[{}]}', '{"components":[{}],"flows":['):
            with self.subTest(text=text):
                self.urlopen.return_value = StreamingResponse(sse(
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
                ))
                with self.assertRaises(llm.LLMError) as err:
                    self.call()
                self.assertEqual(err.exception.status_code, 502)
                self.assertIn(str(len(text)), str(err.exception))

    def test_missing_blank_line_separators(self):
        wire = sse(
            {"choices": [{"index": 0, "delta": {"content": '{"name":'}}]},
            {"choices": [{"index": 0, "delta": {"content": '"display"}'}}]},
            {"choices": [{"index": 0, "finish_reason": "stop"}]},
            "[DONE]",
        ).replace(b"\r\n\r\n", b"\n")
        self.urlopen.return_value = StreamingResponse(wire)
        self.assertEqual(json.loads(self.call()), {"name": "display"})

    def test_wrong_sse_content_type_and_wrong_envelope(self):
        self.urlopen.return_value = UpstreamResponse(
            json.dumps({"choices": [{"message": {"content": '{"name":"display"}'}, "finish_reason": "stop"}]}).encode(),
            "text/event-stream",
        )
        self.assertEqual(json.loads(self.call()), {"name": "display"})

    def test_no_text_returns_detailed_diagnostics(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"type": "ping"},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "not final text"}},
        ))
        with self.assertRaises(llm.LLMError) as err:
            self.call()
        self.assertEqual(err.exception.status_code, 502)
        self.assertIn("Anthropic Messages", str(err.exception))
        self.assertNotIn("not final text", str(err.exception))

    def test_stream_refusal_is_distinct_from_a_missing_response(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"choices": [{"delta": {"refusal": "Request declined"}}]},
            {"choices": [{"finish_reason": "stop", "delta": {}}]},
            "[DONE]",
        ))
        with self.assertRaises(llm.LLMError) as raised:
            llm.call_llm_with_info(self.openai, "Return JSON", "Test.", stream=True, stream_schema="nodes")
        self.assertNotIsInstance(raised.exception, llm.LLMEmptyResponseError)

    def test_output_limit_fails_even_when_text_exists(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": '{"name":'}},
            {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}},
            {"type": "message_stop"},
        ))
        with self.assertRaises(llm.LLMError) as err:
            self.call()
        self.assertEqual(err.exception.status_code, 502)

    def test_524_gateway_error_explained_without_retry(self):
        message = "bad response status code 524 (request id: test-request)"
        self.urlopen.side_effect = urllib.error.HTTPError(
            "https://example.invalid", 500, "Bad Gateway", {},
            io.BytesIO(json.dumps({"error": {"message": message}}).encode()),
        )
        with self.assertRaises(llm.LLMError) as err:
            self.call()
        self.assertEqual(err.exception.status_code, 504)
        self.assertIn("524", str(err.exception))
        self.assertIn("test-request", str(err.exception))
        self.assertEqual(self.urlopen.call_count, 1)

    def test_524_stream_error_preserves_request_id(self):
        self.urlopen.return_value = StreamingResponse(sse({
            "type": "error", "error": {"message": "bad response status code 524 (request id: stream-test)"}
        }))
        with self.assertRaises(llm.LLMError) as err:
            self.call()
        self.assertEqual(err.exception.status_code, 504)
        self.assertIn("stream-test", str(err.exception))

    def test_service_busy_errors_are_classified_and_preserve_request_id(self):
        message = ("Service is too busy. We advise users to temporarily switch to alternative LLM API "
                   "service providers. (request_id: busy-test)")
        data = {"error": {"message": message}}
        responses = [
            StreamingResponse(sse(
                {"choices": [{"delta": {"reasoning_content": "sample"}}]},
                {"type": "error", **data},
            )),
            UpstreamResponse(json.dumps(data).encode(), "application/json"),
        ]
        for response in responses:
            with self.subTest(response=type(response).__name__):
                self.urlopen.return_value = response
                with self.assertRaises(llm.LLMServiceBusyError) as raised:
                    llm.call_llm_with_info(self.openai, "Return JSON", "Test.", stream=True, stream_schema="nodes")
                self.assertEqual(raised.exception.status_code, 503)
                self.assertIn("busy-test", str(raised.exception))
        self.urlopen.side_effect = urllib.error.HTTPError(
            "https://example.invalid", 503, "Service Unavailable", {"Retry-After": "9"},
            io.BytesIO(json.dumps(data).encode()))
        with self.assertRaises(llm.LLMServiceBusyError) as raised:
            llm.call_llm_with_info(self.openai, "Return JSON", "Test.", stream_schema="nodes")
        self.assertEqual(raised.exception.retry_after, 9)
        self.assertNotIsInstance(llm._provider_error("No available channel for model main", 503),
                                 llm.LLMServiceBusyError)

    def test_proxy_read_timeout_is_typed_in_http_json_and_stream_errors(self):
        message = ("The origin web server did not return a complete response within the 120-second "
                   "Proxy Read Timeout window. The connection was established, but the origin took "
                   "too long to respond. (request id: proxy-test)")
        data = {"error": {"message": message}}
        responses = [
            urllib.error.HTTPError("https://example.invalid", 500, "Gateway timeout", {},
                                   io.BytesIO(json.dumps(data).encode())),
            UpstreamResponse(json.dumps(data).encode(), "application/json"),
            StreamingResponse(sse({"type": "error", **data})),
        ]
        for response in responses:
            with self.subTest(response=type(response).__name__):
                self.urlopen.reset_mock(side_effect=True)
                self.urlopen.side_effect = [response] if isinstance(response, Exception) else None
                if not isinstance(response, Exception):
                    self.urlopen.return_value = response
                with self.assertRaises(llm.LLMGatewayTimeoutError) as raised:
                    llm.call_llm_with_info(self.anthropic, "Return JSON", "Test.", stream=True, stream_schema="edges")
                self.assertEqual(raised.exception.status_code, 504)
                self.assertIn("120", str(raised.exception))
                self.assertIn("proxy-test", str(raised.exception))
                self.assertEqual(self.urlopen.call_count, 1)

    def test_item_definition_without_stop_marker(self):
        items = {
            "items": [{"itemId":"I-1","itemName":"Display","description":"Displays measurements",
                       "functions":[{"functionId":"F-1","functionName":"Show temperature","description":"Read the display"}]}],
            "systemDescription":"A temperature measurement and display system.",
        }
        self.urlopen.return_value = StreamingResponse(sse(
            {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":json.dumps(items)}},
        ))
        result = llm.call_llm_with_info(self.anthropic, "Return JSON", "Test.", stream=True, stream_schema="items")
        self.assertEqual(json.loads(result), items)

    def test_item_definition_incomplete_without_stop_marker(self):
        self.urlopen.return_value = StreamingResponse(sse(
            {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":'{"items":[{"itemName":"Display"}]}'}},
        ))
        with self.assertRaises(llm.LLMError) as err:
            llm.call_llm_with_info(self.anthropic,"Return JSON","Test.",stream=True,stream_schema="items")
        self.assertEqual(err.exception.status_code,502)

    def test_partial_snapshot_does_not_shadow_complete_asset_deltas(self):
        assets = {"assets":[{"assetId":"AS-1","assetName":"Display","assetType":"Hardware",
                            "description":"Temperature display","securityProperties":{},"damageScenarios":[]}]}
        self.urlopen.return_value = StreamingResponse(sse(
            {"type":"message_start","message":{"content":[{"type":"text","text":"partial"}]}},
            {"type":"content_block_delta","index":0,"delta":{"text":json.dumps(assets)}},
        ))
        result = llm.call_llm_with_info(self.anthropic,"Return JSON","Test.",stream=True,stream_schema="assets")
        self.assertEqual(json.loads(result),assets)

    def test_asset_inventory_without_stop_marker(self):
        assets = {"assets":[{"assetId":"AS-1","assetName":"Display","assetType":"Hardware",
                            "description":"Temperature display","securityProperties":{},"damageScenarios":[]}]}
        self.urlopen.return_value = StreamingResponse(sse(
            {"choices":[{"index":0,"delta":{"content":json.dumps(assets)}}]},
        ))
        result = llm.call_llm_with_info(self.openai,"Return JSON","Test.",stream=True,stream_schema="assets")
        self.assertEqual(json.loads(result), assets)

    def asset_result(self):
        return {"assets": [{"assetName": "Display", "assetType": "Hardware", "description": "Temperature display",
                            "securityProperties": {}, "damageScenarios": []}]}

    def call_assets(self, info=None):
        return llm.call_llm_with_info(info or self.anthropic, "Return JSON", "Test.", stream=True, stream_schema="assets")

    def call_buffered_assets(self, info=None):
        return llm.call_llm_with_info(info or self.anthropic, "Return JSON", "Test.", stream_schema="assets")

    def gateway_524(self, status=500):
        return urllib.error.HTTPError(
            "https://example.invalid", status, "Gateway timeout", {},
            io.BytesIO(json.dumps({"error": {"message": "bad response status code 524 (request id: asset-test)"}}).encode()),
        )

    def test_buffered_asset_524_switches_to_stream(self):
        assets = self.asset_result()
        self.urlopen.side_effect = [self.gateway_524(), StreamingResponse(sse(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": json.dumps(assets)}},
            {"type": "message_stop"},
        ))]
        self.assertEqual(json.loads(self.call_buffered_assets()), assets)
        self.assertEqual(self.urlopen.call_count, 2)
        first, second = (call.args[0] for call in self.urlopen.call_args_list)
        self.assertFalse(json.loads(first.data).get("stream"))
        self.assertEqual(json.loads(second.data), {**json.loads(first.data), "stream": True})
        self.assertIn("text/event-stream", second.headers["Accept"])
        self.assertEqual(first.full_url, second.full_url)

    def test_buffered_asset_direct_524_switches_to_chat_stream(self):
        assets = self.asset_result()
        self.urlopen.side_effect = [self.gateway_524(524), StreamingResponse(sse(
            {"choices": [{"delta": {"content": json.dumps(assets)}}]}, "[DONE]",
        ))]
        self.assertEqual(json.loads(self.call_buffered_assets(self.openai)), assets)
        self.assertEqual(self.urlopen.call_count, 2)

    def test_buffered_asset_wrapped_524_in_successful_http_response(self):
        assets = self.asset_result()
        self.urlopen.side_effect = [
            UpstreamResponse(b'{"error":{"message":"bad response status code 524"}}', "application/json"),
            StreamingResponse(sse({"choices": [{"delta": {"content": json.dumps(assets)}}]}, "[DONE]")),
        ]
        self.assertEqual(json.loads(self.call_buffered_assets(self.openai)), assets)
        self.assertEqual(self.urlopen.call_count, 2)

    def test_asset_524_and_empty_recovery_do_not_loop(self):
        self.urlopen.side_effect = [self.gateway_524(), StreamingResponse(b": ping\n\n")]
        with self.assertRaises(llm.LLMError) as err:
            self.call_buffered_assets()
        self.assertEqual(self.urlopen.call_count, 2)
        self.assertIn("524", str(err.exception))
        self.assertIn("asset-test", str(err.exception))
        self.assertIn("流式请求重试一次", str(err.exception))

    def test_asset_524_on_stream_does_not_repeat_same_request(self):
        self.urlopen.side_effect = self.gateway_524()
        with self.assertRaises(llm.LLMError) as err:
            self.call_assets()
        self.assertEqual(self.urlopen.call_count, 1)
        self.assertEqual(err.exception.status_code, 504)

    def test_asset_nonstream_fallback_524_does_not_loop(self):
        self.urlopen.side_effect = [StreamingResponse(b": ping\n\n"), self.gateway_524()]
        with self.assertRaises(llm.LLMError) as err:
            self.call_assets()
        self.assertEqual(self.urlopen.call_count, 2)
        self.assertEqual(err.exception.status_code, 504)
        self.assertIn("asset-test", str(err.exception))

    def test_asset_524_respects_stream_opt_out(self):
        os.environ["TARA_DIAGRAM_STREAM"] = "false"
        self.urlopen.side_effect = self.gateway_524()
        with self.assertRaises(llm.LLMError):
            self.call_buffered_assets()
        self.assertEqual(self.urlopen.call_count, 1)

    def test_buffered_asset_local_timeout_not_retried(self):
        self.urlopen.side_effect = TimeoutError("timed out")
        with self.assertRaises(llm.LLMError) as err:
            self.call_buffered_assets()
        self.assertEqual(self.urlopen.call_count, 1)
        self.assertNotIn("524", str(err.exception))

    def test_buffered_asset_authentication_failure_not_retried(self):
        self.urlopen.side_effect = urllib.error.HTTPError(
            "https://example.invalid", 401, "Unauthorized", {}, io.BytesIO(b'{"error":"invalid key"}'),
        )
        with self.assertRaises(llm.LLMError):
            self.call_buffered_assets()
        self.assertEqual(self.urlopen.call_count, 1)

    def test_heartbeat_only_asset_stream_retries_as_json(self):
        assets = self.asset_result()
        # Matches the reported diagnostic: zero SSE data events, no answer text.
        self.urlopen.side_effect = [
            StreamingResponse(b": keepalive\r\n\r\n: ping\r\n\r\n"),
            UpstreamResponse(json.dumps({"content": [{"type": "text", "text": json.dumps(assets)}],
                                         "stop_reason": "end_turn"}).encode(), "application/json"),
        ]
        self.assertEqual(json.loads(self.call_assets()), assets)
        self.assertEqual(self.urlopen.call_count, 2)
        first, second = (call.args[0] for call in self.urlopen.call_args_list)
        self.assertEqual(json.loads(first.data), {**json.loads(second.data), "stream": True})
        self.assertIs(json.loads(second.data)["stream"], False)
        self.assertEqual(second.headers["Accept"], "application/json")
        self.assertEqual(first.full_url, second.full_url)

    def test_empty_asset_response_retries_openai_as_json(self):
        assets = self.asset_result()
        self.urlopen.side_effect = [
            StreamingResponse(b""),
            UpstreamResponse(json.dumps({"choices": [{"message": {"content": json.dumps(assets)},
                                                     "finish_reason": "stop"}]}).encode(), "application/json"),
        ]
        self.assertEqual(json.loads(self.call_assets(self.openai)), assets)
        self.assertEqual(self.urlopen.call_count, 2)

    def test_indented_sse_fields_do_not_trigger_retry(self):
        assets = self.asset_result()
        data = sse({"choices": [{"delta": {"content": json.dumps(assets)}}]}, "[DONE]")
        self.urlopen.return_value = StreamingResponse(data.replace(b"data:", b"  data:"))
        self.assertEqual(json.loads(self.call_assets(self.openai)), assets)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_empty_asset_retry_failure_is_bounded_and_explained(self):
        self.urlopen.side_effect = [StreamingResponse(b": ping\n\n"), StreamingResponse(b": ping\n\n")]
        with self.assertRaises(llm.LLMError) as err:
            self.call_assets()
        self.assertEqual(self.urlopen.call_count, 2)
        self.assertEqual(err.exception.status_code, 502)
        self.assertIn("事件 0 个", str(err.exception))
        self.assertIn("非流式请求重试一次", str(err.exception))

    def test_empty_asset_retry_rejects_truncated_json(self):
        self.urlopen.side_effect = [
            StreamingResponse(b": ping\n\n"),
            UpstreamResponse(json.dumps({"content": [{"type": "text", "text": '{"assets": ['}],
                                         "stop_reason": "end_turn"}).encode(), "application/json"),
        ]
        with self.assertRaises(llm.LLMError) as err:
            self.call_assets()
        self.assertEqual(self.urlopen.call_count, 2)
        self.assertIn("未返回完整有效的资产 JSON", str(err.exception))

    def test_asset_partial_stream_does_not_retry(self):
        self.urlopen.return_value = StreamingResponse(sse({"choices": [{"delta": {"content": '{"assets":['}}]}))
        with self.assertRaises(llm.LLMError):
            self.call_assets(self.openai)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_asset_explicit_output_limit_does_not_retry(self):
        self.urlopen.return_value = StreamingResponse(sse({"choices": [{"finish_reason": "length", "delta": {}}]}))
        with self.assertRaises(llm.LLMError):
            self.call_assets(self.openai)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_heartbeat_only_diagram_stream_does_not_retry(self):
        self.urlopen.return_value = StreamingResponse(b": ping\n\n")
        with self.assertRaises(llm.LLMError):
            self.call()
        self.assertEqual(self.urlopen.call_count, 1)

    def test_canvas_item_retries_output_limit_with_compact_prompt(self):
        items = {"items": [{"itemName": "Display", "functions": []}]}
        diagram = {"name": "Display", "shapes": [{"id": "a", "kind": "rect", "text": "Display"}]}
        limit = llm.LLMOutputLimitError("truncated", 502)
        with patch("tara_core.services.call_llm", side_effect=[limit, json.dumps(items)]) as model:
            result = extract_item_definition_from_diagram({"diagram": diagram})
        first, second = model.call_args_list
        self.assertEqual(second.kwargs, first.kwargs)
        self.assertIn(first.args[1], second.args[1])
        self.assertGreater(second.args[3], first.args[3])
        self.assertEqual(result["items"][0]["itemName"], "Display")

    def test_canvas_item_and_inventory_use_scoped_streaming(self):
        items = {"items":[{"itemName":"Display","description":"Display measurement","functions":[]}],
                 "systemDescription":"A temperature measurement and display system."}
        diagram = {"name":"Display","shapes":[{"id":"a","kind":"rect","text":"Display","x":123,"fill":"red"}]}
        with patch("tara_core.services.call_llm",return_value=json.dumps(items)) as model:
            result = extract_item_definition_from_diagram({"diagram":diagram})
            self.assertTrue(result["success"])
            self.assertEqual(result["source"],"architecture_diagram")
            self.assertEqual(model.call_args.kwargs, {"stream":True,"stream_schema":"items"})
            self.assertNotIn('"fill"',model.call_args.args[1])
            self.assertNotIn('"x"',model.call_args.args[1])
            self.assertIn("画板资料",model.call_args.args[1])
            self.assertNotIn("表格",model.call_args.args[1])
            extract_item_definition({"extractedText":"A temperature measurement and display system."})
            self.assertEqual(model.call_args.kwargs,{})
        assets = {"assets":[{"assetName":"Display","assetType":"Hardware","description":"Display device",
                            "securityProperties":{},"damageScenarios":[]}]}
        with patch("tara_core.services.call_llm",return_value=json.dumps(assets)) as model:
            data = {"systemDescription":"A temperature measurement and display system."}
            generate_assets({**data,"fromDiagram":True})
            self.assertEqual(model.call_args.kwargs["stream_schema"],"assets")
            self.assertTrue(model.call_args.kwargs["stream"])
            generate_assets(data)
            self.assertNotIn("stream",model.call_args.kwargs)
            self.assertEqual(model.call_args.kwargs["stream_schema"], "assets")

    def test_stream_opt_out(self):
        self.assertTrue(llm.diagram_stream_enabled())
        os.environ["TARA_DIAGRAM_STREAM"] = "false"
        self.assertFalse(llm.diagram_stream_enabled())

    def test_only_diagram_calls_opt_in(self):
        replies = ['{"systems":[]}', '{"system_id":"S00","nodes":[{"key":"phone","label":"Phone","type":"device"}]}']
        with patch("tara_core.architecture.resolve_provider", return_value=None), patch(
            "tara_core.architecture.call_llm", side_effect=replies * 2
        ) as model:
            self.assertTrue(generate_diagram({"description": "An external phone."})["success"])
            self.assertTrue(generate_document_diagram({"extractedText": "An external phone."})["success"])
            self.assertTrue(all(call.kwargs["stream"] for call in model.call_args_list))


if __name__ == "__main__":
    unittest.main()
