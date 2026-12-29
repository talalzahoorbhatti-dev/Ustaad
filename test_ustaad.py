"""Local, deterministic tests for Ustaad. Run python -m unittest -v."""
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import ustaad as app


class StudyTests(unittest.TestCase):
    def test_physics_index_and_page_numbers(self):
        tutor, doc = app.prepare(app.SAMPLES["physics"].split("\f"), [])
        self.assertEqual(doc["kind"], "notes")
        self.assertGreaterEqual(len(doc["notes"]), 10)
        self.assertEqual(tutor.ask("What is velocity?")[0]["page"], 2)
        self.assertIn("rate of change of displacement", tutor.ask("What is velocity?")[0]["text"])
        self.assertEqual(tutor.ask("Tell me about the Amazon rainforest"), [])
        self.assertIn("Kinetic energy", [q["answer"] for q in doc["notes"]])

    def test_notes_use_a_real_source_term_and_one_correct_option(self):
        _, doc = app.prepare(app.SAMPLES["physics"].split("\f"), [])
        for card in doc["notes"]:
            self.assertIn("_____", card["prompt"])
            self.assertIn(card["answer"], card["source"])
            self.assertEqual(card["options"].count(card["answer"]), 1)

    def test_original_mcq_paper(self):
        _, doc = app.prepare(app.SAMPLES["computer"].split("\f"), [])
        self.assertEqual(doc["kind"], "exam")
        self.assertEqual("".join(x["answer"] for x in doc["exam"]), "BCADBCCA")
        self.assertEqual(doc["exam"][0]["options"][1], "RAM")
        self.assertEqual(doc["exam"][-1]["page"], 2)

    def test_paper_with_separate_numbers(self):
        text = "1\nDefine acceleration. [2]\n...........\n2\nCalculate the velocity. [3]"
        _, doc = app.prepare([text], [])
        self.assertEqual(len(doc["exam"]), 2)
        self.assertEqual(doc["exam"][1]["num"], "2")
        self.assertEqual(doc["exam"][0]["answer"], "")

    def test_inline_options_and_key(self):
        _, doc = app.prepare(["Q1. Which number is even? A 1 B 2 C 3 D 5\nAnswer: B"], [])
        card = doc["exam"][0]
        self.assertEqual(card["options"], ["1", "2", "3", "5"])
        self.assertEqual(card["answer"], "B")

    def test_invalid_key_does_not_invent_an_answer(self):
        _, doc = app.prepare(["1 Which is larger?\nA 1\nB 3\nAnswer key\n1 D"], [])
        self.assertEqual(doc["exam"][0]["answer"], "")

    def test_glossary(self):
        _, doc = app.prepare(["Evaporation: the change of a liquid into a gas."], [])
        self.assertEqual(doc["notes"][0]["answer"], "Evaporation")

    def test_empty(self):
        with self.assertRaises(app.StudyError):
            app.prepare([""], [])

    def test_pdf(self):
        try:
            from pypdf import PdfWriter
            from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
        except ImportError:
            self.skipTest("pypdf is optional for text-only use")
        writer = PdfWriter()
        page = writer.add_blank_page(width=600, height=800)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        fonts = DictionaryObject({NameObject("/F1"): font})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 700 Td (Velocity is the rate of change of displacement.) Tj ET")
        page[NameObject("/Contents")] = stream
        out = io.BytesIO()
        writer.write(out)
        pages, warnings = app.read_pdf(out.getvalue())
        self.assertFalse(warnings)
        self.assertIn("Velocity", pages[0])
        with self.assertRaises(app.StudyError):
            app.read_pdf(b"bad data")

    def test_history_contains_no_answers(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(app, "HISTORY", Path(folder)/"scores.json"):
            self.assertEqual(app.history(), [])
            data = dict(total=4, score=2, manual=1, mode="quiz", title="Biology", answer="secret")
            app.history("save", data)
            self.assertEqual(app.history()[0]["score"], 2)
            self.assertNotIn("secret", app.HISTORY.read_text())
            app.history("clear")
            self.assertFalse(app.HISTORY.exists())

    def test_local_server(self):
        with app.new_server() as srv:
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection(srv.host, timeout=5)
                conn.request("GET", srv.route)
                self.assertIn(b"Ustaad", conn.getresponse().read())
                conn.request("POST", srv.route + "sample", b"{}")
                self.assertEqual(conn.getresponse().status, 403)
                headers = {"Origin": "http://" + srv.host, "X-Ustaad": "local"}
                conn.request("POST", srv.route + "sample", json.dumps({"sample":"physics"}), headers)
                doc = json.loads(conn.getresponse().read())
                body = json.dumps({"query": "What is inertia?", "id": doc["id"]})
                conn.request("POST", srv.route + "ask", body, headers)
                self.assertIn("Inertia", json.loads(conn.getresponse().read())[0]["text"])
                conn.close()
            finally:
                srv.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
