"""「生成答案」背后的解答生成器。

省 token 的调用顺序：
1. 录题时已经填过答案的题（包括首页「各科资料」练习带进来的答案）直接用当时填的，不重新算；
2. 首页资料带进来的题没填答案、或者用户手打的文字题，一律先用 Windows 本机的规则 / OCR
   解题器离线跑，绝不主动调大模型；
3. 只有用户自己拍照 / 框选录入的图片题，并且明确点了「AI生成」（录入页的「AI生成答案」
   或打印预览的「系统 AI 生成」）才调用硅基流动大模型；模型没调通时再退回本机解题器兜底。

结果都存进 `Paper.answers`，导出 Word / PDF / 纯文本时直接用缓存，不重复算。
"""

import json
import math
import os
import re
import urllib.error
import urllib.request
from fractions import Fraction
from pathlib import Path

from django.conf import settings

from .export import _read_image, guess_type

# ---------------------------------------------------------------- 规则解题器

_PCT_OP = re.compile(
    r"(降价|涨价|提价|上涨|下跌|下调|上调|降低|提高)\s*(\d+(?:\.\d+)?)\s*[%％]"
)
_FRACTION = re.compile(r"(\d+)\s*/\s*(\d+)")
_LEFT = re.compile(r"(?:还|剩|余)下?\s*(\d+(?:\.\d+)?)\s*([^\s，。？?、,]{0,3})")
_PRICE_WORDS = ("原价", "现价", "商品", "价格", "售价", "降价", "涨价", "打折")

_TYPE_HINT = {
    "选择题": "先把四个选项逐一带回题干验证，注意「下列说法正确的是」这类题往往只有一个能对上条件。",
    "判断题": "找出命题里的关键词（一定、都、只有），能用反例推翻的就是错的。",
    "填空题": "先看空前面缺的是什么量，再决定用加减乘除里的哪一个。",
    "计算题": "按运算顺序来：先括号、再乘除、最后加减；能约分的先约分。",
    "应用题": "把题目里的条件一条条写成式子，问什么就设什么，最后检查单位对不对。",
}


def _analyze_percent(stem):
    """连续两次百分比变化：把原价当 100 算最直观。"""
    ops = _PCT_OP.findall(stem)
    if len(ops) < 2 or not any(word in stem for word in _PRICE_WORDS):
        return None

    value = 100.0
    steps = ["设原价为 100 元（设成多少都不影响结论，设 100 最好算）。"]
    for name, raw in ops:
        pct = float(raw)
        if name in ("降价", "下跌", "下调", "降低"):
            value *= 1 - pct / 100
            steps.append(f"{name} {pct:g}% 后：{value / (1 - pct / 100):.4g} × (1 − {pct:g}%) = {value:.4g} 元")
        else:
            value *= 1 + pct / 100
            steps.append(f"{name} {pct:g}% 后：{value / (1 + pct / 100):.4g} × (1 + {pct:g}%) = {value:.4g} 元")

    if abs(value - 100) < 1e-9:
        answer = "没变，现价和原价相同。"
        tail = "两次变化正好抵消，最后又回到原价。"
    elif value < 100:
        answer = f"降了，现价是原价的 {value:.4g}%。"
        tail = f"现价比原价低 {100 - value:.4g}%。"
    else:
        answer = f"涨了，现价是原价的 {value:.4g}%。"
        tail = f"现价比原价高 {value - 100:.4g}%。"

    analysis = "\n".join(
        [
            "考点：百分数的实际应用（连续两次变化，单位「1」变了）。",
            "思路：每次变化都在「上一次的结果」上算，不能把两次百分数直接相加。",
            *[f"{i}) {line}" for i, line in enumerate(steps, start=1)],
            f"{len(steps) + 1}) 和原价比：{tail}所以是{'降' if value < 100 else '涨' if value > 100 else '没变'}。",
        ]
    )
    return answer, analysis


def _analyze_fraction(stem):
    """「剪去全长的 a/b 后还剩 n 单位」这类：先求剩下的分率，再倒推总量。"""
    frac = _FRACTION.search(stem)
    left = _LEFT.search(stem)
    if not frac or not left:
        return None
    a, b = int(frac.group(1)), int(frac.group(2))
    if not b or a >= b:
        return None
    remain = float(left.group(1))
    unit = (left.group(2) or "").strip()
    rest_ratio = (b - a) / b
    total = remain / rest_ratio

    answer = f"{total:g} {unit}".strip()
    analysis = "\n".join(
        [
            f"考点：分数除法——已知一个数的几分之几是多少，求这个数（单位「1」是总量）。",
            f"思路：用去 {a}/{b}，剩下就是全长的 1 − {a}/{b} = {b - a}/{b}，这 {b - a}/{b} 正好是 {remain:g} {unit}。",
            f"1) 剩下占全长的分率：1 − {a}/{b} = {b - a}/{b}",
            f"2) 全长 = 剩下的量 ÷ 剩下的分率 = {remain:g} ÷ {b - a}/{b} = {remain:g} × {b}/{b - a} = {total:g}{unit}",
            f"3) 检验：{total:g} 的 {a}/{b} 是 {total * a / b:g}{unit}，减去后正好剩 {remain:g}{unit}。",
            f"所以全长是 {total:g}{unit}。",
        ]
    )
    return answer, analysis


_CIRCLE_LEN = re.compile(r"(直径|半径)\s*(?:是|为)?\s*(\d+(?:\.\d+)?)\s*(厘米|cm|分米|米|毫米)")
_RATIO = re.compile(r"(\d+(?:\.\d+)?)\s*[∶:：]\s*(\d+(?:\.\d+)?)")


def _analyze_circle(stem):
    """圆的周长 / 面积：小学都按 π = 3.14 算。"""
    hit = _CIRCLE_LEN.search(stem)
    if not hit or not any(word in stem for word in ("周长", "面积")):
        return None
    kind, raw, unit = hit.group(1), float(hit.group(2)), hit.group(3)
    radius = raw if kind == "半径" else raw / 2
    pi = 3.14

    if "周长" in stem:
        result = pi * radius * 2
        answer = f"{result:g} {unit}"
        analysis = "\n".join(
            [
                "考点：圆的周长。",
                "思路：周长 = 3.14 × 直径，也等于 2 × 3.14 × 半径，题目给的是"
                + ("直径，直接用 3.14 × 直径最快。" if kind == "直径" else "半径，先乘 2 得直径。"),
                f"1) 直径 d = {raw:g} {unit}"
                if kind == "直径"
                else f"1) 半径 r = {raw:g} {unit}，直径 d = {radius * 2:g} {unit}",
                f"2) C = 3.14 × {radius * 2:g} = {result:g}（{unit}）",
                f"所以周长是 {result:g} {unit}。",
            ]
        )
        return answer, analysis

    result = pi * radius * radius
    answer = f"{result:g} 平方{unit}"
    analysis = "\n".join(
        [
            "考点：圆的面积。",
            "思路：面积 = 3.14 × 半径 × 半径，先把半径找出来。",
            f"1) 半径 r = {radius:g} {unit}",
            f"2) S = 3.14 × {radius:g} × {radius:g} = 3.14 × {radius * radius:g} = {result:g}（平方{unit}）",
            f"所以面积是 {result:g} 平方{unit}。",
        ]
    )
    return answer, analysis


def _analyze_ratio(stem):
    """化简比：把两个数都变成整数，再同除最大公因数。"""
    if not any(word in stem for word in ("化简", "最简")):
        return None
    hit = _RATIO.search(stem)
    if not hit:
        return None
    left, right = hit.group(1), hit.group(2)
    decimals = max(len(part.split(".")[1]) if "." in part else 0 for part in (left, right))
    scale = 10 ** decimals
    a = round(float(left) * scale)
    b = round(float(right) * scale)
    if not a or not b:
        return None
    common = math.gcd(a, b)
    answer = f"{a // common} ∶ {b // common}"
    analysis = "\n".join(
        [
            "考点：比的基本性质——比的前项和后项同乘（同除）一个不为 0 的数，比值不变。",
            "思路：先都化成整数（同时乘 10、100…），再同时除以最大公因数。",
            f"1) 同乘 {scale} 化成整数：{a} ∶ {b}",
            f"2) {a} 和 {b} 的最大公因数是 {common}",
            f"3) 同除 {common}：{a // common} ∶ {b // common}",
            f"所以最简整数比是 {answer}。",
        ]
    )
    return answer, analysis


_AREA = re.compile(
    r"面积(?:是|为|约|：|:)?\s*(?:约)?\s*(\d+(?:\.\d+)?)\s*(平方米|平方厘米|平方分米|平方毫米)?"
)


def _with_unit(value, unit):
    return f"{value}{(' ' + unit) if unit else ''}"


_UNIT = re.compile(r"(平方米|平方厘米|平方分米|平方毫米)")


def _unit_in(stem):
    hit = _UNIT.search(stem)
    return hit.group(1) if hit else ""


def _tidy(stem):
    """把「6 . 28」「50 ％」这类被空格掰开的数字拼回去。"""
    stem = re.sub(r"(?<=\d)\s+(?=[.．])", "", stem)
    stem = re.sub(r"(?<=[.．])\s+(?=\d)", "", stem)
    stem = re.sub(r"(?<=\d)\s+(?=[%％])", "", stem)
    return stem.replace("．", ".")


def _analyze_square_circle(stem):
    """圆和正方形套在一起：外方内圆的空白部分、正方形里画最大的圆。"""
    if "面积" not in stem:
        return None

    # ① 正方形里画最大的圆（内切圆）：边长就是直径，用 r² = 边长² ÷ 4 绕开开方
    if "正方形" in stem and "最大的圆" in stem:
        hit = _AREA.search(stem.replace("圆的面积", ""))
        if not hit:
            return None
        square = float(hit.group(1))
        unit = hit.group(2) or _unit_in(stem)
        radius_sq = square / 4
        circle = 3.14 * radius_sq
        answer = _with_unit(f"{circle:g}", unit)
        lines = [
            "考点：正方形和圆的关系（内切圆）。",
            "思路：正方形里最大的圆，直径正好等于正方形的边长，所以 r² = 边长² ÷ 4。",
            f"1) 正方形面积 = 边长² = {_with_unit(f'{square:g}', unit)}",
            f"2) r² = 边长² ÷ 4 = {square:g} ÷ 4 = {radius_sq:g}",
            f"3) 圆面积 = 3.14 × r² = 3.14 × {radius_sq:g} = {circle:g}（{_with_unit('', unit).strip() or '面积单位'}）",
        ]
        if "再在这个圆内画一个最大的正方形" in stem or "圆内画一个最大" in stem:
            inner = square / 2
            answer = f"{answer}；里面那个正方形是 {_with_unit(f'{inner:g}', unit)}"
            lines += [
                "4) 圆里再画最大的正方形：它的对角线就是直径，面积 = 直径² ÷ 2 = 边长² ÷ 2 = "
                f"{square:g} ÷ 2 = {_with_unit(f'{inner:g}', unit)}",
                "所以第二个正方形的面积正好是第一个的一半。",
            ]
        return answer, "\n".join(lines)

    # ② 外方内圆：问空白部分 = 正方形 − 圆，正方形面积 = 直径² = 4r²
    if "空白" in stem and "圆的面积" in stem:
        hit = _AREA.search(stem)
        if not hit:
            return None
        circle = float(hit.group(1))
        unit = hit.group(2) or _unit_in(stem)
        radius_sq = circle / 3.14
        square = radius_sq * 4
        blank = square - circle
        answer = _with_unit(f"{blank:.2f}".rstrip("0").rstrip("."), unit)
        analysis = "\n".join(
            [
                "考点：外方内圆——正方形边长就是圆的直径。",
                "思路：先由圆的面积倒推出 r²，正方形面积 = 边长² = (2r)² = 4r²，再相减。",
                f"1) 由 3.14 × r² = {circle:g} 得 r² = {circle:g} ÷ 3.14 = {radius_sq:g}",
                f"2) 正方形面积 = 4r² = 4 × {radius_sq:g} = {_with_unit(f'{square:g}', unit)}",
                f"3) 空白部分 = 正方形 − 圆 = {square:g} − {circle:g} = {_with_unit(f'{blank:.2f}', unit)}",
                f"所以空白部分的面积是 {answer}。",
            ]
        )
        return answer, analysis
    return None


_WORK_FRAC = re.compile(r"(\d+)\s*/\s*(\d+)")
_WORK_TIAN = re.compile(r"(\d+)\s*天")


def _frac_text(frac):
    """Fraction → 「9/40」或「10」这样的短文本。"""
    return str(frac.numerator) if frac.denominator == 1 else f"{frac.numerator}/{frac.denominator}"


def _num_text(frac):
    """Fraction → 尽量好读的数字：整数原样，有限小数给小数，否则给分数。"""
    if frac.denominator == 1:
        return str(frac.numerator)
    value = float(frac)
    if abs(value * 100 - round(value * 100)) < 1e-6:
        text = f"{value:.2f}".rstrip("0").rstrip(".")
        return text if text else "0"
    return _frac_text(frac)


def _squash(stem):
    """去掉所有空白，方便正则匹配（OCR 会在字、数字之间插空格）。"""
    return re.sub(r"\s+", "", stem or "").replace("／", "/")


def _analyze_work(stem):
    """工程问题：两队合作工效 + 若干天合做完成的分率，联立两个方程求某队单独做的天数。

    例：「一项工程，甲、乙两队合作，每天能完成全部工程的 9/40。甲队单独做 3 天，
    乙队单独做 5 天后，可完成全部工程的 7/8。乙队单独做多少天能完成这项工程？」
    """
    text = _squash(stem)
    if "工程" not in text:
        return None
    if not any(word in text for word in ("合作", "合做", "共同")):
        return None

    # OCR 把一两行题干认出来时，句号可能被漏掉、换行也可能落在句子中间，
    # 所以不依赖「按句号切句」，直接在整段文字上用正则找条件。
    # 1) 合作工效：「……合作，每天能完成全部工程的 9/40」或「……合作 6 天完成」
    coop_rate = None
    hit = re.search(r"(?:合作|合做|共同)[^。；;]{0,30}?(\d+)\s*/\s*(\d+)", text)
    if hit and int(hit.group(2)):
        coop_rate = Fraction(int(hit.group(1)), int(hit.group(2)))
    else:
        hit = re.search(r"(?:合作|合做|共同)[^。；;]{0,16}?(\d+)\s*天", text)
        if hit and int(hit.group(1)):
            coop_rate = Fraction(1, int(hit.group(1)))
    if coop_rate is None:
        return None

    # 2) 甲做 m 天 + 乙做 n 天 = 完成的分率 q（q 紧跟在天数后面，可能在同一行也可能折到下一行）
    day_hits = list(re.finditer(r"([甲乙])[^，,。；;、\d天]{0,12}?(\d+)\s*天", text))
    days, last_end = {}, -1
    for m_hit in day_hits:
        name = m_hit.group(1)
        if name not in days:
            days[name] = int(m_hit.group(2))
            last_end = max(last_end, m_hit.end())
    if "甲" not in days or "乙" not in days:
        return None
    m, n = days["甲"], days["乙"]
    if m == n:
        return None
    q_hit = _WORK_FRAC.search(text, max(last_end, 0))
    if not q_hit or not int(q_hit.group(2)):
        return None
    q = Fraction(int(q_hit.group(1)), int(q_hit.group(2)))

    # 3) 问的是谁单独做、做多少天（取最后一个「甲/乙……多少天」）
    ask_hits = re.findall(r"([甲乙])[^。？?]{0,16}?(?:多少天|几天)", text)
    if not ask_hits:
        return None
    who = ask_hits[-1]
    if who not in ("甲", "乙"):
        return None
    other = "乙" if who == "甲" else "甲"

    # 4) 解方程：甲工效 + 乙工效 = coop_rate；m×甲工效 + n×乙工效 = q
    if who == "乙":
        rate = (q - m * coop_rate) / (n - m)
        elim_line_a = f"第1)式两边 × {m}：{m}×甲工效 + {m}×乙工效 = {_frac_text(coop_rate * m)}"
        elim_line_b = (
            f"第2)式 − 第3)式：({n}−{m})×乙工效 = {_frac_text(q)} − {_frac_text(coop_rate * m)} = "
            f"{_frac_text(q - coop_rate * m)}"
        )
        elim_line_c = f"乙工效 = {_frac_text(q - coop_rate * m)} ÷ {n - m} = {_frac_text(rate)}"
    else:
        rate = (q - n * coop_rate) / (m - n)
        elim_line_a = f"第1)式两边 × {n}：{n}×甲工效 + {n}×乙工效 = {_frac_text(coop_rate * n)}"
        elim_line_b = (
            f"第2)式 − 第3)式：({m}−{n})×甲工效 = {_frac_text(q)} − {_frac_text(coop_rate * n)} = "
            f"{_frac_text(q - coop_rate * n)}"
        )
        elim_line_c = f"甲工效 = {_frac_text(q - coop_rate * n)} ÷ {m - n} = {_frac_text(rate)}"

    other_rate = coop_rate - rate
    if rate <= 0 or other_rate <= 0:
        return None
    total_days = Fraction(1, 1) / rate
    rate_map = {who: rate, other: other_rate}
    # 回代检验
    check = m * rate_map["甲"] + n * rate_map["乙"]
    answer = f"{_num_text(total_days)}天"
    analysis = "\n".join(
        [
            "考点：工程问题——把整项工程看作单位「1」，工效 = 工作量 ÷ 时间，两队合作时工效相加。",
            "思路：两队合作每天完成 "
            f"{_frac_text(coop_rate)}，就是「甲工效 + 乙工效 = {_frac_text(coop_rate)}」；"
            f"甲做 {m} 天、乙做 {n} 天完成 {_frac_text(q)}，就是「{m}×甲工效 + {n}×乙工效 = {_frac_text(q)}」。"
            f"两个方程联立，消去{other}的工效，先求出{who}的工效，再用「1 ÷ 工效」算单独完成的天数。",
            f"1) 由合作工效得：甲工效 + 乙工效 = {_frac_text(coop_rate)}",
            f"2) 由{m}天、{n}天完成 {_frac_text(q)} 得：{m}×甲工效 + {n}×乙工效 = {_frac_text(q)}",
            f"3) {elim_line_a}",
            f"4) {elim_line_b}",
            f"   {elim_line_c}",
            f"5) {who}单独做需要：1 ÷ {_frac_text(rate)} = {_num_text(total_days)}（天）",
            f"检验：{other}工效 = {_frac_text(coop_rate)} − {_frac_text(rate)} = {_frac_text(other_rate)}，"
            f"{m}×{_frac_text(rate_map['甲'])} + {n}×{_frac_text(rate_map['乙'])} = {_frac_text(check)} ✓",
            f"所以{who}队单独做 {_num_text(total_days)} 天能完成这项工程。",
        ]
    )
    return answer, analysis


def split_user_answer(text):
    """把用户写的一整段答案拆成（最终答案, 后面的补充）。

    从资料练习带过来的答案常常是「2 ∶ 5 换行 解析：…」这种两行，
    第一行当答案，剩下的并进解析里，不然 PDF 里会挤成一行。
    """
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return "", ""
    return lines[0], "\n".join(lines[1:])


def stored_answer(mistake):
    """题里录题时已经填过的答案 → 统一的答案字典；没填过返回 None。"""
    raw = (getattr(mistake, "answer", "") or "").strip()
    if not raw:
        return None
    head, tail = split_user_answer(raw)
    extra = (getattr(mistake, "analysis", "") or "").strip()
    return {
        "answer": head,
        "analysis": "\n".join(part for part in (tail, extra) if part),
        "source": "user",
        "engine": "user",
    }


def is_own_image_question(mistake):
    """是不是「用户自己拍照 / 框选录入的图片题」——唯一允许调用大模型的题型。

    从首页「各科资料」练习点「加入错题」进来的题带 from_library=True，不算；
    录入页还没保存的 PendingQuestion 带一张裁剪图和 from_library=False，算。
    """
    if getattr(mistake, "from_library", False):
        return False
    return bool(getattr(mistake, "image", None))


def _generic_analysis(mistake, user_answer, user_analysis):
    """认不出题型时给的解题框架，至少让人知道下一步干什么。"""
    kind = guess_type(mistake)
    head, tail = split_user_answer(user_answer)
    # 录入页点「AI生成答案」时还没选科目也照样出解析，考点就只写题型
    subject_name = mistake.subject.name if mistake.subject else ""
    lead = f"{subject_name} · {kind}" if subject_name else kind
    lines = [
        f"考点：{lead}（难度 {'★' * mistake.difficulty}）。",
        f"思路：{_TYPE_HINT.get(kind, '先把条件抄下来，问什么设什么，再一步步列式。')}",
        "步骤：1) 圈出题目给了什么、要求什么；2) 把条件写成式子；3) 按运算顺序算出结果；4) 代回去检查单位和合理性。",
    ]
    if tail:
        lines.append(tail)
    if user_analysis:
        lines.append(f"你之前记的解析：{user_analysis}")
    if not head:
        lines.append("这道题系统没识别出具体算式，结果请按上面的思路自己算一遍。")
    answer = head or "（按上面思路算出结果后填在答题区）"
    return answer, "\n".join(lines)


_OCR_NOTE = "（题干是系统从图片里认出来的，认错的地方可以去错题详情改，改完再生成一次）"


def _ocr_stem(mistake):
    """图片题先认字：把图上的题目识别成文字，顺带存进题干，下次不用再认。"""
    data = _read_image(mistake)
    if not data:
        return ""

    from .ocr import read_text

    text = read_text(data[0])
    if len(re.sub(r"\s", "", text)) < 6:
        return ""

    from .models import Mistake

    # 只在题干还是空的时候写回去，别覆盖用户自己打的字；录入页还没保存的题（pk 为空）只认字不落库
    if mistake.pk:
        Mistake.objects.filter(pk=mistake.pk, stem="").update(stem=text)
    mistake.stem = text
    return text


def _local_solve(mistake):
    """离线规则解题器。"""
    stem = (mistake.stem or "").strip()
    user_answer = (mistake.answer or "").strip()
    user_analysis = (mistake.analysis or "").strip()

    ocr_used = False
    if not stem:
        # 图片题：先让 OCR 从图上把题目认出来，认出来了就照常解题
        stem = _ocr_stem(mistake)
        ocr_used = bool(stem)

    if not stem:
        # 认不出来（没装中文识别包 / 图太糊）：老实说明并给出可行的下一步
        head, tail = split_user_answer(user_answer)
        if mistake.pk is None:
            # 录入页「AI生成答案」：还没保存的题，提示直接在这个框里自己写
            parts = [
                "这道题目前是图片，系统没能从图上认出文字，自动解答拿不到题面。",
                "可以直接在答案框里自己写；或者退回上一步，换一张拍得更清楚的图再点一次「AI生成答案」。",
            ]
        else:
            parts = [
                "这道题录的是拍照 / 裁剪图，系统没能从图上认出文字题干，自动解题拿不到题面。",
                "想让它自动出答案：在错题详情里点「换一张图 / 改题干」，把题目文字补充进去，再回来点「系统 AI 生成」。",
                "也可以改用「自定义生成」，直接填你自己写的答案。",
            ]
        if tail:
            parts.append(tail)
        if user_analysis:
            parts.append(f"你之前记的解析：{user_analysis}")
        return {
            "answer": head or "（这道题是图片题，系统没认出题面）",
            "analysis": "\n".join(parts),
            "engine": "local",
        }

    for solver in (
        _analyze_work,
        _analyze_square_circle,
        _analyze_percent,
        _analyze_circle,
        _analyze_ratio,
        _analyze_fraction,
    ):
        hit = solver(_tidy(stem))
        if hit:
            answer, analysis = hit
            if ocr_used and mistake.pk:
                analysis = _OCR_NOTE + "\n" + analysis
            return {"answer": answer, "analysis": analysis, "engine": "local"}

    answer, analysis = _generic_analysis(mistake, user_answer, user_analysis)
    if ocr_used:
        # 把 OCR 认到的题干亮出来：让用户知道系统确实看了图，也方便判断有没有认错
        tail_note = _OCR_NOTE if mistake.pk else "（这是系统从图上认出来的题干；要是认错了，把题目拍清楚一点再生成一次）"
        analysis = f"{analysis}\n系统从图上认到的题干：{stem}\n{tail_note}"
    return {"answer": answer, "analysis": analysis, "engine": "local"}


# ---------------------------------------------------------------- 大模型（可选）

# 默认按硅基流动（OpenAI 兼容接口）配置；想换火山方舟等，改 .ai_config.json 的 base_url / model 即可
_AI_DEFAULT_BASE_URL = "https://api.siliconflow.cn/v1"
_AI_DEFAULT_MODEL = "Qwen/Qwen3-VL-32B-Instruct"
_LLM_LAST_ERROR = ""


def _ai_file_config():
    """读项目根目录 .ai_config.json（用户自己的本地密钥文件，已加 .gitignore）。"""
    base_dir = getattr(settings, "BASE_DIR", None)
    if not base_dir:
        return {}
    try:
        path = Path(base_dir) / ".ai_config.json"
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _llm_config():
    """读取大模型配置：环境变量 / Django settings 优先，其次本地 .ai_config.json。"""
    file_cfg = _ai_file_config()
    key = (
        getattr(settings, "AI_API_KEY", "")
        or os.environ.get("AI_API_KEY", "")
        or str(file_cfg.get("api_key") or "")
    ).strip()
    if not key:
        return None
    base = (
        getattr(settings, "AI_BASE_URL", "")
        or os.environ.get("AI_BASE_URL", "")
        or str(file_cfg.get("base_url") or "")
        or _AI_DEFAULT_BASE_URL
    ).strip().rstrip("/")
    model = (
        getattr(settings, "AI_MODEL", "")
        or os.environ.get("AI_MODEL", "")
        or str(file_cfg.get("model") or "")
        or _AI_DEFAULT_MODEL
    ).strip()
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    try:
        timeout = int(os.environ.get("AI_TIMEOUT", "60"))
    except ValueError:
        timeout = 60
    return {"key": key, "url": url, "model": model, "timeout": max(10, timeout)}


def _plain_math(text):
    """把模型偶尔吐出的 Markdown / LaTeX 转成普通人手写的纯文本（不用渲染也能直接读）。"""
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    # 去掉代码围栏
    s = re.sub(r"```[a-zA-Z0-9_-]*", "", s)
    # LaTeX 的换行、空白、括号修饰命令
    s = s.replace("\\\\", "\n").replace("\\ ", " ")
    s = re.sub(r"\\(?:left|right|displaystyle|textstyle|quad|qquad|,|;|!|:)", " ", s)
    # \frac{分子}{分母} 由内向外反复替换：简单项写成 x/6，复杂项加括号
    frac = re.compile(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}")

    def _wrap(part):
        part = part.strip()
        if re.fullmatch(r"[A-Za-z0-9.]+", part):
            return part
        return f"({part})"

    for _ in range(8):
        ns = frac.sub(lambda m: f"{_wrap(m.group(1))}/{_wrap(m.group(2))}", s)
        if ns == s:
            break
        s = ns
    s = re.sub(r"\\(?:text|mathrm|mathbf|operatorname)\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(
        r"\\sqrt\s*\{([^{}]*)\}",
        lambda m: "√" + (m.group(1).strip() if re.fullmatch(r"[A-Za-z0-9.]+", m.group(1).strip()) else f"({m.group(1).strip()})"),
        s,
    )
    s = re.sub(r"\^\{([^{}]*)\}", r"^\1", s)
    symbols = {
        r"\times": "×", r"\div": "÷", r"\cdot": "·", r"\pm": "±",
        r"\leq": "≤", r"\le": "≤", r"\geq": "≥", r"\ge": "≥",
        r"\neq": "≠", r"\ne": "≠", r"\approx": "≈", r"\%": "%",
        r"\pi": "π", r"\alpha": "α", r"\beta": "β",
    }
    for old, new in symbols.items():
        s = s.replace(old, new)
    # 去掉 $ \( \) \[ \] 这些数学定界符
    s = re.sub(r"\\[()\[\]]", "", s)
    s = s.replace("$", "")
    # Markdown 粗体、斜体、行内代码
    s = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", s)
    s = re.sub(r"__([^_\n]+)__", r"\1", s)
    s = re.sub(r"`([^`\n]+)`", r"\1", s)
    s = s.replace("`", "")
    lines = []
    for line in s.split("\n"):
        line = line.rstrip()
        line = re.sub(r"^\s*#{1,6}\s+", "", line)   # 标题
        line = re.sub(r"^\s*>\s?", "", line)        # 引用
        if re.fullmatch(r"\s*[-*_]{3,}\s*", line):   # 分隔线
            continue
        line = re.sub(r"^\s*[-*]\s+", "", line)      # 无序列表符号
        line = line.strip()
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _llm_solve(mistake):
    """把题干和原图发给大模型，拿回 {answer, analysis}。没配 Key 或失败返回 None。

    只由 `generate_for(..., allow_llm=True)` 在「用户自己录入的图片题 + 用户点了
    AI生成」时调用；不要在其他批量路径里直接调它。
    """
    global _LLM_LAST_ERROR
    _LLM_LAST_ERROR = ""
    cfg = _llm_config()
    if not cfg:
        return None

    data = _read_image(mistake)
    stem = (mistake.stem or "").strip()
    ask = (
        "你是一位认真负责的中小学老师。请完成两件事：\n"
        "1. 直接仔细看图片，把图片里的题目完整、准确地识别成文字题干（数字、分数、单位、标点都要对）；"
        "OCR 文字可能有错，如果它和图片不一致，一律以图片为准。\n"
        "2. 根据识别出的题目写出最终答案和详细的分步解析。\n"
    )
    if mistake.subject is not None:
        ask += f"科目：{mistake.subject.name}\n"
    if data:
        # 有图就不把本地 OCR 文字塞给模型，避免识别错的题干把它带偏
        ask += "题目就在下面的图片里，请直接看图识别。\n"
    else:
        ask += f"题干：{stem or '（没有题干）'}\n"
    if (mistake.answer or "").strip():
        ask += f"学生之前写的答案：{(mistake.answer or '').strip()}\n"
    if (mistake.analysis or "").strip():
        ask += f"学生之前写的解析：{(mistake.analysis or '').strip()}\n"
    ask += (
        "解析要求：先想清楚再写，直接给出确定、精炼的最终解法，不要在解析里写草稿、自我怀疑、反复检查或重算；"
        "写出用到的公式或等量关系，每一步要有列式和计算结果，不能只说思路；"
        "最后用「答：」收尾，answer 必须和解析最后得出的结论完全一致。\n"
        "书写格式要求：全部用自然的中文纯文本，像老师手写在作业本上一样；"
        "不要用 Markdown（不要 **、#、`、---、表格），不要用 LaTeX（不要 $、\\frac{x}{6}、\\times 这类代码），"
        "分数直接写成 x/6，乘号用 ×，除号用 ÷；步骤之间只换行，不要空行。\n"
        '只输出一个 JSON，不要 Markdown 代码块，字段顺序固定为：'
        '{"stem": "识别出的完整题干", "analysis": "详细分步解析", "answer": "最终答案（简洁一行）"}'
    )

    content = [{"type": "text", "text": ask}]
    if data:
        import base64

        content.append(
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{data[1]};base64,{base64.b64encode(data[0]).decode()}",
                    "detail": "high",
                },
            }
        )

    payload = json.dumps(
        {
            "model": cfg["model"],
            "messages": [{"role": "user", "content": content}],
            "temperature": 0.1,
            # 给测试/余额很少时兜个底：单次最多输出约 1200 token，约几分钱以内
            "max_tokens": 1200,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        cfg["url"],
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['key']}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=cfg.get("timeout", 60)) as response:
            body = json.loads(response.read().decode("utf-8"))
        text = body["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "ignore")[:300]
        except OSError:
            detail = ""
        _LLM_LAST_ERROR = f"HTTP {exc.code} {detail}".strip()
        return None
    except (urllib.error.URLError, KeyError, IndexError, ValueError, TimeoutError, OSError) as exc:
        _LLM_LAST_ERROR = str(getattr(exc, "reason", exc))[:300]
        return None

    if not isinstance(text, str) or not text.strip():
        _LLM_LAST_ERROR = "模型返回了空内容"
        return None

    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.S)
    candidates = []
    if fence:
        candidates.append(fence.group(1))
    candidates.append(cleaned)
    match = re.search(r"\{.*\}", cleaned, re.S)
    if match:
        candidates.append(match.group(0))
    for raw_json in candidates:
        try:
            parsed = json.loads(raw_json)
        except ValueError:
            continue
        if not isinstance(parsed, dict):
            continue
        answer = _plain_math(str(parsed.get("answer") or ""))
        analysis = _plain_math(str(parsed.get("analysis") or ""))
        new_stem = _plain_math(str(parsed.get("stem") or parsed.get("question") or ""))
        # 大模型偶尔会把 answer 字段和解析最后的「答：…」写矛盾：以解析最后结论为准
        tail_answer = ""
        for am in re.finditer(r"答\s*[:：]\s*([^\n]+)", analysis):
            tail_answer = am.group(1).strip().rstrip("。．. ")
        if tail_answer:
            nums = re.findall(r"\d+(?:\.\d+)?", answer)
            if (
                not answer
                or (nums and any(n not in tail_answer for n in nums))
                or (not nums and answer not in tail_answer)
            ):
                answer = tail_answer
        if answer or analysis:
            return {
                "answer": answer,
                "analysis": analysis,
                "engine": "llm",
                "stem": new_stem,
            }
    # 模型没按 JSON 回，就把整段当解析
    return {"answer": "", "analysis": _plain_math(text.strip()), "engine": "llm", "stem": ""}


# ---------------------------------------------------------------- 对外入口


def generate_for(mistake, allow_llm=False):
    """生成一道题的解答。

    allow_llm=True 时也只有在「用户自己录入的图片题」上才会真正尝试大模型；
    大模型没配 Key / 没调通都退回本机解题器。默认 allow_llm=False，一律本机跑，
    免得后台批量补答案时无脑消耗 token。
    """
    if allow_llm and is_own_image_question(mistake):
        result = _llm_solve(mistake)
        if result is None:
            result = _local_solve(mistake)
            if _LLM_LAST_ERROR:
                note = f"（大模型这次没调通：{_LLM_LAST_ERROR[:160]}；下面先用本地方式生成）\n"
                result["analysis"] = note + (result.get("analysis") or "")
    else:
        result = _local_solve(mistake)
    result["source"] = "ai"
    if not result.get("answer"):
        result["answer"] = "（见下方解析）"
    return result


class _RawUpload:
    """把内存里的图片字节包成 `_read_field` 认得的「上传字段」样子。"""

    def __init__(self, raw):
        self._raw = raw

    def open(self, *args, **kwargs):
        return self

    def read(self, *args):
        return self._raw

    def close(self):
        pass


class PendingQuestion:
    """录入页还没保存的题：只有一张刚框选的裁剪图，字段跟 Mistake 对齐，解题器照常能用。"""

    def __init__(self, subject, raw, answer=""):
        self.pk = None
        self.subject = subject
        self.stem = ""
        self.answer = answer or ""
        self.analysis = ""
        self.difficulty = 2
        self.image = _RawUpload(raw)
        self.from_library = False


def answer_text(result):
    """拼成答案框里的一整段：第一行是结果，后面跟「解析：…」（跟资料练习带过来的格式一致）。"""
    answer = (result.get("answer") or "").strip()
    analysis = (result.get("analysis") or "").strip()
    if analysis:
        return f"{answer}\n解析：{analysis}" if answer else f"解析：{analysis}"
    return answer


def build_answers(paper, mode, allow_llm=False):
    """按方式生成整卷答案（默认不调大模型，只有调用方明确允许且符合条件才调）。

    - 录题时已经填过答案的题：
      * mode=custom：直接用；
      * 首页资料带进来的题（from_library）：不管 ai / custom 都直接用当时填的答案；
    - 首页资料带进来但没填答案的题：只用本机解题器（OCR + 规则）跑；
    - 用户自己录入的图片题：仅当 allow_llm=True 且 mode=ai（用户点了「系统 AI 生成」）
      才调用大模型，失败退回本机解题器；
    - 其余文字题、自定义生成里没写答案的题：一律本机解题器算，不调大模型。
    """
    out = {}
    mistakes = paper.mistakes.select_related("subject").all()
    for mistake in mistakes:
        saved = stored_answer(mistake)
        if saved and (mode == "custom" or getattr(mistake, "from_library", False)):
            out[str(mistake.id)] = saved
            continue
        out[str(mistake.id)] = generate_for(
            mistake, allow_llm=bool(allow_llm and mode == "ai")
        )
    return out


def answer_of(answers, mistake):
    """从缓存里取某道题的答案。"""
    if not answers:
        return {}
    return answers.get(str(mistake.id)) or {}