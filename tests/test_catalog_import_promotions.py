"""Proposal contracts only. No network, tenant configuration or hotel-specific reader."""
import base64
from io import BytesIO
from itertools import permutations
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from app.services.catalog_import import ImportRequest, analyze

MODEL = 'app.services.catalog_import.call_openai_json_result'
WINDOWS = [dict(daysOfWeek=[1,2,3], startTime='16:00', endTime='18:00')]


def response(**payload):
    return SimpleNamespace(payload=payload, usage=SimpleNamespace(input_tokens=10, output_tokens=8))


def upload(name, data):
    if not isinstance(data,(str,bytes)):
        data = json.dumps(data)
    if isinstance(data,str):
        data = data.encode()
    return dict(name=name,content=base64.b64encode(data).decode())


def analyze_data(*files, kind='PRODUCT', **kwargs):
    return analyze(ImportRequest(requestId=uuid4(), catalogType=kind, files=files, **kwargs))


class CatalogImportPromotionTests(unittest.TestCase):
    @patch(MODEL, side_effect=AssertionError("Unexpected request"))
    def test_regular_and_sale_columns_do_not_overwrite_each_other(self, _):
        for base, offer in [('Precio original','Precio'),('Price','Sale Price'),
                            ('Precio','Precio de oferta'),('shop_price','shop_offer')]:
            with self.subTest(base=base,offer=offer):
                row, = analyze_data(upload('list.csv', f'Nombre;{base};{offer};Moneda\nPase;300;225;MXN'))['rows']
                self.assertEqual(row['price'],'300')
                self.assertEqual(row['offer'],dict(type='SPECIAL_PRICE',value=225))

    @patch(MODEL, side_effect=AssertionError("Unexpected request"))
    def test_percent_amount_and_schedule_are_explicit(self,_):
        source = upload('rates.csv','Nombre;Precio;Descuento (%);Nombre de la promoción;'
                        'Fecha de inicio de la promoción;Días oferta;Hora inicio oferta;Hora fin oferta\n'
                        'Tour;110;12,5;Temprano;2028-01-01;1,2,3;16:00;18:00')
        row, = analyze_data(source,kind='BOOKABLE_SERVICE')['rows']
        self.assertEqual(row['offer'],dict(type='PERCENT',value=12.5,name='Temprano',
                                            startDate='2028-01-01',windows=WINDOWS))
        row, = analyze_data(upload('bar.tsv','name\tprice\tDiscount Amount\tOffer Hours\n'
                                   'Tea\t50\t15\tAll day'))['rows']
        self.assertEqual(row['offer'],dict(type='AMOUNT',value=15,windows=[]))

    @patch(MODEL, side_effect=AssertionError("Unexpected request"))
    def test_excel_styled_percentage_goes_to_discounts(self,_):
        doc = BytesIO()
        with ZipFile(doc,'w') as z:
            z.writestr('xl/workbook.xml','<w xmlns:r="rid"><sheet name="rates" r:id="id"/></w>')
            z.writestr('xl/_rels/workbook.xml.rels','<r><n Id="id" Target="worksheets/s.xml"/></r>')
            z.writestr('xl/styles.xml','<s><cellXfs><xf numFmtId="0"/><xf numFmtId="10"/></cellXfs></s>')
            z.writestr('xl/worksheets/s.xml','<x><sheetData><row><c r="A1"><v>Name</v></c>'
                       '<c r="B1"><v>Price</v></c><c r="C1"><v>Discount</v></c></row>'
                       '<row><c r="A2"><v>Board</v></c><c r="B2"><v>120</v></c>'
                       '<c r="C2" s="1"><v>0.2</v></c></row></sheetData></x>')
        row, = analyze_data(upload('board.xlsx',doc.getvalue()),kind='RENTAL_EQUIPMENT')['rows']
        self.assertEqual(row['price'],'120')
        self.assertEqual(row['offer'],dict(type='PERCENT',value=20))

    @patch(MODEL, side_effect=AssertionError("Unexpected request"))
    def test_json_structured_offer_unknowns_and_nulls(self,_):
        explicit = dict(name='Tarde',type='PERCENT',value=20,startDate='2028-05-01',
                        endDate='2028-05-31',windows=WINDOWS)
        source=upload('services.json',[
            dict(name='Masaje',price=500,offer=explicit),dict(name='Sauna',price=100,offer=None),
            dict(name='Yoga',price=200,offer=''),dict(name='Facial',price=200,offer='15% OFF'),
            dict(name='Pase',price=200,offer=dict(type='AMOUNT',value=30,windows=[]))])
        a,b,c,d,e = analyze_data(source,kind='BOOKABLE_SERVICE')['rows']
        self.assertEqual(a['offer'],explicit)
        self.assertNotIn('offer',b)
        self.assertNotIn('offer',c)
        self.assertEqual(d['offer'],dict(type='PERCENT',value=15))
        self.assertEqual(e['offer'],dict(type='AMOUNT',value=30,windows=[]))

    @patch(MODEL, side_effect=AssertionError("Unexpected request"))
    def test_price_only_or_faq_never_implies_a_campaign(self,_):
        source = upload('price.csv','name,price\nPase,60')
        self.assertNotIn('offer', analyze_data(source)['rows'][0])
        source = upload('help.csv','Pregunta;Respuesta;Oferta\n¿Venden tours?;Sí, al 20%;20%')
        self.assertNotIn('offer',analyze_data(source,kind='FAQ')['rows'][0])

    @patch(MODEL,side_effect=AssertionError("Unexpected request"))
    def test_ambiguous_or_invalid_never_changes_regular_price(self,_):
        untyped = upload('item.json',[dict(name='Pase',price=80,offer=dict(value=30))])
        self.assertIsNone(analyze_data(untyped)['rows'][0]['offer']['type'])
        for field,value in [('Oferta','2x1'),('Discount','5'),('Offer','105%'),
                            ('Sale price','90'), ('Oferta','EUR 30'), ('Oferta','USD 40')]:
            with self.subTest(value=value):
                row,=analyze_data(upload('ambiguous.csv',f'name;price;currency;{field}\nBar;80;MXN;{value}'))['rows']
                self.assertIsNone(row['offer']['type'])
                self.assertIsNone(row['offer']['value'])
                self.assertTrue(row['offer']['issue'])
                self.assertEqual(row['price'],'80')

    @patch(MODEL,side_effect=AssertionError("Unexpected request"))
    def test_invalid_dates_and_windows_must_be_resolved(self,_):
        for attrs in [dict(startDate='2028-13-15'),dict(windows=[dict(WINDOWS[0],daysOfWeek=[8])]),
                      dict(startDate='2029-01-01',endDate='2028-12-31')]:
            with self.subTest(attrs=attrs):
                source=upload('s.json',[dict(name='Café',price=120,offer=dict(type='AMOUNT',value=20,**attrs))])
                row,=analyze_data(source)['rows']
                self.assertTrue(row['offer']['issue'])
                self.assertNotIn('windows',row['offer'])

    @patch(MODEL,side_effect=AssertionError("Unexpected request"))
    def test_multiple_sections_cannot_choose_an_offer_by_file_order(self,_):
        def section(value):
            return upload(f'sec-{value}.csv',f'Code;Name;Price;Sale price\nA;Pase;120;{value}')
        variants = (section(65),section(66),section(''))
        expected = None
        for files in permutations(variants):
            row,=analyze_data(*files)['rows']
            self.assertEqual('120',row['price'])
            self.assertIn('no coinciden',row['offer']['issue'])
            self.assertIsNone(row['offer']['type'])
            expected = expected or row['offer']
            self.assertEqual(expected, row['offer'])
        row,=analyze_data(section(65),section(65))['rows']
        self.assertEqual(row['offer'],dict(type='SPECIAL_PRICE',value=65))

    @patch('app.services.catalog_import.load_source',return_value=('browser',base64.b64encode(b'https://hotel.example/menu'),25))
    @patch('app.services.catalog_import.render_source')
    @patch(MODEL)
    def test_dynamic_optional_column_with_approved_map_and_two_channels(self,model,browser,_):
        req=ImportRequest(requestId=uuid4(),catalogType='FOOD_AND_BEVERAGE',urls=['https://hotel.example/menu'])
        dish=dict(label='Café',sku='CA',restaurant_price=80,restaurant_offer=None,
                  delivery_price=100,delivery_offer=70)
        browser.return_value=[dict(title='Bar',documents=[[dish]],text='Café 80')]
        fields = dict(name='label',code='sku',price='restaurant_price')
        model.return_value = response(maps=[dict(table='T1',fields=fields)])
        initial=analyze(req)
        self.assertNotIn('offer',initial['rows'][0])
        approved=initial['formats'][0]
        req.approvedMappings={approved['key']:approved['plan']}
        dish['restaurant_offer']=55
        for _ in range(2):
            data=analyze(req)
            row, = data['rows']
            self.assertTrue(data['formats'][0]['reused'])
            self.assertEqual(row['price'],'80')
            self.assertEqual(row['offer'],dict(type='SPECIAL_PRICE',value=55))
        self.assertEqual(model.call_count,1)
        self.assertNotIn('offer',approved['plan']['maps'][0]['fields'])

    @patch(MODEL)
    def test_nested_data_and_minor_units_correct_bad_price_mapping(self,model):
        doc=upload('nested.json',dict(services=[
            dict(title='Sailing',priceCents=50000,offer=dict(priceCents=37500,windows=WINDOWS))]))
        model.return_value = response(maps=[dict(table='T2',fields=dict(name='title',price='offer.priceCents'))])
        row, = analyze_data(doc,kind='BOOKABLE_SERVICE')['rows']
        self.assertEqual(row['price'],'500')
        self.assertEqual(row['offer'],dict(type='SPECIAL_PRICE',value=375,windows=WINDOWS))

    @patch(MODEL)
    def test_word_and_chat_context(self,model):
        doc = BytesIO()
        with ZipFile(doc,'w') as z:
            z.writestr('word/document.xml','<doc><p><t>Kayak 80, en oferta 60.</t></p></doc>')
        model.return_value=response(rows=[dict(name='Kayak',code='K',price=80,offer=dict(type='SPECIAL_PRICE',value=60))])
        row,=analyze_data(upload('rent.docx',doc.getvalue()),kind='RENTAL_EQUIPMENT')['rows']
        self.assertEqual(row['price'],'80')
        self.assertEqual(row['offer'],dict(type='SPECIAL_PRICE',value=60))
        self.assertIn('Nunca',model.call_args.args[0])
        self.assertIn('SPECIAL_PRICE',model.call_args.args[0])
        model.return_value=response(groups=[dict(codes='target',offer=dict(windows=[],startDate='2027-01-01'))])
        data=analyze_data(text='Todo el día desde el 1 de enero de 2027',kind='RENTAL_EQUIPMENT',
                          context=[dict(row,target=True),dict(code='J',target=False)])
        revised,=data['rows']
        self.assertEqual(revised['code'],'K')
        self.assertEqual(revised['offer'],dict(type='SPECIAL_PRICE',value=60,windows=[],startDate='2027-01-01'))
        self.assertFalse(revised['price'])
