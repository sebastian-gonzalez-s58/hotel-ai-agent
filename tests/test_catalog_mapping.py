import base64
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.services.catalog_import import ImportRequest, analyze
from app.services.catalog_mapping import Collections, MappingError


class SchemaTests(unittest.TestCase):
    def test_upload_unfamiliar_columns_currency_and_sampling(self):
        rows=[{"ref":str(i),"intitule":"Facial "+str(i),"tarif":{"centimes":12550,"devise":"EUR"},
               "temps":45,"access_token":"example-private"} for i in range(250)]
        doc=json.dumps({"data":{"prestations":rows}}).encode()
        req=ImportRequest(requestId=uuid4(),catalogType="BOOKABLE_SERVICE",
                          files=[dict(name="spa.json",content=base64.b64encode(doc).decode())])
        fields={"code":"ref","name":"intitule","price":"tarif.centimes","currency":"tarif.devise","duration":"temps"}
        with patch("app.services.catalog_import.call_openai_json_result") as model:
            model.return_value=SimpleNamespace(payload={"maps":[dict(table="T2",fields=fields)]},
                                              usage=SimpleNamespace(input_tokens=40,output_tokens=10))
            result=analyze(req)
            prompt=model.call_args.args[0]
            self.assertNotIn("Facial 249",prompt)
            self.assertNotIn("example-private",prompt)
            self.assertEqual(1,model.call_count)
        self.assertEqual(len(result["rows"]),250)
        last=result["rows"][-1]
        self.assertEqual(("Facial 249","125.5","EUR","45"),(last["name"],last["price"],last["currency"],last["duration"]))

    def test_untrusted_path_cannot_supply_values_or_calculations(self):
        tables=Collections()
        tables.add(0,[[{"titulo":"Coffee","cost":45}]])
        for price in ("cost * 2","__class__",100,["cost"]):
            with self.assertRaises(MappingError):
                tables.apply({"maps":[{"table":"T1","fields":{"name":"titulo","price":price}}]})
        row,=tables.apply({"maps":[{"table":"T1","fields":{"name":"titulo","price":"cost"},"minor":True}]})[0]
        self.assertEqual("45",row["price"])

    def test_nested_faq_parent_heading(self):
        tables=Collections()
        tables.add(0,[{"capitulos":[{"titulo":"Lobby","consultas":[{"duda":"Salida","solucion":"12 PM"}]}]}])
        fields={"name":"duda","category":"../titulo","description":"solucion"}
        row,=tables.apply({"maps":[{"table":"T3","fields":fields}]})[0]
        self.assertEqual(("Lobby","Salida","12 PM"),(row["category"],row["name"],row["description"]))

    def test_missing_extras_cannot_be_borrowed_from_another_section(self):
        tables=Collections()
        for src,ref in [(0,2),(1,3)]:
            tables.add(src,[[{"product":"Ice tea","toppings":[2]}],[{"reference":ref,"flavor":"Lime","delta":5}]])
        opt={"table":"T2","from":"toppings","to":"reference","fields":{"name":"flavor","price":"delta"},
             "kind":"extra","mode":"delta"}
        with self.assertRaises(MappingError):
            tables.apply({"maps":[{"table":"T1","fields":{"name":"product"},"options":[opt]}]})

    def test_parent_bound_variants_and_multiple_levels(self):
        tables=Collections()
        tables.add(0,[{"entries":[{"title":"Tea","groups":[{"label":"Size","choices":[
            {"label":"Small","amount":10},{"label":"Large","amount":15}]}]},
            {"title":"Juice","groups":[{"label":"Size","choices":[{"label":"Large","amount":15}]}]}]}])
        opt={"table":"T4","fields":{"name":"label","group":"../label","price":"amount"},
             "kind":"variant","mode":"total"}
        tea,juice=tables.apply({"maps":[{"table":"T2","fields":{"name":"title"},"options":[opt]}]})[0]
        self.assertEqual(["0","5"],[o["extra"] for o in tea["options"]])
        self.assertEqual(["Size"],[o["group"] for o in juice["options"]])
        self.assertEqual("15",juice["price"])

    def test_foreign_key_category_and_unknown_values(self):
        tables=Collections()
        tables.add(0,[{"offers":[{"caption":"Tour","familyKey":9},{"caption":"Yoga","familyKey":8}],
                       "families":[{"slug":9,"label":"Outdoors"}]}])
        spec={"table":"T2","fields":{"name":"caption"},
              "categoryLookup":{"table":"T3","from":"familyKey","to":"slug","label":"label"}}
        tour,yoga=tables.apply({"maps":[spec]})[0]
        self.assertEqual("Outdoors",tour["category"])
        self.assertTrue(yoga["sourceWarnings"])

    def test_web_metadata_not_sent_to_mapper(self):
        tables=Collections()
        tables.add(0,[[{"sku":"T1","label":"Massage"}], [{"account":"unrelated","secret":"123"}]],"Massage 500")
        self.assertNotIn("unrelated",str(tables.sample()))
        self.assertNotIn("123",str(tables.sample()))
