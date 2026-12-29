"""Google file links, tested with local fixtures and no network or real documents."""
import base64
from email.message import Message
from io import BytesIO
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from app.services.catalog_files import unpack
from app.services.catalog_import import Upload
from app.services.catalog_urls import fetch, sheet_export


FILE = "https://drive.google.com/file/d/Ab-C_123/view?usp=sharing"
DOC = "https://docs.google.com/document/d/Ab-C_123/edit"
SHEET = "https://docs.google.com/spreadsheets/d/Ab-C_123/edit"


def response(data=b"", mime="text/html", *, status=200, location=None, filename=None):
    headers = Message()
    headers["Content-Type"] = mime
    if location:
        headers["Location"] = location
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    r = MagicMock(status=status, length=len(data), headers=headers)
    r.getheader.side_effect = headers.get
    r.read.return_value = data
    r.__enter__.return_value = r
    return r


class GoogleLinkTests(unittest.TestCase):
    def test_drive_urls_preserve_only_id_and_resource_key(self):
        for path in ("file/d/Ab-C_123/view", "file/u/0/d/Ab-C_123/preview",
                     "open?id=Ab-C_123", "uc?export=download&id=Ab-C_123"):
            url = "https://drive.google.com/" + path + ("&" if "?" in path else "?")
            self.assertEqual(
                "https://drive.google.com/uc?export=download&id=Ab-C_123&resourcekey=0-k_1",
                sheet_export(url + "authuser=1&usp=sharing&resourcekey=0-k_1&confirm=1"))

    def test_edit_links_resolve_to_exports(self):
        self.assertEqual("https://docs.google.com/document/d/Ab-C_123/export?format=docx&resourcekey=0-key",
                         sheet_export(DOC.replace("/d/", "/u/1/d/") + "?resourcekey=0-key#heading=h"))
        self.assertEqual("https://docs.google.com/spreadsheets/d/Ab-C_123/export?format=csv&gid=5&resourcekey=0-key",
                         sheet_export(SHEET.replace("/d/", "/u/0/d/") + "?resourcekey=0-key#gid=5"))
        self.assertTrue(sheet_export(SHEET + "?gid=0#gid=7").endswith("&gid=0"))
        self.assertTrue(sheet_export(SHEET.replace("/d/", "/d/e/") + "?gid=23").endswith(
            "/pub?output=csv&single=true&gid=23"))

    @patch("app.services.catalog_urls.PublicConnection")
    def test_folder_bad_ids_and_unsupported_links_never_fetch(self, connection):
        for url, message in (
            ("https://drive.google.com/drive/u/1/folders/XYZ", "carpeta"),
            ("https://drive.google.com/folderview?id=XYZ", "carpeta"),
            ("https://drive.google.com/open?id=bad%26next%3D1", "archivo"),
            ("https://docs.google.com/forms/d/ABC/edit", "Google Docs"),
            (SHEET + "#gid=x", "pestaña"),
            (DOC + "?resourcekey=0-bad%26more%3D1", "enlace"),
            ("https://staff@drive.google.com/open?id=ABC", "HTTPS"),
            ("http://drive.google.com/open?id=ABC", "HTTPS"),
        ):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, message):
                fetch(url, 4096)
        connection.assert_not_called()

    @patch("app.services.catalog_urls.PublicConnection")
    def test_drive_redirect_downloads_only_public_file(self, connection):
        pdf = b"%PDF-1.7\n"
        connection.return_value.getresponse.side_effect = [
            response(status=302, location="https://drive.usercontent.google.com/download?id=X"),
            response(pdf, "application/octet-stream"),
        ]
        self.assertEqual(("pdf", pdf, len(pdf)), fetch(FILE, 4096))
        self.assertEqual(["drive.google.com", "drive.usercontent.google.com"],
                         [r.args[0] for r in connection.call_args_list])
        for call in connection.return_value.request.call_args_list:
            self.assertEqual("GET", call.args[0])
            self.assertEqual({"User-Agent", "Accept-Encoding"}, set(call.kwargs["headers"]))

    @patch("app.services.catalog_urls.PublicConnection")
    def test_docs_export_is_readable_by_existing_docx_parser(self, connection):
        buffer = BytesIO()
        with ZipFile(buffer, "w") as z:
            z.writestr("word/document.xml", "<document><p><t>Masaje 600</t></p></document>")
        connection.return_value.getresponse.return_value = response(buffer.getvalue(), "application/octet-stream")
        ext, data, size = fetch(DOC, 4096)
        self.assertEqual(("docx", len(buffer.getvalue())), (ext, size))
        self.assertEqual("Masaje 600", unpack(Upload(name="menu.docx", content=base64.b64encode(data).decode())))

    @patch("app.services.catalog_urls.PublicConnection")
    def test_tabular_files_keep_format(self, connection):
        connection.return_value.getresponse.side_effect = [
            response(b"PK\x03\x04", "application/octet-stream", filename="Menu del spa.XLSX"),
            response(b"name,price\nTea,45", "text/plain"),
        ]
        self.assertEqual("xlsx", fetch(FILE, 4096)[0])
        self.assertEqual("csv", fetch(SHEET + "#gid=88", 4096)[0])

    @patch("app.services.catalog_urls.PublicConnection")
    def test_google_redirects_apply_checks_at_each_hop(self, connection):
        for url, msg in (("https://accounts.google.com/ServiceLogin", "solicita acceso"),
                         ("https://drive.google.com.evil.example/file", "fuera"),
                         ("http://docs.google.com/document/d/X/edit", "HTTPS"),
                         ("https://127.0.0.1/menu", "fuera")):
            connection.reset_mock()
            connection.return_value.getresponse.return_value = response(status=302, location=url)
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, msg):
                fetch(FILE, 4096)
            self.assertEqual(1, connection.call_count)

    @patch("app.services.catalog_urls.PublicConnection")
    def test_viewer_and_login_are_never_catalogs(self, connection):
        for source in (DOC, FILE, SHEET):
            for reply, msg in (
                (response(status=401), "solicita acceso"),
                (response(status=403), "solicita acceso"),
                (response(status=404), "no encontró"),
                (response(b'<script></script><input type="password">'), "solicita acceso"),
                (response(b"<html><script></script>Google Drive</html>"), "vista previa"),
                (response(b"<!DOCTYPE html><body>Drive</body>", "text/plain"), "vista previa"),
                (response(b"bytes", "application/zip"), "no compatible"),
                (response(b"x" * 31, "text/csv"), "3 MB"),
            ):
                connection.return_value.getresponse.return_value = reply
                with self.subTest(source=source, msg=msg), self.assertRaisesRegex(ValueError, msg):
                    fetch(source, 30 if msg == "3 MB" else 4096)

    def test_unrelated_https_links_are_not_rewritten(self):
        for host in ("hotel.example", "docs.google.com.example", "drive.google.com.example"):
            url = f"https://{host}/file/d/a/view?menu=1#food"
            self.assertEqual(url, sheet_export(url))
