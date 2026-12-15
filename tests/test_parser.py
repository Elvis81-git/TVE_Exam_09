import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "tools"))
import update_exams as u

class ParserTests(unittest.TestCase):
    def test_expected_papers(self):
        papers = u.expected_papers()
        self.assertEqual(len(papers), 45)  # 5 common + 20*2
        self.assertEqual(len({(c, s) for c, s, *_ in papers}), 45)

    def test_shared_sources(self):
        self.assertEqual(u.source_key("03", "1"), ("04", "1"))
        self.assertEqual(u.source_key("13", "1"), ("12", "1"))
        self.assertEqual(u.source_key("15", "1"), ("09", "1"))
        self.assertEqual(u.source_key("16", "1"), ("09", "1"))

    def test_split_options(self):
        q, opts, found = u.split_options("題目？ (A) 甲 (B) 乙 (C) 丙 (D) 丁")
        self.assertEqual(found, ["A", "B", "C", "D"])
        self.assertEqual(opts["C"], "丙")

    def test_validate_multi_and_free(self):
        exam = {"examType": "multiple_choice", "expectedQuestions": 2, "questions": [
            {"number": 1, "question": "q", "options": dict.fromkeys("ABCD", "x"), "answer": "AC"},
            {"number": 2, "question": "q", "options": dict.fromkeys("ABCD", "x"), "answer": "送分"},
        ]}
        self.assertEqual(u.validate_exam(exam), [])

    def test_validate_practical(self):
        exam = {"examType": "practical", "questions": [{}, {}]}
        self.assertEqual(u.validate_exam(exam), [])

    def test_quality_flags_image_option(self):
        q = {"question": "如圖所示", "groupStem": "",
             "options": {"A": "", "B": "x", "C": "y", "D": "z"},
             "sourcePages": [2]}
        flags = u.quality_flags(q, {2: {"images": [{"width": 100, "height": 80}]}})
        self.assertIn("figure_or_table_reference", flags)
        self.assertIn("empty_option_text_image_likely", flags)
        self.assertIn("page_contains_images", flags)

if __name__ == "__main__":
    unittest.main()

class CropTests(unittest.TestCase):
    def _make_pdf(self, path):
        import fitz
        doc = fitz.open()
        doc.new_page()  # cover
        page = doc.new_page()
        page.insert_text((55, 80), "1. First question as shown in figure")
        page.draw_rect(fitz.Rect(80, 100, 300, 220))
        page.insert_text((55, 250), "(A) one (B) two (C) three (D) four")
        page.insert_text((55, 300), "2. Second plain question")
        page.insert_text((55, 330), "(A) one (B) two (C) three (D) four")
        doc.save(path)
        doc.close()

    def test_stem_overlap(self):
        self.assertGreater(u._stem_overlap("如圖所示求面積", "如圖所示，求面積為何"), 0.5)
        self.assertEqual(u._stem_overlap("完全無關", "如圖所示求面積"), 0.0)

    def test_generate_crops(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            pdf = td / "exam.pdf"
            self._make_pdf(pdf)
            exam = {"id": "115-4y-00-ma", "examType": "multiple_choice",
                    "questions": [
                        {"number": 1, "groupStem": "",
                         "question": "First question as shown in figure",
                         "options": dict.fromkeys("ABCD", "x"),
                         "sourcePages": [2],
                         "qualityFlags": ["figure_or_table_reference"]},
                        {"number": 2, "groupStem": "",
                         "question": "Second plain question",
                         "options": dict.fromkeys("ABCD", "x"),
                         "sourcePages": [2], "qualityFlags": []},
                    ]}
            made, failures = u.generate_crops(
                pdf, exam, "115-4y-00-ma", td / "images")
            self.assertEqual(failures, [])
            self.assertEqual(made, 1)
            self.assertEqual(exam["questions"][0]["image"],
                             "data/images/115-4y-00-ma/q1.webp")
            self.assertTrue((td / "images/115-4y-00-ma/q1.webp").exists())
            self.assertNotIn("image", exam["questions"][1])
            # Idempotent: second run reuses the existing image.
            made2, failures2 = u.generate_crops(
                pdf, exam, "115-4y-00-ma", td / "images")
            self.assertEqual((made2, failures2), (1, []))

class ReferenceBoxTests(unittest.TestCase):
    def test_reference_box_stripped_from_q1(self):
        # Regression: 115 math(A) Q1 included "414 ≈ log2 0.3010 ..." because
        # the line "1.414" was mistaken for the real question 1 marker.
        text = (
            "數學(A)參考公式\n"
            "1. 點到直線的距離公式\n"
            "4. 參考數值：\n2\n1.414\n≈\n，log2\n0.3010\n≈\n"
            "1. 有30 位同學透過外賣平台下單買飲料，統計結果如表 ( 一 )。\n"
            "(A) 甲 (B) 乙 (C) 丙 (D) 丁\n"
            "2. 第二題題幹\n(A) 甲 (B) 乙 (C) 丙 (D) 丁\n"
        )
        pages = [{"number": 1, "text": "cover", "textSorted": "cover"},
                 {"number": 2, "text": text, "textSorted": text}]
        qs = u.parse_questions(pages, 115, 2)
        self.assertTrue(qs[0]["question"].startswith("有30"))
        self.assertNotIn("log2", qs[0]["question"])
        self.assertNotIn("0.3010", qs[0]["question"])
