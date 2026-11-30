import json
import unittest
from unittest.mock import patch

from tara_core.inventory_preview import preview_asset_inventory
from tara_core.llm import _is_complete_stream_json
from backend.schemas import AssetInventoryPreviewRequest


class InventoryPreviewTests(unittest.TestCase):
    @patch("tara_core.inventory_preview.diagram_stream_enabled", return_value=True)
    @patch("tara_core.inventory_preview.call_llm")
    def test_preview_is_bounded_and_separate_from_formal_assets(self, call, _stream):
        candidate = {"name":"Display","category":"硬件","description":"Displays temperature readings"}
        call.return_value = json.dumps({"candidates":[candidate]})
        result = preview_asset_inventory({"sourceText":"A display shows temperature readings."})
        self.assertTrue(result["previewOnly"])
        self.assertEqual(result["candidates"],[candidate])
        self.assertNotIn("assets",result)
        self.assertEqual(call.call_args.args[-1],2048)
        self.assertEqual(call.call_args.kwargs,{"stream":True,"stream_schema":"inventory"})

    @patch("tara_core.inventory_preview.call_llm")
    def test_large_input_is_not_sent(self, call):
        result = preview_asset_inventory({"sourceText":"a"*6001})
        self.assertFalse(result["success"])
        call.assert_not_called()

    @patch("tara_core.inventory_preview.diagram_stream_enabled", return_value=True)
    @patch("tara_core.inventory_preview.call_llm")
    def test_extra_model_fields_do_not_become_analysis_data(self, call, _stream):
        call.return_value = json.dumps({"candidates":[{"name":"Display","category":"其他","description":"Display",
                                                       "extra":"not a preview field"}],"assets":[]})
        result = preview_asset_inventory({"sourceText":"Display"})
        self.assertEqual(set(result["candidates"][0]),{"name","category","description"})

    def test_strict_stream_schema(self):
        self.assertTrue(_is_complete_stream_json('{"candidates":[]}',"inventory"))
        self.assertFalse(_is_complete_stream_json('{"candidates":[{"name":"Display"}]}',"inventory"))
        self.assertFalse(_is_complete_stream_json('{"candidates":[',"inventory"))

    def test_preview_route_does_not_save_step(self):
        from backend.api import routes
        reply = {"success":True,"previewOnly":True,"candidates":[]}
        async def inline(fn,*args):
            return fn(*args)
        with patch.object(routes,"run_in_threadpool",side_effect=inline), \
             patch.object(routes,"preview_asset_inventory",return_value=reply), \
             patch.object(routes,"_maybe_save_step") as save:
            coroutine = routes.preview_asset_inventory_route(AssetInventoryPreviewRequest(sourceText="Display"))
            try:
                coroutine.send(None)
            except StopIteration as result:
                self.assertEqual(result.value,reply)
            finally:
                coroutine.close()
            save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
