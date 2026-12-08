import email.message
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import openrouter

ENDPOINT = "https://openrouter.ai/api/v1/example"


def setUpModule():
    # No test may reach OpenRouter: every request costs money.
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to open a URL")
    patcher = mock.patch.object(openrouter.urllib.request, "urlopen", refuse)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class LoadKeyTests(unittest.TestCase):
    def load(self, environment):
        with mock.patch.dict(os.environ, environment, clear=True):
            return openrouter.load_key()

    def load_file(self, text):
        with tempfile.TemporaryDirectory() as directory:
            secrets = Path(directory) / "secrets"
            secrets.mkdir()
            (secrets / "openrouter.env").write_text(text, encoding="utf-8")
            return self.load({"CLAUDE_CONFIG_DIR": directory})

    def test_reads_the_key_from_the_secrets_file(self):
        self.assertEqual(self.load_file("OTHER=x\nOPENROUTER_API_KEY= sk-or-test \n"), "sk-or-test")

    def test_environment_overrides_the_file(self):
        self.assertEqual(self.load({"OPENROUTER_API_KEY": "from-env", "CLAUDE_CONFIG_DIR": "/nowhere"}), "from-env")

    def test_a_missing_file_or_key_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(openrouter.OpenRouterError, "^Missing OpenRouter key file: "):
                self.load({"CLAUDE_CONFIG_DIR": directory})
        with self.assertRaisesRegex(openrouter.OpenRouterError, "^Missing OPENROUTER_API_KEY in "):
            self.load_file("OPENROUTER_API_KEY=\n")


class PostTests(unittest.TestCase):
    """post() against a stand-in for urllib's reply."""

    def post(self, **urlopen):
        with mock.patch.object(openrouter.urllib.request, "urlopen", **urlopen):
            return openrouter.post(ENDPOINT, "the-key", {}, 10)

    def headers(self, generation=None):
        headers = email.message.Message()
        if generation:
            headers["x-generation-id"] = generation  # header names are case-insensitive
        return headers

    def refusal(self, status, body, generation=None):
        return urllib.error.HTTPError(ENDPOINT, status, "x", self.headers(generation), io.BytesIO(body))

    def test_the_generation_id_comes_from_the_header_of_a_reply_and_of_a_refusal(self):
        class Reply(io.BytesIO):
            status = 200

        reply = Reply(json.dumps({"text": "x"}).encode())
        reply.headers = self.headers("gen-42")
        self.assertEqual(self.post(return_value=reply), (200, {"text": "x"}, "gen-42"))
        refusal = self.refusal(403, b'{"error": {"message": "no"}}', "gen-42")
        self.assertEqual(self.post(side_effect=refusal), (403, {"error": {"message": "no"}}, "gen-42"))

    def test_no_header_gives_no_generation_id(self):
        class Reply(io.BytesIO):
            status = 200

        reply = Reply(b'{"segments": []}')
        reply.headers = self.headers()
        self.assertIsNone(self.post(return_value=reply)[2])

    def test_an_error_reply_is_returned_whole(self):
        body = {"error": {"message": "no", "code": 403, "metadata": {"provider_name": None}}, "user_id": "u"}
        self.assertEqual(self.post(side_effect=self.refusal(403, json.dumps(body).encode())), (403, body, None))

    def test_a_reply_that_is_not_json_is_kept_as_it_came(self):
        status, reply, _ = self.post(side_effect=self.refusal(502, b"<html>Bad gateway</html>"))
        self.assertEqual((status, reply), (502, {"raw": "<html>Bad gateway</html>"}))
        self.assertIn("[OpenRouter's details: {\"raw\": \"<html>Bad gateway</html>\"}]",
                      openrouter.failure_text(502, "", reply, "A request"))

    def test_a_network_failure_says_what_failed(self):
        reply = self.post(side_effect=urllib.error.URLError("Name or service not known"))
        self.assertEqual(reply, (0, {"error": {"message": "URLError: Name or service not known"}}, None))


class FailureTextTests(unittest.TestCase):
    def test_the_key_and_the_balance_are_named_as_openrouter_s_and_other_refusals_by_the_request(self):
        self.assertRegex(openrouter.failure_text(401, "No auth", {}, "Gemini request"),
                         r"^OpenRouter rejected the key \(401\): No auth; check OPENROUTER_API_KEY in ")
        self.assertRegex(openrouter.failure_text(402, "low", {}, "Transcription request"),
                         r"^OpenRouter balance too low \(402\): low; top up the balance$")
        self.assertEqual(openrouter.failure_text(400, "bad", {}, "Transcription request"),
                         "Transcription request failed (400): bad")


if __name__ == "__main__":
    unittest.main()
