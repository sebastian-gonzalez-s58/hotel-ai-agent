import base64
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.services.catalog_import import ImportRequest, analyze
from app.services.catalog_mapping import Collections, MappingError


class SchemaTests(unittest.TestCase):
    def test_nested_variants_and_independent_additions_are_bound_to_their_owners(self):
        for ids in ("aggregates", "agregados", "additions"):
            tables=Collections()
            tables.add(0,[{"items":[
                {"name":"Visit","rate":70,ids:[23],"variants":[{"id":23,"name":"Morning","price":70}]},
                {"name":"Tour","rate":90,"variants":[{"id":23,"name":"Evening","price":90}]}]},
                [{"id":23,"name":"Camera","rate":20}]])
            for incorrect in (False,True):
                opts=[{"table":"T3","kind":"extra","mode":"total","from":ids,"to":"id",
                       "fields":{"name":"name","price":"price"}}]
                if incorrect:
                    opts.append({"table":"T4","kind":"extra","mode":"total","fields":{"name":"name","price":"rate"}})
                plan={"maps":[{"table":"T2","fields":{"name":"name","price":"rate"},"options":opts}]}
                visit,tour=tables.apply(plan)[0]
                self.assertEqual([("Morning","variant","0"),("Camera","extra","20")],
                                 [(o["name"],o["kind"],o["extra"]) for o in visit["options"]])
                self.assertEqual(["Evening"],[o["name"] for o in tour["options"]])
                self.assertEqual([visit,tour],tables.apply(plan)[0])

    def test_aggregate_metadata_is_not_a_priced_complement(self):
        tables=Collections()
        tables.add(0,[[{"label":"Visit","price":75,"aggregates":[8]}],
                      [{"id":8,"label":"Sales","count":100}]])
        with self.assertRaisesRegex(MappingError,"sin interpretar"):
            tables.apply({"maps":[{"table":"T1","fields":{"name":"label","price":"price"}}]})

    def test_referenced_addons_are_not_separate_products(self):
        tables=Collections()
        tables.add(0,[{"offers":[{"label":"Excursion","amount":90,"refs":[77]}],
                       "supplements":[{"id":77,"label":"Camera","amount":10}]}])
        spec={"maps":[{"table":"T2","fields":{"name":"label","price":"amount"}},
                      {"table":"T3","fields":{"name":"label","price":"amount"}}]}
        excursion,=tables.apply(spec)[0]
        self.assertEqual("Camera",excursion["options"][0]["name"])
        self.assertEqual("10",excursion["options"][0]["extra"])
        self.assertEqual(1,len(spec["maps"]))
        self.assertEqual(excursion,tables.apply(spec)[0][0])

    def test_reuse_and_reverse_conflicts_and_inactive(self):
        def upload(price, name):
            return dict(name=name,content=base64.b64encode(json.dumps([
                {"sku":"Y","label":"Drink","active":1,"delivery":0,"cost":price},
                {"sku":"N","label":"Tea","active":0,"delivery":1,"cost":6}
            ]).encode()).decode())
        files=[upload(12,"day.json"),upload(8,"night.json")]
        req=ImportRequest(requestId=uuid4(),catalogType="PRODUCT",files=files)
        with patch("app.services.catalog_import.call_openai_json_result") as model:
            model.return_value=SimpleNamespace(payload={"maps":[dict(table="T1",fields={
                "code":"sku","name":"label","available":"delivery","price":"cost"})]},
                usage=SimpleNamespace(input_tokens=15,output_tokens=12))
            first=analyze(req)
            fmt=first["formats"][0]
            req.approvedMappings={fmt["key"]:fmt["plan"]}
            req.files.reverse()
            second=analyze(req)
            self.assertTrue(second["formats"][0]["reused"])
            self.assertEqual(1,model.call_count)
            for result in (first,second):
                drink,tea=result["rows"]
                self.assertTrue(drink["available"])
                self.assertFalse(tea["available"])
                self.assertIsNone(drink["price"])
                self.assertEqual({"8","12"},{p["price"] for p in drink["priceChoices"]})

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
