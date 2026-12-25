import unittest

from smoketester import is_html, looks_like_ai_response


class SmokeResponseValidationTests(unittest.TestCase):
    def test_html_is_not_accepted_as_ai_response(self):
        self.assertTrue(is_html("<!DOCTYPE html><html><body>error</body></html>"))
        self.assertTrue(is_html("prefix <HTML lang='en'>"))
        self.assertFalse(is_html("A normal assistant response with useful content."))

    def test_response_heuristic_rejects_empty_short_and_error_payloads(self):
        self.assertFalse(looks_like_ai_response(""))
        self.assertFalse(looks_like_ai_response("short"))
        self.assertFalse(looks_like_ai_response('{"error":"unauthorized"}'))
        self.assertFalse(looks_like_ai_response("<html>not an AI response</html>"))

    def test_response_heuristic_accepts_non_html_text(self):
        self.assertTrue(
            looks_like_ai_response("This is a sufficiently long plain-text response.")
        )


if __name__ == "__main__":
    unittest.main()
