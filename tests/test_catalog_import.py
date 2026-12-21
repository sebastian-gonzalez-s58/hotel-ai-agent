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


class DialogueTests(unittest.TestCase):
    daily = [dict(daysOfWeek=[1,2,3,4,5,6,7], startTime='09:00', endTime='18:00')]

    def chat(self, payload, kind='BOOKABLE_SERVICE', text='Usa estos datos', **kwargs):
        with patch('app.services.catalog_import.call_openai_json_result') as model:
            model.return_value = SimpleNamespace(payload=payload,
                usage=SimpleNamespace(input_tokens=5, output_tokens=10))
            data = analyze(ImportRequest(requestId=uuid4(), catalogType=kind, text=text, **kwargs))
            self.assertEqual(model.call_count, 1)
            self.prompt = model.call_args.args[0]
            return data

    def test_guidance_before_any_rows_for_each_catalog(self):
        for kind in ('BOOKABLE_SERVICE', 'FOOD_AND_BEVERAGE', 'FAQ', 'RENTAL_EQUIPMENT', 'PRODUCT', 'CHOICE_SET'):
            with self.subTest(kind=kind):
                guide = dict(title=kind, draft="Campos obligatorios según el hotel", optional="Categoría")
                data = self.chat(dict(intent='consulta', reply="Te puedo ayudar.", rows=[dict(name='Ejemplo')],
                                      policy={'pricesOnly':True}), kind, '¿Qué necesitas?', guide=guide)
                self.assertIn(guide['draft'], self.prompt)
                self.assertIn(guide['optional'], self.prompt)
                self.assertEqual(data['reply'], "Te puedo ayudar.")
                self.assertEqual(data['rows'], [])
                self.assertNotIn('policy', data)

    def test_shared_hours_and_exception_never_modify_existing_calendar(self):
        rows = [dict(name='Servicio '+str(i), code='C'+str(i), fresh=(i != 0)) for i in range(202)]
        early = [dict(self.daily[0], endTime='16:00')]
        data = self.chat(dict(bookingGroups=[
            dict(codes='all', excludeCodes=['C1'], weeklyWindows=self.daily, bufferAfterMinutes=15),
            dict(codes=['C1'], weeklyWindows=early)]), context=rows)
        by_code = {r['code']:r for r in data['rows']}
        self.assertEqual(201, len(by_code))
        self.assertNotIn('C0', by_code)
        self.assertEqual(by_code['C1']['weeklyWindows'], early)
        self.assertNotIn('bufferAfterMinutes', by_code['C1'])
        self.assertEqual(by_code['C201']['weeklyWindows'], self.daily)
        self.assertEqual(by_code['C201']['bufferAfterMinutes'],15)

    def test_unknown_exception_cannot_expand_scope(self):
        data = self.chat(dict(groups=[dict(codes='all', excludeCodes=['UNKNOWN'], weeklyWindows=self.daily)]),
                         context=[dict(code='A', name='Uno', fresh=True)])
        self.assertEqual(data['rows'], [])
        self.assertTrue(data['questions'])

    def test_new_rows_can_share_a_schedule_with_one_exception(self):
        early = [dict(self.daily[0], endTime='16:00')]
        data = self.chat(dict(rows=[dict(name='Taller'), dict(name='Práctica', code='P')],
                              groups=[dict(codes=['P'], weeklyWindows=early),
                                      dict(codes='all', weeklyWindows=self.daily)]))
        self.assertEqual(data['rows'][0]['weeklyWindows'], self.daily)
        self.assertEqual(data['rows'][1]['weeklyWindows'], early)

    def test_common_days_with_an_exception_without_a_ui_target(self):
        early = [dict(self.daily[0], endTime='16:00')]
        rows = [dict(code='AUTO-'+str(i), name=name, target=False, fresh=True, needs=['weeklyWindows'])
                for i,name in enumerate(('Masaje relajante','Masaje acuático','Facial'),1)]
        data = self.chat(dict(groups=[dict(codes=['AUTO-1'], weeklyWindows=self.daily),
                                      dict(codes=['AUTO-2'], weeklyWindows=early)]), context=rows,
                         pending='¿Qué días ofrecen ambos masajes?',
                         text='Todos los días de 9 a 6 de la tarde excepto el acuático, que termina a las 4 de la tarde.')
        self.assertIn('HEREDA los días', self.prompt)
        self.assertIn('¿Qué días ofrecen ambos masajes?', self.prompt)
        self.assertEqual({r['code']:r['weeklyWindows'] for r in data['rows']}, {'AUTO-1':self.daily,'AUTO-2':early})
        self.assertEqual([], data['questions'])

    def test_bulk_schedule_does_not_override_an_individual_correction(self):
        early = [dict(self.daily[0], endTime='16:00')]
        data = self.chat(dict(rows=[dict(code='B', weeklyWindows=early)], groups=[
            dict(codes='target', weeklyWindows=self.daily)]), context=[
            dict(code='A', target=True), dict(code='B', target=True), dict(code='C')])
        self.assertEqual({r['code']:r['weeklyWindows'] for r in data['rows']}, {'A':self.daily,'B':early})

    def test_pending_and_missing_bulk_replies_are_scoped(self):
        rows = [dict(code='A', target=True, needs=['price']), dict(code='B', needs=['available']),
                dict(code='C', needs=[])]
        for kind, key, value, result in [
            ('RENTAL_EQUIPMENT', 'duration', 45, '45'),
            ('FOOD_AND_BEVERAGE', 'alcohol', False, False),
            ('PRODUCT', 'price', 200, '200'),
            ('CHOICE_SET', 'available', True, True),
            ('FAQ', 'description', 'Abierto 24 horas', 'Abierto 24 horas'),
        ]:
            with self.subTest(kind=kind):
                data = self.chat(dict(groups=[{'codes':'target',key:value}]), kind, context=rows)
                self.assertEqual([(r['code'], r[key]) for r in data['rows']], [('A', result)])
        data = self.chat(dict(groups=[dict(codes='missing', status='inactivo')]), 'PRODUCT', context=rows)
        self.assertEqual([(r['code'],r['available']) for r in data['rows']], [('B',False)])

    def test_text_schedule_file_keeps_original_fields_even_without_code(self):
        body = 'Nombre;Horario semanal;Precio;Minutos después\nFacial;diario 9 a 18;200;10'
        data = self.chat(dict(rows=[dict(code='AUTO-1', price=1, weeklyWindows=self.daily)]),
            text='',files=[dict(name='spa.csv',content=base64.b64encode(body.encode()).decode())])
        self.assertIn('diario 9 a 18', self.prompt)
        self.assertEqual(data['rows'][0]['price'], '200')
        self.assertEqual(data['rows'][0]['weeklyWindows'], self.daily)
        self.assertEqual(data['rows'][0]['bufferAfterMinutes'], 10)

    def test_booking_groups_resolve_directory_locally(self):
        ident, role, room = str(uuid4()), str(uuid4()), str(uuid4())
        guide = dict(employees=[dict(id=ident,name='Nombre Privado')], roles=[dict(id=role,name='Guía')],
                     resources=[dict(id=room,name='Equipo individual')])
        context = [dict(name='Recorrido', code='EX', fresh=True, requirements=[dict(employeeIds=[ident])])]
        reqs = [dict(name='Persona',quantity=1,employeeNames=['Nombre privado'],roleNames=['Guía']),
                dict(name='Material',quantity=1,resourceNames=['Equipo individual'])]
        data = self.chat(dict(rows=[dict(code='EX', requirements=reqs)]), guide=guide, context=context)
        self.assertNotIn(ident, self.prompt)
        self.assertNotIn('Nombre Privado', self.prompt)
        groups = data['rows'][0]['requirements']
        self.assertEqual(groups[0]['employeeIds'], [ident])
        self.assertEqual(groups[0]['roleIds'], [role])
        self.assertEqual(groups[1]['resourceIds'], [room])

    def test_ambiguous_names_invalid_identifiers_and_windows_ask_again(self):
        guide = dict(employees=[dict(id=str(uuid4()),name='Juan') for _ in range(2)])
        bad_windows = [dict(self.daily[0],daysOfWeek=[0])]
        for query in (dict(employeeNames=['Juan']), dict(employeeIds=[str(uuid4())])):
            data = self.chat(dict(rows=[dict(name='Servicio',requirements=[dict(name='Persona',quantity=1,**query)],
                                            weeklyWindows=bad_windows)]),guide=guide)
            self.assertEqual(len(data['questions']), 2)
            self.assertNotIn('weeklyWindows', data['rows'][0])
            self.assertNotIn('requirements', data['rows'][0])

    def test_followup_preserves_explicit_false_and_rejects_unrelated_code(self):
        data = self.chat(dict(rows=[dict(code='A', available=False, description='Sí, con aviso.'),
                                    dict(code='B', name='No corresponde')]),
                         'FAQ', context=[dict(code='A', name='¿Pueden ayudar?')])
        self.assertEqual(len(data['rows']),1)
        self.assertEqual(data['rows'][0]['description'], 'Sí, con aviso.')
        self.assertIs(data['rows'][0]['available'],False)
        self.assertTrue(data['questions'])
