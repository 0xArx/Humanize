"""Exercise the optional HTTP boundary without requiring an HTTP runtime."""
import contextlib
import io
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import helpers  # sets the scripts search path
import card
import card_service as api


class RenderAPI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "token"
        self.key = secrets.token_hex(32)
        self.file.write_text(self.key + "\n")
        env = patch.dict(os.environ, CARD_TOKEN_FILE=str(self.file))
        env.start()
        self.addCleanup(env.stop)

    def call(self, path="/v1/card.vcf", data=None, **overrides):
        payload = json.dumps({"name": "نور حديد"} if data is None else data).encode()
        env = dict(REQUEST_METHOD="POST", PATH_INFO=path, CONTENT_TYPE="application/json",
                   CONTENT_LENGTH=str(len(payload)), HTTP_AUTHORIZATION="Bearer " + self.key)
        env["wsgi.input"] = io.BytesIO(payload)
        env.update(overrides)
        reply = []
        with contextlib.redirect_stdout(io.StringIO()) as logs:
            body = b"".join(api.application(env, lambda s, h: reply.extend([s, dict(h)])))
        status, headers = reply
        self.assertNotIn(self.key, logs.getvalue())
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.logs = logs.getvalue()
        self.headers = headers
        return int(status.split()[0]), body

    def test_only_public_fields(self):
        status, body = self.call(data={"name": "Ada Vale", "email": "ada@example.org",
                                       "phone": "+12025550134", "title": "Support"})
        self.assertEqual(status, 200)
        self.assertIn(b"FN:Ada Vale\r\n", body)
        self.assertIn(b"EMAIL;TYPE=INTERNET:ada@example.org", body)
        self.assertEqual(set(json.loads(self.logs)), {"format", "status", "elapsed_ms"})
        _, metrics = self.call("/metrics", REQUEST_METHOD="GET")
        self.assertIn(b'humanize_card_requests_total{format="vcf",status="200"}', metrics)
        self.assertNotIn(b"ada@example.org", metrics)

    def test_non_latin(self):
        self.assertIn("نور حديد".encode(), self.call()[1])

    @unittest.skipUnless(card.have_pillow(), "Pillow required")
    def test_real_pdf(self):
        status, body = self.call("/v1/card.pdf")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"%PDF"))
        self.assertEqual(self.headers["Content-Type"], "application/pdf")

    def test_rejects_whole_identities_and_invalid_values(self):
        for contact in ({}, ["Ada"], {"name": {}}, {"name": "Ada", "accounts": {}},
                        {"name": "secret:name"}, {"name": "A\nB"}, {"name": "\ud800"},
                        {"name": "Ada", "website": "file:///dir"}, {"name": "A" * 101},
                        {"name": "Ana", "email": 7}, {"name": "Ada", "phone": "123"}):
            with self.subTest(contact=contact):
                self.assertEqual(self.call(data=contact)[0], 400)

    def test_body_protocol(self):
        for expected, args in [(401, {"HTTP_AUTHORIZATION": ""}), (415, {"CONTENT_TYPE": "text/plain"}),
                               (411, {"CONTENT_LENGTH": ""}), (413, {"CONTENT_LENGTH": "4097"}),
                               (400, {"CONTENT_LENGTH": "2"}), (404, {"PATH_INFO": "/api/identity"})]:
            self.assertEqual(self.call(**args)[0], expected)

    def test_rotation_and_fail_closed(self):
        self.file.write_text(secrets.token_hex(32))
        self.assertEqual(self.call()[0], 401)
        self.key = self.file.read_text()
        self.assertEqual(self.call()[0], 200)
        self.file.write_text("short")
        self.assertEqual(self.call()[0], 503)
        self.file.unlink()
        self.assertEqual(self.call("/ready", REQUEST_METHOD="GET")[0], 503)
        self.assertEqual(self.call("/live", REQUEST_METHOD="GET")[0], 200)

    def test_backpressure(self):
        with api._pdf:
            self.assertEqual(self.call("/v1/card.pdf")[0], 429)
            self.assertEqual(self.headers["Retry-After"], "1")
            self.assertEqual(self.call()[0], 200)

    def test_render_failure_is_redacted_and_slot_released(self):
        with patch.object(card, "pdf_bytes", side_effect=RuntimeError(self.key)):
            self.assertEqual(self.call("/v1/card.pdf"), (500, b"render failed\n"))
        self.assertTrue(api._pdf.acquire(blocking=False))
        api._pdf.release()
