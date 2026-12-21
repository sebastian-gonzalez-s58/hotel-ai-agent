import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.catalog_job import run
from app.services.catalog_import import ImportRequest, analyze


class CatalogJobTests(unittest.TestCase):
    @patch("app.catalog_job.settings")
    @patch("app.catalog_job.httpx.Client")
    @patch("app.catalog_job.analyze")
    def test_authenticated_job(self, reader, client, settings):
        ticket = uuid4()
        settings.chatbotinn_api_base_url = "https://backend.example"
        settings.chatbotinn_api_internal_token = "internal"
        post = client.return_value.__enter__.return_value.post
        post.return_value.json.return_value = dict(
            requestId=str(ticket), catalogType="FOOD_AND_BEVERAGE", urls=["https://example.org/"])
        reader.return_value = {"rows": []}
        run(ticket)
        self.assertEqual("Bearer internal",client.call_args.kwargs["headers"]["Authorization"])
        self.assertTrue(reader.call_args.kwargs["one_off"])
        self.assertEqual(2,post.call_count)
        self.assertEqual("https://backend.example/api/agent/catalog-jobs/"+str(ticket)+"/claim",
                         post.call_args_list[0].args[0])
        self.assertEqual({"rows":[]},post.call_args.kwargs["json"])
        reader.reset_mock()
        post.return_value.json.return_value["requestId"] = str(uuid4())
        run(ticket)
        reader.assert_not_called()
        self.assertIn("error",post.call_args.kwargs["json"])

    @patch.dict(os.environ, {"CATALOG_BROWSER_JOB_ONLY":"true"})
    @patch("app.services.catalog_import.render_source")
    @patch("app.services.catalog_import.load_source",return_value=("browser","",1))
    def test_agent_cannot_launch_browser(self, load, render):
        req = ImportRequest(requestId=uuid4(),catalogType="FAQ",urls=["https://example.org/"])
        with self.assertRaisesRegex(ValueError,"trabajo temporal"):
            analyze(req)
        render.assert_not_called()
