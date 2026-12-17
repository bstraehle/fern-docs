"""Offline tests for sync_postman.py: python -m unittest discover scripts"""
import unittest

from sync_postman import collection_specs, method_name, split_url


class SyncPostmanTest(unittest.TestCase):
    def test_method_name_matches_fern(self):
        self.assertEqual(method_name("Messages (claude-opus-5-5)"), "messagesClaudeOpus55")
        self.assertEqual(method_name("inclusionAI/Ling-3.1-flash"), "inclusionAILing31Flash")
        self.assertEqual(method_name("openai/gpt-oss-120b"), "openaiGptOss120b")
        self.assertEqual(method_name("black-forest-labs/FLUX.1-dev"), "blackForestLabsFLUX1Dev")

    def test_split_url(self):
        v = {"baseUrl": "https://api.anthropic.com/v1"}
        self.assertEqual(split_url("{{baseUrl}}/messages", v), ("https://api.anthropic.com/v1", "/messages", []))
        self.assertEqual(split_url("https://api.x.ai/v1/models/:model_id?limit=5", {}),
                         ("https://api.x.ai", "/v1/models/{model_id}", [("limit", "5")]))
        self.assertEqual(split_url("https://{{resource}}.openai.azure.com/openai/v1/responses", {}),
                         ("https://{resource}.openai.azure.com", "/openai/v1/responses", []))

    def test_same_path_requests_go_to_separate_parts(self):
        def req(i, name, folder):
            return {"id": i, "name": name, "method": "POST", "url": "{{baseUrl}}/messages", "folder": folder,
                    "dataMode": "raw", "rawModeData": '{"model": "%s"}' % name}
        data = {"name": "📌 Test API", "variables": [{"key": "baseUrl", "value": "https://api.example.com/v1"}],
                "folders": [{"id": "f", "name": "Messages", "folder": None}], "folders_order": ["f"],
                "requests": [req("a", "model-a", "f"), req("b", "model-b", "f"), req("c", "model-a", "f")]}
        data["folders"][0]["order"] = ["a", "b", "c"]
        specs = collection_specs(data)
        self.assertEqual([s for s, _ in specs], ["", "-part-2", "-part-3"])
        ops = [spec["paths"]["/messages"]["post"] for _, spec in specs]
        self.assertEqual([o["x-fern-sdk-method-name"] for o in ops], ["modelA", "modelB", "modelA2"])
        self.assertEqual(ops[0]["x-fern-sdk-group-name"], ["Messages"])
        self.assertEqual(specs[0][1]["servers"], [{"url": "https://api.example.com/v1"}])


if __name__ == "__main__":
    unittest.main()
