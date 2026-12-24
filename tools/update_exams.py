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
from PIL import Image, ImageChops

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


# Circled/enclosed markers (①②③, Ⓐ, ㊑...) carry meaning in stems
# and combination options, but NFKC folds them to bare digits/letters
# (115 商業與管理群專業一 Q8: "上述①甲公司...②乙公司" and options
# "(A)①1.1、②$160,000" became "上述1甲公司...2乙公司" /
# "1 1.1、2$160,000", the marker digit glued to the following
# number). Park them in supplementary private-use codepoints during
# normalization, then restore. Parenthesized forms like ⑴/⒈ are
# deliberately left to NFKC: "(1)"/"1." stay readable.
_PRESERVE_NFKC = (
    (0x2460, 0x2473),  # ①-⑳
    (0x24B6, 0x24E9),  # Ⓐ-ⓩ
    (0x24EA, 0x24EA),  # ⓪
    (0x24F5, 0x24FE),  # ⓵-⓾
    (0x2776, 0x2793),  # dingbat circled digits
    (0x3200, 0x32FF),  # enclosed CJK (㊑, ㈱...)
)
_PARK_BASE = 0xF0000


def _park_enclosed(text):
    return "".join(
        chr(_PARK_BASE + ord(c))
        if any(lo <= ord(c) <= hi for lo, hi in _PRESERVE_NFKC) else c
        for c in text)


def _unpark_enclosed(text):
    out = []
    for c in text:
        orig = ord(c) - _PARK_BASE
        if any(lo <= orig <= hi for lo, hi in _PRESERVE_NFKC):
            out.append(chr(orig))
        else:
            out.append(c)
    return "".join(out)


_PUA_MAP = {
    "\uf075": "①", "\uf076": "②", "\uf06e": "●", "\uf06c": "●",
    "\uf0d7": "·", "\uf061": "α", "\uf062": "β", "\uf071": "θ",
    "\uf06d": "μ", "\uf073": "σ", "\uf0b0": "°", "\uf0bb": "≈",
    "\uf0b1": "±", "\uf057": "Ω",
}


def clean(text):
    text = text or ""
    for k, v in _PUA_MAP.items():
        text = text.replace(k, v)
    text = _unpark_enclosed(
        unicodedata.normalize("NFKC", _park_enclosed(text)))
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


def clean_page_numbers(text):
    """Remove printed page numbers ("- 2 -" .. "- 11-") leaked into text.

    Only unambiguous positions are touched: standalone lines, text
    start/end, or directly before a section announcement. Internal
    look-alikes that are real content stay: tool-steel grades
    "6 - 6 - 4 - 2 型鉬系高速鋼" (112 機械群專業二 Q1 option C),
    organic names "4 - 乙基 - 2 - 庚烯" (113 化工群專業二 Q11),
    angle lists "① – 10 °、② – 8 °" (113 機械群專業二 Q23)."""
    t = text or ""
    # Standalone page-number lines anywhere (practical papers leak
    # "- 3-\n參考附圖\n-4-\n- 5-\n-6-" into the stem tail).
    t = re.sub(r"(?m)^[ \t]*-\s*\d{1,2}\s*-[ \t]*\n?", "", t)
    # Leading: "-2- 一、選擇題…" group announcement prefix.
    t = re.sub(r"^\s*-\s*\d{1,2}\s*-\s*", "", t)
    # Before a section announcement: "so far -6- IV. 閱讀測驗",
    # "athlete. -10- 二、非選擇題".
    t = re.sub(r"\s*-\s*\d{1,2}\s*-\s*(?=(?:[一二三四五六七八九十]+、|"
               r"第[一二三四五六七八九十參肆伍]+部分|[IVX]{1,4}\s*[.．、]|▲))",
               " ", t)
    # Trailing, possibly repeated: "…百分濕度 -10-\n-11-".
    t = re.sub(r"(?:[\s\n]*-\s*\d{1,2}\s*-)+\s*$", "", t)
    return t.strip(" \n")


# Next-section announcements that leak into the last question of a
# section (國文 Q38 option D absorbing 二、寫作測驗 + the writing
# prompt, 英文 Q42 absorbing 二、非選擇題, …). A section heading at
# the very start of a group stem is legitimate ("二、文法:第6-15題"
# in 日語) and is kept; only mid-text occurrences are cut.
_NEXT_SECTION_RE = re.compile(
    r"[一二三四五六七八九十]+、\s*(?:寫作測驗|非選擇題)"
    r"|第[一二三四五六七八九十參肆伍]+部分"
    r"|第[IVX]{1,4}部分")


def clean_leakage(text):
    """Cut page-number / next-section leakage from any text field."""
    t = clean_page_numbers(text or "")
    for m in _NEXT_SECTION_RE.finditer(t):
        if m.start() == 0:
            continue
        # Group announcement referencing the writing section
        # (113 國文 Q37-38: "回答37-38 題及「二、寫作測驗」" followed
        # by the passage) is not leakage; cutting here loses the
        # whole passage.
        before = t[max(0, m.start() - 40):m.start()]
        if "回答" in before and ("及" in before or "「" in before):
            continue
        t = t[:m.start()]
        break
    # Trailing roman-numeral section fragment: "so far IV."
    t = re.sub(r"\s+[IVX]{1,4}\s*[.．]\s*$", "", t)
    return clean_page_numbers(t)


def clean_option_tail(text):
    """Cut page furniture / next-group leakage from an option's tail.

    The last option on a page frequently absorbs the page header,
    page number, or the following question group's announcement
    (audit 2026-12-15: ~395 page-number tails like "soft\\n- 3-",
    ~90 header/group leaks like "儲值卡支付\\n113 年四技商業與管理群…
    專業科目(一) ▲ 閱讀下文,回答第18-19 題…"). Only unambiguous
    markers are cut; legitimate option content is left alone."""
    t = clean_leakage(text or "")
    for pat in (
        r"▲\s*(?:閱讀|根據|依據|請|下文|下列|回答)",
        r"(?:閱讀下文|閱讀下列|依據下文|依據下列|請閱讀)\s*[，,、]?\s*回答第\s*\d+",
        # Page header only ("113 年四技商業與管理群…專業科目(一)"),
        # not a legitimate mention of an exam year.
        r"\d{3}\s*年四技(?=[\u4e00-\u9fff、，,A-Za-z()（）\s]{0,40}"
        r"(?:專業科目|共同科目))",
        r"公告試題僅供參考",
        r"共\s*\d+\s*頁(?=\s*[\u4e00-\u9fffA-Za-z()（）\s]{0,15}"
        r"(?:共同科目|專業科目|公告))",
        r"\n\s*共\s*\d+\s*頁\s*$",
        r"【以下空白】",
        r"\n\s*(?:[IVX]{1,4}\s*[.．、]\s*)?"
        r"(?:閱讀測驗|克漏字(?:測驗)?|文意選填|段落重組)\s*[:：]",
        r"\n\s*第[一二三四五六七八九十\d]+部分\s*[:：]",
    ):
        m = re.search(pat, t)
        if m:
            t = t[:m.start()]
    # Next group's boxed poem/passage leaking into the last option
    # (114 國文 Q23 D absorbed 〈詠月〉…〈對菊有感〉… from the
    # following group's side box). A 〈title〉 followed by verse
    # couplets is leakage only when a complete option already
    # precedes it; an option that itself quotes a poem starts with
    # the title (or an intro ending in ：「) and is kept, as are
    # bare title mentions like 莊子〈庖丁解牛〉 with no verse after.
    m = re.search(
        r"[〈《][^〉》\n]{1,12}[〉》]\s*"
        r"[\u4e00-\u9fff]{4,15}\s*[,，]\s*[\u4e00-\u9fff]{4,15}\s*[。．]", t)
    if m and len(t[:m.start()].strip()) >= 8 \
            and not t[:m.start()].rstrip().endswith((":", "：", "「", "『")):
        t = t[:m.start()]
    # Header leak without the year: "…支付 商業與管理群、外語群英語類、
    # 外語群日語類 專業科目(一) -4-". Cut at the first category name in
    # the final segment (after the last sentence end / newline).
    m = re.search(r"專業科目\s*[（(][一二][）)]", t)
    if m and re.fullmatch(
            r"\s*(?:-\s*\d+\s*-?)?\s*(?:▲.*)?", t[m.end():], re.S):
        # Header at the tail; a mid-option mention of 專業科目(一)
        # with real content after it is legitimate and kept.
        head = t[:m.start()]
        seg_start = max(head.rfind("\n"), head.rfind("。"),
                        head.rfind("？"), head.rfind("！")) + 1
        seg = head[seg_start:]
        starts = [seg.find(name) for name in CATEGORIES.values()
                  if name != "共同科目" and seg.find(name) >= 0]
        if starts:
            t = head[:seg_start + min(starts)]
        elif re.search(r"(?:群|類)[、，,\s]*$", head.rstrip()):
            # Category list we do not know verbatim: drop the trailing
            # 群/類 list that directly precedes 專業科目.
            t = re.sub(r"[\u4e00-\u9fff、，,\s]{2,40}(?:群|類)[、，,\s]*$",
                       "", head.rstrip())
        else:
            t = head
    # Trailing "… 共同科目" header (year already cut above when present).
    t = re.sub(r"[\s\n]+[\u4e00-\u9fffA-Za-z()（）]{1,15}\s*共同科目"
               r"\s*(?:-\s*\d+\s*-?)?\s*$", "", t)
    # Flattened next-question table absorbed into (D): scheduling
    # table (112 工程管理二 Q37), cutting table (114 機械二 Q27),
    # English comparison table (115 外語英語二 Q16).
    for pat in (r"\s*\d(?:\s+\d){5,}\s*排程編號.*$",
                r"加工程序\s*①.*$",
                r"\s*City Primary Management Strategy.*$"):
        t = re.sub(pat, "", t, flags=re.S)
    # Page-number tails: "- 3-", "-4-", "- 12".
    t = re.sub(r"[\s\n]*-\s*\d{1,2}\s*-\s*$", "", t)
    t = re.sub(r"\n\s*-\s*\d{1,2}\s*$", "", t)
    return clean_leakage(t)


# --- Rule-based super/subscript restoration -------------------------------
# Extraction flattens exponents/indices ("8.4 × 10 13", "m- 2", "CO2",
# "log 10 ( x )", "27t 2"). The frontend already renders <sup>/<sub>,
# so restore only high-confidence patterns; ambiguous cases stay
# flagged for crop images instead (see _is_garbled).
_ELEMENTS = {
    "H", "He", "Li", "Be", "B", "C", "N", "O", "F", "Ne", "Na", "Mg",
    "Al", "Si", "P", "S", "Cl", "Ar", "K", "Ca", "Cr", "Mn", "Fe",
    "Co", "Ni", "Cu", "Zn", "Br", "Ag", "Sn", "I", "Ba", "Pt", "Au",
    "Hg", "Pb",
}
_CHEM_BLACKLIST = {"B2B", "B2C", "C2C", "O2O", "P2P"}


def _chem_token_sub(m):
    token = m.group(0)
    if token in _CHEM_BLACKLIST:
        return token
    # All-caps acronym + 2-digit number (COP28, FFFF00 hex colour)
    # is a code, not a chemical formula.
    if re.fullmatch(r"[A-Z]{3,}\d{2,}", token):
        return token
    parts = re.findall(r"[A-Z][a-z]?|\d+", token)
    if "".join(parts) != token:
        return token
    elems = [p for p in parts if not p.isdigit()]
    if len(elems) < 2 or not any(p.isdigit() for p in parts):
        return token
    if any(e not in _ELEMENTS for e in elems):
        return token
    return re.sub(r"([A-Za-z])(\d+)", r"\1<sub>\2</sub>", token)


def restore_scripts(text):
    """Restore flattened super/subscripts as <sup>/<sub> (conservative)."""
    t = text or ""
    if not t:
        return t
    # Scientific notation: × 10 13 / × 10– 7 (minus is the exponent sign).
    t = re.sub(r"(×\s*10)\s*[-–−]\s*(\d{1,2})(?!\d)",
               r"\1<sup>-\2</sup>", t)
    t = re.sub(r"(×\s*10)\s+(\d{1,2})"
               r"(?=\s*(?:[，。,;；)）]|$|[\u4e00-\u9fff]"
               r"|(?:ppb|ppm|kgf|kg|cm|mm|km|mol|Pa|m|L|W|J|g)\b))",
               r"\1<sup>\2</sup>", t)
    # Standalone 10–7 before a CJK unit (en-dash is not a range here).
    t = re.sub(r"\b10\s*[–−]\s*(\d{1,2})(?=\s*[\u4e00-\u9fff])",
               r"10<sup>-\1</sup>", t)
    # Unit negative exponents after a middle dot: W · m- 2 · °C - 1,
    # g · cm-3, kg ∙ m–3. The dot requirement keeps variable
    # subtraction like "m - 2" untouched.
    t = re.sub(r"°C\s*[-–−]\s*1\b", "°C<sup>-1</sup>", t)
    t = re.sub(r"([·∙・]\s*)(cm|mm|km|mol|kg|m|g|s|h|W|J|Pa|K|L)"
               r"\s*[-–−]\s*([123])\b", r"\1\2<sup>-\3</sup>", t)
    # Area/volume: "100 m 2" (number + unit + bare 2/3 before CJK/end).
    t = re.sub(r"(\d+(?:\.\d+)?\s*)(cm|mm|km|m)\s+([23])"
               r"(?=\s*(?:[，。,;；?？)）]|$|[\u4e00-\u9fff]))",
               r"\1\2<sup>\3</sup>", t)
    # Area unit without a leading number: "面積應設計為多少 m 2?"
    # (115 化工群專業一 Q50).
    t = re.sub(r"(?<=[\u4e00-\u9fff]\s)(cm|mm|km|m)\s+([23])"
               r"(?=\s*[?？，。,;；)）])", r"\1<sup>\2</sup>", t)
    # Unit exponent after a slash: "10 m / s 2", "210 kgf / cm 2",
    # "g / m 2", "9.0 g / cm 3", "43 kg / mm 2", "10 rad / s 2",
    # "10 m/s 2". Require a number/unit before the slash so plain
    # division of variables is untouched.
    t = re.sub(r"((?:\d+(?:\.\d+)?|kgf|rad|kg|cm|mm|km|mol|Pa|Wb|N|W|J|m|g|s|個)"
               r"\s*/\s*)(cm|mm|km|m|s|h)\s+([23])(?!\d)",
               r"\1\2<sup>\3</sup>", t)
    # Glued volume/area after a number: "0.00314 m3 ∙ s-1" (115
    # 化工群專業一 Q45 group stem), "5 cm3". The following-context
    # requirement keeps model names like "M3" (no leading number)
    # and codes like "3m3" alone.
    t = re.sub(r"(\d+(?:\.\d+)?\s*)(cm|mm|km|m)([23])"
               r"(?=\s*(?:[，。,;；)）·∙・]|$|[\u4e00-\u9fff]))",
               r"\1\2<sup>\3</sup>", t)
    # Ion charges flattened into the formula: CrO42– (chromate),
    # Cr2O72– (dichromate), spaced variants "CrO 42–" / "CrO 4 2 –".
    t = re.sub(r"(?<![A-Za-z])(CrO|SO|NO|CO|PO|MnO)\s*(\d)\s*([2-9])\s*([–\-])",
               r"\1<sub>\2</sub><sup>\3–</sup>", t)
    t = re.sub(r"(?<![A-Za-z])(Cr2O|Cr<sub>2</sub>O)\s*(\d)\s*([2-9])\s*([–\-])",
               r"Cr<sub>2</sub>O<sub>\2</sub><sup>\3–</sup>", t)
    t = re.sub(r"(?<![A-Za-z])Al\s*\(\s*OH\s*\)\s*(\d)\s*([–\-])",
               r"Al(OH)<sub>\1</sub><sup>–</sup>", t)
    t = re.sub(r"(?<![A-Za-z])Al([23])\s*\+", r"Al<sup>\1+</sup>", t)
    # Metal ion charges: Cr 3 +, Fe2+, Cu 2 +, Mg2+ ...
    t = re.sub(r"(?<![A-Za-z])(Cr|Fe|Cu|Zn|Ca|Mg|Ba|Pb|Sn|Mn)\s*([23])\s*\+",
               r"\1<sup>\2+</sup>", t)
    # Simple ion charges: Cl– 的含量, Ag+ (aq), NH4+ / NO2– after sub.
    t = re.sub(r"(?<![A-Za-z0-9])(Cl|Br|OH)([–\-+])(?=\s*(?:\(|的|含量|開始|所需|在|與|、|。|，|\]|$))",
               r"\1<sup>\2</sup>", t)
    t = re.sub(r"(?<![A-Za-z0-9])(Ag|Na)(\+)(?=\s*(?:\(|的|濃度|開始|所需|在|與|、|。|，|\]|$))",
               r"\1<sup>\2</sup>", t)
    # Rotor resistance R2 / external Rex in motor papers.
    if "轉子" in t or "電動機" in t:
        t = re.sub(r"(?<![A-Za-z0-9])Rex(?![A-Za-z0-9])", "R<sub>ex</sub>", t)
        t = re.sub(r"(?<![A-Za-z0-9])R2(?![A-Za-z0-9])", "R<sub>2</sub>", t)
    # Rate unit s-1 after a middle dot: M·s-1.
    t = re.sub(r"([·∙・]\s*)s\s*[-–−]\s*1\b", r"\1s<sup>-1</sup>", t)
    # Decimal base exponent: (1.02) 2 元 -> (1.02)<sup>2</sup> 元.
    t = re.sub(r"(\(\s*\d+\.\d+\s*\))\s+([2-9])(?=\s*(?:元|[，。；;]|$))",
               r"\1<sup>\2</sup>", t)
    # Radical lost before an electrical unit: "220 3 V" for 220√3 V
    # (112 電機類專業二 Q30), options "5 2 A" for 5√2 A. A bare
    # single digit 2-9 between a number and V/A/Ω is the radicand;
    # the √ itself is a vector drawing in these papers.
    t = re.sub(r"(?<![\d.])(\d+(?:\.\d+)?)\s+([2-9])\s+(V|A|Ω)(?![A-Za-z])",
               r"\1√\2 \3", t)
    # Same for force: "50 2 N" / "500 5 N" (113/115 土木一).
    t = re.sub(r"(?<![\d.])(\d{2,}(?:\.\d+)?)\s+([2-9])\s+N(?![A-Za-z])",
               r"\1√\2 N", t)
    # log base: log 10 ( x ) -> log<sub>10</sub>( x )
    t = re.sub(r"\blog\s+(2|3|5|10)\s*\(", r"log<sub>\1</sub>(", t)
    # Chemical formulas, spaced first: C 3 H 8 / C 2 H 6 / CH 4 / CO 2.
    def _spaced_pair(m):
        e1, n1, e2, n2 = m.groups()
        if e1 in _ELEMENTS and e2 in _ELEMENTS:
            return f"{e1}<sub>{n1}</sub>{e2}<sub>{n2}</sub>"
        return m.group(0)
    # Note: \b fails between a digit and a CJK character (both are
    # word characters), so "0.1 M AgNO3標準水溶液" (113 化工群專業二
    # Q49 group stem) was missed. Use ASCII-only boundaries instead.
    t = re.sub(r"(?<![A-Za-z0-9])([A-Z][a-z]?)\s+(\d{1,2})\s+"
               r"([A-Z][a-z]?)\s+(\d{1,2})(?![A-Za-z0-9])",
               _spaced_pair, t)
    t = re.sub(r"(?<![A-Za-z0-9])(CH|CO|NH|SO|NO)\s+(\d)(?![A-Za-z0-9])",
               r"\1<sub>\2</sub>", t)
    t = re.sub(r"(?<![A-Za-z0-9])H\s+2\s+(O|S)(?![A-Za-z0-9])",
               r"H<sub>2</sub>\1", t)
    # Chemical formulas, compact: CO2, H2SO4, C8H18 (validated elements).
    # Coefficient digits may precede the formula: 2H2O(l), 2Ag+.
    t = re.sub(r"(?<![A-Za-z])(?:[A-Z][a-z]?\d*){2,}(?![A-Za-z0-9])",
               _chem_token_sub, t)
    # Single-element diatomic formulas.
    t = re.sub(r"(?<![A-Za-z0-9])(H|O|N|F|Cl|Br|I)(2)(?![A-Za-z0-9])",
               r"\1<sub>\2</sub>", t)
    # Ion charge after a subscript: NH<sub>4</sub>+ (aq), NO<sub>2</sub>–.
    t = re.sub(r"(</sub>)\s*([+–\-])(?=\s*(?:\(|的|在|與|、|。|，|\]|$|開始))",
               r"\1<sup>\2</sup>", t)
    # Coefficient + variable power: 27t 2 + 52t -> 27t<sup>2</sup> + 52t.
    t = re.sub(r"\b(\d+)([a-z])\s+([2-9])(?=\s*[+\-−=,，。])",
               r"\1\2<sup>\3</sup>", t)
    return t


# Page header/footer furniture. Extraction often merges furniture into the
# last option of a page (e.g. "...(D) 1/2 115年四技數學(A)共同科目" or
# "國文 共同科目 共12頁 公告試題僅供參考"), so cut from the marker onward
# instead of only dropping whole lines that match exactly.
FURNITURE_RE = re.compile(
    r"公告試題僅供參考"
    r"|\d{3}\s*年四技"
    r"|【以下空白】"
    r"|共\s*\d+\s*頁"
    r"|第\s*\d+\s*頁\s*共\s*\d+\s*頁"
)


def strip_page_furniture(text, year):
    raw_lines = text.splitlines()
    nonempty = [i for i, x in enumerate(raw_lines) if clean(x)]
    edge = {nonempty[0], nonempty[-1]} if nonempty else set()
    lines = []
    for idx, line in enumerate(raw_lines):
        s = clean(line)
        if not s:
            lines.append("")
            continue
        # Standalone digit line: page number only at page edge; in the
        # middle it is usually a superscript exponent (e.g. 115 math(A)
        # Q15 options' "5" on its own line) and must not be deleted.
        if idx in edge and re.fullmatch(r"-?\s*\d+\s*-?", s):
            continue
        if re.fullmatch(r"第\s*\d+\s*頁.*", s):
            continue
        # Standalone printed page number line ("- 3-", "-11-").
        if re.fullmatch(r"-\s*\d{1,2}\s*-", s):
            continue
        # Page number prefixing a section line ("-2- 一、選擇題…").
        line = re.sub(r"^\s*-\s*\d{1,2}\s*-\s*(?=[一二三四五六七八九十]+、)",
                      "", line)
        s = clean(line)
        m = FURNITURE_RE.search(line)
        if m:
            # A group announcement may share the header line
            # ("113 年四技…專業科目(一) ▲ 閱讀下文,回答第18-19 題"):
            # keep it, or the passage glues onto the previous (D).
            g = re.search(
                r"▲\s*(?:閱讀|根據|依據|請|下文|下列|回答).*"
                r"|(?:閱讀下文|閱讀下列|依據下文|依據下列|請閱讀)"
                r"\s*[，,、]?\s*回答第.*", line[m.start():])
            line = line[:m.start()].rstrip(" \t-–—")
            if g:
                line = (line + "\n" + g.group(0)) if clean(line) \
                    else g.group(0)
            if not clean(line):
                continue
            s = clean(line)
        # Standalone header line, e.g. "國文 共同科目" / "數學(A) 共同科目"
        # (also what remains after cutting "共12頁 公告試題僅供參考").
        if re.fullmatch(r"[\u4e00-\u9fffA-Za-z()（）]{1,20}\s*"
                        r"(共同科目|專業科目\s*[（(][一二][）)])", s):
            continue
        # Category header line, e.g. "商業與管理群、外語群英語類、
        # 外語群日語類 專業科目(一) -4-" (longer than the pattern above,
        # and merged option text before it must be kept).
        if re.search(r"專業科目\s*[（(][一二][）)]", s) \
                and re.search(r"(?:群|類)", s) \
                and "▲" not in s and "回答第" not in s:
            kept = clean_option_tail(line)
            if not clean(kept):
                continue
            line = kept
            s = clean(line)
        lines.append(line)
    return "\n".join(lines)




def _formula_drawing_spans(drawings, page_width):
    """Radical signs and system braces drawn as vector paths.

    In CAP math papers √ and { are not in the text layer at all:
    115 math Q3 "若 √504 的最簡根式為 a√b" extracts as
    "若 504 的最簡根式為 a b" and Q1's brace grouping
    x+2y=5 / 2x-2y=1 vanishes, running the equations together.
    A radical is a small filled check-like glyph (8 path items,
    ~7-9pt wide, ~11-16pt tall in 104-115 CAP math) with the
    vinculum stroke starting at its top-right corner; a brace is a
    tall narrow filled glyph (~5pt wide, ~34pt tall, many items).
    Record positions so affected questions get a crop image.
    Returns (radical_spans, brace_spans)."""
    strokes = [d["rect"] for d in drawings
               if d["type"] == "s" and d["rect"].height <= 1.5
               and 5 <= d["rect"].width <= 80]
    radical_spans, brace_spans = [], []
    for d in drawings:
        if d["type"] not in ("f", "fs"):
            continue
        r = d["rect"]
        span = {"x0": r.x0, "y0": r.y0,
                "column": 0 if r.x0 < page_width / 2 else 1}
        if 5 <= r.width <= 10 and 9 <= r.height <= 18                 and len(d["items"]) <= 10 and any(
                    abs(s.y0 - r.y0) < 2 and abs(s.x0 - r.x1) < 3
                    for s in strokes):
            radical_spans.append(span)
        elif 3 <= r.width <= 8 and 24 <= r.height <= 45                 and len(d["items"]) >= 10:
            brace_spans.append(span)
    return radical_spans, brace_spans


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
        # Super/subscript spans: body text is ~12pt, exponents/indices
        # are ~7pt. Text extraction displaces or drops them (115
        # math(A) Q15: 100(0.88)^5 extracts as "100(0.88 )"), so record
        # their positions to flag affected questions for crop images.
        script_spans = []
        text_spans = []
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                for s in line["spans"]:
                    t = clean(s["text"])
                    if t:
                        text_spans.append((t, s["bbox"]))
                    if s["size"] <= 9.5 and t and len(t) <= 4 \
                            and t not in {"ˉ", "-", "−"}:
                        script_spans.append({
                            "text": t, "x0": s["bbox"][0],
                            "y0": s["bbox"][1],
                            "column": 0 if s["bbox"][0] < page.rect.width / 2 else 1,
                        })
        # Fraction bars: a short horizontal rule with a short span
        # directly above (numerator) and below (denominator). Unlike
        # exponents, fraction parts are full-size (~12pt), so the
        # script-span check misses them; sorted extraction then merges
        # numerator/denominator into neighbouring options (115
        # math(A) Q8: (A)2 (B)3/2 (C)1 (D)1/2 extracted as
        # A:"2 3" B:"2" C:"1 1" D:"2"). Record bar positions so
        # affected questions get a crop image.
        drawings = page.get_drawings()
        radical_spans, brace_spans = _formula_drawing_spans(
            drawings, page.rect.width)
        fraction_spans = []
        for d in drawings:
            r = d["rect"]
            if not (4 <= r.width <= 60 and r.height <= 1.5):
                continue
            def _near(above):
                for t, (x0, y0, x1, y1) in text_spans:
                    if len(t) > 8 or not any(c.isalnum() for c in t):
                        continue
                    if x1 < r.x0 - 4 or x0 > r.x1 + 4:
                        continue
                    if above and -2 <= r.y0 - y1 <= 6:
                        return True
                    if not above and -2 <= y0 - r.y1 <= 6:
                        return True
                return False
            if _near(True) and _near(False):
                fraction_spans.append({
                    "x0": r.x0, "y0": r.y0,
                    "column": 0 if r.x0 < page.rect.width / 2 else 1,
                })
        pages.append({
            "number": i, "text": page.get_text("text"),
            "textSorted": page.get_text("text", sort=True),
            "images": images, "drawings": len(drawings),
            "scriptSpans": script_spans,
            "fractionSpans": fraction_spans,
            "radicalSpans": radical_spans,
            "braceSpans": brace_spans,
        })
    return pages


def subject_full_name(pages, subj, fallback):
    if fallback:
        return fallback
    first = pages[0]["text"] if pages else ""
    # Subject list wraps to a second cover line (…數位科技概論、\n
    # 數位科技應用); capture across lines up to the notes block.
    m = re.search(r"專業科目\s*[（(]([一二])[）)]\s*[:：]?\s*(.{2,120}?)(?=【|注意事項|$)",
                  first, re.S)
    if m:
        name = clean(m.group(2)).replace(" ", "").replace("\n", "")
        name = name.strip("、，,")
        if name:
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


def _strip_trailing_figure_labels(raw_d, other_options):
    """Figure label text often sits at the end of a page's text layer,
    after the last question's (D) option (e.g. 115 math(A) Q12:
    "(D) 35" followed by Q11 figure labels "x / y / 輸入密碼").
    Strip such a tail only when it is clearly label-like: short lines,
    no sentence punctuation, contains a CJK word or single-char labels,
    while (A)-(C) and the (D) head are all short complete options."""
    lines = [clean(x) for x in raw_d.splitlines() if clean(x)]
    if len(lines) < 2:
        return raw_d
    head, tail = lines[0], lines[1:]
    others = [clean(v) for v in other_options.values()]
    if not others or any(not o or len(o) > 20 for o in others):
        return raw_d
    if len(head) > 20 or head[-1] in "=+−-×÷/<>≤≥":
        return raw_d
    tail_text = "".join(tail)
    if any(len(x) > 8 for x in tail) or len(tail_text) > 24:
        return raw_d
    if re.search(r"[。？！；：、]", tail_text):
        return raw_d
    cjk = sum(1 for c in tail_text if "\u4e00" <= c <= "\u9fff")
    if cjk < 2 and not all(len(x) == 1 for x in tail):
        return raw_d
    return head


def split_options(body):
    seq = option_sequence(body)
    if len(seq) != 4:
        return clean(body), {}, [m.group(1) for m in seq]
    question = restore_scripts(join_lines(clean_leakage(body[:seq[0].start()])))
    options = {}
    for i, m in enumerate(seq):
        end = seq[i + 1].start() if i < 3 else len(body)
        raw = body[m.end():end]
        if m.group(1) == "D":
            raw = _strip_trailing_figure_labels(
                raw, {k: v for k, v in options.items()})
        options[m.group(1)] = restore_scripts(
            clean_option_tail(join_lines(clean_leakage(raw))))
    return question, options, list(options)


def _is_soup(segment):
    """Dense digit/letter soup, e.g. graph axis labels merged into an
    option: "1 x y -1 O -2 x y -1 O -2 -1 ...". Real English sentences
    have longer word tokens, so they do not trip this."""
    s = clean(segment)
    if len(s) < 30:
        return False
    cjk = sum(1 for c in s if "\u4e00" <= c <= "\u9fff")
    if cjk / len(s) > 0.15:
        return False
    tokens = s.split()
    if len(tokens) < 8:
        # No spaces at all but long and mostly digits/letters: merged
        # fraction/footer soup like "1xy-10-2xy-10-2-1xy-101-2-1-2".
        alnum = sum(c.isalnum() for c in s)
        return alnum / len(s) > 0.7 and sum(c.isdigit() for c in s) >= 8
    short = sum(1 for t in tokens if len(t) <= 2)
    return short / len(tokens) > 0.7


def _is_garbled(q):
    parts = [q.get("question", "")] + list(q.get("options", {}).values())
    text = " ".join(parts)
    if FURNITURE_RE.search(text):
        return True
    if any("\ue000" <= c <= "\uf8ff" for c in text):  # private-use glyphs
        return True
    if any(_is_soup(p) for p in parts):
        return True
    # One option far longer than the rest with little CJK: merged
    # figure/footer text (legit long Chinese options keep CJK density).
    opts = [clean(v) for v in q.get("options", {}).values() if clean(v)]
    if len(opts) == 4:
        lens = sorted(len(o) for o in opts)
        longest = max(opts, key=len)
        cjk = sum(1 for c in longest if "\u4e00" <= c <= "\u9fff")
        if lens[3] >= 40 and lens[3] > 4 * max(lens[1], 1) \
                and cjk / max(len(longest), 1) < 0.15:
            return True
    # Figure caption leaked at the end of an option, e.g.
    # "...順序為視點 → 投影面 → 物體 右側視圖" or "...1→3→6 圖 ( 十一 )".
    for opt in q.get("options", {}).values():
        o = clean(opt)
        if len(o) > 12 and re.search(
                r"\s[圖表]\s*[（(][一二三四五六七八九十\d]+[）)]\s*$", o):
            return True
        if len(o) > 15 and re.search(
                r"\s[\u4e00-\u9fff]{2,6}(視圖|剖面圖|立體圖|示意圖)\s*$", o):
            return True
    # (D) far longer than short (A)-(C): trailing figure-label leak that
    # the stripper could not confidently remove, e.g. "35 x y 輸入密碼".
    options = q.get("options", {})
    if len(options) == 4:
        others = [clean(options.get(k, "")) for k in "ABC"]
        d = clean(options.get("D", ""))
        # Only when (A)-(C) are short non-CJK (numeric/letter) options
        # and (D) gained a CJK tail: legit long Chinese (D) options
        # have Chinese (A)-(C) too.
        if all(0 < len(o) <= 8 for o in others) \
                and not any("\u4e00" <= c <= "\u9fff"
                            for o in others for c in o) \
                and len(d) >= 12 \
                and len(d) > 2.5 * max(len(o) for o in others) \
                and re.search(r"\s.*[\u4e00-\u9fff]{2,}", d):
            return True
    # Superscript exponent displaced to the front of an option, e.g.
    # "5 100(0.88 )" for 100(0.88)^5, or inside the parenthesis
    # "100(0.88 5 )".
    for opt in q.get("options", {}).values():
        o = clean(opt)
        if re.match(r"^\d{1,2}\s+\d+\s*\(", o) or re.search(
                r"\(\s*[\d.]+\s+\d{1,2}\s*\)", o):
            return True
    # Displaced exponents / coefficient soup in the stem. Content-order
    # extraction moves super/subscripts away from their base (115
    # math(A) Q21: "(x-2)^2+(y+2)^2=4, L:3x-4y+1=0" extracts as
    # "2 2 ( 2) ( 2) 4 x y - + + = ... 3 4 1 0 x y - + + ="), and
    # sorted extraction leaves them trailing ("( x - 2) 2 + ...",
    # "x 2 + y 2 = 25"). Either way the printed formula is not
    # faithfully readable, so flag for a crop image. Patterns are
    # math-specific; audited against 112-115 (8,148 questions) with
    # hits essentially only in math/engineering/chemistry stems.
    stem = "\n".join([q.get("groupStem", ""), q.get("question", "")])
    if re.search(r"(?:\b\d{1,2}\s+){2,}\(", stem):
        return True  # exponent cluster before formula: "2 2 ( 2)..."
    if re.search(r"(?:\b\d\b\s+){2,}(?:[a-zA-Z]{1,2}\s+){1,3}"
                 r"[+\-−–]\s*[+\-−–]?\s*=", stem):
        return True  # coefficients separated: "3 4 1 0 x y - + + ="
    if re.search(r"\)\s*\d{1,2}\s*[+\-−–=]", stem):
        return True  # trailing exponent: "( x - 2) 2 + ..."
    if re.search(r"\b[a-z]\s+\d\s*[+\-−–=]", stem):
        return True  # trailing exponent: "x 2 + y 2 = 25"
    if re.search(r"[=<>≤≥]\s*[+\-−–]?\s*[，。、；,](?!\d)", stem):
        return True  # missing operand: "alpha*beta = ,", "i = -。" (root lost)
    if re.search(r"\(\s*\d+\s*\)\s*\(\s*\d+\s*\)", stem):
        return True  # variables displaced out: "( 2) ( 2) x y"
    if re.search(r"\(\s*\)\s*[fg]\s*[a-z]\b", stem):
        return True  # function displaced: "( ) f x" for f(x)
    # Radical sign lost: it is a vector drawing, not text, in CAP
    # math papers (115 math Q3: "若 √504 的最簡根式為 a√b" extracts
    # as "若 504 的最簡根式為 a b"). A 根式 question with no √
    # anywhere in stem/options cannot be read as printed.
    if "根式" in stem and "√" not in text:
        return True
    # System brace lost (also a drawing): the two equations run
    # together (115 math Q1: "聯立方程式 x + 2y = 5 2x − 2y = 1"),
    # or vanish entirely (110 math Q3). Papers where { extracts
    # as text keep it and are not flagged by this rule.
    if "聯立方程式" in stem and "{" not in stem:
        return True
    # Radical lost before a trig function (114 資電類專業一 Q13:
    # "50√2 sin(500t) V" extracts as "50 2 sin(500 )V t", options
    # "5√2 A" as "5 2 A"). The √ is a drawing in these papers and
    # the radical-span detection does not always attribute it.
    if re.search(r"\d\s+\d\s*(?:sin|cos|tan)\s*\(", text):
        return True
    if re.search(r"(?:sin|cos|tan)\s*\(\s*\d+\s*\)\s*[A-Za-z]\s*[a-z]\b",
                 stem):
        return True
    _opts = [clean(v) for v in q.get("options", {}).values()]
    _rad_opts = [o for o in _opts if re.fullmatch(
        r"\d+(?:\.\d+)?\s+\d+\s*[A-Za-zΩ°%]+", o)]
    _unit_opts = [o for o in _opts if re.fullmatch(
        r"\d+(?:\.\d+)?\s*[A-Za-zΩ°%]+", o)]
    if len(_rad_opts) >= 2 and len(_rad_opts) + len(_unit_opts) >= 3:
        return True
    # Figure/table label contamination after a paragraph break in an
    # option (Gemini recheck 2026-12-16): "48\nx y" (112 math A Q4),
    # "傾斜角將會減小\n① ②" (112 機械一 Q14), "提高電腦的運算能力\n
    # / a b * 3 – 4 5" (112 工程管理二 Q32), "135 元\n52.1公尺
    # 41公尺…" measurements (112 藝術二 Q15), 蒸餾/吸附 figure
    # captions glued to (D) (113 化工一 Q26/Q31), next table text
    # after (D) (114 國文 Q15), "側視圖乙區域甲區域電源" (114
    # 工程管理一 Q48), chart labels + humidity axis (115 化工一
    # Q50). The head may be a complete option, but which part is
    # option vs figure is not reliably separable, so crop.
    for opt in q.get("options", {}).values():
        if "\n" not in opt:
            continue
        head, tail = opt.split("\n", 1)
        tail = clean(tail)
        if not clean(head) or not tail:
            continue
        tokens = tail.split()
        label_like = (
            all(len(tok) <= 3 for tok in tokens)
            or re.fullmatch(r"[①-⑳、，,\s]+", tail)
            or len(re.findall(r"\d+(?:\.\d+)?\s*(?:公尺|公分|cm|mm|m)\b",
                              tail)) >= 3
            or re.search(r"(?:側視圖|俯視圖|前視圖|剖面圖|區域|電源|"
                         r"電極|熱流體|冷流體|絕對濕度|百分濕度|"
                         r"常見特徵|特徵例句)", tail)
            or (not re.search(r"[。？！]", tail)
                and len(tail) >= 8
                and len(clean(head)) >= 6)
        )
        if label_like:
            return True
    # Circled-combination options with figure text glued on:
    # "②、③ 臺灣人喜歡吃飯的原因" (112 國文 Q38, right-side chart
    # labels merged into B/C/D). Pure combinations "①、④" are fine.
    _combo = [clean(v) for v in q.get("options", {}).values()
              if re.match(r"^[①-⑳]\s*[、，,]\s*[①-⑳]", clean(v))]
    if len(_combo) >= 2 and any(
            re.search(r"^[①-⑳]\s*[、，,]\s*[①-⑳]\s*\S", o)
            for o in _combo):
        return True
    # Flowchart options with glued CamelCase step names:
    # "CustomerRequests PreparationProject RecruitmentTranslator…"
    # (114 外語英語二 Q20). Real English options have spaces.
    for opt in q.get("options", {}).values():
        if len(re.findall(r"[a-z][A-Z]", opt)) >= 3:
            return True
    # Dialogue options where (D) absorbs the following dialogue line
    # (115 國文 Q10: speaker-name options, D continues "這詩真豪邁…").
    if "對話" in stem and any("\n" in v for v in
                              q.get("options", {}).values()):
        return True
    # Circuit-label fragments in stem/options: "…接法?\nVR2 VR 場",
    # options "電源端VR1 繞 場繞組組\nVR 場" (114 電機二 Q9).
    if re.search(r"\bVR\d?\b", text) and "電源端" in text:
        return True
    # Stem figure-layout tails: label rows after a paragraph break
    # ("…研判應是:…\n甲 乙\n梅 富士松\n菊水仙" 112 國文 Q21;
    # "…彎曲力矩?\n條件甲 條件乙\n條件丙 條件丁" 114 土木一 Q3;
    # fishbone placeholders "{}、〔〕…\n① ①-1 ② ②-1" 113 國文
    # Q10). The figure itself carries the meaning, so crop.
    qstem = q.get("question", "")
    if "\n" in qstem:
        for seg in qstem.split("\n")[1:]:
            tail = clean(seg)
            if tail and not re.search(r"[。？！]", tail) and (
                    re.fullmatch(r"(?:條件[甲乙丙丁]\s*){1,}", tail)
                    or re.fullmatch(r"[甲乙丙丁]\s+[甲乙丙丁]", tail)
                    or re.fullmatch(r"(?:[①-⑳](?:-\d)?\s*){2,}", tail)
                    or (re.fullmatch(r"(?:[A-Za-z]{1,10}\s*){1,3}", tail)
                        and re.search(r"圖|框|力系|流程", qstem))):
                return True
    if re.search(r"\{\s*\}|〔\s*〕", qstem) and "圖" in qstem:
        return True
    # Symbol-ratio layout flattened (113 日語二 Q2):
    # ":オレンジ:みかん :グレープ:ぶどう" — the emoji/symbol
    # placeholders are gone, leaving leading colons.
    if re.search(r"(?:^|\n)\s*[:：][ァ-ヶー]+[:：]", qstem) \
            or re.search(r"_{2,}[:：][ァ-ヶー]", qstem):
        return True
    # Duplicate options (whitespace-insensitive): extraction lost the
    # distinguishing part (fraction bar, exponent, sign, waveform).
    # Legitimately identical options are vanishingly rare, and a crop
    # image is the safe fallback. E.g. 115 math(A) Q8 after footer
    # stripping: A:"2 3" B:"2" C:"1 1" D:"2" (B == D).
    opts = ["".join(clean(v).split())
            for v in q.get("options", {}).values()]
    if len(opts) == 4 and all(opts) and len(set(opts)) < 4:
        return True
    # Fraction split across option lines: every option is a bare
    # number or digit pair, but token counts differ (some options
    # absorbed a numerator/denominator, e.g. "20" / "20 2" / "20 3" /
    # "45" for 20, 20/2... or 20√2). Uniform digit pairs are left
    # alone: combination options like "1 2" / "1 3" / "2 4" / "3 4"
    # (①②-style) are legitimate and common.
    raw_opts = [clean(v) for v in q.get("options", {}).values()]
    if len(raw_opts) == 4 and all(
            re.fullmatch(r"-?\d+(?:\.\d+)?(?: -?\d+(?:\.\d+)?)?", o)
            for o in raw_opts):
        counts = [len(o.split()) for o in raw_opts]
        if len(set(counts)) > 1:
            return True
    return False


_TABLE_HEADER_WORDS = (
    "項目", "數量", "單價", "金額", "餘額", "資產", "信用貨幣",
    "本位貨幣", "準貨幣", "經濟狀況", "公開市場操作", "法定準備率",
    "重貼現率", "國內生產毛額", "國民所得", "個人所得", "廠商",
    "市場佔有率", "平均成本", "利潤率", "產品訂價", "生產者",
)


def _table_flattened(q):
    """Accounting/economics table flattened into running text.

    These have no 表（X） marker for FIGURE_WORDS to catch (audit
    2026-12-15: 11 in 09-2, e.g. 114 Q17 項目/數量/單價 inventory
    table, 115 Q7 虛帳戶餘額如下所示 account list, 113 Q38 GDP
    header row glued into one line). A crop image is the only
    faithful presentation."""
    stem = q.get("question", "")
    if re.search(r"項目\s*數量\s*單價", stem):
        return True
    if re.search(r"項目.{0,20}國內生產毛額", stem):
        return True
    account_rows = len(re.findall(
        r"[\u4e00-\u9fff]{2,10}\s*\$?\s*[\d,]{2,}", stem))
    if re.search(r"(?:餘額如下|帳戶餘額|虛帳戶餘額)", stem) \
            and account_rows >= 3:
        return True
    money_rows = len(re.findall(
        r"[\u4e00-\u9fff]{2,10}\s*\$ ?[\d,]{3,}", stem))
    if re.search(r"(?:如下所示|如下[:：])", stem) and "\n" in stem \
            and money_rows >= 3:
        return True
    # Glued header row on its own line: "資產信用貨幣本位貨幣準貨幣",
    # "經濟狀況公開市場操作法定準備率重貼現率".
    for line in stem.splitlines()[1:]:
        s = clean(line)
        if re.fullmatch(r"[\u4e00-\u9fff]{8,32}", s) and sum(
                w in s for w in _TABLE_HEADER_WORDS) >= 3:
            return True
    return False


def quality_flags(q, page_meta):
    flags = []
    text = " ".join([
        q.get("groupStem", ""), q.get("question", ""),
        " ".join(q.get("options", {}).values()),
    ])
    if any(w in text for w in FIGURE_WORDS) or re.search(
            r"[圖表]\s*[（(]\s*[一二三四五六七八九十\d]", text):
        flags.append("figure_or_table_reference")
    if any(not v.strip() for v in q.get("options", {}).values()):
        flags.append("empty_option_text_image_likely")
    if len(q.get("question", "").strip()) < 4:
        flags.append("very_short_question_text")
    if "�" in text:
        flags.append("replacement_character")
    if _is_garbled(q):
        flags.append("garbled_text_crop_likely")
    if _table_flattened(q):
        flags.append("table_crop_likely")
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
        ones = [m.start() for m in re.finditer(r"(?m)^\s*1\s*[.．、](?!\d)\s*", full[ref:])]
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
        if "參考公式" in preamble or "參考數值" in preamble:
            preamble = ""
        if len(preamble) > 120:
            pending_group = preamble
            m = re.search(r"第?\s*(\d+)\s*[-－–−~～至]\s*(\d+)\s*題", preamble)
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
                # Next group's announcement often leaks into (D) with
                # only a page header in between and no blank line
                # (113 09-1 Q17: "…儲值卡支付\n113 年四技…專業科目(一)
                # ▲ 閱讀下文,回答第18-19 題…"). Capture it as the
                # pending group instead of leaving it in the option.
                split = re.search(
                    r"(?=(?:▲\s*(?:閱讀|根據|依據|請|下文|下列|回答)|"
                    r"(?:閱讀下文|閱讀下列|依據下文|依據下列|請閱讀)"
                    r"\s*[，,、]?\s*回答第\s*\d+|"
                    r"(?:[IVX]{1,4}\s*[.．、]\s*)?"
                    r"(?:閱讀測驗|克漏字(?:測驗)?|文意選填|段落重組)\s*[:：]))",
                    after_d,
                ) or re.search(
                    r"\n\s*\n\s*(?=(?:[一二三四五六七八九十]+[、.]|"
                    r"第[一二三四五六七八九十\d]+部分|題組|閱讀|依據|"
                    r"請閱讀|下文|下列文章|[ⅠⅡⅢⅣⅤ▲●]))",
                    after_d,
                )
                if split:
                    trailing = restore_scripts(join_lines(clean_leakage(
                        after_d[split.start():])))
                    options["D"] = restore_scripts(clean_option_tail(
                        join_lines(clean_leakage(after_d[:split.start()]))))
        questions.append({
            "number": n,
            "groupStem": restore_scripts(join_lines(clean_leakage(pending_group))) if pending_group and (
                group_range is None or group_range[0] <= n <= group_range[1]) else "",
            "question": question,
            "options": options,
            "_optionsFound": found,
            "sourcePages": sorted({page_at(a), page_at(max(a, end - 1))}),
        })
        if trailing and len(trailing) < 40 and not re.search(
                r"回答|閱讀|依據|題組", trailing) and re.fullmatch(
                r"[A-Za-z0-9\s圖表()（）一二三四五六七八九十IVX]+", trailing):
            trailing = ""
        if trailing:
            pending_group = trailing
            m = re.search(r"第?\s*(\d+)\s*[-－–−~～至]\s*(\d+)\s*題", trailing)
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
                "question": restore_scripts(join_lines(clean_leakage(body)))[:6000],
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


# ---------------------------------------------------------------------------
# Question crop images
#
# Flagged questions (figure/table/formula/image options) are rendered from
# the official PDF as WebP crops so students see the figure inline instead
# of downloading the PDF. Embedded-image extraction is not viable: circuit
# diagrams, tables and math figures are vector drawings, not image XObjects.
# Question markers are located by PDF text coordinates and verified against
# the parsed stem text; sourcePages alone is unreliable (off by one on some
# math papers). A crop failure never blocks publishing: the question simply
# keeps the official-PDF hint and the failure is listed in the report.
# ---------------------------------------------------------------------------

CROP_DPI = 160
CROP_QUALITY = 78
CROP_MARGIN_X = 40        # pt inset from each page edge
CROP_TOP = 62             # pt skipped at page top (header furniture:
                          # 年四技/第X頁/共同科目/共X頁 lines end ~54pt)
CROP_BOTTOM = 58          # pt skipped at page bottom (footer furniture;
                          # red 公告試題僅供參考 starts ~52pt from bottom)
GROUP_MARKER_RE = re.compile(
    r"第?\s*(\d{1,2})\s*[-－–−~～至]\s*(\d{1,2})\s*題")
GROUP_WORDS = ("題組", "閱讀", "依據", "請閱讀", "下文", "文章", "克漏字",
               "文意選填", "段落重組", "▲", "●", "短文", "下表", "下圖")
PRACTICAL_MARKER_RE = re.compile(r"^\s*第([一二])題\s*[:：]")


def _norm_match(text):
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", clean(text or ""))


def _stem_overlap(candidate_text, stem):
    """Fraction of the stem's first bigrams present in candidate text."""
    a, b = _norm_match(candidate_text), _norm_match(stem)[:40]
    if len(b) < 4 or not a:
        return 0.0
    grams = {b[i:i + 2] for i in range(len(b) - 1)}
    return sum(1 for g in grams if g in a) / len(grams)


def pdf_lines(doc, first_page=1):
    """Text lines with coordinates, from page 2 on (page 1 is the cover)."""
    lines = []
    for pno in range(first_page, len(doc)):
        page = doc[pno]
        width = page.rect.width
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                text = "".join(s["text"] for s in line["spans"])
                if not clean(text):
                    continue
                x0, y0, x1, y1 = line["bbox"]
                lines.append({
                    "page": pno, "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "text": text, "pageWidth": width,
                    "pageHeight": page.rect.height,
                    "column": 0 if x0 < width / 2 else 1,
                })
    lines.sort(key=lambda l: (l["page"], l["column"], l["y0"], l["x0"]))
    for i, line in enumerate(lines):
        line["order"] = i
        line["key"] = (line["page"], line["column"], round(line["y0"], 1))
    return lines


def _following_text(lines, idx, count=3):
    return " ".join(l["text"] for l in lines[idx:idx + count])


def find_question_markers(lines, questions, practical=False):
    """Locate each question-number line; returns {number: line}."""
    candidates = {}
    for i, line in enumerate(lines):
        if practical:
            m = PRACTICAL_MARKER_RE.match(line["text"])
            if m:
                n = {"一": 1, "二": 2}[m.group(1)]
                candidates.setdefault(n, []).append((i, line, line["text"]))
            continue
        m = re.match(r"\s*(\d{1,2})\s*[.．、]\s*(.*)", line["text"])
        if not m:
            continue
        # Question numbers sit at the left margin of a column.
        if not (line["x0"] < 140 or 260 < line["x0"] < 400):
            continue
        candidates.setdefault(int(m.group(1)), []).append(
            (i, line, m.group(2)))
    markers, prev_key = {}, (-1, 0, 0.0)
    for q in sorted(questions, key=lambda x: x["number"]):
        n = q["number"]
        options = []
        for i, line, rest in candidates.get(n, []):
            if line["key"] <= prev_key:
                continue
            score = _stem_overlap(
                rest + " " + _following_text(lines, i + 1, 2),
                q.get("question", ""))
            pages = q.get("sourcePages") or []
            if line["page"] + 1 in pages:
                score += 0.5
            elif any(abs(line["page"] + 1 - p) == 1 for p in pages):
                score += 0.25
            options.append((score, line))
        if not options:
            continue
        chosen = next((l for s, l in options if s >= 0.6), None)
        if chosen is None:
            chosen = max(options, key=lambda x: x[0])[1]
        markers[n] = chosen
        prev_key = chosen["key"]
    return markers


def flag_script_questions(pdf_path, pages, questions):
    """Flag questions whose region contains super/subscript or
    fraction-bar spans.

    Extraction displaces exponents (100(0.88)^5 -> "100(0.88 )" or
    "5 100(0.88 )") and merges fraction numerator/denominator into
    neighbouring options, so these questions need a crop image for
    students to see the original. Returns count newly flagged."""
    doc = fitz.open(pdf_path)
    try:
        lines = pdf_lines(doc)
    finally:
        doc.close()
    markers = find_question_markers(lines, questions)
    if not markers:
        return 0
    ordered = sorted(markers.items(), key=lambda kv: kv[1]["key"])
    # A superscript on the question's first line sits above that
    # line's top edge (115 math(A) Q21: exponent spans at y=673.5,
    # marker line at y=674.4), so a bound starting exactly at the
    # marker assigns first-line scripts to the *previous* question
    # and Q21 got no flag. Start each range a few points above the
    # marker instead; line spacing is ~20pt, so 8pt cannot reach
    # the previous question's last line. Ranges partition at the
    # next question's adjusted start, so no span is double-counted.
    starts = [(n, (line["page"], line["column"], line["key"][2] - 8))
              for n, line in ordered]
    bounds = {}
    for i, (n, start_key) in enumerate(starts):
        end_key = starts[i + 1][1] if i + 1 < len(starts) \
            else (10 ** 9, 9, 1e9)
        bounds[n] = (start_key, end_key)
    spans = []
    for p in pages:
        for s in p.get("scriptSpans", []):
            # pdf_lines pages are 0-based; page numbers here are 1-based.
            spans.append(((p["number"] - 1, s["column"], round(s["y0"], 1)),
                          "superscript_subscript_crop_likely"))
        for s in p.get("fractionSpans", []):
            spans.append(((p["number"] - 1, s["column"], round(s["y0"], 1)),
                          "fraction_crop_likely"))
        for s in p.get("radicalSpans", []):
            spans.append(((p["number"] - 1, s["column"], round(s["y0"], 1)),
                          "radical_crop_likely"))
        for s in p.get("braceSpans", []):
            spans.append(((p["number"] - 1, s["column"], round(s["y0"], 1)),
                          "brace_crop_likely"))
    newly = 0
    for q in questions:
        if q["number"] not in bounds:
            continue
        start_key, end_key = bounds[q["number"]]
        # Ignore the reference-formula box before Q1 (its spans sit
        # above the Q1 marker, so the range check already excludes
        # them) and figure-axis labels are fine to flag: crop helps.
        for k, flag in spans:
            if start_key <= k < end_key:
                flags = q.setdefault("qualityFlags", [])
                if flag not in flags:
                    flags.append(flag)
                    flags.sort()
                    newly += 1
    return newly


def find_group_markers(lines):
    """Lines announcing a question group, e.g. 閱讀下文，回答第47-48題."""
    out = []
    for line in lines:
        m = GROUP_MARKER_RE.search(line["text"])
        if m and any(w in line["text"] for w in GROUP_WORDS):
            out.append({"start": int(m.group(1)), "end": int(m.group(2)),
                        "line": line})
    return out


def _segment_parts(doc, start, end):
    """(page, y0, y1) slices from start marker to end marker (exclusive).

    start/end are line dicts or None (doc start of questions / doc end).
    Full-width crops are used, which stays safe on two-column papers.
    """
    last = len(doc) - 1
    if start is None:
        sp, sy = 1, CROP_TOP
    else:
        sp, sy = start["page"], max(CROP_TOP - 10, start["y0"] - 3)
    if end is None:
        ep, ey = last, doc[last].rect.height - CROP_BOTTOM
    else:
        ep, ey = end["page"], end["y0"] - 1
    if ep < sp or (ep == sp and ey <= sy):
        # Two-column wrap or bad boundary: take to the page bottom.
        ep, ey = sp, doc[sp].rect.height - CROP_BOTTOM
    parts = []
    for p in range(sp, ep + 1):
        h = doc[p].rect.height
        y0 = sy if p == sp else CROP_TOP
        y1 = ey if p == ep else h - CROP_BOTTOM
        if y1 - y0 >= 18:
            parts.append((p, y0, y1))
    return parts


def render_crop(doc, parts, dest, x_frac=(0.0, 1.0)):
    """Render segment slices, stitch vertically, trim, save WebP."""
    if not parts or sum(y1 - y0 for _, y0, y1 in parts) > 2600:
        return False
    zoom = CROP_DPI / 72.0
    images = []
    for pno, y0, y1 in parts:
        page = doc[pno]
        clip = fitz.Rect(
            max(CROP_MARGIN_X, page.rect.width * x_frac[0]), y0,
            min(page.rect.width - CROP_MARGIN_X,
                page.rect.width * x_frac[1]), y1)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip)
        images.append(Image.frombytes(
            "RGB", (pix.width, pix.height), pix.samples))
    width = max(im.width for im in images)
    canvas = Image.new("RGB", (width, sum(im.height for im in images)),
                       "white")
    y = 0
    for im in images:
        canvas.paste(im, (0, y))
        y += im.height
    # White-out the red 公告試題僅供參考 footer stamp (content is black).
    raw = bytearray(canvas.tobytes())
    for i in range(0, len(raw), 3):
        if raw[i] > 150 and raw[i] - raw[i + 1] > 60 \
                and raw[i] - raw[i + 2] > 60:
            raw[i] = raw[i + 1] = raw[i + 2] = 255
    canvas = Image.frombytes("RGB", canvas.size, bytes(raw))
    # Trim surrounding white, keep a small pad.
    gray = canvas.convert("L").point(lambda v: 0 if v > 248 else 255)
    bbox = gray.getbbox()
    if not bbox:
        return False
    pad = 12
    bbox = (max(0, bbox[0] - pad), max(0, bbox[1] - pad),
            min(canvas.width, bbox[2] + pad),
            min(canvas.height, bbox[3] + pad))
    canvas = canvas.crop(bbox)
    if canvas.height < 40:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part.webp")
    canvas.save(tmp, "WEBP", quality=CROP_QUALITY, method=4)
    tmp.replace(dest)
    return True


def _valid_image(path):
    try:
        if path.exists() and path.stat().st_size > 800:
            with Image.open(path) as im:
                im.verify()
            return True
    except Exception:
        pass
    return False



# --- Extra defect classes found by the 2026-12-24 full rescan ---------
# These run after the extraction variant is chosen, so new flags do
# not flip a paper to the other extraction order.

def _cid_garbled(text):
    """Whole-question CID/Big5 garble (112 家政生活二 Q1/Q7/...):
    dense rare-CJK/Hangul/radical-block glyphs. Kana and zhuyin are
    legitimate and excluded; threshold audited on 8,148 questions
    (exactly the 8 known garbled questions, no false positives)."""
    if not text:
        return False
    def bad(c):
        o = ord(c)
        return (0x3400 <= o <= 0x4DBF or 0x31C0 <= o <= 0x31EF
                or 0xA000 <= o <= 0xA4FF or 0xAC00 <= o <= 0xD7AF
                or 0x2E80 <= o <= 0x2FFF or 0x31A0 <= o <= 0x31BF
                or c == "\ufffd")
    return sum(bad(c) for c in text) / max(len(text), 1) > 0.15


def flag_extra_questions(questions):
    for q in questions:
        flags = q.setdefault("qualityFlags", [])
        text = q.get("question", "") + " " + " ".join(
            q.get("options", {}).values())
        if _cid_garbled(text) and "garbled_text_crop_likely" not in flags:
            flags.append("garbled_text_crop_likely")
        # Side-box / side-figure references FIGURE_WORDS misses:
        # 右框/下框/右圖/甲圖/乙表/對聯 (國文 papers).
        if re.search(r"右框|下框|上框|右圖|左圖|甲圖|乙表|對聯",
                     q.get("question", "")) \
                and "figure_or_table_reference" not in flags:
            flags.append("figure_or_table_reference")
        # PUA glyphs in the group stem (notes/dialogue columns):
        # the stem needs a group crop, not just the question.
        gs = q.get("groupStem", "")
        if any("\ue000" <= c <= "\uf8ff" for c in gs):
            q["_forceGroupCrop"] = q.get("_forceGroupCrop") or "segment"
            if "garbled_text_crop_likely" not in flags:
                flags.append("garbled_text_crop_likely")
        # Announcement-only group stem: the passage sits in a side
        # column or after the announcement and never reached the
        # stem, so crop the group region.
        if gs and len(gs) < 50 and "回答" in gs:
            q["_forceGroupCrop"] = q.get("_forceGroupCrop") or "auto"
        flags.sort()
    return questions


# Per-exam overrides for defects no general rule can prove. Kept in
# the parser so auto-updates reapply them instead of reverting.
FORCE_CROP = {
    "112-4y-13-2": {1, 7, 12, 17, 21, 27, 46, 47},
    "112-4y-00-c": {4, 13},
    "113-4y-00-c": {6, 22},
    "114-4y-00-c": {2, 16, 28, 30},
    "115-4y-00-c": {4, 19, 27},
    "114-4y-00-mc": {1, 4},
    "114-4y-13-2": {29},
}
# (exam, first, last) -> crop mode: segment | right | auto
FORCE_GROUP_CROP = {
    ("114-4y-00-c", 16, 19): "segment",
    ("114-4y-00-c", 24, 27): "segment",
    ("112-4y-00-c", 22, 23): "segment",
    ("115-4y-00-c", 16, 18): "segment",
    ("115-4y-00-c", 31, 34): "segment",
    ("113-4y-13-2", 49, 50): "segment",
    ("114-4y-08-1", 49, 50): "segment",
    ("114-4y-13-2", 41, 43): "segment",
    ("115-4y-05-1", 47, 48): "segment",
    ("115-4y-18-1", 35, 37): "segment",
    ("115-4y-18-1", 38, 40): "segment",
    ("112-4y-02-1", 39, 40): "segment",
    ("112-4y-14-2", 48, 50): "segment",
    ("113-4y-09-1", 20, 21): "segment",
    ("114-4y-05-1", 22, 23): "segment",
    ("114-4y-05-1", 47, 48): "segment",
    ("115-4y-01-2", 11, 12): "segment",
    ("115-4y-10-1", 47, 48): "segment",
    ("115-4y-14-1", 49, 50): "segment",
    ("115-4y-19-1", 41, 42): "segment",
    ("112-4y-05-1", 19, 20): "segment",
    ("113-4y-05-2", 49, 50): "segment",
}
TEXT_FIXES = {
    ("114-4y-00-mc", 1): [("question", "i = 1 −。", "i = √(−1)。")],
    ("114-4y-00-mb", 2): [("question", "標準位置角 =3.1 θ",
                           "標準位置角 θ = 3.1")],
    ("115-4y-00-ma", 18): [("question", "f ( − 1) = −、8 f (1) = − 4",
                            "f(−1) = −8、f(1) = −4")],
    ("112-4y-00-mc", 9): [("question", "平面 1 E ,與另一平面 2 E",
                           "平面 E<sub>1</sub>，與另一平面 E<sub>2</sub>")],
    ("114-4y-00-c", 17): [("options.D",
                           "夾燈盞省油效能受氣溫影響貴重?",
                           "夾燈盞省油效能受氣溫影響")],
    ("114-4y-00-c", 27): [("options.D",
                           "恐將淪為「蠻邦鄙野之地」 古代韓國",
                           "恐將淪為「蠻邦鄙野之地」")],
    ("112-4y-16-2", 9): [("question", "なんだか 9. 部下:「ら。」",
                          "なんだから。」")],
}
# Option-D passage tails cut at a marker (the rest is the group
# passage, shown via the group crop).
OPTION_D_CUT = {
    ("114-4y-00-c", 17): "夾燈盞省油效能受氣溫影響",
    ("114-4y-00-c", 27): "恐將淪為「蠻邦鄙野之地」",
}


def apply_exam_overrides(exam):
    eid = exam["id"]
    # Shared papers are built under each sharer's id with the same
    # questions; overrides keyed to the source id apply to sharers.
    scat, ssubj = source_key(exam["categoryCode"], exam["subjectCode"])
    source_id = f"{exam['year']}-4y-{scat}-{ssubj}"
    for q in exam["questions"]:
        n = q["number"]
        for key in (eid, source_id):
            for field, old, new in TEXT_FIXES.get((key, n), []):
                if field.startswith("options."):
                    k = field.split(".")[1]
                    q["options"][k] = q["options"].get(k, "").replace(old, new)
                else:
                    q[field] = q.get(field, "").replace(old, new)
            cut = OPTION_D_CUT.get((key, n))
            if cut and cut in q.get("options", {}).get("D", ""):
                d = q["options"]["D"]
                q["options"]["D"] = d[:d.index(cut) + len(cut)]
            if n in FORCE_CROP.get(key, set()):
                flags = q.setdefault("qualityFlags", [])
                if "garbled_text_crop_likely" not in flags:
                    flags.append("garbled_text_crop_likely")
                    flags.sort()
                q["_forceRecrop"] = True
        for (key, first, last), mode in FORCE_GROUP_CROP.items():
            if key in (eid, source_id) and first <= n <= last:
                q["_forceGroupCrop"] = mode
    return exam


def generate_crops(pdf_path, exam, source_exam_id, image_cache):
    """Crop flagged questions of one paper into image_cache.

    Sets image/groupImage fields on questions. Returns (made, failures)
    where failures is a list of human-readable strings. Shared papers are
    generated once under the source exam id and referenced by all sharers.
    """
    questions = exam["questions"]
    flagged = [q for q in questions if q.get("qualityFlags")
               or q.get("_forceRecrop")]
    made, failures = 0, []
    doc = fitz.open(pdf_path)
    try:
        lines = pdf_lines(doc)
        practical = exam["examType"] == "practical"
        markers = find_question_markers(lines, questions, practical)
        group_markers = find_group_markers(lines)
        end_line = next((l for l in lines if "以下空白" in l["text"]),
                        None)
        boundaries = sorted(
            [l for l in markers.values()]
            + [g["line"] for g in group_markers]
            + ([end_line] if end_line else []),
            key=lambda l: l["key"])

        def next_boundary(line):
            return next((b for b in boundaries if b["key"] > line["key"]),
                        None)

        out_dir = image_cache / source_exam_id
        rel_dir = f"data/images/{source_exam_id}"

        # Reference-formula box (math A/B/C; generic detection): crop as
        # an exam-level image students can open during the exam, like the
        # printed paper. Q1's own crop starts at Q1, below the box.
        ref_words = ("參考公式", "公式表", "常數表", "週期表")
        ref_candidates = [
            l for l in pdf_lines(doc, first_page=0)
            if l["page"] <= 1 and any(w in l["text"] for w in ref_words)
            and (1 not in markers or l["key"] < markers[1]["key"])]
        # Prefer the box heading on page 2 over cover-page mentions
        # ("試題本內附有參考公式...") on page 1.
        ref_line = next((l for l in ref_candidates if l["page"] >= 1),
                        ref_candidates[0] if ref_candidates else None)
        if ref_line is not None and 1 in markers:
            dest = out_dir / "reference.webp"
            ok = _valid_image(dest) or render_crop(
                doc, _segment_parts(doc, ref_line, markers[1]), dest)
            if ok:
                exam["referenceImage"] = f"{rel_dir}/reference.webp"
                made += 1
            else:
                failures.append(f"{exam['id']}: reference crop failed")
        if not flagged:
            return made, failures

        # Group-stem figures / passages: one shared crop per group.
        # Groups are consecutive questions sharing a stem, plus any
        # forced range (table/passage groups whose stem text is
        # flattened or missing). Spaced labels "表 ( 一 )" count.
        groups = {}
        for q in questions:
            stem = q.get("groupStem") or ""
            forced = q.get("_forceGroupCrop")
            if stem and (forced or re.search(
                    r"[圖表]\s*[（(]\s*[一二三四五六七八九十\d]", stem)
                    or any(w in stem for w in FIGURE_WORDS)):
                groups.setdefault(stem, []).append(q["number"])
            elif forced:
                groups.setdefault(f"__force_{q['number']}", []).append(
                    q["number"])
        # Merge forced ranges that share a mode but not a stem
        # (subsequent questions may still have an empty stem).
        merged = {}
        for stem, nums in groups.items():
            merged.setdefault(tuple(sorted(nums)), stem)
        for nums_tuple, stem in merged.items():
            nums = list(nums_tuple)
            first, last_n = min(nums), max(nums)
            name = f"group{first}-{last_n}.webp"
            dest = out_dir / name
            mode = next((q.get("_forceGroupCrop") for q in questions
                         if q["number"] in nums
                         and q.get("_forceGroupCrop")), None)
            gm = next((g for g in group_markers
                       if g["start"] <= first and g["end"] >= last_n
                       and (first not in markers
                            or g["line"]["key"] < markers[first]["key"])),
                      None)
            # Forced groups always recrop: a cached crop may be the
            # old announcement-only sliver.
            ok = False if mode else _valid_image(dest)
            if not ok:
                if mode == "right" and gm is not None:
                    # Passage in the right column of the marker page
                    # (114 國文 Q16-19 / Q24-27).
                    page = doc[gm["line"]["page"]]
                    ok = render_crop(
                        doc,
                        [(gm["line"]["page"], CROP_TOP,
                          page.rect.height - CROP_BOTTOM)],
                        dest, x_frac=(0.50, 1.0))
                elif gm is not None and first in markers:
                    parts = _segment_parts(doc, gm["line"],
                                           markers[first])
                    height = sum(y1 - y0 for _, y0, y1 in parts)
                    if mode == "auto" and height < 120 \
                            and last_n in markers:
                        # Announcement-only stem and nothing between
                        # it and Q1 of the group: the passage is
                        # beside/below the questions, so crop the
                        # whole group span.
                        end = next_boundary(markers[last_n])
                        parts = _segment_parts(doc, gm["line"], end)
                    ok = render_crop(doc, parts, dest)
                elif first == 1 and first in markers:
                    ok = render_crop(
                        doc, _segment_parts(doc, None, markers[first]),
                        dest)
            if ok:
                made += 1
                for q in questions:
                    if q["number"] in nums:
                        q["groupImage"] = f"{rel_dir}/{name}"
            else:
                failures.append(
                    f"{exam['id']} group {first}-{last_n}: "
                    "group figure not located")

        for q in flagged:
            n = q["number"]
            name = f"q{n}.webp"
            dest = out_dir / name
            if _valid_image(dest) and not q.get("_forceRecrop"):
                q["image"] = f"{rel_dir}/{name}"
                made += 1
                continue
            marker = markers.get(n)
            if marker is None:
                failures.append(f"{exam['id']} Q{n}: marker not located")
                continue
            try:
                ok = render_crop(
                    doc,
                    _segment_parts(doc, marker, next_boundary(marker)),
                    dest)
            except Exception as e:  # never block publishing on a crop
                ok = False
                failures.append(f"{exam['id']} Q{n}: render error {e}")
            if ok:
                q["image"] = f"{rel_dir}/{name}"
                made += 1
            else:
                failures.append(f"{exam['id']} Q{n}: crop rejected")
    finally:
        doc.close()
    return made, failures


def build_year(year, cache, jobs=8, image_cache=None):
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
    exams, failures, image_failures = [], [], []
    image_cache = image_cache or (cache / "images")
    done_sources = set()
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
                contaminated = sum(
                    1 for q in qs[:1]
                    if "參考公式" in q["question"]
                    or "參考數值" in q["question"]
                    or "log2 0.3010" in q["question"]
                    or "log3 0.4771" in q["question"])
                # Empty options are worse than flagged-but-present
                # text (114 外語英語二 Q20 flowchart: content-order
                # extraction puts all step labels after (D), sorted
                # extraction keeps them per option but garbled; both
                # get a crop, the sorted text is still more useful).
                empty_opts = sum(
                    1 for q in qs for v in q.get("options", {}).values()
                    if not v.strip())
                score = (len(validate_exam(probe)) + contaminated * 10,
                         empty_opts,
                         sum(1 for q in qs if q["qualityFlags"]))
                variants.append((score, qs))
            questions = min(variants, key=lambda x: x[0])[1]
            flag_script_questions(paths[exam_name], pages, questions)
            flag_extra_questions(questions)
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
        apply_exam_overrides(exam)
        problems = validate_exam(exam)
        exam["validation"] = {
            "ok": not problems, "problems": problems,
            "flaggedQuestions": sum(1 for q in questions if q.get("qualityFlags")),
        }
        if problems:
            failures.append({"id": exam["id"], "problems": problems})
        # Crop images for flagged questions. Failures are reported but
        # never block publishing; the PDF hint remains as fallback.
        scat, ssubj = source_key(cat, subj)
        source_id = f"{year}-4y-{scat}-{ssubj}"
        try:
            made, crop_failures = generate_crops(
                paths[exam_name], exam, source_id, image_cache)
        except Exception as e:
            made, crop_failures = 0, [f"{exam['id']}: crop error {e}"]
        if source_id not in done_sources:
            exam["validation"]["cropImages"] = made
            image_failures.extend(crop_failures)
            done_sources.add(source_id)
        exams.append(exam)
    return exams, failures, image_failures


def public_exam(exam):
    out = json.loads(json.dumps(exam, ensure_ascii=False))
    for q in out["questions"]:
        for k in [k for k in q if k.startswith("_")]:
            q.pop(k, None)
    return out


def write_output(root, years_data, keep_years=4, image_cache=None):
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
                "sourceExamPdf": exam.get("sourceExamPdf"),
                "path": rel,
            })
    # Crop images: preserve existing ones (years not rebuilt this run),
    # overlay freshly generated ones, drop years no longer retained.
    staging_images = staging / "images"
    existing_images = root / "data" / "images"
    if existing_images.exists():
        shutil.copytree(existing_images, staging_images)
    if image_cache and Path(image_cache).exists():
        for src_dir in sorted(Path(image_cache).iterdir()):
            if not src_dir.is_dir():
                continue
            if src_dir.name.split("-")[0] not in {str(y) for y in years}:
                continue
            dest_dir = staging_images / src_dir.name
            dest_dir.mkdir(parents=True, exist_ok=True)
            for img in src_dir.glob("*.webp"):
                shutil.copyfile(img, dest_dir / img.name)
    if staging_images.exists():
        keep = {str(y) for y in years}
        for d in staging_images.iterdir():
            if d.is_dir() and d.name.split("-")[0] not in keep:
                shutil.rmtree(d)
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
    results, all_failures, all_image_failures = {}, [], []
    for year in years:
        print(f"Building {year} ...", flush=True)
        exams, failures, image_failures = build_year(
            year, cache, image_cache=cache / "images")
        results[year] = exams
        all_failures.extend(failures)
        all_image_failures.extend(image_failures)
        print(f"  crop images: "
              f"{sum(e['validation'].get('cropImages', 0) for e in exams)}, "
              f"{len(image_failures)} crop failures")
        print(f"  {len(exams)} exams, "
              f"{sum(e['totalQuestions'] for e in exams)} questions, "
              f"{len(failures)} validation failures")
    report = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "yearsBuilt": years, "failures": all_failures,
        "imageFailures": all_image_failures,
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
    manifest = write_output(root, merged, keep_years=args.keep_years,
                            image_cache=cache / "images")
    print(f"Published years {manifest['years']}: "
          f"{len(manifest['exams'])} exams")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
