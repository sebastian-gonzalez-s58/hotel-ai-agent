import base64
import json
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace
from uuid import uuid4
from app.services.catalog_import import analyze, ImportRequest


class FaqDraftTests(TestCase):
    def setUp(self):
        parts = [{"title":"Spa", "page":5, "text":"Circuito privado $200 MXN de lunes a viernes."}]
        self.req = ImportRequest(requestId=uuid4(), catalogType="FAQ", documentFaqDraft=True,
            files=[{"name":"Guía.txt","content":base64.b64encode(json.dumps(parts).encode()).decode()}])
        self.valid = dict(source=1, question="¿Cuánto cuesta el circuito privado?",
                          answer="De lunes a viernes cuesta $200 MXN.",
                          quote=parts[0]["text"])
    def test_no_non_faq_sources(self):
        for changes in (dict(catalogType="ORDER"),dict(context=[{}]),dict(files=[])):
            with self.assertRaises(ValueError):
                analyze(self.req.model_copy(update=changes))

    @patch("app.services.catalog_import.call_openai_json_result")
    def test_discards_product_names_missing_citations_and_unquoted_prices(self, model):
        model.return_value = SimpleNamespace(usage=SimpleNamespace(input_tokens=1,output_tokens=2),
            payload={"rows":[dict(self.valid, question="Circuito"),dict(self.valid,answer="$100 MXN"),
                             dict(self.valid,quote="Oferta"),dict(self.valid,source=3)]})
        with self.assertRaises(ValueError):
            analyze(self.req)
        model.return_value.payload["rows"].extend([self.valid,self.valid])
        model.return_value.payload["questions"]=["¿La tarifa cambia el fin de semana?"]
        result = analyze(self.req)
        row, = result["rows"]
        self.assertEqual(row["sources"][0]["row"],5)
        self.assertEqual(row["name"],self.valid["question"])
        self.assertEqual(row["description"],self.valid["answer"])
        self.assertEqual(len(result["questions"]),1)
        self.assertNotIn("approved",row)
