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
