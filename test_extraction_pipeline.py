import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from Extraction_pipe_line import (
    DynamicExtractionPipeline,
    ExtractedTable,
    ExtractionError,
    PipelineConfig,
    extract_pdf,
    flatten_tables,
    match_columns,
    normalize_header,
    parse_pages,
    records_to_bytes,
    table_to_records,
    write_output,
)


class PipelineTests(unittest.TestCase):
    def test_targeted_columns_and_header_detection(self):
        table = [
            ["Monthly sales report", None, None],
            ["Invoice No.", "Customer Name", "Total Amount"],
            ["A-1", "Ada", "$12.00"],
            ["A-2", "Grace", "$15.00"],
        ]
        self.assertEqual(
            table_to_records(table, ["invoice number", "amount"]),
            [
                {"invoice number": "A-1", "amount": "$12.00"},
                {"invoice number": "A-2", "amount": "$15.00"},
            ],
        )

    def test_target_name_in_title_does_not_displace_structural_header(self):
        table = [
            ["Amount", None],
            ["Amount", "Date"],
            ["12", "2026-01-01"],
        ]
        self.assertEqual(table_to_records(table, ["Amount"]), [{"Amount": "12"}])

    def test_dynamic_mode_skips_title_row(self):
        table = [
            ["Monthly sales report", None, None],
            ["Invoice", "Customer", "Amount"],
            ["A-1", "Ada", "12.00"],
        ]
        self.assertEqual(
            table_to_records(table),
            [{"Invoice": "A-1", "Customer": "Ada", "Amount": "12.00"}],
        )

    def test_dynamic_mode_accepts_sparse_and_numeric_headers(self):
        self.assertEqual(
            table_to_records([["Item", None, "Amount"], ["Widget", "EA", "12"]]),
            [{"Item": "Widget", "column_2": "EA", "Amount": "12"}],
        )
        self.assertEqual(
            table_to_records([["2024", "2025"], ["North", "South"], ["10", "20"]]),
            [{"2024": "North", "2025": "South"}, {"2024": "10", "2025": "20"}],
        )

    def test_missing_column_is_reported(self):
        with self.assertRaisesRegex(ExtractionError, "Missing"):
            match_columns(["Name", "Date"], ["Missing"])

    def test_short_column_does_not_false_match(self):
        with self.assertRaises(ExtractionError):
            match_columns(["Paid"], ["ID"])
        with self.assertRaises(ExtractionError):
            match_columns(["Update"], ["Date"])

    def test_short_column_matches_only_at_word_boundary(self):
        self.assertEqual(match_columns(["Order ID"], ["ID"]), [("ID", 0)])
        self.assertEqual(match_columns(["Invoice Date"], ["Date"]), [("Date", 0)])

    def test_exact_match_wins_over_nearby_ambiguous_header(self):
        self.assertEqual(match_columns(["Amount", "Amounts"], ["Amount"]), [("Amount", 0)])

    def test_unicode_header_normalization(self):
        self.assertEqual(normalize_header("Número de Factura"), "númerodefactura")
        self.assertEqual(match_columns(["Número"], ["número"]), [("número", 0)])

    def test_page_ranges(self):
        self.assertEqual(parse_pages("1,3-4", 5), [0, 2, 3])
        with self.assertRaises(ExtractionError):
            parse_pages("1-100000000000", 5)

    def test_json_output(self):
        output = Path("test_extraction_output.json")
        try:
            write_output([{"Name": "Ada"}], output)
            self.assertIn('"Ada"', output.read_text(encoding="utf-8"))
        finally:
            output.unlink(missing_ok=True)

    def test_csv_download_bytes(self):
        content = records_to_bytes([{"Name": "Ada", "Amount": "12"}], ".csv")
        self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"Name,Amount", content)

    def test_spreadsheet_formula_is_neutralized_but_json_is_not(self):
        csv_content = records_to_bytes([{"Value": "=1+1"}], ".csv").decode("utf-8-sig")
        json_content = records_to_bytes([{"Value": "=1+1"}], ".json").decode("utf-8")
        self.assertIn("'=1+1", csv_content)
        self.assertIn('"=1+1"', json_content)

    def test_spreadsheet_headers_are_safe_and_negative_numbers_are_preserved(self):
        from openpyxl import load_workbook

        workbook = load_workbook(BytesIO(records_to_bytes([{"=formula": "-12.50"}], ".xlsx")))
        sheet = workbook.active
        self.assertEqual(sheet["A1"].value, "'=formula")
        self.assertEqual(sheet["A1"].data_type, "s")
        self.assertEqual(sheet["A2"].value, "-12.50")

    def test_source_metadata_cannot_be_overwritten_by_pdf_columns(self):
        table = ExtractedTable(
            page=2,
            table=3,
            rows=[{"_page": "untrusted", "Name": "Ada"}],
            strategy="native-text",
        )
        self.assertEqual(
            flatten_tables([table], include_source=True, include_strategy=True)[0],
            {"_page": 2, "Name": "Ada", "_table": 3, "_strategy": "native-text"},
        )

    def test_unified_pipeline_aligns_deduplicates_and_reports_quality(self):
        pdf = Path("test_pipeline_input.pdf")
        pdf.write_bytes(b"%PDF-1.7\n")
        tables = [
            ExtractedTable(1, 1, [{"Name": "Ada", "Amount": "12"}], "native-lines"),
            ExtractedTable(2, 1, [{"Name": "Ada", "Amount": "12"}], "native-text"),
            ExtractedTable(2, 2, [{"Name": "Grace", "Amount": ""}], "native-text"),
        ]
        try:
            with patch("Extraction_pipe_line.extract_pdf", return_value=tables):
                result = DynamicExtractionPipeline(
                    PipelineConfig(
                        include_source=False,
                        deduplicate_rows=True,
                    )
                ).run(pdf)
        finally:
            pdf.unlink(missing_ok=True)
        self.assertEqual(result.row_count, 2)
        self.assertEqual(result.strategies, {"native-lines": 1, "native-text": 2})
        self.assertEqual([stage.name for stage in result.stages], ["validate", "extract", "transform", "quality"])
        self.assertTrue(any("Amount" in warning for warning in result.warnings))

    def test_pipeline_accepts_business_column_starting_with_underscore(self):
        pdf = Path("test_pipeline_underscore.pdf")
        pdf.write_bytes(b"%PDF-1.7\n")
        try:
            with patch(
                "Extraction_pipe_line.extract_pdf",
                return_value=[ExtractedTable(1, 1, [{"_business": "value"}])],
            ):
                result = DynamicExtractionPipeline().run(pdf)
        finally:
            pdf.unlink(missing_ok=True)
        self.assertEqual(result.records, [{"_business": "value"}])

    def test_pipeline_rejects_punctuation_only_target(self):
        with self.assertRaises(ExtractionError):
            PipelineConfig(target_columns=("---",)).validate()

    def test_end_to_end_native_pdf_pipeline(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        pdf = Path("test_native_table.pdf")
        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
        )
        content = DecodedStreamObject()
        content.set_data(
            b"0.5 w "
            b"72 700 m 500 700 l S 72 680 m 500 680 l S "
            b"72 660 m 500 660 l S 72 640 m 500 640 l S "
            b"72 700 m 72 640 l S 250 700 m 250 640 l S 500 700 m 500 640 l S "
            b"BT /F1 10 Tf 80 686 Td (Invoice) Tj ET "
            b"BT /F1 10 Tf 260 686 Td (Amount) Tj ET "
            b"BT /F1 10 Tf 80 666 Td (A-1) Tj ET "
            b"BT /F1 10 Tf 260 666 Td (12.00) Tj ET "
            b"BT /F1 10 Tf 80 646 Td (A-2) Tj ET "
            b"BT /F1 10 Tf 260 646 Td (15.00) Tj ET"
        )
        page[NameObject("/Contents")] = writer._add_object(content)
        with pdf.open("wb") as stream:
            writer.write(stream)
        try:
            result = DynamicExtractionPipeline().run(pdf)
        finally:
            pdf.unlink(missing_ok=True)
        self.assertEqual(
            result.records,
            [
                {"Invoice": "A-1", "Amount": "12.00"},
                {"Invoice": "A-2", "Amount": "15.00"},
            ],
        )
        self.assertEqual(result.strategies, {"native-lines": 1})

    def test_failed_native_strategy_falls_through_and_reports_diagnostic(self):
        class FakePage:
            def extract_tables(self, table_settings):
                if not table_settings:
                    raise ValueError("line detector failed")
                return [[["Invoice", "Amount"], ["A-1", "12.00"]]]

        class FakePdf:
            pages = [FakePage()]

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        pdf = Path("test_strategy_fallback.pdf")
        pdf.write_bytes(b"%PDF-1.7\n")
        diagnostics: list[str] = []
        try:
            with patch("pdfplumber.open", return_value=FakePdf()):
                tables = extract_pdf(pdf, diagnostics=diagnostics)
        finally:
            pdf.unlink(missing_ok=True)
        self.assertEqual(tables[0].strategy, "native-text")
        self.assertTrue(any("line detector failed" in issue for issue in diagnostics))


class UiHelperTests(unittest.TestCase):
    def test_target_column_parser(self):
        from ui_app import parse_target_columns

        self.assertEqual(
            parse_target_columns("Invoice number, Amount\nDate, Amount"),
            ["Invoice number", "Amount", "Date"],
        )


if __name__ == "__main__":
    unittest.main()
