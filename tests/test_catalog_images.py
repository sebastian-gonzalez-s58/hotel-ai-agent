import base64
import json
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import settings
from app.main import app
from app.services.catalog_images import download_image, image_url, item_photos, optimize
from app.services.catalog_import import ImportRequest, analyze
from app.services.catalog_urls import fetch, public_get

SITE = 'https://example.org/catalog/'
PHOTO = SITE + 'water.jpg'


def upload(name, data):
    return dict(name=name, content=base64.b64encode(data).decode())


def request(kind='PRODUCT', **kw):
    return ImportRequest(requestId=uuid4(), catalogType=kind, **kw)


def response(payload):
    return SimpleNamespace(payload=payload, usage=SimpleNamespace(input_tokens=0, output_tokens=0))


class CatalogPhotos(TestCase):
    def test_csv_and_xlsx_url_columns(self):
        archive = BytesIO()
        with ZipFile(archive, 'w') as z:
            z.writestr('xl/workbook.xml', '<workbook><sheet xmlns:r="x" name="Stock" r:id="a"/></workbook>')
            z.writestr('xl/_rels/workbook.xml.rels', '<r><rel Id="a" Target="worksheets/stock.xml"/></r>')
            z.writestr('xl/worksheets/stock.xml', '<sheet><sheetData><row><c><v>Nombre</v></c>'
                       '<c><v>URL de la foto</v></c></row><row><c><v>Agua</v></c>'
                       f'<c><v>{PHOTO}</v></c></row></sheetData></sheet>')
        csv = upload('answer.csv', f'Pregunta,Respuesta,Imagen\n¿Dónde?,Alberca,{PHOTO}'.encode())
        for kind, file in (('FAQ', csv), ('PRODUCT', upload('stock.xlsx', archive.getvalue()))):
            row, = analyze(request(kind, files=[file]))['rows']
            self.assertEqual(PHOTO, row['imageUrl'])
            self.assertNotIn('imageUrls', row)

    def test_flat_json_and_conflicting_sources(self):
        doc = json.dumps([{'sku':'X1', 'name':'Tour', 'image':{'contentUrl':PHOTO},
                           'photos':[{'path':PHOTO}, {'url':SITE + 'second.png'}]}]).encode()
        a = upload('tour.json', doc)
        b = upload('prices.csv', f'Name,SKU,Photo\nTour,X1,{SITE}other.jpg'.encode())
        row, = analyze(request('RENTAL_EQUIPMENT', files=[a]))['rows']
        self.assertEqual([PHOTO, SITE+'second.png'], row['imageUrls'])
        for files in ([a, b], [b, a]):
            conflict, = analyze(request(files=files))['rows']
            self.assertNotIn('imageUrl', conflict)
            self.assertNotIn('imageUrls', conflict)
            self.assertTrue(any('fotos' in w for w in conflict['warnings']))

    @patch('app.services.catalog_import.call_openai_json_result')
    @patch('app.services.catalog_import.render_source')
    @patch('app.services.catalog_import.load_source')
    def test_nested_dynamic_and_cached_mapping(self, loader, render, model):
        loader.return_value=('browser',base64.b64encode(SITE.encode()),100)
        doc=[{'name':'Wellness','image':SITE+'banner.png','services':[
            {'id':7,'name':'Massage','minutes':60,'image':'water.jpg',
             'images':[{'path':PHOTO},{'path':'/two.webp'}]},
            {'id':8,'name':'Facial','minutes':30,'images':[{'path':'/facial.webp'}]},
            {'id':9,'name':'Yoga','minutes':90}
        ]}]
        render.return_value=[dict(title='Spa',url=SITE,text='Massage Facial Yoga',documents=[doc])]
        model.return_value=response({'maps':[{'table':'T2','fields':{'code':'id','name':'name','duration':'minutes'}}]})
        req=request('BOOKABLE_SERVICE',urls=[SITE])
        initial=analyze(req)
        fmt,=initial['formats']
        req.approvedMappings={fmt['key']:fmt['plan']}
        repeated=analyze(req)
        self.assertEqual(1,model.call_count)
        self.assertNotIn(PHOTO,model.call_args.args[0])
        for data in (initial,repeated):
            massage,facial,yoga=data['rows']
            self.assertEqual(('I7',PHOTO), (massage['code'],massage['imageUrl']))
            self.assertEqual([PHOTO,'https://example.org/two.webp'],massage['imageUrls'])
            self.assertEqual('https://example.org/facial.webp',facial['imageUrl'])
            self.assertNotIn('imageUrl',yoga)

    @patch('app.services.catalog_import.call_openai_json_result')
    @patch('app.services.catalog_import.load_source')
    @patch('app.services.catalog_urls.public_get')
    def test_html_requires_exact_unique_match_and_model_cannot_supply_photos(self,get,loader,model):
        headers=Message()
        headers['Content-Type']='text/html'
        html=(b'<h1>Welcome to our menu</h1>Water 10 Coffee 20 Tea 30'
              b'<img alt="Water" data-src="water.jpg"><img alt="Tea" src="tea.jpg">'
              b'<img alt="Tea" src="other.jpg">')
        get.return_value=(SITE,html,headers)
        ext,data,size=fetch(SITE,3000)
        loader.return_value=(ext,base64.b64encode(data),size)
        model.return_value=response({'rows':[{'name':'Water'},{'name':'Coffee','imageUrl':PHOTO,
                                              '_photos':[PHOTO]},{'name':'Tea'}]})
        water,coffee,tea=analyze(request(urls=[SITE]))['rows']
        self.assertEqual(PHOTO,water['imageUrl'])
        self.assertNotIn('imageUrl',coffee)
        self.assertNotIn('imageUrl',tea)

    def test_album_order_omissions_and_size_limit(self):
        urls=[SITE+str(i)+'.jpg' for i in range(10)]
        result=item_photos({'images':[{'url':u, 'primary':i==4} for i,u in enumerate(urls)]})
        self.assertEqual([urls[4],*urls[:4],*urls[5:8]], result)
        self.assertEqual([], item_photos({'logo':PHOTO, 'category':{'image':PHOTO}, 'link':PHOTO}))
        for url in ('data:image/png;base64,ff','https://localhost/a','https://127.0.0.1/x',
                    'https://example.org/a?X-Amz-Signature=fake','https://example.org/a?auth=fake',
                    'http://example.org/a','https://a:b@example.org/a','https://example.org/a.svg',
                    'https://example.org/'+'a'*2048):
            self.assertIsNone(image_url(url))
        self.assertEqual(PHOTO+'?w=400',image_url(PHOTO+'?w=400#hi'))

    @patch('app.services.catalog_urls.PublicConnection')
    def test_redirect_rechecks_url(self, connection):
        res=connection.return_value.getresponse.return_value.__enter__.return_value
        res.status=302
        res.getheader.return_value=SITE+'second?token=fake'
        with self.assertRaises(ValueError):
            public_get(PHOTO,4096,validate_url=image_url)
        self.assertEqual(1,connection.call_count)

    def test_binary_limits_and_reencode(self):
        raw=BytesIO()
        img=Image.new('RGB',(1700,850),(55,127,69))
        img.save(raw,'JPEG',comment=b'test-metadata')
        out=optimize(raw.getvalue())
        self.assertNotIn(b'test-metadata',out)
        with Image.open(BytesIO(out)) as decoded:
            self.assertEqual(('WEBP',(1280,640)), (decoded.format, decoded.size))
        with patch('app.services.catalog_images.MAX_PIXELS',100):
            with self.assertRaises(ValueError):
                optimize(raw.getvalue())
        with self.assertRaises(OSError):
            optimize(b'<svg></svg>')
        with self.assertRaises(ValueError):
            download_image('file:///not-an-image')

    @patch('app.main.download_image')
    @patch.object(settings,'agent_internal_token','image-test')
    def test_bearer_protection_and_binary_response(self, download):
        api=TestClient(app)
        path='/internal/v2/catalog/image'
        body={'url':PHOTO}
        headers={'Authorization':'Bearer image-test'}
        self.assertEqual(401,api.post(path,json=body).status_code)
        download.assert_not_called()
        download.return_value=b'webp'
        res=api.post(path,json=body,headers=headers)
        self.assertEqual((200,'image/webp',b'webp'), (res.status_code,res.headers['content-type'],res.content))
        download.side_effect=ValueError(PHOTO)
        failure=api.post(path,json=body,headers=headers)
        self.assertEqual(422,failure.status_code)
        self.assertNotIn(PHOTO,failure.text)
        download.side_effect=BlockingIOError()
        self.assertEqual(503,api.post(path,json=body,headers=headers).status_code)
