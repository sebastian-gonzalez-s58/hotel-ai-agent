"""Item-level classification, independent of operator intent and import transport."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import Mock

from app.services.catalog_filter import classes_for, evidence


class ItemEvidenceTests(TestCase):
    def test_information_and_vouchers_are_not_physical_by_default(self):
        for name in ('Access code','Vale presente','Bon cadeau','Código de canje'):
            self.assertEqual(evidence(dict(name=name)), 'UNKNOWN')
        self.assertEqual(evidence(dict(name='Natación',description='Consulta los requisitos')), 'UNKNOWN')
        self.assertEqual(evidence(dict(name='Dinner',description='Reservations for two')), 'SERVICE')
        self.assertEqual(evidence(dict(name='Sombrero del tour')), 'PRODUCT')

    def test_category_cannot_stand_in_for_item_evidence(self):
        cases = [
            dict(name="Primavera",category="Tienda"),
            dict(name="Fresh Start",category="Massages"),
            dict(name="Primavera",category="Clases"),
            dict(name="Niebla",category="Retail"),
            dict(name="Rotación",category="Salón de belleza"),
        ]
        for row in cases:
            with self.subTest(row=row):
                self.assertIsNone(evidence(row))

    def test_scope_not_inferred_from_incidental_weight_volume_or_other_supplies(self):
        cases = [
            ("Taller de fragancias", "Incluye frasco de 30 ml para llevar."),
            ("Excursión al bosque", "Se recomienda llevar repelente y botella de 1 litro."),
            ("Alquiler de bici", "Capacidad máxima 90 kg."),
            ("Paseo fotográfico", "Incluye 1 botella de agua y 200 g de fruta."),
            ("Dégustation", "La réservation comprend trois verres de 90 ml."),
            ("Baking class", "Take home a 250 g loaf."),
            ("Afternoon tea tasting", "Four cups of 100 ml each."),
        ]
        for name, desc in cases:
            with self.subTest(name=name):
                self.assertEqual(evidence(dict(name=name,description=desc,category="Tienda")), "SERVICE")

    def test_goods_named_after_an_activity_are_not_a_booking(self):
        for name in ("Aceite para masaje", "Vela de masaje", "Massage chair",
                     "Massage oil 75 ml", "Haircut scissors", "Perfume herbal"):
            with self.subTest(name=name):
                self.assertEqual(evidence(dict(name=name,category="Masajes")), "PRODUCT")

    def test_wait_time_or_usage_instructions_do_not_reserve_a_time_slot(self):
        cases = [
            ("Sopa fría","Tiempo de preparación 30 min"),
            ("Desayuno continental","Entrega en 45 minutos"),
            ("Infrared mask","Apply for 15 minutes and rinse"),
            ("Pedido exprés 20 minutos",""),
            ("Infusión","Dejar reposar 5 minutos"),
        ]
        for name, desc in cases:
            with self.subTest(name=name):
                self.assertNotEqual(evidence(dict(name=name, description=desc)), "SERVICE")

    def test_hybrid_advertisement_and_conflicting_items_require_review(self):
        rows = [
            dict(name="Kit de viaje + masaje facial"),
            dict(name="Massage and body lotion bundle"),
            dict(name="Masaje corporal más crema hidratante"),
            dict(name="Botella de perfume",duration=30),
            dict(name="Servicio premium",description="25% de descuento en tratamientos."),
            dict(name="Descuento en masajes",description="Todos los días de 12 a 14 horas."),
            dict(name="Tour cancellation policy"),
            dict(name="Gift card",description="Includes a 45 minute consultation."),
            dict(name="Clase de pintura",itemType="Producto"),
        ]
        model = Mock(side_effect=AssertionError)
        result = classes_for([dict(r,code=str(i)) for i,r in enumerate(rows)],model)
        self.assertEqual({k for k,v in result.items() if v!="UNKNOWN"},set())
        model.assert_not_called()

    def test_non_latin_script_and_mixed_results_fall_back_to_the_original_text(self):
        model = Mock(return_value={"products":[1],"services":[2]})
        rows = [dict(code="A",name="香水",description="手工制作"),
                dict(code="B",name="託児サービス",description="予約制")]
        self.assertEqual(classes_for(rows,model),{"A":"PRODUCT","B":"SERVICE"})
        sample = model.call_args.args[1]['filas']
        self.assertEqual("香水",sample[0][1])
        self.assertEqual("予約制",sample[1][-1])
        self.assertEqual(evidence(dict(name="瑜伽",duration=30)), "SERVICE")
        self.assertEqual(evidence(dict(name="紅茶",itemType="Product")), "PRODUCT")

    def test_explicit_classification_survives_subsequent_requests(self):
        self.assertEqual(evidence(dict(name="Masaje con kit",classification="PRODUCT")), "PRODUCT")
        self.assertEqual(evidence(dict(name="Kit artesanal",classification="SERVICE")), "SERVICE")

    def test_duration_options_inline_and_flat_carry_the_same_evidence(self):
        base = dict(code="C", name="Sunlight", category="Other")
        opt = dict(group="Duración",name="45 min")
        self.assertEqual(evidence(dict(base,options=[opt])),"SERVICE")
        self.assertIsNone(evidence(dict(base,options=[dict(group="Entrega",name="45 minutos")])))
        flat = [base,dict(code="C",group="Duración",option="45 min")]
        previous = deepcopy(flat)
        self.assertEqual(classes_for(flat),{"C":"SERVICE"})
        self.assertEqual(classes_for(flat[::-1]),{"C":"SERVICE"})
        self.assertEqual(flat, previous)

    def test_unknown_rows_use_a_single_compact_request(self):
        rows = [dict(code=f"C{i}",name="ソフト"+str(i),category="製品",description="x"*1000+"例")
                for i in range(500)]
        model = Mock(return_value={"products":[1,500],"services":[200]})
        result = classes_for(rows,model)
        self.assertEqual(len(result),500)
        self.assertEqual(result["C499"],"PRODUCT")
        self.assertEqual(result["C199"],"SERVICE")
        self.assertEqual(result["C12"],"UNKNOWN")
        self.assertEqual(model.call_count,1)
        sample = model.call_args.args[1]
        self.assertTrue(sample["filas"][-1][-1].endswith("例"))
        self.assertLess(len(json.dumps(sample,ensure_ascii=False,separators=(',',':'))),60000)
