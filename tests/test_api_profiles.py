import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tara_core import config, config_store


class ApiProfileStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = Path(self.tmp.name) / ".env"
        self.legacy = self.env.with_name(".tara_configs.json")
        self.original = b"# existing settings\nAPI_PROVIDER=auto\nDATABASE_URL=postgresql://example/db\nRAG_EMBEDDING_DIMENSION=512\n"
        self.env.write_bytes(self.original)
        self.addCleanup(patch.stopall)
        patch.object(config_store, "ENV_FILE", self.env).start()
        patch.object(config_store, "LEGACY_CONFIG_FILE", self.legacy).start()
        patch.dict(os.environ, {}, clear=True).start()

    def save_first(self):
        return config.set_runtime_config(
            "openai", "fake-openai-key-123456789", "custom-model",
            "https://example.invalid/v1", name="Primary"
        )

    def test_save_switch_and_restore_from_disk(self):
        first = self.save_first()
        self.assertTrue(first["active"])
        self.assertNotIn("fake-openai-key-123456789", json.dumps(first))
        self.assertTrue(self.env.read_bytes().startswith(self.original))
        self.assertEqual(config.resolve_provider().model, "custom-model")

        config.set_runtime_config("local", "", "local-model", "http://localhost:11434/v1", name="Local")
        self.assertEqual(config.resolve_provider().provider, "local")
        self.assertEqual(len(config.list_saved_configs()), 2)
        config.activate_saved_config("Primary")
        self.assertEqual(config.resolve_provider().api_key, "fake-openai-key-123456789")
        self.assertEqual(config_store.read_store()["active"], "Primary")
        self.assertEqual([e["name"] for e in config.list_saved_configs() if e["active"]], ["Primary"])
        self.assertEqual(config.get_runtime_config()["name"], "Primary")
        self.assertEqual(self.env.read_bytes().count(b"TARA_API_CONFIG_STORE="), 1)

    def test_edit_inactive_profile_preserves_its_own_key(self):
        self.save_first()
        config.set_runtime_config("deepseek", "different-fake-key-987654321", "second", name="Second")
        config.set_runtime_config("openai", "", "new-model", "https://example.invalid/v1",
                                  name="Renamed", original_name="Primary", keep_key=True)
        self.assertEqual(config.resolve_provider().api_key, "fake-openai-key-123456789")
        self.assertEqual(config.resolve_provider().model, "new-model")
        self.assertEqual({e["name"] for e in config.list_saved_configs()}, {"Renamed", "Second"})
        with self.assertRaises(ValueError):
            config.build_provider_info("openai", "", "new-model", "https://other.invalid/v1",
                                       original_name="Renamed", keep_key=True)

    def test_mask_is_not_saved_and_duplicate_name_is_safe(self):
        first = self.save_first()
        config.set_runtime_config("openai", first["api_key"], "changed", "https://example.invalid/v1",
                                  name="Primary", original_name="Primary")
        self.assertEqual(config.resolve_provider().api_key, "fake-openai-key-123456789")
        before = self.env.read_bytes()
        with self.assertRaises(ValueError):
            config.set_runtime_config("local", "", name="Primary")
        self.assertEqual(self.env.read_bytes(), before)

    def test_clear_and_delete_do_not_remove_other_profiles(self):
        self.save_first()
        config.set_runtime_config("local", "", name="Local")
        config.clear_runtime_config()
        self.assertIsNone(config.resolve_provider())
        self.assertEqual(len(config.list_saved_configs()), 2)
        config.activate_saved_config("Local")
        self.assertTrue(config.delete_saved_config("Local"))
        self.assertIsNone(config.resolve_provider())
        self.assertEqual([e["name"] for e in config.list_saved_configs()], ["Primary"])

    def test_environment_fallback_can_be_saved_and_retained(self):
        self.env.write_bytes(self.original + b"OPENAI_API_KEY=fake-env-key-12345678\nOPENAI_MODEL=env-model\n")
        self.assertEqual(config.get_runtime_config()["source"], "env")
        entry = config.save_current_config("Environment")
        self.assertTrue(entry["active"])
        self.assertEqual(config.resolve_provider().model, "env-model")
        config.clear_runtime_config()
        self.assertEqual(config.resolve_provider().model, "env-model")
        self.assertIn(b"OPENAI_API_KEY=fake-env-key-12345678\n", self.env.read_bytes())

    def test_legacy_migration_and_unicode_quote_round_trip(self):
        self.legacy.write_text(json.dumps({"Old": {"provider": "local", "api_key": "", "model": "legacy", "base_url": ""}}))
        self.assertEqual(config.list_saved_configs()[0]["name"], "Old")
        self.assertTrue(self.legacy.exists())
        self.assertIsNone(config_store.read_store()["active"])
        name = "\u6d4b\u8bd5 'profile'"
        key = "fake-quoted-'abc-123456789"
        config.set_runtime_config("openai", key, "model", name=name)
        self.assertEqual(config_store.read_store()["active"], name)
        self.assertEqual(config.resolve_provider().api_key, key)
        managed = next(l for l in self.env.read_bytes().splitlines() if l.startswith(b"TARA_API_CONFIG_STORE="))
        self.assertEqual(managed.count(b"'"), 2)

    def test_corrupt_store_and_failed_writes_leave_original_untouched(self):
        self.env.write_bytes(self.original + b"TARA_API_CONFIG_STORE=bad-json\n")
        before = self.env.read_bytes()
        with self.assertRaises(config_store.ConfigStoreError):
            config.set_runtime_config("local", "", name="New")
        self.assertEqual(self.env.read_bytes(), before)
        self.env.write_bytes(self.original)
        with patch.object(config_store.os, "replace", side_effect=OSError("write failed")):
            with self.assertRaises(config_store.ConfigStoreError):
                config.set_runtime_config("local", "", name="New")
        self.assertEqual(self.env.read_bytes(), self.original)

    def test_connection_test_uses_selected_profile_without_activating(self):
        self.save_first()
        config.set_runtime_config("local", "", name="Local")
        info = config.build_provider_info("openai", "", "test-model", "https://example.invalid/v1",
                                         original_name="Primary", keep_key=True)
        self.assertEqual(info.api_key, "fake-openai-key-123456789")
        self.assertEqual(config.resolve_provider().provider, "local")


    def test_active_connection_probe_uses_only_benign_test_message(self):
        from backend.api import routes
        from backend.schemas import ApiConfigRequest
        from tara_core.llm import LLMError

        self.save_first()
        before = self.env.read_bytes()
        request = ApiConfigRequest(provider="auto", api_key="")
        with patch.object(routes, "call_llm_with_info", return_value="OK") as llm:
            result = routes.test_config(request)
            self.assertTrue(result["success"])
            self.assertEqual(llm.call_args.args[1:], ("Reply with exactly OK.", "Connection test"))
            self.assertEqual(result["model"], "custom-model")
            self.assertNotIn("fake-openai-key", json.dumps(result))
        with patch.object(routes, "call_llm_with_info", side_effect=LLMError("upstream HTTP 524", 504)):
            result = routes.test_config(request)
            self.assertEqual(result.status_code, 504)
            self.assertIn("524", json.loads(result.body)["message"])
        self.assertEqual(self.env.read_bytes(), before)

    def test_deepseek_connection_probe_disables_thinking_and_has_answer_budget(self):
        import io
        from backend.api import routes
        from backend.schemas import ApiConfigRequest
        from tara_core import llm
        from tara_core.providers import build_chat_payload

        self.save_first()
        before = self.env.read_bytes()
        request = ApiConfigRequest(
            provider="deepseek", api_key="fake-deepseek-key", model="deepseek-flash",
            base_url="https://api.deepseek.com",
        )
        payload = {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}
        with patch.object(llm.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode())) as upstream:
            result = routes.test_config(request)
            sent = upstream.call_args.args[0]
            body = json.loads(sent.data)
            self.assertTrue(result["success"])
            self.assertEqual(sent.full_url, "https://api.deepseek.com/chat/completions")
            self.assertEqual(body["model"], "deepseek-flash")
            self.assertEqual(body["thinking"], {"type": "disabled"})
            self.assertEqual(body["max_tokens"], 256)
            self.assertEqual(body["messages"], [
                {"role": "system", "content": "Reply with exactly OK."},
                {"role": "user", "content": "Connection test"},
            ])
        self.assertEqual(self.env.read_bytes(), before)
        self.assertEqual(config.resolve_provider().provider, "openai")
        regular = build_chat_payload("deepseek-flash", "Say hello.", "Hello.", 0.1, 2048, "deepseek")
        self.assertNotIn("thinking", regular)
        self.assertEqual(regular["max_tokens"], 2048)

    def test_route_crud_and_connection_test_do_not_expose_keys(self):
        from backend.api import routes
        from backend.schemas import ApiConfigRequest

        key = "fake-route-api-key-123456789"
        result = routes.set_config(ApiConfigRequest(
            provider="openai", api_key=key, model="example-model",
            base_url="https://example.invalid/v1", name="Route"
        ))
        self.assertTrue(result["success"])
        self.assertNotIn(key, json.dumps(result))
        self.assertNotIn(key, json.dumps(routes.get_configs()))
        self.assertNotIn(key, json.dumps(routes.get_config()))

        routes.set_config(ApiConfigRequest(provider="local", name="Local"))
        with patch.object(routes, "call_llm_with_info", return_value="OK") as llm:
            response = routes.test_config(ApiConfigRequest(
                provider="openai", original_name="Route", keep_key=True,
                model="example-model", base_url="https://example.invalid/v1"
            ))
            self.assertTrue(response["success"])
            self.assertEqual(llm.call_args.args[0].api_key, key)
            self.assertEqual(config.resolve_provider().provider, "local")
        self.assertEqual(routes.activate_config("Route")["entry"]["name"], "Route")
        self.assertTrue(routes.delete_config_entry("Route")["success"])
        self.assertEqual(len(routes.get_configs()["saved"]), 1)


if __name__ == "__main__":
    unittest.main()
