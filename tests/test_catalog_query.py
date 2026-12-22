"""Local predicate evaluation and separation of read-only requests from catalog edits."""
from unittest import TestCase
from unittest.mock import Mock
from app.services import catalog_query as q
from uuid import uuid4
from tests.test_catalog_filter import uploaded
from app.services.catalog_import import analyze, ImportRequest


class QueryTests(TestCase):
    def test_ranges_units_and_order(self):
        rows=[dict(code=c,price=p,duration=d) for c,p,d in (
            ('Z','19.99',60), ('B',20,90), ('A',20,91), ('J',20000,15), ('Y',20001,120))]
        for text,codes in [
            ('Deja sólo los que cuestan menos de 20 pesos.', ['Z']),
            ('Solo citas de por lo menos una hora y máximo 90 minutos.', ['Z','B']),
            ('Solo los dos productos más baratos, sin cambiarles el precio.', ['Z','A']),
            ('Solo artículos de más de 20,000 pesos.', ['Y']),
            ('Precios entre 19,99 y 20, incluyendo ambos límites.', ['Z','B','A']),
            ('Keep only services under 1.5 hours.', ['Z','J']),
        ]:
            with self.subTest(text=text):
                plan,question = q.translate(text,rows,[],Mock(side_effect=AssertionError))
                self.assertFalse(question)
                self.assertIsNotNone(plan)
                hit,_ = q.evaluate(plan, rows, 'GENERIC')
                self.assertEqual(hit['codes'],codes)
        plan=q.literal_query('¿Cuántos artículos hay por menos de 20? Solo dime el número, sin cambiar la selección.')
        self.assertEqual(q.evaluate(plan,rows,'GENERIC'),(None,'1 artículo cumple el criterio.'))

    def test_three_valued_nested_rules_and_current_selection(self):
        rows=[dict(code='A',category='RÍO',available=True),
              dict(code='B',category='Bosque',available=False),
              dict(code='C',category='Bosque',price=23,available=True,excluded=True),
              dict(code='D',category='Pradera',available=True)]
        rule={'action':'ONLY','current':True,'where':[
            {'not':['available','eq',False]},
            {'any':[['category','eq','rio'],{'all':[['price','lt',25],['category','eq','Bosque']]}]}]}
        self.assertEqual(q.evaluate(rule,rows,'OTHER')[0],dict(action='ONLY',codes=['A'],uncertainCodes=[]))
        rule['current']=False
        self.assertEqual(q.evaluate(rule,rows,'OTHER')[0]['codes'],['A','C'])
        rule['where']=[{'not':['price','gt',21]}]
        self.assertEqual(q.evaluate(rule,rows,'OTHER')[0]['uncertainCodes'],['A','B','D'])

    def test_category_exceptions_resolve_unambiguous_titles_or_codes(self):
        rows=[dict(code=c,category='Actividades',name=n) for c,n in (
            ('U1','Ruta de observación'),('U2','Paseo al manglar'),('U3','Clase de pintura'))]
        for text in ['Deja solo las actividades excepto la de pintura y el paseo.',
                     'Only the category Actividades except U2 and U3.']:
            plan,_=q.translate(text,rows,[],Mock(side_effect=AssertionError))
            self.assertEqual(q.evaluate(plan,rows,'RENTAL_EQUIPMENT')[0]['codes'],['U1'])
        self.assertIsNone(q.category_exceptions('Solo Actividades excepto Paseo y U9',rows))

    def test_promotion_and_variants_present_even_on_excluded_rows(self):
        rows=[dict(code='X',excluded=True,hasPromotion=True,options=[
                  {'name':'Gránde','kind':'variant'},{'name':'Extra','kind':'extra'}]),
              dict(code='Y',hasPromotion=False,options=[])]
        rule=dict(action='INCLUDE',where=[['promotion','eq',True],['option','contains','grande'],
                                          ['variants','gte',1]])
        self.assertEqual(q.evaluate(rule,rows,'FOOD_AND_BEVERAGE')[0]['codes'],['X'])

    def test_bad_conditions_and_untrusted_plans(self):
        for where in ([],[['price','gt','NaN']],[['price','gt',True]],[['available','eq','true']],
                      [['category','contains','']], [['name','regex','x']], [{'any':[]}]):
            with self.assertRaises(ValueError):
                q.evaluate(dict(action='ONLY',where=where),[],'FAQ')
        with self.assertRaises(ValueError):
            q.evaluate(dict(action='ONLY',where=[['name','eq','x']],policy={}),[],'FAQ')
        self.assertFalse(q.intent('Actualiza solo los precios'))
        self.assertFalse(q.intent('Cambia el precio de todos a 35'))
        self.assertTrue(q.intent('Solo los tres más baratos, sin cambiarles el precio'))
        self.assertTrue(q.intent('Omite las filas cuya descripción termina en MARCADOR-0'))
        self.assertTrue(q.intent('Solo las categorías activas'))

    def test_filter_upload_and_followup_cannot_include_wrong_type(self):
        source = uploaded("Código,Nombre,Precio,Tipo\nR1,Equipo,17,Producto\nR2,Excursión,12,Servicio\n")
        for catalog,expected in [('BOOKABLE_SERVICE','R2'),('PRODUCT','R1')]:
            req=ImportRequest(requestId=uuid4(),catalogType=catalog,files=[source],text="Solo artículos de menos de 25")
            result=analyze(req)
            self.assertEqual(result['filter']['codes'],[expected])
            self.assertEqual(len(result['rows']),2)
            rows=[dict(r,classification=r['itemType']) for r in result['rows']]
            req=ImportRequest(requestId=uuid4(),catalogType=catalog,context=rows,text="Solo artículos de menos de 25")
            self.assertEqual(analyze(req)['filter'],result['filter'])
            req.text='Solo los más caros'
            self.assertNotIn('filter',analyze(req))
            req=ImportRequest(requestId=uuid4(),catalogType=catalog,files=[source],text=req.text)
            self.assertEqual(analyze(req)['filter']['codes'],[])

    def test_ambiguous_and_followup(self):
        model=Mock(side_effect=AssertionError)
        self.assertFalse(q.clarify('Solo los cuatro recorridos privados más baratos'))
        self.assertFalse(q.clarify('Show the five cheapest'))
        self.assertEqual(q.translate('Solo los más baratos',[],[],model),(None,q.PRICE_QUESTION))
        clarified=q.followup('Hasta 300',[q.PRICE_QUESTION])
        self.assertEqual(q.translate(clarified,[],[],model)[0]['where'],[['price','lte','300']])
        self.assertEqual(q.followup('300',[q.PRICE_QUESTION]),'300')
        self.assertEqual(q.followup('Hasta 300',[]),'Hasta 300')
        self.assertTrue(q.help_request('¿Cómo hago para filtrar mis artículos?'))
