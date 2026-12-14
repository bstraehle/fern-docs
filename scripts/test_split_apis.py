"""Offline tests for split_apis.py: python -m unittest discover scripts"""
import unittest

from split_apis import base_url, resolve, server_name, template


class SplitApisTest(unittest.TestCase):
    def test_base_url_strips_the_spec_path(self):
        self.assertEqual(base_url("https://api.anthropic.com/v1/chat/completions", "/chat/completions", []),
                         "https://api.anthropic.com/v1")

    def test_base_url_matches_path_parameters(self):
        url = "https://bedrock-agent-runtime.us-west-2.amazonaws.com/knowledgebases/:knowledgebase_id/retrieve"
        self.assertEqual(base_url(url, "/knowledgebases/{knowledgebase_id}/retrieve", []),
                         "https://bedrock-agent-runtime.us-west-2.amazonaws.com")

    def test_base_url_falls_back_to_known_servers(self):
        self.assertEqual(base_url("https://api.example.com/v2/other", "/nope", ["https://api.example.com", "https://api.example.com/v2"]),
                         "https://api.example.com/v2")

    def test_resolve_and_template(self):
        url = resolve("{{gw}}/chat/completions", {"gw": "https://{{host}}/v1", "host": "ca-tor.example.com"})
        self.assertEqual(url, "https://ca-tor.example.com/v1/chat/completions")
        self.assertEqual(template("https://{{resource}}.openai.azure.com/openai/v1"), "https://{resource}.openai.azure.com/openai/v1")

    def test_server_name(self):
        self.assertEqual(server_name("https://api.anthropic.com/v1"), "api_anthropic_com_v1")
        self.assertEqual(server_name("https://{resource}.openai.azure.com"), "resource_openai_azure_com")


if __name__ == "__main__":
    unittest.main()
