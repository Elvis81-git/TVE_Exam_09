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


class RadicalBraceTests(unittest.TestCase):
    def test_radical_lost_flagged(self):
        # Regression: 115 CAP math Q3, √ is a vector drawing and
        # extracts as nothing: "若 √504 的最簡根式為 a√b" -> "a b".
        q = {"question": "若 504 的最簡根式為 a b,則 a + b 之值為何?",
             "groupStem": "",
             "options": {"A": "13", "B": "19", "C": "20", "D": "50"},
             "sourcePages": [2]}
        self.assertIn("garbled_text_crop_likely", u.quality_flags(q, {}))

    def test_radical_present_not_flagged(self):
        q = {"question": "若 √504 的最簡根式為 a√b,則 a + b 之值為何?",
             "groupStem": "",
             "options": {"A": "13", "B": "19", "C": "20", "D": "50"},
             "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(q, {}))

    def test_system_brace_lost_flagged(self):
        # Regression: 115 CAP math Q1, { is a vector drawing; the
        # two equations run together without the brace.
        q = {"question": "解二元一次聯立方程式 x + 2y = 5 "
                         "2x − 2y = 1 ,得 x 值為何?",
             "groupStem": "",
             "options": {"A": "-4", "B": "-2", "C": "2", "D": "4"},
             "sourcePages": [2]}
        self.assertIn("garbled_text_crop_likely", u.quality_flags(q, {}))

    def test_system_brace_present_not_flagged(self):
        q = {"question": "若二元一次聯立方程式 { 7x − 3y = 8 "
                         "3x − y = 8 的解為 x = a , y = b,"
                         "則 a + b 之值為何?",
             "groupStem": "",
             "options": {"A": "24", "B": "0", "C": "-4", "D": "-8"},
             "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(q, {}))

    def test_radical_brace_drawing_spans_flagged(self):
        # Synthetic PDF: radical = filled check glyph + vinculum
        # stroke; brace = tall narrow filled glyph. Neither is in
        # the text layer, so only the drawings reveal them.
        import tempfile
        import fitz
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "exam.pdf"
            doc = fitz.open()
            doc.new_page()  # cover
            page = doc.new_page()
            page.insert_text((55, 80), "1. Radical question 504")
            # radical glyph ~7x12pt at (150,68)-(157,80) + vinculum
            shape = page.new_shape()
            shape.draw_polyline([fitz.Point(150, 76), fitz.Point(153, 80),
                                 fitz.Point(157, 68), fitz.Point(156, 68),
                                 fitz.Point(153, 78), fitz.Point(151, 75),
                                 fitz.Point(150, 76)])
            shape.finish(fill=(0, 0, 0), closePath=True)
            shape.commit()
            page.draw_line(fitz.Point(157, 68), fitz.Point(180, 68))
            page.insert_text((55, 110), "(A) 13 (B) 19 (C) 20 (D) 50")
            page.insert_text((55, 160), "2. System question")
            # brace glyph ~5x34pt at (150,146)-(155,180), many items
            pts = [fitz.Point(154, 146 + 3 * i) if i % 2
                   else fitz.Point(150, 146 + 3 * i) for i in range(12)]
            shape = page.new_shape()
            shape.draw_polyline(pts + [fitz.Point(155, 180),
                                       fitz.Point(155, 146),
                                       fitz.Point(154, 146)])
            shape.finish(fill=(0, 0, 0), closePath=True)
            shape.commit()
            page.insert_text((55, 210), "(A) -4 (B) -2 (C) 2 (D) 4")
            page.insert_text((55, 260), "3. Plain question")
            page.insert_text((55, 290),
                             "(A) one (B) two (C) three (D) four")
            doc.save(pdf)
            doc.close()
            pages = u.pdf_pages(pdf)
            self.assertTrue(any(p["radicalSpans"] for p in pages))
            self.assertTrue(any(p["braceSpans"] for p in pages))
            questions = [
                {"number": 1, "question": "Radical question 504",
                 "options": {"A": "13", "B": "19", "C": "20", "D": "50"},
                 "sourcePages": [2], "qualityFlags": []},
                {"number": 2, "question": "System question",
                 "options": {"A": "-4", "B": "-2", "C": "2", "D": "4"},
                 "sourcePages": [2], "qualityFlags": []},
                {"number": 3, "question": "Plain question",
                 "options": {"A": "one", "B": "two", "C": "three",
                             "D": "four"},
                 "sourcePages": [2], "qualityFlags": []},
            ]
            u.flag_script_questions(pdf, pages, questions)
            self.assertIn("radical_crop_likely",
                          questions[0]["qualityFlags"])
            self.assertIn("brace_crop_likely",
                          questions[1]["qualityFlags"])
            self.assertEqual(questions[2]["qualityFlags"], [])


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

class FooterPollutionTests(unittest.TestCase):
    def test_strip_merged_footer(self):
        # Regression: 115 math(A) Q8 option D absorbed the page header
        # "115年四技數學(A)共同科目"; other papers merge
        # "國文 共同科目 共12頁 公告試題僅供參考" into the last option.
        text = ("8. 坐標平面上相異三點共線,斜率為多少?\n"
                "(A) 2 (B) 3 (C) 1 (D) 1\n"
                "115 年四技數學(A) 共同科目\n"
                "國文 共同科目 共 12 頁 公告試題僅供參考\n"
                "2. 下一題\n(A) 甲 (B) 乙 (C) 丙 (D) 丁\n")
        cleaned = u.strip_page_furniture(text, 115)
        self.assertNotIn("年四技", cleaned)
        self.assertNotIn("公告試題", cleaned)
        self.assertNotIn("共同科目", cleaned)
        self.assertIn("(D) 1", cleaned)
        self.assertIn("2. 下一題", cleaned)

    def test_garbled_axis_soup_flagged(self):
        # Q8's D option also absorbed Q7 graph axis labels; the fraction
        # options extract badly, so the question must get a crop image.
        q = {"question": "坐標平面上相異三點共線,直線BC的斜率為多少?",
             "groupStem": "",
             "options": {"A": "2", "B": "3", "C": "1",
                         "D": "1 x y -1 O -2 x y -1 O -2 -1 x y -1 O 1 "
                              "-2 -1 -2 -3 x y O -1 -2"},
             "sourcePages": [3]}
        self.assertIn("garbled_text_crop_likely",
                      u.quality_flags(q, {}))

    def test_trailing_figure_labels_stripped_from_d(self):
        # Regression: 115 math(A) Q12 (D) 35 absorbed Q11 figure
        # labels "x / y / 輸入密碼" from the end of the page text layer.
        q, opts, found = u.split_options(
            "園遊會有7個攤位,選出3個有幾種組合?\n"
            "(A) 210 (B) 140 (C) 70 (D) 35\nx\ny\n輸入密碼\n")
        self.assertEqual(opts["D"], "35")

    def test_long_chinese_d_not_stripped_or_garbled(self):
        q, opts, found = u.split_options(
            "下列何者正確?\n(A) 甲說法正確無誤 (B) 乙說法正確無誤 "
            "(C) 丙說法正確無誤 (D) 丁說法正確無誤且有完整說明文字")
        self.assertIn("完整說明", opts["D"])
        qq = {"question": q, "groupStem": "", "options": opts,
              "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(qq, {}))

    def test_superscript_digit_line_not_deleted(self):
        # Regression: 115 math(A) Q15 exponent "5" sat on its own line
        # and was deleted as a page number.
        text = "15. 題幹\n(A)\n5\n100(0.88 )\n(B) 乙 (C) 丙 (D) 丁\n"
        cleaned = u.strip_page_furniture(text, 115)
        self.assertIn("\n5\n", cleaned)

    def test_displaced_exponent_flagged(self):
        q = {"question": "第6年價格為多少萬元?", "groupStem": "",
             "options": {"A": "5 100(0.88 )", "B": "5 100(1 0.12 ) −",
                         "C": "5 100(0.12 )", "D": "5 100(1 0.88 ) −"},
             "sourcePages": [5]}
        self.assertIn("garbled_text_crop_likely",
                      u.quality_flags(q, {}))

    def test_english_options_not_garbled(self):
        q = {"question": "Which is correct?", "groupStem": "",
             "options": {"A": "I have lived here since 2020 and I like it",
                         "B": "She goes to school by bus every morning",
                         "C": "They were playing soccer in the park",
                         "D": "He does not know where the station is"},
             "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(q, {}))

class FractionSplitTests(unittest.TestCase):
    def test_q8_fraction_split_flagged(self):
        # Regression: 115 math(A) Q8 (A)2 (B)3/2 (C)1 (D)1/2 extracted
        # (sorted) as A:"2 3" B:"2" C:"1 1" D:"2" with no flag once the
        # footer pollution that used to trip garbled detection was
        # stripped. Duplicate B==D + mixed digit pairs must flag it.
        q = {"question": "坐標平面上相異三點共線,直線BC的斜率為多少?",
             "groupStem": "",
             "options": {"A": "2 3", "B": "2", "C": "1 1", "D": "2"},
             "sourcePages": [3]}
        self.assertIn("garbled_text_crop_likely",
                      u.quality_flags(q, {}))

    def test_duplicate_options_flagged(self):
        q = {"question": "下列何者正確?", "groupStem": "",
             "options": {"A": "11", "B": "17", "C": "8", "D": "11"},
             "sourcePages": [2]}
        self.assertIn("garbled_text_crop_likely",
                      u.quality_flags(q, {}))

    def test_mixed_digit_pairs_flagged(self):
        q = {"question": "下列何者正確?", "groupStem": "",
             "options": {"A": "20", "B": "20 2", "C": "20 3", "D": "45"},
             "sourcePages": [2]}
        self.assertIn("garbled_text_crop_likely",
                      u.quality_flags(q, {}))

    def test_combination_options_not_flagged(self):
        # Uniform digit pairs are legitimate ①②-style combinations.
        q = {"question": "下列敘述何者正確?", "groupStem": "",
             "options": {"A": "1 2", "B": "1 3", "C": "2 4", "D": "3 4"},
             "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(q, {}))

    def test_distinct_numeric_options_not_flagged(self):
        q = {"question": "斜率為多少?", "groupStem": "",
             "options": {"A": "2", "B": "3", "C": "1", "D": "4"},
             "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(q, {}))

    def test_fraction_bar_span_flagged(self):
        # Synthetic PDF: fraction parts are full-size, so only the
        # horizontal bar drawing reveals the fraction.
        import tempfile
        import fitz
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "exam.pdf"
            doc = fitz.open()
            doc.new_page()  # cover
            page = doc.new_page()
            page.insert_text((55, 80), "1. Slope question")
            page.insert_text((55, 110), "(A) 2")
            page.insert_text((55, 140), "(B)")
            page.insert_text((98, 135), "3")   # numerator
            page.draw_line(fitz.Point(97, 140), fitz.Point(105, 140))
            page.insert_text((98, 155), "2")   # denominator
            page.insert_text((55, 185), "(C) 1 (D) 4")
            page.insert_text((55, 230), "2. Plain question")
            page.insert_text((55, 260), "(A) one (B) two (C) three (D) four")
            doc.save(pdf)
            doc.close()
            pages = u.pdf_pages(pdf)
            self.assertTrue(any(p["fractionSpans"] for p in pages))
            questions = [
                {"number": 1, "question": "Slope question",
                 "options": {"A": "2", "B": "3 2", "C": "1", "D": "4"},
                 "sourcePages": [2], "qualityFlags": []},
                {"number": 2, "question": "Plain question",
                 "options": {"A": "one", "B": "two", "C": "three",
                             "D": "four"},
                 "sourcePages": [2], "qualityFlags": []},
            ]
            u.flag_script_questions(pdf, pages, questions)
            self.assertIn("fraction_crop_likely",
                          questions[0]["qualityFlags"])
            self.assertEqual(questions[1]["qualityFlags"], [])

class DisplacedExponentStemTests(unittest.TestCase):
    def test_q21_displaced_exponents_flagged(self):
        # Regression: 115 math(A) Q21 (x-2)^2+(y+2)^2=4, L:3x-4y+1=0
        # extracted (content order) with exponents/coefficients
        # displaced to the front and no quality flag / crop image.
        q = {"question": "已知圓C:\n2 2 ( 2) ( 2) 4 x y − + + = 與直線"
                         "L:3 4 1 0 x y − + = 。試問下列敘述何者正確?",
             "groupStem": "",
             "options": {"A": "圓C 與直線L 交於相異兩點,且直線L 通過圓C 的圓心",
                         "B": "圓C 與直線L 交於相異兩點,且直線L 未通過圓C 的圓心",
                         "C": "圓C 與直線L 相切",
                         "D": "圓C 與直線L 不相交"},
             "sourcePages": [6]}
        self.assertIn("garbled_text_crop_likely",
                      u.quality_flags(q, {}))

    def test_q21_sorted_trailing_exponents_flagged(self):
        # Sorted extraction leaves exponents trailing: "( x - 2) 2 +".
        q = {"question": "已知圓C: ( x − 2) 2 + ( y + 2) 2 = 4 與直線"
                         "L:3 x − 4 y + 1 = 0 。試問下列敘述何者正確?",
             "groupStem": "",
             "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"},
             "sourcePages": [6]}
        self.assertIn("garbled_text_crop_likely",
                      u.quality_flags(q, {}))

    def test_missing_operand_and_displaced_function_flagged(self):
        for stem in ("已知a , b 為實數,且 αβ = , α + β > 0",
                     "已知 ( ) f x 為多項式,且 f ( − 1) = −、8",
                     "已知i = −。若將 ( 1 + 2 i ) 化成a + b i 之形式"):
            q = {"question": stem, "groupStem": "",
                 "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"},
                 "sourcePages": [6]}
            self.assertIn("garbled_text_crop_likely",
                          u.quality_flags(q, {}), stem)

    def test_plain_stems_not_flagged(self):
        # Plain word problem and a legitimate fill-in blank must not
        # trip the displaced-exponent patterns.
        for stem, opts in (
                ("運動會的大隊接力有6 組進入決賽,取前三名授與冠軍、"
                 "亞軍和季軍,共有幾種可能情況?",
                 {"A": "20", "B": "60", "C": "120", "D": "720"}),
                ("下列何者最適合填入 ( ) 中?",
                 {"A": "甲詞", "B": "乙詞", "C": "丙詞", "D": "丁詞"})):
            q = {"question": stem, "groupStem": "", "options": opts,
                 "sourcePages": [6]}
            self.assertNotIn("garbled_text_crop_likely",
                             u.quality_flags(q, {}), stem)

    def test_first_line_superscript_assigned_to_own_question(self):
        # Regression: a superscript on a question's first line sits
        # above that line's top edge (115 math(A) Q21: exponent spans
        # y=673.5, marker line y=674.4), so bounds starting exactly
        # at the marker assigned it to the previous question.
        import tempfile
        import fitz
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "exam.pdf"
            doc = fitz.open()
            doc.new_page()  # cover
            page = doc.new_page()
            page.insert_text((55, 100), "1. Plain question")
            page.insert_text((55, 130), "(A) one (B) two (C) three (D) four")
            page.insert_text((55, 200), "2. Circle equation question")
            # Exponent span above the Q2 line's top edge.
            page.insert_text((230, 194), "2", fontsize=7)
            page.insert_text((55, 230), "(A) one (B) two (C) three (D) four")
            doc.save(pdf)
            doc.close()
            pages = u.pdf_pages(pdf)
            questions = [
                {"number": 1, "question": "Plain question",
                 "options": {"A": "one", "B": "two", "C": "three",
                             "D": "four"},
                 "sourcePages": [2], "qualityFlags": []},
                {"number": 2, "question": "Circle equation question",
                 "options": {"A": "one", "B": "two", "C": "three",
                             "D": "four"},
                 "sourcePages": [2], "qualityFlags": []},
            ]
            u.flag_script_questions(pdf, pages, questions)
            self.assertEqual(questions[0]["qualityFlags"], [])
            self.assertIn("superscript_subscript_crop_likely",
                          questions[1]["qualityFlags"])

class CircledNumberTests(unittest.TestCase):
    def test_clean_preserves_circled_numbers(self):
        # Regression: 115 商業與管理群專業一 Q8 uses ①② markers;
        # NFKC in clean() folded them to bare digits, gluing the
        # marker to the following number ("上述1甲公司", "1 1.1、2$160,000").
        self.assertEqual(
            u.clean("上述①甲公司的酸性測驗比率、②乙公司的平均應收帳款"),
            "上述①甲公司的酸性測驗比率、②乙公司的平均應收帳款")
        self.assertEqual(u.clean("① 1.1、②$160,000"), "① 1.1、②$160,000")
        self.assertEqual(u.clean("①、②、③、④、⑤"), "①、②、③、④、⑤")
        # Fullwidth text still normalizes as before.
        self.assertEqual(u.clean("ＡＢＣ　１２３"), "ABC 123")
        # Parenthesized forms stay readable via NFKC.
        self.assertEqual(u.clean("⑴甲 ⑵乙"), "(1)甲 (2)乙")

    def test_q8_circled_options_parse(self):
        text = (
            "1. 甲公司 2025 年的流動比率為 1.5。上述①甲公司的酸性測驗"
            "比率、②乙公司的平均應收帳款,依序何者正確?\n"
            "(A) ① 1.1、②$160,000 (B) ① 1.1、②$200,000\n"
            "(C) ① 1.3、②$160,000 (D) ① 1.3、②$200,000\n"
            "2. 下一題\n(A) 甲 (B) 乙 (C) 丙 (D) 丁\n"
        )
        pages = [{"number": 1, "text": "cover", "textSorted": "cover"},
                 {"number": 2, "text": text, "textSorted": text}]
        qs = u.parse_questions(pages, 115, 2)
        self.assertIn("上述①甲公司", qs[0]["question"])
        self.assertIn("②乙公司", qs[0]["question"])
        self.assertEqual(qs[0]["options"]["A"], "① 1.1、②$160,000")
        self.assertEqual(qs[0]["options"]["D"], "① 1.3、②$200,000")
        # Restored markers are readable text: no crop flag needed.
        qs[0]["sourcePages"] = [2]
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(qs[0], {}))


class FixRound20261215Tests(unittest.TestCase):
    """Audit fix round: option tails, tables, sup/sub, radical loss."""

    def test_option_page_number_tail_cut(self):
        self.assertEqual(u.clean_option_tail("soft\n- 3-"), "soft")
        self.assertEqual(u.clean_option_tail("quick -4-"), "quick")

    def test_option_header_and_group_leak_cut(self):
        # 113-4y-09-1 Q17 (D) absorbed header + next group.
        self.assertEqual(
            u.clean_option_tail(
                "儲值卡支付\n113 年四技商業與管理群、外語群英語類、"
                "外語群日語類 專業科目(一) ▲ 閱讀下文,回答第18-19 題"
                "因應半導體產業蓬勃發展"),
            "儲值卡支付")
        # Header without year, with page number.
        self.assertEqual(
            u.clean_option_tail(
                "客群為主 商業與管理群、外語群英語類、外語群日語類"
                " 專業科目(一) -4-"),
            "客群為主")
        self.assertEqual(
            u.clean_option_tail(
                "業者因仿效外國而成功\n共12 頁 國文 共同科目 "
                "公告試題僅供參考"),
            "業者因仿效外國而成功")

    def test_next_group_poem_box_leak_cut(self):
        # 114 國文 Q23 (D) absorbed the following group's side-box
        # poems 〈詠月〉/〈對菊有感〉.
        self.assertEqual(
            u.clean_option_tail(
                "旦視而暮撫,已去而復顧。甚者爪其膚以驗其生枯,"
                "搖其本以觀其疏密 〈詠月〉 憶年八九學堂遊, "
                "似鏡如鉤誦不休。 中歲始知真樂處, 躍金沉璧岳陽樓。 "
                "〈對菊有感〉 人情那似物無情, 觸境年來漸不平。"),
            "旦視而暮撫,已去而復顧。甚者爪其膚以驗其生枯,"
            "搖其本以觀其疏密")
        # Options that themselves quote a poem / mention a title
        # without verse after it are legitimate and kept.
        for legit in (
                "〈靜夜思〉床前明月光,疑是地上霜。",
                "李白〈靜夜思〉:床前明月光,疑是地上霜。",
                "關鍵 / 莊子〈庖丁解牛〉",
                "十四世紀的韓國士大夫,大多不能直接閱讀漢文的〈岳陽樓記〉"):
            self.assertEqual(u.clean_option_tail(legit), legit)

    def test_legit_option_mentions_kept(self):
        self.assertEqual(
            u.clean_option_tail("屬於專業科目(一)的範圍,應加強練習"),
            "屬於專業科目(一)的範圍,應加強練習")
        self.assertEqual(
            u.clean_option_tail("參加113年四技統測的學生"),
            "參加113年四技統測的學生")

    def test_group_leak_becomes_pending_group(self):
        text = (
            "17. 林小明付款時,是採用哪一種金流交易方式?\n"
            "(A) 行動支付 (B) 第三方支付 (C) 簽帳卡支付 "
            "(D) 儲值卡支付\n113 年四技商業與管理群、外語群英語類、"
            "外語群日語類 專業科目(一) ▲ 閱讀下文,回答第18-19 題\n"
            "因應半導體產業蓬勃發展,菁英半導體公司對外招募人才。\n"
            "18. 下列敘述何者正確?\n"
            "(A) 甲 (B) 乙 (C) 丙 (D) 丁\n"
            "19. 下列敘述何者正確?\n"
            "(A) 甲 (B) 乙 (C) 丙 (D) 丁\n"
        )
        pages = [{"number": 1, "text": "cover", "textSorted": "cover"},
                 {"number": 2, "text": text, "textSorted": text}]
        qs = {q["number"]: q for q in u.parse_questions(pages, 113, 19)}
        self.assertEqual(qs[17]["options"]["D"], "儲值卡支付")
        self.assertIn("因應半導體產業", qs[18]["groupStem"])
        self.assertIn("因應半導體產業", qs[19]["groupStem"])

    def test_accounting_table_flagged(self):
        for stem in (
            "下列為某公司之存貨相關資料:\n項目\n數量\n單價期初存貨\n"
            "10 單位\n$ 4 第一次進貨\n100 單位\n$ 5",
            "甲企業X6 年度調整後虛帳戶餘額如下所示: 銷貨收入 "
            "$1,650,000\n銷貨折讓 $50,000 進貨 800,000\n"
            "進貨退出 14,000 薪資支出 300,000",
            "下列項目是否包含在國內生產毛額 ( GDP ) 中?\n"
            "項目國內生產毛額 (GDP) 國民所得淨額 (NNI)",
            "有關下列資產之貨幣屬性何者正確?\n資產信用貨幣本位貨幣準貨幣",
        ):
            q = {"question": stem, "groupStem": "",
                 "options": dict.fromkeys("ABCD", "x"),
                 "sourcePages": [2]}
            self.assertIn("table_crop_likely", u.quality_flags(q, {}),
                          stem[:30])

    def test_plain_accounting_stem_not_table_flagged(self):
        q = {"question": "甲公司賒銷商品 $3,000,下列分錄何者正確?",
             "groupStem": "", "options": dict.fromkeys("ABCD", "x"),
             "sourcePages": [2]}
        self.assertNotIn("table_crop_likely", u.quality_flags(q, {}))

    def test_restore_scientific_and_units(self):
        self.assertEqual(
            u.restore_scripts("能量約為8.4 × 10 13 焦耳"),
            "能量約為8.4 × 10<sup>13</sup> 焦耳")
        self.assertEqual(
            u.restore_scripts("導磁係數為 4 π × 10– 7亨利 / 公尺"),
            "導磁係數為 4 π × 10<sup>-7</sup>亨利 / 公尺")
        self.assertEqual(
            u.restore_scripts("80 W · m- 2 · °C - 1,面積 100 m 2,"),
            "80 W · m<sup>-2</sup> · °C<sup>-1</sup>,面積 100 m<sup>2</sup>,")
        self.assertEqual(
            u.restore_scripts("密度 1500 kg ∙ m–3,顆粒 3 g · cm-3"),
            "密度 1500 kg ∙ m<sup>-3</sup>,顆粒 3 g · cm<sup>-3</sup>")
        # Variable subtraction is not a unit exponent.
        self.assertEqual(u.restore_scripts("若 m - 2 = 3"), "若 m - 2 = 3")

    def test_restore_chemical_and_log_and_power(self):
        self.assertEqual(
            u.restore_scripts("吸收 CO2 與 H2SO4,甲烷 CH 4、乙烷 C 2 H 6"),
            "吸收 CO<sub>2</sub> 與 H<sub>2</sub>SO<sub>4</sub>,"
            "甲烷 CH<sub>4</sub>、乙烷 C<sub>2</sub>H<sub>6</sub>")
        self.assertEqual(
            u.restore_scripts("37 × log 10 ( x ) + 31"),
            "37 × log<sub>10</sub>( x ) + 31")
        self.assertEqual(
            u.restore_scripts("v ( t ) =27t 2 +52t+1262"),
            "v ( t ) =27t<sup>2</sup> +52t+1262")
        # Non-chemical tokens stay untouched.
        self.assertEqual(
            u.restore_scripts("X6 年度 GDP 與 B2B 電商"),
            "X6 年度 GDP 與 B2B 電商")

    def test_radical_lost_trig_flagged(self):
        # 114-4y-04-1 Q13: 50√2 sin(500t) V, options 5√2 A …
        q = {"question": "交流電路中,電感為 20 mH 其端電壓為"
                         "50 2 sin(500 )V t ,則電感電流的有效值為何?",
             "groupStem": "",
             "options": {"A": "5 A", "B": "5 2 A",
                         "C": "10 A", "D": "10 2 A"},
             "sourcePages": [2]}
        self.assertIn("garbled_text_crop_likely", u.quality_flags(q, {}))


class FixRound2Tests(unittest.TestCase):
    """Gemini recheck round 2: slash units, page/section leakage,
    figure-label contamination, stem layout tails."""

    def test_restore_slash_unit_exponents(self):
        for raw, want in (
            ("加速度為 10 m / s 2", "加速度為 10 m / s<sup>2</sup>"),
            ("210 kgf / cm 2", "210 kgf / cm<sup>2</sup>"),
            ("g / m 2", "g / m<sup>2</sup>"),
            ("9.0 g / cm 3", "9.0 g / cm<sup>3</sup>"),
            ("43 kg / mm 2", "43 kg / mm<sup>2</sup>"),
            ("10 rad / s 2", "10 rad / s<sup>2</sup>"),
            ("重力加速度為10 m/s 2", "重力加速度為10 m/s<sup>2</sup>"),
            ("體積流率 0.00314 m3 ∙ s-1",
             "體積流率 0.00314 m<sup>3</sup> ∙ s<sup>-1</sup>"),
        ):
            self.assertEqual(u.restore_scripts(raw), want, raw)

    def test_restore_radical_and_chem_before_cjk(self):
        # 112-4y-03-2 Q30: 220√3 V; 113-4y-05-2 Q49 group stem.
        self.assertEqual(u.restore_scripts("三相 220 3 V、60 Hz"),
                         "三相 220√3 V、60 Hz")
        self.assertEqual(
            u.restore_scripts("以 0.1 M AgNO3標準水溶液滴定"),
            "以 0.1 M AgNO<sub>3</sub>標準水溶液滴定")
        self.assertEqual(u.restore_scripts("甲烷 CH 4標準"),
                         "甲烷 CH<sub>4</sub>標準")

    def test_page_number_and_section_leakage_cut(self):
        self.assertEqual(u.clean_leakage("-2- 一、選擇題"), "一、選擇題")
        self.assertEqual(u.clean_leakage("so far -6- IV."), "so far")
        self.assertEqual(
            u.clean_leakage("athlete. -10- 二、非選擇題 (共16分)"),
            "athlete.")
        self.assertEqual(
            u.clean_leakage("③、⑤ 飯讓桌菜呈美味\n二、寫作測驗 "
                            "(共24分)\n請寫一篇文章"),
            "③、⑤ 飯讓桌菜呈美味")
        self.assertEqual(u.clean_leakage("- 3-\n參考附圖\n-4-\n- 5-\n-6-"),
                         "參考附圖")
        self.assertEqual(u.clean_leakage("絕對濕度 -10-\n-11-"), "絕對濕度")

    def test_real_content_lookalikes_kept(self):
        # Verified against official PDFs: these are real content.
        for text in ("6 - 6 - 4 - 2 型鉬系高速鋼",   # 112-01-2 Q1 C
                     "4 - 乙基 - 2 - 庚烯",          # 113-05-2 Q11 B
                     "2,3 - 二甲基 - 3 - 乙基 - 1 - 戊烯",
                     "① – 10 °、② – 8 °、③ 8 °",   # 113-01-2 Q23
                     "二、文法:第6 - 15 題"):        # 113-16-2 Q6 group
            self.assertEqual(u.clean_leakage(text), text, text)

    def test_figure_label_contamination_flagged(self):
        cases = [
            # 112 math A Q4 / 112-01-1 Q14 / 112-08-2 Q32 / 112-20-2 Q15
            {"question": "有幾種搭配方式?",
             "options": {"A": "12", "B": "24", "C": "36", "D": "48\nx y"}},
            {"question": "下列敘述何者正確?",
             "options": {"A": "側向壓力會減輕", "B": "上升作用力減小",
                         "C": "接觸磨損會增大",
                         "D": "傾斜角將會減小\n① ②"}},
            {"question": "他必須做什麼動作?",
             "options": {"A": "使用雲端運算", "B": "安裝防毒軟體",
                         "C": "輸入資料預處理",
                         "D": "提高電腦的運算能力\n/ a b * 3 – 4 5"}},
            {"question": "發票收據會是多少金額?",
             "options": {"A": "655 元", "B": "603 元", "C": "141 元",
                         "D": "135 元\n52.1公尺 41公尺 28.7公尺 37.9公尺"}},
            # 113-05-1 Q26/Q31 figure captions on (D)
            {"question": "下列有關蒸餾的敘述,何者正確?",
             "options": {"A": "簡單蒸餾是一種批次進料的方法,濃度維持固定",
                         "B": "回流比恆小於 1",
                         "C": "全回流時所需蒸餾板數最少,稱為理論板數",
                         "D": "可由泡點線獲得平衡液相的組成\n"
                              "三用電表甘汞電極氯化鉀藥粉銀線高分子塞"}},
            # 114-08-1 Q48 / 114-15-2 Q20 / 114-03-2 Q9
            {"question": "關於四種基本交互作用,下列何者正確?",
             "options": {"A": "弱交互作用僅發生在β衰變中",
                         "B": "重力最弱但作用範圍可達無窮遠",
                         "C": "電子不受重力影響",
                         "D": "強交互作用的作用範圍僅次於重力\n"
                              "側視圖乙區域甲區域電源"}},
            {"question": "Which flowchart correctly represents the process?",
             "options": {
                 "A": "CustomerRequests PreparationProject "
                      "RecruitmentTranslator TranslationProcess",
                 "B": "CustomerRequests RecruitmentTranslator "
                      "PreparationProject AssuranceQuality",
                 "C": "CustomerRequests AssuranceQuality "
                      "PreparationProject RecruitmentTranslator",
                 "D": "CustomerRequests TranslationProcess "
                      "AssuranceQuality PreparationProject"}},
            {"question": "若VR 為可變電阻器,則何者接線正確?\nVR2 VR 場",
             "options": {"A": "電源端", "B": "電源端VR1 繞 場繞組組\nVR 場",
                         "C": "電源端 場繞組", "D": "電源端VR 繞"}},
            # 112 國文 Q38 circled combos + chart labels
            {"question": "依序相當於右圖的哪個理由?",
             "options": {"A": "①、④", "B": "②、③ 臺灣人喜歡吃飯的原因",
                         "C": "②、④ ①吃飯才有飽足感",
                         "D": "③、⑤ ②米食種類變化多"}},
        ]
        for q in cases:
            q.setdefault("groupStem", "")
            q.setdefault("sourcePages", [2])
            self.assertIn("garbled_text_crop_likely",
                          u.quality_flags(q, {}), q["question"][:30])

    def test_stem_figure_layout_flagged(self):
        cases = [
            # 112 國文 Q21 / 113 國文 Q10 / 114 土木一 Q3 / 113 日語二 Q2
            "甲、乙二圖出自《宏道流插花圖》,對①、②的研判應是:\n"
            "甲 乙\n梅 富士松\n菊水仙",
            "這段話若依下框所示,繪製魚骨圖,{}、〔〕最適合填入何者?\n"
            "① ①-1 ② ②-1",
            "在何種受力條件下,AD 構件不會產生剪力?\n"
            "條件甲 條件乙\n條件丙 條件丁",
            "根據以下的符號和詞語組合,填入畫線處:\n"
            ":オレンジ:みかん :グレープ:ぶどう\n:ピーチ:もも :____:さくらんぼ",
        ]
        for stem in cases:
            q = {"question": stem, "groupStem": "",
                 "options": dict.fromkeys("ABCD", "x"),
                 "sourcePages": [2]}
            self.assertIn("garbled_text_crop_likely",
                          u.quality_flags(q, {}), stem[:30])

    def test_plain_multiline_not_flagged(self):
        q = {"question": "下列敘述何者正確?",
             "groupStem": "",
             "options": {"A": "第一行說明。\n第二行補充說明,內容完整。",
                         "B": "乙選項的說明文字。", "C": "丙選項說明。",
                         "D": "丁選項說明。"},
             "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(q, {}))


class Rescan20261224Tests(unittest.TestCase):
    """Defect classes from the 2026-12-24 full-bank rescan."""

    def test_ion_charge_markup(self):
        cases = {
            "CrO4 2– 與 Cr2O7 2–": "CrO<sub>4</sub><sup>2–</sup>",
            "含 Cr 3 + 與 Fe 2 +": "Cr<sup>3+</sup>",
            "Mg 2+ 離子": "Mg<sup>2+</sup>",
            "COP28 氣候大會": "COP28",
        }
        for src, want in cases.items():
            self.assertIn(want, u.restore_scripts(src), src)
        self.assertNotIn("COP<sub>", u.restore_scripts("COP28 氣候大會"))

    def test_sqrt_restored(self):
        self.assertIn("50√2 N", u.restore_scripts("50 2 N"))
        self.assertIn("500√5 N", u.restore_scripts("500 5 N"))

    def test_cid_garble_detection(self):
        garbled = ("⯙⸛朊∝ἄㇳ㱽侴妨炻⤪⚾ ( Ḵ ) 炻ʂ↿ỽ侭㬋䡢烎 ⚾(Ḵ) ġ ġ "
                   "−層㱽㗗ẍ㨇䷓㊤忋䘬㓰㝄 墅伖喅埻䘬䳬⎰㓰㝄")
        self.assertTrue(u._cid_garbled(garbled))
        self.assertFalse(u._cid_garbled("下列敘述何者正確？請選出最適當的答案。"))
        self.assertFalse(u._cid_garbled("あのう、水道工事は予定どおり終わるんですか。"))

    def test_group_range_dash_variants(self):
        for marker in ("回答第46–48 題", "回答第46-48 題",
                       "回答46~48 題", "回答第46至48 題"):
            self.assertRegex(marker, u.GROUP_MARKER_RE.pattern
                             if hasattr(u.GROUP_MARKER_RE, "pattern")
                             else u.GROUP_MARKER_RE)
