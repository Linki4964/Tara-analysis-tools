import io
import json
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from openpyxl import Workbook
from docx import Document

from backend.services.diagram_document import extract_diagram_document, MAX_DIAGRAM_DOCUMENT_CHARS
from tara_core.services import generate_document_diagram


class DiagramDocumentTests(unittest.TestCase):
    def test_read_text(self):
        text = "System A sends readings to Display B."
        self.assertEqual(extract_diagram_document("spec.txt", text.encode()), text)

    def test_read_word(self):
        d = Document()
        d.add_paragraph("The display receives temperature readings.")
        f = io.BytesIO()
        d.save(f)
        self.assertIn("temperature readings", extract_diagram_document("spec.docx", f.getvalue()))

    def test_read_excel(self):
        workbook = Workbook()
        workbook.active.append(["Sensor", "Display", "Temperature"])
        f = io.BytesIO()
        workbook.save(f)
        self.assertIn("Sensor | Display | Temperature", extract_diagram_document("spec.xlsx", f.getvalue()))

    def test_invalid_inputs(self):
        for name, content, code in [
            ("image.png", b"image", 415),
            ("empty.pdf", b"", 400),
            ("bad.docx", b"invalid", 400),
            ("bad.json", b"invalid", 400),
            ("short.txt", b"  ", 422),
            ("large.txt", b"a" * (MAX_DIAGRAM_DOCUMENT_CHARS + 1), 413),
        ]:
            with self.subTest(name=name):
                with self.assertRaises(HTTPException) as error:
                    extract_diagram_document(name, content)
                self.assertEqual(error.exception.status_code, code)

    @patch("tara_core.architecture.resolve_provider", return_value=None)
    @patch("tara_core.architecture.call_llm")
    def test_ai_model(self, llm, _provider):
        def respond(_system, prompt, *args, stream_schema, **kwargs):
            context = json.loads(prompt.split("\n输入资料\n")[1])
            if stream_schema == "systems":
                return json.dumps({"item_name": "Temperature display", "systems": [{"id":"S01","name":"Display"}]})
            if stream_schema == "nodes":
                domain = context["system"]["id"]
                nodes = [] if domain == "S00" else [
                    {"key":"sensor","label":"Sensor","category":"hardware","type":"sensor"},
                    {"key":"can","label":"CAN","category":"bus","type":"can"}]
                return json.dumps({"system_id": domain, "nodes": nodes})
            return json.dumps({"edges":[{"source":"sensor","target":"can","direction":"single","data_flow":"Readings"}]})
        llm.side_effect = respond
        text = "Sensor sends readings over CAN."
        result = generate_document_diagram({"filename": "spec.txt", "extractedText": text})
        self.assertTrue(result["success"])
        self.assertEqual(result["counts"]["components"], 2)
        self.assertEqual(result["counts"]["flows"], 1)
        self.assertEqual(result["source"]["charCount"], len(text))
        self.assertIn(text, llm.call_args_list[0].args[1])

    @patch("tara_core.architecture.resolve_provider", return_value=None)
    @patch("tara_core.architecture.call_llm", side_effect=['{"systems":[]}', '{"system_id":"S00","nodes":[]}'])
    def test_no_components(self, _llm, _provider):
        result = generate_document_diagram({"filename": "spec.txt", "extractedText": "No system described."})
        self.assertFalse(result["success"])


class DiagramDocumentRouteTests(unittest.TestCase):
    def test_route_success_and_invalid_format(self):
        from backend.api.routes import generate_diagram_from_document

        class InMemoryUpload:
            def __init__(self, filename, content):
                self.filename = filename
                self.content = io.BytesIO(content)

            async def read(self, length):
                return self.content.read(length)

            async def close(self):
                self.content.close()

        async def inline_worker(fn, *args):
            return fn(*args)

        def run_inline(coroutine):
            # All IO and worker awaits are mocked; no network/event loop is needed.
            try:
                coroutine.send(None)
            except StopIteration as result:
                return result.value
            finally:
                coroutine.close()
            raise AssertionError("Unexpected suspension")

        with patch("backend.api.routes.run_in_threadpool", side_effect=inline_worker), patch(
            "tara_core.architecture.call_llm", side_effect=['{"systems":[]}', '{"system_id":"S00","nodes":[{"key":"tool","label":"Tool","type":"device"}]}']
        ) as llm, patch("tara_core.architecture.resolve_provider", return_value=None):
            upload = InMemoryUpload("system.txt", b"Sensor provides readings.")
            result = run_inline(generate_diagram_from_document(upload))
            self.assertEqual(result["counts"]["components"], 1)
            self.assertTrue(upload.content.closed)

            invalid = InMemoryUpload("system.png", b"image")
            with self.assertRaises(HTTPException) as error:
                run_inline(generate_diagram_from_document(invalid))
            self.assertEqual(error.exception.status_code, 415)
            self.assertTrue(invalid.content.closed)
            self.assertEqual(llm.call_count, 2)


if __name__ == "__main__":
    unittest.main()
