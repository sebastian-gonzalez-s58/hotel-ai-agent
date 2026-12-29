import base64
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from app.catalog_job import outcome
from app.services import catalog_browser as browser
from app.services.catalog_import import ImportRequest, analyze


class BrowserErrors(unittest.TestCase):
    def test_early_failure_is_a_service_issue_and_does_not_leak_details(self):
        reader = browser.Reader("https://example.org/")
        for error in (RuntimeError("Executable doesn't exist at /very/private/path"),
                      ModuleNotFoundError("playwright"), TimeoutError("driver"), ValueError("config")):
            with patch.object(reader, "_read", side_effect=error), self.assertRaises(ValueError) as raised:
                reader.read()
            self.assertEqual(str(raised.exception), browser.UNAVAILABLE)
            self.assertEqual(outcome({"error": str(raised.exception)}), "browser_unavailable")

    def test_page_failures_hide_signed_urls(self):
        reader = browser.Reader("https://example.org/")
        reader.ready = True
        for exc, text in [(RuntimeError, browser.PAGE_FAILED), (TimeoutError, browser.PAGE_TIMEOUT)]:
            with patch.object(reader, "_read", side_effect=exc("url?secret=123")), self.assertRaises(ValueError) as raised:
                reader.read()
            self.assertEqual(str(raised.exception), text)

    def test_document_denied_is_not_a_broken_script(self):
        reader = browser.Reader("https://example.org/")
        reader.ready = True
        req = Mock()
        req.request.method = "GET"
        req.request.url = reader.url
        req.request.frame.parent_frame = None
        with patch.object(browser, "public_get", side_effect=ValueError("HTTP 403")):
            req.request.resource_type = "script"
            reader.serve(req)
            self.assertIsNone(reader.document_error)
            req.request.resource_type = "document"
            reader.serve(req)
        with patch.object(reader, "_read", side_effect=RuntimeError("blocked")), self.assertRaises(ValueError) as raised:
            reader.read()
        self.assertEqual(str(raised.exception), browser.ACCESS_REQUIRED)

    @patch("app.services.catalog_import.render_source", side_effect=ValueError(browser.UNAVAILABLE))
    @patch("app.services.catalog_import.load_source")
    def test_import_identifies_the_source_without_printing_the_link(self, fetch, render):
        url = "https://example.org/menu?secret=123"
        fetch.return_value = ("browser", base64.b64encode(url.encode()).decode(), 20)
        req = ImportRequest(requestId=uuid4(), catalogType="FOOD_AND_BEVERAGE", urls=[url])
        with self.assertRaises(ValueError) as raised:
            analyze(req, one_off=True)
        self.assertEqual(str(raised.exception), "Enlace 1: " + browser.UNAVAILABLE)
        self.assertEqual(outcome({"error": str(raised.exception)}), "browser_unavailable")
        self.assertEqual(outcome({"rows": []}), "analyzed")
        self.assertEqual(outcome({"error": "arbitrary content"}), "source_error")
        self.assertEqual(outcome({"error": "Enlace 1: Google solicita acceso. Adjunta el archivo aquí o usa un enlace que abra sin iniciar sesión."}), "access_required")
