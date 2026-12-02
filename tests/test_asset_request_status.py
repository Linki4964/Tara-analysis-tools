import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from backend.api import routes
from backend.schemas import AssetRequest
from backend.services import asset_request_status


def inline_result(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as result:
        return result.value
    finally:
        coroutine.close()
    raise AssertionError("Unexpected suspension")


async def inline_worker(fn, *args, **kwargs):
    return fn(*args, **kwargs)


class AssetRequestStatusTests(unittest.TestCase):
    def test_canvas_embedding_is_prepared_once_for_three_libraries(self):
        request_id = str(uuid4())
        search = AsyncMock(return_value=[{"name":"Display","relevance":1}])
        with patch.object(routes,"is_database_configured",return_value=True), \
                patch.object(routes,"encode_query",return_value=[0.1,0.2]) as encode, \
                patch.object(routes,"run_in_threadpool",side_effect=inline_worker), \
                patch.object(routes.knowledge,"search",search):
            result = inline_result(routes._canvas_asset_rag_context("Temperature display",request_id))
        encode.assert_called_once_with("Temperature display")
        self.assertEqual(search.await_count,3)
        for call in search.call_args_list:
            self.assertTrue(call.kwargs["embedding_prepared"])
            self.assertIsInstance(call.kwargs["prepared_vector"],str)
        self.assertIn("Display",result)
        self.assertEqual(asset_request_status.get(request_id)["phase"],"knowledge")

    def test_embedding_failure_uses_existing_keyword_fallback_without_repeating_request(self):
        search = AsyncMock(return_value=[])
        with patch.object(routes,"is_database_configured",return_value=True), \
                patch.object(routes,"encode_query",side_effect=RuntimeError("Unavailable")) as encode, \
                patch.object(routes,"run_in_threadpool",side_effect=inline_worker), \
                patch.object(routes.knowledge,"search",search):
            inline_result(routes._canvas_asset_rag_context("Temperature display",str(uuid4())))
        encode.assert_called_once()
        self.assertEqual(search.await_count,3)
        self.assertTrue(all(call.kwargs["prepared_vector"] is None for call in search.call_args_list))

    def test_asset_route_status_tracks_result_and_preserves_response(self):
        request_id = str(uuid4())
        result = {"assets":[{"assetName":"Display"}]}
        request = AssetRequest(systemDescription="A temperature display device",fromDiagram=True,progressId=request_id)
        async def rag(_query,_id):
            self.assertEqual(asset_request_status.get(request_id)["phase"],"knowledge")
            return ""
        def service(_payload, report):
            report("正在分析资产 1/1：Display")
            return result
        async def save(*args):
            self.assertEqual(asset_request_status.get(request_id)["phase"],"saving")
        with patch.object(routes,"_canvas_asset_rag_context",side_effect=rag), \
                patch.object(routes.services,"generate_diagram_assets",side_effect=service), \
                patch.object(routes,"_maybe_save_step",side_effect=save), \
                patch.object(asset_request_status,"update",wraps=asset_request_status.update) as update:
            self.assertEqual(asyncio.run(routes.generate_assets(request)),result)
        update.assert_any_call(request_id, "model", "正在分析资产 1/1：Display")
        response = inline_result(routes.get_asset_request_status(request_id))
        status = json.loads(response.body)
        self.assertEqual(status["phase"],"complete")
        self.assertNotIn("assets",status)

    def test_unknown_status_has_no_data(self):
        response = inline_result(routes.get_asset_request_status(str(uuid4())))
        self.assertEqual(response.status_code,404)


if __name__ == "__main__":
    unittest.main()
