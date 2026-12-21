import base64
import os
import socket
import unittest
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.services.catalog_import import ImportRequest, analyze
from app.services.catalog_urls import extract_html, fetch, load_source, public_addresses, public_parts, sheet_export


def request(*urls, files=None):
    return ImportRequest(requestId=uuid4(),catalogType="FOOD_AND_BEVERAGE",urls=list(urls),files=files or [])


class URLTests(unittest.TestCase):
    def test_google_tab(self):
        self.assertEqual("https://docs.google.com/spreadsheets/d/ABC/export?format=csv&gid=49",
                         sheet_export("https://docs.google.com/spreadsheets/d/ABC/edit?usp=sharing#gid=49"))
        self.assertTrue(sheet_export("https://docs.google.com/spreadsheets/d/e/abc/pubhtml?gid=1").endswith("/pub?output=csv&single=true&gid=1"))

    def test_non_public(self):
        for url in ["file:///tmp/menu","http://public.example","https://user@hotel.example","https://example.org:8080","https://localhost","https://foo.internal","https://hotel.example\\x","https://[::1]"]:
            with self.assertRaises(ValueError):
                public_parts(url)
        for ip in ["10.0.0.1","127.0.0.1","169.254.169.254","100.64.0.2","::1","::ffff:127.0.0.1","fd00::1","fe80::2","224.0.0.1"]:
            with patch("socket.getaddrinfo", return_value=[(socket.AF_INET,1,0,"",("8.8.8.8",443)),(socket.AF_INET,1,0,"",(ip,443))]):
                with self.assertRaises(ValueError):
                    public_addresses("hotel.example")

    @patch("app.services.catalog_urls.PublicConnection")
    def test_redirect_and_size(self,client):
        response=client.return_value.getresponse.return_value.__enter__.return_value
        response.status=302
        response.getheader.return_value="http://localhost/"
        with self.assertRaises(ValueError):
            fetch("https://hotel.example/",100)
        self.assertEqual(1,client.call_count)
        response.status=200
        response.getheader.return_value="identity"
        response.length=301
        with self.assertRaisesRegex(ValueError,"3 MB"):
            fetch("https://hotel.example/menu",300)
        response.length=None
        response.headers=Message()
        response.headers["Content-Type"]="text/csv; charset=utf-8"
        response.read.return_value=b"name,price\nCoffee,85"
        self.assertEqual("csv",fetch("https://hotel.example/menu",300)[0])

    def test_web_text_only(self):
        data=extract_html(b"<head>ignore</head><script>ignore</script><div>Caf&eacute; con leche $60</div><footer>ignore</footer>",None)
        self.assertEqual("Café con leche $60",data.decode())
        for html in [b"<script>foo</script>",b"Enable JavaScript",b"<form><input type=password></form>"]:
            with self.assertRaises(ValueError):
                extract_html(html,None)

    def test_pdf(self):
        from pypdf import PdfWriter
        from pypdf.generic import NameObject,DecodedStreamObject,DictionaryObject
        writer=PdfWriter()
        page=writer.add_blank_page(width=300,height=300)
        font=DictionaryObject({NameObject("/Type"):NameObject("/Font"),NameObject("/Subtype"):NameObject("/Type1"),NameObject("/BaseFont"):NameObject("/Helvetica")})
        page[NameObject("/Resources")]=DictionaryObject({NameObject("/Font"):DictionaryObject({NameObject("/F1"):font})})
        content=DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 20 20 Td (Coco 45 MXN) Tj ET")
        page[NameObject("/Contents")]=content
        output=BytesIO()
        writer.write(output)
        ext,data,size=load_source(pdf=base64.b64encode(output.getvalue()).decode())
        self.assertEqual(ext,"txt")
        self.assertIn(b"Coco 45 MXN",base64.b64decode(data))
        self.assertEqual(size,len(output.getvalue()))

    @patch("app.services.catalog_import.load_source")
    def test_files_plus_url(self,loader):
        data=b"code,name,price\nI1,Cafe,30"
        loader.return_value=("csv",base64.b64encode(data).decode(),len(data))
        row,=analyze(request("https://hotel.example/menu.csv",files=[{"name":"menu.csv","content":base64.b64encode(data).decode()}]))["rows"]
        self.assertEqual([0,1],[s["file"] for s in row["sources"]])
        self.assertEqual("30",row["price"])

    @patch("app.services.catalog_import.call_openai_json_result")
    @patch("app.services.catalog_import.load_source")
    def test_html_review_and_provenance(self,loader,model):
        loader.return_value=("txt",base64.b64encode(b"cafe a 60 pesos").decode(),16)
        model.return_value=SimpleNamespace(payload={"rows":[{"name":"Cafe","price":"60"}]},usage=SimpleNamespace(input_tokens=5,output_tokens=10))
        row,=analyze(request("https://hotel.example/menu?private=123"))["rows"]
        self.assertEqual(0,row["sources"][0]["file"])
        self.assertTrue(row["warnings"])
        self.assertNotIn("private",str(model.call_args))

class DynamicTests(unittest.TestCase):
    @patch("app.services.catalog_import.render_source")
    @patch("app.services.catalog_import.load_source")
    def test_rendered_sections_and_price_adjustments(self,loader,browser):
        from app.services.catalog_browser import allowed_host
        url="https://hotel.example/"
        self.assertTrue(allowed_host("hotel.example","menu.hotel.example"))
        self.assertFalse(allowed_host("hotel.example","hotel.example.invalid"))
        loader.return_value=("browser",base64.b64encode(url.encode()).decode(),127)
        product=dict(id=91,name="Café",local_price=50,currency="MX$",active=1,aggregates=[7],
                     variations=[dict(type="Tamaño",name="Chico",price=55,active=1),
                                 dict(type="Tamaño",name="Grande",price=80,active=1)])
        documents=[[dict(name="Bebidas",items=[product])],[dict(id=7,type="standard",name="Leche",local_price=12)]]
        browser.return_value=[dict(title=title,documents=documents,text="Café de la casa") for title in ("Almuerzo","Cena")]
        schema={"maps":[{"table":"T2","fields":{"name":"name","category":"../name","code":"id","price":"local_price"},
                 "options":[{"table":"T3","kind":"variant","mode":"total","fields":{"name":"name","price":"price","group":"type"}},
                            {"table":"T4","kind":"extra","mode":"delta","from":"aggregates","to":"id","fields":{"name":"name","price":"local_price"}}]}]}
        with patch("app.services.catalog_import.call_openai_json_result") as model:
            model.return_value=SimpleNamespace(payload=schema,usage=SimpleNamespace(input_tokens=50,output_tokens=10))
            doc=analyze(request(url))
            self.assertEqual(1,model.call_count)
        row,=doc['rows']
        self.assertEqual('55',row['price'])
        self.assertEqual(['0','25','12'],[o['extra'] for o in row['options']])
        self.assertEqual(['variant','variant','extra'],[o['kind'] for o in row['options']])
        self.assertEqual([0,1],[s['file'] for s in row['sources']])
        self.assertTrue(doc['files'][1].endswith("Cena"))

    @patch("app.services.catalog_import.call_openai_json_result")
    @patch("app.services.catalog_import.render_source")
    @patch("app.services.catalog_import.load_source")
    def test_rendered_text_goes_to_model(self,loader,browser,model):
        url="https://hotel.example/"
        loader.return_value=("browser",base64.b64encode(url.encode()).decode(),221)
        browser.return_value=[dict(title="Menú",text="Café a 55 pesos")]
        model.return_value=SimpleNamespace(payload={"rows":[{"name":"Café","price":55}]},usage=SimpleNamespace(input_tokens=4,output_tokens=3))
        row,=analyze(request(url))['rows']
        self.assertTrue(row["warnings"])
        self.assertIn("Café a 55 pesos",model.call_args.args[0])

    @patch("app.services.catalog_urls.public_get")
    def test_use_browser_only_when_needed(self,get):
        headers=Message()
        headers["Content-Type"]="text/html"
        url="https://hotel.example/"
        get.return_value=(url,b"<script>showMenu()</script><main></main>",headers)
        self.assertEqual("browser",fetch(url,2000)[0])
        get.return_value=(url,b"<h2>Menu de la casa</h2>",headers)
        self.assertEqual("txt",fetch(url,2000)[0])

    @patch("app.services.catalog_urls.public_get")
    def test_render_even_when_initial_page_has_prices(self, get):
        headers=Message()
        headers["Content-Type"]="text/html"
        url="https://activities.example/packages"
        get.return_value=(url,b"<section>Excursions from $250 </section>"*15 + b'<script src="/app.js"></script>',headers)
        self.assertEqual("browser",fetch(url,2000)[0])

    def test_recognize_data_without_matching_host_or_api_path(self):
        from app.services.catalog_mapping import Collections, MappingError
        schema={"maps":[{"table":"T3","fields":{"name":"name","category":"../name","price":"price"}}]}
        data={"categories":[{"name":"Spa","products":[{"id":91,"name":"Facial","price":450,"currency":"USD"}]}]}
        tables=Collections()
        tables.add(0,[data],"Book a facial for $450")
        row,=tables.apply(schema)[0]
        self.assertEqual(("Facial","Spa","450"),(row["name"],row["category"],row["price"]))
        tables.add(1,[data],"Room service breakfast")
        with self.assertRaises(MappingError):
            tables.apply(schema)

    @unittest.skipUnless(os.environ.get("CATALOG_BROWSER_TEST")=="1","Requires local Playwright Firefox")
    @patch("app.services.catalog_browser.public_get")
    def test_render_unrelated_sites_without_external_network(self,get):
        from app.services.catalog_browser import Reader
        root="https://spa.example/"
        pages={
            root: ("text/html",b'<body>From $200<script src="https://cdn.example/app.js"></script>'),
            "https://cdn.example/app.js": ("application/javascript",
                b"setTimeout(async()=>{document.body.innerText=(await (await fetch('/data')).json()).label},800)"),
            root+"data": ("application/json",b'{"label":"Facial 80 min $520"}'),
            root+"lazy": ("text/html",b'<div style="height:1400px">Activities</div>'
                b"<script>addEventListener('scroll',()=>document.querySelector('div').innerText='Canoe tour $300')</script>"),
        }
        def serve(url,limit):
            mime,content=pages[url]
            headers=Message()
            headers["Content-Type"]=mime
            return url,content,headers
        get.side_effect=serve
        for path,expected in [("", "Facial 80 min $520"), ("lazy","Canoe tour $300")]:
            section,=Reader(root+path).read()
            self.assertIn(expected,section["text"])
