import json
import unittest

from es3_document import inspect_document, serialize_document
from oracle_support import javascript_result
from test_es3_items import fixture


class DocumentTests(unittest.TestCase):
    def test_out_of_range_sanity_is_resettable_only_to_range(self):
        text = '{"global":{"__type":"ES3PlayMaker.PMDataWrapper,Assembly-CSharp-firstpass","value":{"objs":{"Sanity":{"__type":"float","value":-5},"PlayerHealth":{"__type":"float","value":100}}}}}'
        document = inspect_document(text)
        sanity = next(field for field in document.fields if field.id == "global.Sanity")
        self.assertTrue(sanity.out_of_range)
        self.assertEqual(document.readonly, [])
        self.assertEqual(serialize_document(text, {}), text)
        self.assertEqual(serialize_document(text, {"global.Sanity": 0}), text.replace('"value":-5', '"value":0'))
        for value in (-5, -1, 101):
            with self.subTest(value=value), self.assertRaises(ValueError):
                serialize_document(text, {"global.Sanity": value})

    def test_unusual_sanity_and_player_health_records_stay_readonly(self):
        text = ('{"global":{"__type":"ES3PlayMaker.PMDataWrapper,Assembly-CSharp-firstpass","value":{"objs":'
                '{"Sanity":{"__type":"int","value":-5},"PlayerHealth":{"__type":"float","value":true}}}}}')
        document = inspect_document(text)
        self.assertEqual(sorted(field.id for field in document.readonly), ["global.PlayerHealth", "global.Sanity"])
        self.assertEqual(document.fields, [])
        with self.assertRaises(ValueError):
            serialize_document(text, {"global.Sanity": 0})

    def test_synthetic_item_and_weapon_edits_match_javascript_bytes(self):
        root = json.loads(fixture())
        root["weaponsAmmoInGun"] = {
            "__type": "ES3PlayMaker.PMDataWrapper,Assembly-CSharp-firstpass",
            "value": {"objs": {"ammoslamberg500": {"__type": "int", "value": 2}}},
        }
        text = json.dumps(root, indent=1) + "\r\n"
        document = inspect_document(text)
        by_id = {field.id: field for field in document.fields}
        changes = {
            next(identifier for identifier in by_id if identifier.endswith(":Quantity")): 999,
            next(identifier for identifier in by_id if identifier.endswith(":Liquid")): 3,
            next(identifier for identifier in by_id if identifier.endswith(":Condition")): 100,
            "weaponsAmmoInGun.ammoslamberg500": 999,
        }
        self.assertTrue(by_id["weaponsAmmoInGun.ammoslamberg500"].top_off)
        self.assertEqual(serialize_document(text, changes).encode("utf-8"),
                         javascript_result(self._testMethodName).encode("utf-8"))
        with self.assertRaises(ValueError):
            serialize_document(text, {"unknown": 1})


if __name__ == "__main__":
    unittest.main()
