"""Offline tests for order_nav.py: python -m unittest discover scripts"""
import unittest
from collections import defaultdict, deque

from order_nav import camel, contents_for


def spec(*ops):
    out = defaultdict(deque)
    for groups, name, method, verb, path in ops:
        out[groups].append((name, method, verb, path))
    return out


RESPONSES = spec((("Responses",), "Response", "response", "GET", "/responses/{temp.id}"),
                 (("Responses",), "Response", "response2", "DELETE", "/responses/{temp.id}"))


class OrderNavTest(unittest.TestCase):
    def test_same_name_requests_follow_postman_order(self):
        tree = [("Responses", [(None, ("Response", "DELETE", "{{baseUrl}}/responses/{{temp.id}}")),
                               (None, ("Response", "GET", "{{baseUrl}}/responses/{{temp.id}}"))])]
        items = contents_for("openai-api", tree, RESPONSES.copy(), [])
        self.assertEqual(items, [("package", "openai-api.responses", [
            ("endpoint", "openai-api.responses.response2"), ("endpoint", "openai-api.responses.response")])])

    def test_folder_missing_in_postman_keeps_its_package(self):
        endpoints = spec((("Chat",), "gpt-5", "gpt5", "POST", "/chat/completions"),
                         (("Chat", "Legacy"), "gpt-4", "gpt4", "POST", "/chat/completions"))
        tree = [("Chat", [(None, ("gpt-5", "POST", "{{baseUrl}}/chat/completions"))])]
        warnings = []
        items = contents_for("openai-api", tree, endpoints, warnings)
        self.assertEqual(items, [("package", "openai-api.chat", [
            ("endpoint", "openai-api.chat.gpt5"),
            ("package", "openai-api.chat.legacy", [("endpoint", "openai-api.chat.legacy.gpt4")])])])
        self.assertEqual(len(warnings), 1)

    def test_camel(self):
        self.assertEqual(camel("🚀 Get Started"), "🚀GetStarted")
        self.assertEqual(camel("Messages Batches"), "messagesBatches")
        self.assertEqual(camel("{engine_id}"), "engineId")
        self.assertEqual(camel("v2beta"), "v2Beta")


if __name__ == "__main__":
    unittest.main()
