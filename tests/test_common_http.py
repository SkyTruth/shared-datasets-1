from __future__ import annotations

import unittest
import urllib.error
import urllib.request

from ingestion.common import http


class CommonHttpTests(unittest.TestCase):


    def test_request_with_retries_returns_exhausted_transient(self):
        request = urllib.request.Request("https://example.test/source")

        def opener(_request, *, timeout):
            raise urllib.error.HTTPError(
                request.full_url,
                503,
                "unavailable",
                hdrs=None,
                fp=None,
            )

        outcome, payload = http.request_with_retries(
            request,
            timeout_seconds=10,
            max_attempts=2,
            retry_backoff_seconds=0,
            opener=opener,
        )

        self.assertEqual(outcome.status, http.STATUS_TRANSIENT)
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(outcome.http_status, 503)
        self.assertIsNone(payload)

    def test_request_with_retries_classifies_fatal_status(self):
        request = urllib.request.Request("https://example.test/source")

        def opener(_request, *, timeout):
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "unauthorized",
                hdrs=None,
                fp=None,
            )

        outcome, payload = http.request_with_retries(
            request,
            timeout_seconds=10,
            opener=opener,
        )

        self.assertEqual(outcome.status, http.STATUS_FATAL)
        self.assertEqual(outcome.attempts, 1)
        self.assertEqual(outcome.http_status, 401)
        self.assertIsNone(payload)


if __name__ == "__main__":
    unittest.main()
