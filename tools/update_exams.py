#!/usr/bin/env python3
"""Discover, download and parse official TVE exam PDFs.

The official year page is fetched and its downloader.php?obj=<base64>
links are decoded; filenames are never guessed blindly. A year is
published only when every expected paper parses and validates.
Quality flags (image/formula/table dependence) are recorded, not hidden.
Output is manifest + one JSON per exam for lazy loading on GitHub Pages.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import datetime as dt
import json
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

import fitz  # PyMuPDF

BASE = "https://web1.tcte.edu.tw/EXAM/{year}_4y/"
UA = {"User-Agent": "TVE-Exam-Automation/1.0 (school practice site updater)"}

CATEGORIES = {
    "00": "共同科目", "01": "機械群", "02": "動力機械群",
    "03": "電機與電子群電機類", "04": "電機與電子群資電類",
    "05": "化工群", "06": "土木與建築群", "07": "設計群",
    "08": "工程與管理類", "09": "商業與管理群", "10": "衛生與護理類",
    "11": "食品群", "12": "家政群幼保類", "13": "家政群生活應用類",
    "14": "農業群", "15": "外語群英語類", "16": "外語群日語類",
    "17": "餐旅群", "18": "海事群", "19": "水產群", "20": "藝術群影視類",
}
COMMON = {
    "c": ("國文", "國文科"), "e": ("英文", "英文科"),
    "ma": ("數學(A)", "數學(A)"), "mb": ("數學(B)", "數學(B)"),
    "mc": ("數學(C)", "數學(C)"),
}
SHARED_SOURCE = {
    ("03", "1"): ("04", "1"), ("13", "1"): ("12", "1"),
    ("15", "1"): ("09", "1"), ("16", "1"): ("09", "1"),
}
PRACTICAL = {("07", "2")}

OPTION_RE = re.compile(r"\(([A-D])\)")
QUESTION_RE = re.compile(r"(?m)^\s*(\d{1,2})\s*[.．、]\s*")
FIGURE_WORDS = (
    "如圖", "下圖", "圖(", "圖（", "圖一", "圖二", "圖三", "圖四", "圖五",
    "下表", "表(", "表（", "表一", "表二", "表三", "圖表", "示意圖",
    "電路圖", "流程圖", "座標圖", "統計圖", "地圖", "照片", "圖片",
    "圖形", "圖示",
)
GROUP_HINTS = (
    "題組", "閱讀下文", "閱讀下列", "依據下文", "依據下列", "請閱讀",
    "下文為", "下列文章", "閱讀測驗", "克漏字", "文意選填", "段落重組",
    "依據下表", "依據下圖",
)


def fetch(url, timeout=45, retries=3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e
            if isinstance(e, urllib.error.HTTPError) and e.code == 404:
                raise
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"fetch failed {url}: {last}")


def discover(year):
    page = BASE.format(year=year)
    html = fetch(page).decode("utf-8", "ignore")
    out = {}
    for obj in re.findall(r"downloader\.php\?obj=([A-Za-z0-9+/=]+)", html):
        try:
            name = base64.b64decode(obj).decode("utf-8")
        except Exception:
            continue
        out[name] = page + "downloader.php?obj=" + obj
    if not out:
        raise RuntimeError(f"{year}: official page contained no download links")
    return out


def expected_papers():
    papers = []
    for code, (short, full) in COMMON.items():
        papers.append(("00", code, short, full))
    for cat in [f"{i:02d}" for i in range(1, 21)]:
        for subj in ("1", "2"):
            papers.append((cat, subj, "專業一" if subj == "1" else "專業二", None))
    return papers


def source_key(cat, subj):
    return SHARED_SOURCE.get((cat, subj), (cat, subj))


def clean(text):
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\u00ad", "").replace("ˉ", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(" \n")


def join_lines(text):
    parts = []
    for para in re.split(r"\n\s*\n", text):
        lines = [clean(x) for x in para.splitlines() if clean(x)]
        if not lines:
            continue
        buf = lines[0]
        for line in lines[1:]:
            cjk = ("\u4e00" <= buf[-1] <= "\u9fff") and ("\u4e00" <= line[0] <= "\u9fff")
            buf += line if cjk else " " + line
        parts.append(clean(buf))
    return "\n".join(parts)


def strip_page_furniture(text, year):
    lines = []
    for line in text.splitlines():
        s = clean(line)
        if not s:
            lines.append("")
            continue
        if s == "公告試題僅供參考":
            continue
        if re.fullmatch(r"-?\s*\d+\s*-?", s):
            continue
        if re.search(rf"{year}\s*年四技", s) and ("頁" in s or "共" in s):
            continue
        if re.fullmatch(r"第\s*\d+\s*頁.*", s) or re.fullmatch(r"共\s*\d+\s*頁", s):
            continue
        lines.append(line)
    return "\n".join(lines)



def pdf_pages(path):
    doc = fitz.open(path)
    pages = []
    for i, page in enumerate(doc, start=1):
        images = []
        for img in page.get_image_info(xrefs=True):
            bbox = img.get("bbox") or (0, 0, 0, 0)
            w, h = abs(bbox[2] - bbox[0]), abs(bbox[3] - bbox[1])
            if w >= 35 and h >= 25:
                images.append({"width": round(w, 1), "height": round(h, 1)})
        pages.append({
            "number": i, "text": page.get_text("text"),
            "textSorted": page.get_text("text", sort=True),
            "images": images, "drawings": len(page.get_drawings()),
        })
    return pages


def subject_full_name(pages, subj, fallback):
    if fallback:
        return fallback
    first = clean(pages[0]["text"]) if pages else ""
    m = re.search(r"專業科目\s*[（(]([一二])[）)]\s*[:：]?\s*([^\n【]{2,90})", first)
    if m:
        name = clean(m.group(2)).replace(" ", "")
        name = re.split(r"【|注意事項", name)[0]
        return f"專業科目({m.group(1)})：{name}"
    return "專業科目(一)" if subj == "1" else "專業科目(二)"


def parse_answers(path):
    doc = fitz.open(path)
    text = "\n".join(p.get_text("text") for p in doc)
    tokens = [clean(x) for x in text.splitlines() if clean(x)]
    answers = {}
    for i, tok in enumerate(tokens[:-1]):
        if re.fullmatch(r"\d{1,2}", tok):
            nxt = tokens[i + 1].replace(" ", "")
            if re.fullmatch(r"[A-D]{1,4}", nxt) or nxt in {"送分", "一律給分"}:
                answers.setdefault(int(tok), nxt)
    if len(answers) < 10:
        for n, a in re.findall(r"(?<!\d)(\d{1,2})\s+([A-D]{1,4}|送分|一律給分)(?![A-Za-z])", text):
            answers.setdefault(int(n), a)
    return answers


def option_sequence(body):
    # Two-column layouts may extract options out of order (e.g. B A C D).
    first = {}
    for m in OPTION_RE.finditer(body):
        first.setdefault(m.group(1), m)
    if len(first) != 4:
        return [first[k] for k in sorted(first, key=lambda k: first[k].start())]
    return sorted(first.values(), key=lambda m: m.start())


def split_options(body):
    seq = option_sequence(body)
    if len(seq) != 4:
        return clean(body), {}, [m.group(1) for m in seq]
    question = join_lines(body[:seq[0].start()])
    options = {}
    for i, m in enumerate(seq):
        end = seq[i + 1].start() if i < 3 else len(body)
        options[m.group(1)] = join_lines(body[m.end():end])
    return question, options, list(options)


def quality_flags(q, page_meta):
    flags = []
    text = " ".join([
        q.get("groupStem", ""), q.get("question", ""),
        " ".join(q.get("options", {}).values()),
    ])
    if any(w in text for w in FIGURE_WORDS):
        flags.append("figure_or_table_reference")
    if any(not v.strip() for v in q.get("options", {}).values()):
        flags.append("empty_option_text_image_likely")
    if len(q.get("question", "").strip()) < 4:
        flags.append("very_short_question_text")
    if "�" in text:
        flags.append("replacement_character")
    symbols = sum(text.count(c) for c in "=<>≤≥√∫∑πθλΩαβγΔ±×÷")
    if symbols >= 3:
        flags.append("formula_heavy_check_original")
    pages = q.get("sourcePages") or []
    if any(page_meta.get(p, {}).get("images") for p in pages) and (
        "figure_or_table_reference" in flags
        or "empty_option_text_image_likely" in flags
    ):
        flags.append("page_contains_images")
    return sorted(set(flags))


def parse_questions(pages, year, expected, text_key="text"):
    chunks, spans, pos = [], [], 0
    for p in pages[1:]:
        t = strip_page_furniture(p[text_key], year)
        chunks.append(t)
        spans.append((pos, pos + len(t), p["number"]))
        pos += len(t) + 1
    full = "\n".join(chunks)
    # Math papers print a numbered reference-formula list before Q1.
    ref = full.find("參考公式")
    if ref >= 0:
        ones = [m.start() for m in re.finditer(r"(?m)^\s*1\s*[.．、]\s*", full[ref:])]
        if len(ones) >= 2:
            full = full[:ref] + "\n" + full[ref + ones[1]:]

    def page_at(offset):
        for a, b, n in spans:
            if a <= offset <= b:
                return n
        return spans[-1][2] if spans else 1

    candidates = [(int(m.group(1)), m.start(), m.end())
                  for m in QUESTION_RE.finditer(full)]
    starts, want = [], 1
    limit = expected or 60
    for n, a, b in candidates:
        if n == want and want <= limit:
            starts.append((n, a, b))
            want += 1
    # Column extraction can place a later question before earlier ones
    # (e.g. Q49 before a Q47-48 group). Fill any missing numbers from
    # their first unused occurrence, then process in document order.
    found = {n for n, _, _ in starts}
    used = {a for _, a, _ in starts}
    for n in range(1, limit + 1):
        if n not in found:
            for cn, a, b in candidates:
                if cn == n and a not in used:
                    starts.append((cn, a, b)); used.add(a); break
    starts.sort(key=lambda x: x[1])

    questions, pending_group, group_range = [], "", None
    if starts:
        preamble = clean(full[:starts[0][1]])
        if len(preamble) > 120:
            pending_group = preamble
            m = re.search(r"第\s*(\d+)\s*[-－~至]\s*(\d+)\s*題", preamble)
            group_range = (int(m.group(1)), int(m.group(2))) if m else None
    for idx, (n, a, b) in enumerate(starts):
        end = starts[idx + 1][1] if idx + 1 < len(starts) else len(full)
        segment = full[b:end]
        question, options, found = split_options(segment)
        trailing = ""
        if options and idx + 1 < len(starts):
            seq = option_sequence(segment)
            if len(seq) == 4:
                after_d = segment[seq[3].end():]
                split = re.search(
                    r"\n\s*\n\s*(?=(?:[一二三四五六七八九十]+[、.]|"
                    r"第[一二三四五六七八九十\d]+部分|題組|閱讀|依據|"
                    r"請閱讀|下文|下列文章|[ⅠⅡⅢⅣⅤ▲●]))",
                    after_d,
                )
                if split:
                    trailing = clean(after_d[split.start():])
                    options["D"] = join_lines(after_d[:split.start()])
        questions.append({
            "number": n,
            "groupStem": join_lines(pending_group) if pending_group and (
                group_range is None or group_range[0] <= n <= group_range[1]) else "",
            "question": question,
            "options": options,
            "_optionsFound": found,
            "sourcePages": sorted({page_at(a), page_at(max(a, end - 1))}),
        })
        if trailing:
            pending_group = trailing
            m = re.search(r"第\s*(\d+)\s*[-－~至]\s*(\d+)\s*題", trailing)
            group_range = (int(m.group(1)), int(m.group(2))) if m else None
        elif group_range is None and questions[-1]["question"].strip() \
                and not questions[-1]["question"].startswith("請依短文"):
            pending_group = ""
        if not questions[-1]["question"].strip() and questions[-1]["groupStem"]:
            questions[-1]["question"] = "請依短文文意，選出一個最適合該空格的答案。"
    questions.sort(key=lambda q: q["number"])
    return questions


def parse_practical(pages, year):
    text = "\n".join(strip_page_furniture(p["text"], year) for p in pages[1:])
    parts = re.split(r"(?m)^\s*第([一二])題\s*[:：]", text)
    questions = []
    if len(parts) >= 5:
        for i in range(2):
            body = parts[2 + i * 2] if 2 + i * 2 < len(parts) else ""
            body = re.split(r"【以下空白】", body)[0]
            questions.append({
                "number": i + 1, "groupStem": "",
                "question": join_lines(body)[:6000],
                "options": {}, "answer": "", "_optionsFound": [],
                "sourcePages": [],
                "qualityFlags": ["practical_no_standard_answer",
                                 "figure_or_table_reference"],
            })
    return questions

def validate_exam(exam):
    problems = []
    qs = exam["questions"]
    if exam["examType"] == "practical":
        if len(qs) != 2:
            problems.append(f"practical question count {len(qs)} != 2")
        return problems
    expected = exam.get("expectedQuestions")
    if not expected:
        return ["no answers parsed"]
    if len(qs) != expected:
        problems.append(f"question count {len(qs)} != answers {expected}")
    nums = [q["number"] for q in qs]
    if nums != list(range(1, expected + 1)):
        problems.append(f"question numbers not 1..{expected}: {nums[:60]}")
    for q in qs:
        if sorted(q.get("options", {})) != ["A", "B", "C", "D"]:
            problems.append(f"Q{q['number']} options {sorted(q.get('options', {}))}")
        if not q.get("answer"):
            problems.append(f"Q{q['number']} missing answer")
        elif not (re.fullmatch(r"[A-D]{1,4}", q["answer"])
                  or q["answer"] in {"送分", "一律給分"}):
            problems.append(f"Q{q['number']} bad answer {q['answer']!r}")
        if not q.get("question", "").strip():
            problems.append(f"Q{q['number']} empty question")
    return problems


def download(url, dest):
    if dest.exists() and dest.stat().st_size > 1000 \
            and dest.read_bytes()[:4] == b"%PDF":
        return dest
    data = fetch(url)
    if data[:4] != b"%PDF":
        raise RuntimeError(f"not a PDF: {url} ({len(data)} bytes)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(dest)
    return dest


def build_year(year, cache, jobs=8):
    links = discover(year)
    papers = expected_papers()
    tasks, missing = {}, []
    for cat, subj, short, full in papers:
        scat, ssubj = source_key(cat, subj)
        exam_name = f"{year}-4y-{scat}-{ssubj}.pdf"
        ans_name = f"{year}-4y-{scat}-{ssubj}-standard.pdf"
        if exam_name not in links:
            missing.append(exam_name)
        if (cat, subj) not in PRACTICAL and ans_name not in links:
            missing.append(ans_name)
        tasks[(cat, subj)] = (exam_name, ans_name)
    if missing:
        raise RuntimeError(f"{year}: official page missing {sorted(set(missing))}")
    downloads = {}
    for exam_name, ans_name in tasks.values():
        downloads[exam_name] = links[exam_name]
        if ans_name in links:
            downloads[ans_name] = links[ans_name]

    def one(item):
        name, url = item
        return name, download(url, cache / str(year) / name)

    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
        paths = dict(ex.map(one, sorted(downloads.items())))
    exams, failures = [], []
    for cat, subj, short, full in papers:
        exam_name, ans_name = tasks[(cat, subj)]
        pages = pdf_pages(paths[exam_name])
        page_meta = {p["number"]: p for p in pages}
        practical = (cat, subj) in PRACTICAL
        answers = {} if practical else parse_answers(paths[ans_name])
        expected = max(answers) if answers else None
        if practical:
            questions = parse_practical(pages, year)
        else:
            # Two-column papers sometimes extract better sorted by
            # coordinates; math papers extract better in content order.
            # Parse both and keep whichever validates better.
            variants = []
            for key in ("text", "textSorted"):
                qs = parse_questions(pages, year, expected, text_key=key)
                for q in qs:
                    q["answer"] = answers.get(q["number"], "")
                    q["qualityFlags"] = quality_flags(q, page_meta)
                probe = {"examType": "multiple_choice",
                         "expectedQuestions": expected, "questions": qs}
                score = (len(validate_exam(probe)),
                         sum(1 for q in qs if q["qualityFlags"]))
                variants.append((score, qs))
            questions = min(variants, key=lambda x: x[0])[1]
        title = (f"{year}學年度 共同科目 {short}" if cat == "00"
                 else f"{year}學年度 {CATEGORIES[cat]} {short}")
        exam = {
            "id": f"{year}-4y-{cat}-{subj}",
            "year": str(year), "categoryCode": cat,
            "categoryName": CATEGORIES[cat], "subjectCode": subj,
            "subjectShort": short, "title": title,
            "subjectFullName": subject_full_name(pages, subj, full),
            "totalQuestions": len(questions),
            "expectedQuestions": expected if not practical else len(questions),
            "examType": "practical" if practical else "multiple_choice",
            "sourceExamPdf": links[exam_name],
            "sourceAnswerPdf": None if practical else links[ans_name],
            "sharedSource": (
                {"categoryCode": source_key(cat, subj)[0],
                 "subjectCode": source_key(cat, subj)[1]}
                if source_key(cat, subj) != (cat, subj) else None
            ),
            "questions": questions,
        }
        problems = validate_exam(exam)
        exam["validation"] = {
            "ok": not problems, "problems": problems,
            "flaggedQuestions": sum(1 for q in questions if q.get("qualityFlags")),
        }
        if problems:
            failures.append({"id": exam["id"], "problems": problems})
        exams.append(exam)
    return exams, failures


def public_exam(exam):
    out = json.loads(json.dumps(exam, ensure_ascii=False))
    for q in out["questions"]:
        q.pop("_optionsFound", None)
    return out


def write_output(root, years_data, keep_years=4):
    years = sorted(years_data)[-keep_years:]
    staging = root / ".staging-data"
    if staging.exists():
        shutil.rmtree(staging)
    (staging / "exams").mkdir(parents=True)
    manifest_exams = []
    for year in years:
        for exam in years_data[year]:
            rel = f"data/exams/{exam['id']}.json"
            (staging / "exams" / f"{exam['id']}.json").write_text(
                json.dumps(public_exam(exam), ensure_ascii=False,
                           separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            manifest_exams.append({
                "id": exam["id"], "year": exam["year"],
                "categoryCode": exam["categoryCode"],
                "categoryName": exam["categoryName"],
                "subjectCode": exam["subjectCode"],
                "subjectShort": exam["subjectShort"],
                "title": exam["title"],
                "subjectFullName": exam["subjectFullName"],
                "totalQuestions": exam["totalQuestions"],
                "examType": exam["examType"],
                "flaggedQuestions": exam["validation"]["flaggedQuestions"],
                "path": rel,
            })
    manifest = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": "https://web1.tcte.edu.tw/EXAM/{year}_4y/",
        "years": [str(y) for y in years],
        "categories": [{"code": k, "name": v} for k, v in CATEGORIES.items()],
        "exams": manifest_exams,
    }
    (staging / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    target, old = root / "data", root / ".old-data"
    if old.exists():
        shutil.rmtree(old)
    if target.exists():
        target.rename(old)
    staging.rename(target)
    if old.exists():
        shutil.rmtree(old)
    return manifest


def load_existing_years(root):
    manifest_path = root / "data" / "manifest.json"
    if not manifest_path.exists():
        return {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    years = {}
    for item in manifest.get("exams", []):
        p = root / item["path"]
        if p.exists():
            exam = json.loads(p.read_text(encoding="utf-8"))
            exam.setdefault("validation", {
                "ok": True, "problems": [],
                "flaggedQuestions": item.get("flaggedQuestions", 0),
            })
            years.setdefault(int(item["year"]), []).append(exam)
    return years

def current_roc_year():
    return dt.date.today().year - 1911


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path,
                    default=Path(__file__).resolve().parents[1])
    ap.add_argument("--years", help="comma list, e.g. 112,113,114,115")
    ap.add_argument("--backfill", type=int, default=0)
    ap.add_argument("--keep-years", type=int, default=4)
    ap.add_argument("--cache", type=Path, default=Path(".cache/pdfs"))
    ap.add_argument("--report", type=Path,
                    default=Path("reports/update-report.json"))
    ap.add_argument("--check-only", action="store_true")
    args = ap.parse_args(argv)
    root = args.root.resolve()
    cache = args.cache if args.cache.is_absolute() else root / args.cache
    report_path = args.report if args.report.is_absolute() else root / args.report
    if args.years:
        years = [int(x) for x in args.years.split(",") if x.strip()]
    elif args.backfill:
        years, y = [], current_roc_year()
        while len(years) < args.backfill and y > current_roc_year() - 8:
            try:
                discover(y)
                years.append(y)
            except Exception as e:
                print(f"{y}: not available ({e})")
            y -= 1
        years.sort()
    else:
        years = []
        for y in range(current_roc_year(), current_roc_year() - 3, -1):
            try:
                discover(y)
                years = [y]
                break
            except Exception as e:
                print(f"{y}: not available yet ({e})")
        if not years:
            print("No official exam year page found; nothing to do.")
            return 0
    if args.check_only:
        for y in years:
            print(y, len(discover(y)), "official download links")
        return 0
    existing = load_existing_years(root)
    results, all_failures = {}, []
    for year in years:
        print(f"Building {year} ...", flush=True)
        exams, failures = build_year(year, cache)
        results[year] = exams
        all_failures.extend(failures)
        print(f"  {len(exams)} exams, "
              f"{sum(e['totalQuestions'] for e in exams)} questions, "
              f"{len(failures)} validation failures")
    report = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "yearsBuilt": years, "failures": all_failures,
        "exams": [
            {"id": e["id"], "questions": e["totalQuestions"],
             "expected": e.get("expectedQuestions"),
             "flagged": e["validation"]["flaggedQuestions"],
             "ok": e["validation"]["ok"]}
            for y in years for e in results[y]
        ],
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if all_failures:
        print("VALIDATION FAILED; published data left untouched.",
              file=sys.stderr)
        for f in all_failures:
            print(" ", f, file=sys.stderr)
        return 2
    merged = dict(existing)
    merged.update(results)
    manifest = write_output(root, merged, keep_years=args.keep_years)
    print(f"Published years {manifest['years']}: "
          f"{len(manifest['exams'])} exams")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
