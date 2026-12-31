import base64
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

from app import document_job as worker
from app.services import document_ingestion as ingest
from app.services.document_extract import _word


def deadline():
    return time.monotonic() + 80


class DocumentJobTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.path = self.tmp / "source"

    @patch.object(worker, "PublicConnection")
    def test_only_signed_storage_never_follows_redirects(self, connect):
        for url in [
            "https://127.0.0.1/file", "https://bucket.wasabisys.com.example/file?X-Amz-Signature=x",
            "https://s3.wasabisys.com/document", "http://s3.wasabisys.com/file?X-Amz-Signature=x",
            "https://s3.wasabisys.com@host.example/file?X-Amz-Signature=x",
        ]:
            with self.assertRaises(ingest.DocumentError):
                worker._download(url, self.path)
        connect.assert_not_called()
        response = connect.return_value.getresponse.return_value.__enter__.return_value
        response.status = 302
        with self.assertRaises(ingest.DocumentError):
            worker._download("https://s3.example.wasabisys.com/file?X-Amz-Signature=x", self.path)
        self.assertEqual(connect.call_count, 1)
        response.read.assert_not_called()
        self.assertNotIn("Authorization", connect.return_value.request.call_args.kwargs["headers"])

    @patch.object(worker, "PublicConnection")
    def test_bound_streamed_download(self, connect):
        response = connect.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.length = None
        response.read.side_effect = [b"abc", b"def", b""]
        with patch.object(worker, "MAX_BYTES", 5), self.assertRaisesRegex(ingest.DocumentError, "50 MB"):
            worker._download("https://s3.wasabisys.com/doc?X-Amz-Signature=a", self.path)

    @patch.object(worker, "settings")
    @patch.object(worker.httpx, "Client")
    @patch.object(worker, "_process")
    def test_failure_only_reported_to_issuing_backend(self, process, client, settings):
        ticket = uuid4()
        settings.chatbotinn_api_base_url = "https://backend.example"
        settings.chatbotinn_api_internal_token = "private"
        process.side_effect = ValueError("Do not expose signed link, contents or credentials")
        post = client.return_value.__enter__.return_value.post
        post.return_value.status_code = 200
        self.assertEqual(worker.run(ticket), "error")
        self.assertFalse(client.call_args.kwargs["follow_redirects"])
        self.assertEqual("Bearer private", client.call_args.kwargs["headers"]["Authorization"])
        self.assertEqual([call.args[0] for call in post.call_args_list], [
            f"https://backend.example/api/agent/document-jobs/{ticket}/claim",
            f"https://backend.example/api/agent/document-jobs/{ticket}/result",
        ])
        self.assertNotIn("credentials", post.call_args.kwargs["json"]["error"])

    def test_docx_rows_and_explicit_page_break(self):
        buf = io.BytesIO()
        with ZipFile(buf, "w") as z:
            z.writestr("word/document.xml", """<doc xmlns:w="test"><w:tr>
            <w:tc><w:p><w:t>Tiempo</w:t></w:p></w:tc>
            <w:tc><w:p><w:t>2 horas</w:t></w:p></w:tc>
            </w:tr><w:br w:type="page"/><w:t>Final</w:t></doc>""")
        buf.seek(0)
        self.assertEqual("Tiempo | 2 horas\n\fFinal", _word(buf))

    def test_scanned_pdf_rendered_without_native_text(self):
        from PIL import Image
        image = Image.new("RGB", (125, 150), "white")
        image.save(self.path, "PDF", save_all=True, append_images=[image])
        self.assertEqual(worker._kind(self.path, "A.pdf"), "pdf")
        result = ingest._reader(self.tmp, "pdf", 1, deadline())
        self.assertEqual(result["pages"], 2)
        for num, item in enumerate(result["items"], 1):
            self.assertEqual(num, item["page"])
            self.assertFalse(item["text"])
            self.assertEqual("JPEG", Image.open(io.BytesIO(base64.b64decode(item["image"]))).format)
            header = Image.open(io.BytesIO(base64.b64decode(item["header"])))
            self.assertLessEqual(header.width, 1800)
            self.assertLessEqual(header.height, 440)

    def test_tables_preserve_column_scope_and_printed_ranges(self):
        parts = [
            ingest.PageSection(text="Sessions", columns=["", "Early", "Late"],
                               rows=[["Basic", "08:30", "16:00"], ["Plus", "", "16:00"]]),
            ingest.PageSection(text="Office", columns=["Day", "Hours"],
                               rows=[["Monday", "09:00–18:00"]]),
            ingest.PageSection(text="Closed on holidays.", columns=[], rows=[]),
        ]
        warnings = []
        self.assertEqual(ingest._transcript(parts, warnings), (
            "Sessions\nBasic | Early 08:30 | Late 16:00\nPlus | Late 16:00\n"
            "Office\nDay Monday | Hours 09:00–18:00\nClosed on holidays."
        ))
        self.assertFalse(warnings)

    def test_uncertain_table_alignment_does_not_create_claims(self):
        part = ingest.PageSection(text="Prices", columns=["", "Base", "Additional"],
                                  rows=[["A", "$80"], ["B", "$60", "$5"]])
        warnings = []
        self.assertEqual(ingest._transcript([part], warnings), "Prices\nB | Base $60 | Additional $5")
        self.assertIn("desalineadas", warnings[0])

    @patch.object(ingest, "get_openai_client")
    @patch.object(ingest, "embed_texts")
    def test_page_boundaries_and_language_preserved(self, embed, client):
        self.path.write_text("Opening hours\n" + "Our hours are from 9 AM until 5 PM.\n" * 140
                             + "\fClosed on bank holidays.", encoding="utf8")
        embed.side_effect = lambda rows, **kw: ([[0.01] * 512 for _ in rows], {"inputTokens": 100})
        result = ingest.ingest(self.tmp, "txt", {"language": "en-US"}, deadline(), Mock())
        chunks = result["chunks"]
        self.assertGreater(len(chunks), 2)
        self.assertTrue(all(c["page"] == 1 and c["title"] == "Opening hours" for c in chunks[:-1]))
        self.assertTrue(all(c["language"] == "en" and len(c["text"]) <= 2800 for c in chunks))
        self.assertEqual(chunks[-1]["page"], 2)
        self.assertEqual(chunks[-1]["text"], "Closed on bank holidays.")
        self.assertEqual(result["usage"]["embeddingTokens"], 100)
        client.return_value.responses.create.assert_not_called()

    def test_vision_warnings_are_visible_on_page_and_job(self):
        client = Mock()
        response = SimpleNamespace(output_text="""{"title":"Lünch Nº2",
            "sections":[{"text":"Open from noon.", "columns":[], "rows":[]}],
            "language":"en","incomplete_tables":false,"warnings":["Confirma el horario de cierre."]}""", usage=None)
        client.with_options.return_value.responses.create.return_value = response
        mocked = {"pages": 1, "items": [{"page": 1, "image": "xyz", "header":"abc", "text": ""}]}
        with patch.object(ingest, "get_openai_client", return_value=client), \
                patch.object(ingest, "_reader", return_value=mocked), \
                patch.object(ingest, "embed_texts", return_value=([[.01] * 512], {})):
            result = ingest.ingest(self.tmp, "pdf", {"language": "auto"}, deadline(), Mock())
        chunk, = result["chunks"]
        self.assertEqual(chunk["title"], "Lünch Nº2")
        self.assertEqual(chunk["text"], "Open from noon.")
        self.assertEqual(chunk["language"], "en")
        self.assertIn(chunk["warnings"][0], result["warnings"][0])
        create = client.with_options.return_value.responses.create
        create.assert_called_once()
        opts = create.call_args.kwargs
        self.assertEqual([c["image_url"].split(",")[1] for c in opts["input"][0]["content"]
                          if c["type"] == "input_image"], ["xyz", "abc"])
        self.assertFalse(opts["store"])
        self.assertNotIn("tools", opts)

    def test_visual_reread_recovers_misaligned_blocks_and_accounts_for_both_calls(self):
        client = Mock()
        create = client.with_options.return_value.responses.create
        create.side_effect = [
            SimpleNamespace(output_text="""{"title":"Gym","language":"en","incomplete_tables":false,
                "sections":[{"text":"Bring towels.","columns":["Early","Late"],
                             "rows":[["Standard","08:15","16:00"],["VIP","09:00","16:00"]]},
                            {"text":"Members only.","columns":["Entry"],"rows":[["$120","$8"]]}],
                "warnings":["Revisar el nombre."]}""", usage={"input_tokens":40,"output_tokens":8}),
            SimpleNamespace(output_text="""{"lines":["Standard | Early 08:15 | Late 16:00",
                "VIP | Early 09:00 | Late 16:00","Entry $120 (1-4 people)","Extra guest $8"],
                "warnings":["Confirmar el aforo."]}""", usage={"input_tokens":24,"output_tokens":6}),
        ]
        page = {"page": 7, "image":"xyz", "header":"abc", "text":""}
        n, title, text, lang, warnings, usage = ingest._read_page(page, client, self.tmp, "auto", deadline())
        self.assertEqual((n, title, lang), (7, "Gym", "en"))
        self.assertEqual(text, ("Bring towels.\nMembers only.\nStandard | Early 08:15 | Late 16:00\n"
                                "VIP | Early 09:00 | Late 16:00\nEntry $120 (1-4 people)\nExtra guest $8"))
        self.assertEqual(warnings, ["Revisar el nombre.", "Confirmar el aforo."])
        self.assertEqual((usage["inputTokens"], usage["outputTokens"], usage["totalTokens"]), (64, 14, 78))
        self.assertEqual((usage["tableRetries"], usage["tableRecoveries"]), (1, 1))
        self.assertEqual(create.call_count, 2)
        first, second = [c.kwargs for c in create.call_args_list]
        self.assertNotEqual(first["text"], second["text"])
        self.assertFalse(second["store"])
        self.assertNotIn("tools", second)
        self.assertNotIn("Bring towels", str(second["input"]))
        self.assertEqual([i["image_url"].split(",")[1] for i in second["input"][0]["content"]
                          if i["type"] == "input_image"], ["xyz"])

    def test_incomplete_even_if_rectangular_and_failed_repairs_keep_primary_evidence(self):
        first = SimpleNamespace(output_text="""{"title":"Sauna","language":"es","incomplete_tables":true,
            "sections":[{"text":"Trae toalla.","columns":["Precio"],"rows":[["$100"]]},
                        {"text":"","columns":["Incluye"],"rows":[["Sandalias"]]}],
            "warnings":[]}""", usage={"input_tokens":5})
        for reply,expected in [
            (RuntimeError("unavailable"), 5),
            (SimpleNamespace(output_text="{", usage={"input_tokens":3}), 8),
            (SimpleNamespace(output_text='{"lines":["Precio $80"],"warnings":[]}',
                             usage={"input_tokens":3}), 8),
            (SimpleNamespace(output_text='{"lines":["Precio $100"],"warnings":[]}',
                             usage={"input_tokens":3}), 8),
        ]:
            with self.subTest(reply=reply):
                client = Mock()
                create = client.with_options.return_value.responses.create
                create.side_effect = [first,reply]
                page = {"page": 3, "image":"xyz", "text":"backup"}
                _,_,text,_,warnings,usage = ingest._read_page(page, client, self.tmp, "auto", deadline())
                self.assertEqual(text, "Trae toalla.\nPrecio $100\nIncluye Sandalias")
                self.assertIn("incompleta", warnings[0])
                self.assertEqual(usage["inputTokens"], expected)
                self.assertEqual(usage["tableRetries"], 1)
                self.assertFalse(usage["tableRecoveries"])
                self.assertEqual(create.call_count,2)

    @patch.object(ingest, "_reader", return_value={"text": "Noche, 25 MXN"})
    @patch.object(ingest, "_visual", side_effect=RuntimeError("model unavailable"))
    def test_ocr_fallback_always_marked(self, visual, reader):
        page = {"page": 4, "image": "AQ==", "text": ""}
        n, title, text, lang, warnings, _ = ingest._read_page(page, Mock(), self.tmp, "es", deadline())
        self.assertEqual((n, text, lang), (4, "Noche, 25 MXN", "es"))
        self.assertIn("manualmente", warnings[0])
        self.assertEqual(reader.call_args.args[1], "ocr")

    def test_rejects_empty_or_oversize_documents(self):
        for text in ["", "a" * 700_001, "test\f" * 80]:
            self.path.write_text(text, encoding="utf8")
            with patch.object(ingest, "get_openai_client"), self.assertRaises(ingest.DocumentError):
                ingest.ingest(self.tmp, "txt", {}, deadline(), Mock())
