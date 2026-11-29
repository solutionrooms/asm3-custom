
import unittest
import base

import asm3.microchip_extract
import asm3.users


class FakeChatResponse:
    def __init__(self, text, stop_reason="end"):
        self.text = text
        self.tool_calls = []
        self.stop_reason = stop_reason
        self.model = "fake"
        self.input_tokens = 0
        self.output_tokens = 0


class FakeProvider:
    """Provider that returns a canned vision response."""
    def __init__(self, text, stop_reason="end"):
        self._text = text
        self._stop_reason = stop_reason
        self.last_prompt = None
        self.last_images = None

    def extract_from_images(self, system_prompt, user_prompt, images):
        self.last_prompt = user_prompt
        self.last_images = images
        return FakeChatResponse(self._text, self._stop_reason)


class SheetEchoProvider:
    """Thread-safe provider returning one row per call, named after the image data,
    so tests can check calls are per sheet and results come back in sheet order."""
    def __init__(self, cut_off=()):
        import threading
        self.calls = []
        self._lock = threading.Lock()
        self._cut_off = set(cut_off)

    def extract_from_images(self, system_prompt, user_prompt, images):
        with self._lock:
            self.calls.append(images)
        data = images[0]["data"]
        text = '{"rows":[{"microchip":"","name":"%s","date_of_birth":"","implant_date":"","sex":""}]}' % data
        return FakeChatResponse(text, "max_tokens" if data in self._cut_off else "end")


class FakeOpenAIClient:
    """Stands in for openai.OpenAI: records the create() kwargs, returns a canned completion."""
    def __init__(self, finish_reason):
        from types import SimpleNamespace as NS
        self.kwargs = None
        outer = self

        class Completions:
            def create(self, **kwargs):
                outer.kwargs = kwargs
                return NS(choices=[NS(finish_reason=finish_reason, message=NS(content='{"rows": ['))],
                          usage=NS(prompt_tokens=10, completion_tokens=20), model="fake-vision")
        self.chat = NS(completions=Completions())


class TestVisionTokenCap(unittest.TestCase):

    def _provider(self, finish_reason, max_tokens=2048):
        from asm3.ai_providers.openai import OpenAIProvider
        p = OpenAIProvider(api_key="k", model="m", max_tokens=max_tokens, vision_model="v")
        p._client = FakeOpenAIClient(finish_reason)
        return p

    def test_vision_cap_ignores_small_chat_cap(self):
        from asm3.ai_providers.base import VISION_MAX_TOKENS
        p = self._provider("stop", max_tokens=2048)
        p.extract_from_images("sys", "user", [{"media_type": "image/jpeg", "data": "xxxx"}])
        self.assertEqual(p._client.kwargs["max_completion_tokens"], VISION_MAX_TOKENS)

    def test_length_finish_maps_to_max_tokens(self):
        r = self._provider("length").extract_from_images("sys", "user", [])
        self.assertEqual(r.stop_reason, "max_tokens")

    def test_normal_finish_maps_to_end(self):
        r = self._provider("stop").extract_from_images("sys", "user", [])
        self.assertEqual(r.stop_reason, "end")


class TestSplitDataUrl(unittest.TestCase):

    def test_valid(self):
        mt, data = asm3.microchip_extract._split_data_url("data:image/jpeg;base64,AAAA")
        self.assertEqual(mt, "image/jpeg")
        self.assertEqual(data, "AAAA")

    def test_png(self):
        mt, data = asm3.microchip_extract._split_data_url("data:image/png;base64,xyz123==")
        self.assertEqual(mt, "image/png")
        self.assertEqual(data, "xyz123==")

    def test_invalid_raises(self):
        with self.assertRaises(ValueError):
            asm3.microchip_extract._split_data_url("not a data url")


class TestParseJsonResponse(unittest.TestCase):

    def test_plain_json(self):
        r = asm3.microchip_extract._parse_json_response('{"rows":[{"name":"a"}]}')
        self.assertEqual(r, {"rows": [{"name": "a"}]})

    def test_fenced_json(self):
        s = "```json\n{\"rows\":[{\"name\":\"a\"}]}\n```"
        r = asm3.microchip_extract._parse_json_response(s)
        self.assertEqual(r, {"rows": [{"name": "a"}]})

    def test_malformed_returns_empty(self):
        r = asm3.microchip_extract._parse_json_response("this is not json at all")
        self.assertEqual(r, {"rows": []})

    def test_embedded_json(self):
        s = "Here is the data:\n{\"rows\":[{\"name\":\"a\"}]}\nHope this helps."
        r = asm3.microchip_extract._parse_json_response(s)
        self.assertEqual(r, {"rows": [{"name": "a"}]})

    def test_rows_not_list(self):
        r = asm3.microchip_extract._parse_json_response('{"rows":"oops"}')
        self.assertEqual(r, {"rows": []})

    def test_empty_text(self):
        r = asm3.microchip_extract._parse_json_response("")
        self.assertEqual(r, {"rows": []})


class TestExtractRows(unittest.TestCase):

    def test_normalises_fields(self):
        provider = FakeProvider('{"rows":[{"microchip":" 900255003188952 ","name":" Janet ","implant_date":"2025-08-01","sex":"f"}]}')
        rows = asm3.microchip_extract.extract_rows(
            ["data:image/jpeg;base64,xxxx"], provider=provider)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["microchip"], "900255003188952")
        self.assertEqual(rows[0]["name"], "Janet")
        self.assertEqual(rows[0]["sex"], "F")
        self.assertEqual(rows[0]["implant_date"], "2025-08-01")

    def test_empty_input(self):
        rows = asm3.microchip_extract.extract_rows([], provider=FakeProvider("{}"))
        self.assertEqual(rows, [])

    def test_malformed_response_returns_empty(self):
        provider = FakeProvider("sorry I can't read this image")
        rows = asm3.microchip_extract.extract_rows(
            ["data:image/jpeg;base64,xxxx"], provider=provider)
        self.assertEqual(rows, [])

    def test_cut_off_reply_raises(self):
        provider = FakeProvider('{"rows":[{"microchip":"9002550', stop_reason="max_tokens")
        with self.assertRaises(ValueError) as cm:
            asm3.microchip_extract.extract_rows(["data:image/jpeg;base64,xxxx"], provider=provider)
        self.assertIn("cut off", str(cm.exception))

    def test_one_request_per_sheet_in_sheet_order(self):
        provider = SheetEchoProvider()
        urls = ["data:image/jpeg;base64,s%d" % i for i in range(1, 9)]
        rows = asm3.microchip_extract.extract_rows(urls, provider=provider)
        self.assertEqual(len(provider.calls), 8)
        self.assertTrue(all(len(c) == 1 for c in provider.calls))
        self.assertEqual([r["name"] for r in rows], ["s%d" % i for i in range(1, 9)])

    def test_cut_off_names_the_sheet(self):
        provider = SheetEchoProvider(cut_off={"s2"})
        with self.assertRaises(ValueError) as cm:
            asm3.microchip_extract.extract_rows(
                ["data:image/jpeg;base64,s1", "data:image/jpeg;base64,s2", "data:image/jpeg;base64,s3"],
                provider=provider)
        self.assertIn("Sheet 2 of 3", str(cm.exception))

    def test_passes_images_to_provider(self):
        provider = SheetEchoProvider()
        asm3.microchip_extract.extract_rows(
            ["data:image/jpeg;base64,abc", "data:image/png;base64,def"],
            provider=provider)
        media = sorted(c[0]["media_type"] for c in provider.calls)
        self.assertEqual(media, ["image/jpeg", "image/png"])


class Row(dict):
    """dict with attribute access, mirroring asm3.utils.ResultRow case-insensitive access."""
    def __getattr__(self, k):
        if k in self:
            return self[k]
        u = k.upper()
        if u in self:
            return self[u]
        raise AttributeError(k)


class FakeDBO:
    """Minimal DBO: routes by which column is in the WHERE clause."""
    def __init__(self, animal_rows=None, chip_rows=None):
        self.animal_rows = animal_rows or []
        self.chip_rows = chip_rows or []

    def query(self, sql, params=None):
        if "WHERE IdentichipNumber" in sql:
            return self.chip_rows
        return self.animal_rows


class TestMatchRows(unittest.TestCase):

    def test_exact_match_one_candidate(self):
        dbo = FakeDBO(animal_rows=[
            Row(ID=42, SHELTERCODE="H2501", ANIMALNAME="Janet", ARCHIVED=0, IDENTICHIPNUMBER="", DATEOFBIRTH=None)
        ])
        rows = [{"name": "janet", "microchip": "900255003188952",
                 "implant_date": "2025-08-01", "sex": "F"}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertEqual(matched[0]["matched_animal_id"], 42)
        self.assertEqual(matched[0]["warnings"], [])

    def test_multiple_candidates_no_auto_match(self):
        dbo = FakeDBO(animal_rows=[
            Row(ID=1, SHELTERCODE="A1", ANIMALNAME="Janet", ARCHIVED=0, IDENTICHIPNUMBER="", DATEOFBIRTH=None),
            Row(ID=2, SHELTERCODE="A2", ANIMALNAME="Janet", ARCHIVED=1, IDENTICHIPNUMBER="", DATEOFBIRTH=None)
        ])
        rows = [{"name": "Janet", "microchip": "900255003188952",
                 "implant_date": "", "sex": ""}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertIsNone(matched[0]["matched_animal_id"])
        self.assertIn("2 animals share this name", " | ".join(matched[0]["warnings"]))

    def test_unknown_name_warns(self):
        dbo = FakeDBO(animal_rows=[])
        rows = [{"name": "ZZZNoSuch", "microchip": "900255003188999",
                 "implant_date": "", "sex": ""}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertIsNone(matched[0]["matched_animal_id"])
        self.assertIn("No animal matches this name",
            " | ".join(matched[0]["warnings"]))

    def test_blank_name_warns(self):
        dbo = FakeDBO()
        rows = [{"name": "", "microchip": "900255003188999",
                 "implant_date": "", "sex": ""}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertIn("No name extracted", " | ".join(matched[0]["warnings"]))

    def test_blank_chip_warns(self):
        dbo = FakeDBO()
        rows = [{"name": "Nobody", "microchip": "", "implant_date": "", "sex": ""}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertIn("No microchip number extracted",
            " | ".join(matched[0]["warnings"]))

    def test_short_chip_warns(self):
        dbo = FakeDBO()
        rows = [{"name": "Nobody", "microchip": "123", "implant_date": "", "sex": ""}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertIn("Chip number is not 15 digits",
            " | ".join(matched[0]["warnings"]))

    def test_chip_already_in_use_flagged(self):
        dbo = FakeDBO(
            animal_rows=[Row(ID=42, SHELTERCODE="H2501", ANIMALNAME="Janet", ARCHIVED=0, IDENTICHIPNUMBER="", DATEOFBIRTH=None)],
            chip_rows=[Row(ID=99, SHELTERCODE="H9900", ANIMALNAME="OtherAnimal")]
        )
        rows = [{"name": "Janet", "microchip": "900255003188952",
                 "implant_date": "", "sex": ""}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertEqual(len(matched[0]["chip_in_use_by"]), 1)
        self.assertEqual(matched[0]["chip_in_use_by"][0]["id"], 99)

    def test_candidate_includes_existing_dob(self):
        import datetime
        dbo = FakeDBO(animal_rows=[
            Row(ID=42, SHELTERCODE="H2501", ANIMALNAME="Janet", ARCHIVED=0,
                IDENTICHIPNUMBER="", DATEOFBIRTH=datetime.datetime(2024, 6, 21))
        ])
        rows = [{"name": "Janet", "microchip": "900255003188952",
                 "implant_date": "", "date_of_birth": "", "sex": ""}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertEqual(matched[0]["candidates"][0]["existing_dob"], "2024-06-21")

    def test_candidate_includes_existing_chip(self):
        dbo = FakeDBO(animal_rows=[
            Row(ID=42, SHELTERCODE="H2501", ANIMALNAME="Janet",
                ARCHIVED=0, IDENTICHIPNUMBER="900255003188000", DATEOFBIRTH=None)
        ])
        rows = [{"name": "Janet", "microchip": "900255003188952",
                 "implant_date": "", "sex": ""}]
        matched = asm3.microchip_extract.match_rows(dbo, rows)
        self.assertEqual(matched[0]["candidates"][0]["existing_chip"], "900255003188000")


class TestBarcodeReconciliation(unittest.TestCase):
    """Verify pyzbar results override vision extraction when they disagree."""

    def _patch_decode(self, chips):
        """Replace decode_barcodes with a stub returning the given chips."""
        self._orig = asm3.microchip_extract.decode_barcodes
        asm3.microchip_extract.decode_barcodes = lambda urls: chips

    def tearDown(self):
        if hasattr(self, "_orig"):
            asm3.microchip_extract.decode_barcodes = self._orig

    def test_barcode_overrides_misread_chip(self):
        # Vision misreads chip; pyzbar reads it correctly from the barcode
        self._patch_decode(["900255003198960"])
        provider = FakeProvider('{"rows":[{"microchip":"900255003198900","name":"Alice","date_of_birth":"","implant_date":"","sex":""}]}')
        rows = asm3.microchip_extract.extract_rows(
            ["data:image/jpeg;base64,xxxx"], provider=provider)
        self.assertEqual(rows[0]["microchip"], "900255003198960")
        self.assertEqual(rows[0]["chip_vision"], "900255003198900")
        self.assertEqual(rows[0]["chip_source"], "barcode")

    def test_barcode_agrees_marks_verified(self):
        # When vision and pyzbar both produce the same chip, we have higher
        # confidence — flag as barcode-verified so the UI can show a tick.
        self._patch_decode(["900255003198960"])
        provider = FakeProvider('{"rows":[{"microchip":"900255003198960","name":"Alice","date_of_birth":"","implant_date":"","sex":""}]}')
        rows = asm3.microchip_extract.extract_rows(
            ["data:image/jpeg;base64,xxxx"], provider=provider)
        self.assertEqual(rows[0]["microchip"], "900255003198960")
        self.assertEqual(rows[0]["chip_source"], "barcode")
        # No replacement happened, so we don't carry chip_vision
        self.assertNotIn("chip_vision", rows[0])

    def test_partial_barcode_coverage_marks_only_decoded_rows(self):
        # Real-world case: 5 vision rows, pyzbar only decodes 2 of them.
        # The 2 matched rows get verified; the other 3 stay vision-sourced.
        self._patch_decode(["900255003198952", "900255003198955"])
        provider = FakeProvider(
            '{"rows":['
            '{"microchip":"900255003198952","name":"A","date_of_birth":"","implant_date":"","sex":""},'
            '{"microchip":"900255003198948","name":"B","date_of_birth":"","implant_date":"","sex":""},'
            '{"microchip":"900255003198955","name":"C","date_of_birth":"","implant_date":"","sex":""},'
            '{"microchip":"900255003198851","name":"D","date_of_birth":"","implant_date":"","sex":""},'
            '{"microchip":"900255003198960","name":"E","date_of_birth":"","implant_date":"","sex":""}'
            ']}')
        rows = asm3.microchip_extract.extract_rows(
            ["data:image/jpeg;base64,xxxx"], provider=provider)
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["chip_source"], "barcode")  # 952 matched
        self.assertEqual(rows[1]["chip_source"], "vision")   # 948 not in pyzbar
        self.assertEqual(rows[2]["chip_source"], "barcode")  # 955 matched
        self.assertEqual(rows[3]["chip_source"], "vision")   # 851 not in pyzbar
        self.assertEqual(rows[4]["chip_source"], "vision")   # 960 not in pyzbar

    def test_extra_barcodes_appended_as_blank_rows(self):
        # Vision returned 1 row, pyzbar found 3 barcodes — the other 2 become rows
        self._patch_decode(["900255003198960", "900255003198954", "900255003198957"])
        provider = FakeProvider('{"rows":[{"microchip":"900255003198960","name":"Alice","date_of_birth":"","implant_date":"","sex":""}]}')
        rows = asm3.microchip_extract.extract_rows(
            ["data:image/jpeg;base64,xxxx"], provider=provider)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["microchip"], "900255003198954")
        self.assertEqual(rows[1]["name"], "")
        self.assertEqual(rows[1]["chip_source"], "barcode")

    def test_no_barcodes_decoded_does_not_touch_vision(self):
        self._patch_decode([])
        provider = FakeProvider('{"rows":[{"microchip":"900255003198960","name":"Alice","date_of_birth":"","implant_date":"","sex":""}]}')
        rows = asm3.microchip_extract.extract_rows(
            ["data:image/jpeg;base64,xxxx"], provider=provider)
        self.assertEqual(rows[0]["microchip"], "900255003198960")
        self.assertEqual(rows[0]["chip_source"], "vision")

    def test_barcodes_reconciled_within_their_own_sheet(self):
        # Sheet 1's spare barcode must not overwrite a misread on sheet 2.
        self._orig = asm3.microchip_extract.decode_barcodes
        per_sheet = {"data:image/jpeg;base64,s1": ["900255003100001", "900255003100002"],
                     "data:image/jpeg;base64,s2": ["900255003200001"]}
        asm3.microchip_extract.decode_barcodes = lambda urls: per_sheet[urls[0]]

        class Provider:
            def extract_from_images(self, system_prompt, user_prompt, images):
                chip = {"s1": "900255003100001", "s2": "900255003299999"}[images[0]["data"]]
                return FakeChatResponse('{"rows":[{"microchip":"%s","name":"%s","date_of_birth":"","implant_date":"","sex":""}]}'
                                        % (chip, images[0]["data"]))
        rows = asm3.microchip_extract.extract_rows(list(per_sheet), provider=Provider())
        self.assertEqual([(r["name"], r["microchip"]) for r in rows], [
            ("s1", "900255003100001"),
            ("", "900255003100002"),      # sheet 1 leftover stays with sheet 1
            ("s2", "900255003200001"),    # sheet 2 misread fixed from sheet 2's barcode
        ])


class TestOutlierPrefixFilter(unittest.TestCase):

    def test_drops_lone_outlier(self):
        # 4 chips share prefix 9002550033, one has 9002550043 — drop it
        chips = ["900255003386029", "900255003386030", "900255003386022",
                 "900255043386105", "900255003386263"]
        out = asm3.microchip_extract._filter_outlier_prefixes(chips)
        self.assertEqual(len(out), 4)
        self.assertNotIn("900255043386105", out)

    def test_keeps_all_when_no_clear_majority(self):
        # 2 vs 2 split — don't filter, return everything
        chips = ["900255003386029", "900255003386030",
                 "900255043386105", "900255043386106"]
        out = asm3.microchip_extract._filter_outlier_prefixes(chips)
        self.assertEqual(len(out), 4)

    def test_keeps_all_when_too_few(self):
        # Below 3 chips, no voting
        chips = ["900255003386029", "900255043386105"]
        out = asm3.microchip_extract._filter_outlier_prefixes(chips)
        self.assertEqual(out, chips)


class TestPermissionConstant(unittest.TestCase):

    def test_bumc_defined(self):
        self.assertEqual(asm3.users.BULK_UPDATE_MICROCHIP, "bumc")


if __name__ == "__main__":
    unittest.main()
