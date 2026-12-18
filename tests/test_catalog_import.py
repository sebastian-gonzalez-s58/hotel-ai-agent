import base64
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile
from app.services.catalog_import import ImportRequest,analyze


def run(*files, text=''):
    uploads=[{'name':name,'content':base64.b64encode(data if isinstance(data,bytes) else data.encode()).decode()}
             for name,data in files]
    return analyze(ImportRequest(requestId=uuid4(),catalogType="FOOD_AND_BEVERAGE",files=uploads,text=text))


class ImportTests(unittest.TestCase):
    def test_duplicate_conflicts_and_supplements(self):
        rows=run(('a.csv','Código;Nombre;Precio (MX$);Variantes\nI1;Helado;15;2\nI2;Helado;10;'),
                 ('b.json','[{"code":"I1","name":"Helado","precio":12,"variants":2}]'),
                 ('c.csv','code,option,extra\nI1,Mango,0\nI1,Coco,5'))['rows']
        self.assertEqual(2,len(rows))
        self.assertEqual(4,len(rows[0]['sources']))
        self.assertTrue(rows[0]['warnings'])
        self.assertEqual('5',rows[0]['options'][1]['extra'])

    def test_formula_file_is_not_evaluated(self):
        doc=BytesIO()
        with ZipFile(doc,'w') as z:
            z.writestr('xl/workbook.xml','<w xmlns:r="rid"><sheet name="data" r:id="id"/></w>')
            z.writestr('xl/_rels/workbook.xml.rels','<r><n Id="id" Target="worksheets/s.xml"/></r>')
            z.writestr('xl/worksheets/s.xml','<x><sheetData><row><c r="A1"><f>SUM()</f></c></row></sheetData></x>')
        with self.assertRaisesRegex(ValueError,'fórmulas'):
            run(('a.xlsx',doc.getvalue()))

    @patch('app.services.catalog_import.call_openai_json_result')
    def test_free_text_is_staged(self,model):
        model.return_value=SimpleNamespace(payload={'rows':[{'name':'Café','price':65}],'questions':['¿Moneda?']},
                                           usage=SimpleNamespace(input_tokens=5,output_tokens=10))
        data=run(text='Café 65')
        self.assertEqual('65',data['rows'][0]['price'])
        self.assertEqual(['¿Moneda?'],data['questions'])
        self.assertTrue(data['rows'][0]['inferred'])
        self.assertEqual(10,data['usage']['output'])

    @patch('app.services.catalog_import.call_openai_json_result')
    def test_chat_turn_keeps_target_and_limits_policy(self, model):
        model.return_value = SimpleNamespace(
            payload={'rows': [{'code':'A1', 'duration':45}], 'reply':'Son 45 minutos.',
                     'policy':{'options':'merge', 'publish':True,'pricesOnly':'true'}},
            usage=SimpleNamespace(input_tokens=5,output_tokens=10))
        data = analyze(ImportRequest(requestId=uuid4(), catalogType='BOOKABLE_SERVICE',
                       text='45', context=[{'code':'A1','name':'Masaje'}],
                       history=['Tú · Solo el masaje'],pending='¿Cuántos minutos dura A1?'))
        self.assertIn('¿Cuántos minutos dura A1?', model.call_args.args[0])
        self.assertIn('Solo el masaje', model.call_args.args[0])
        self.assertEqual('45',data['rows'][0]['duration'])
        self.assertEqual({'options':'merge'},data['policy'])
        self.assertEqual('Son 45 minutos.',data['reply'])
