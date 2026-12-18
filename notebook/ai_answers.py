"""「生成答案」背后的解答生成器。

两个来源：
1. 配了大模型（`AI_API_KEY`）就走真模型：把题干文字 + 题目原图一起发过去，让它出「最终答案」和「分步解析」；
2. 没配 Key 就用内置的规则解题器离线跑——认得连续涨跌、分数剩余这几类常见题型，
   算得出结果就给出完整步骤，认不出就给解题框架（纯图片题会提示先把题干转成文字）。

两种结果都存进 `Paper.answers`，导出 Word / PDF / 纯文本时直接用缓存，不重复算。
"""

import json
import math
import os
import re
import urllib.error
import urllib.request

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


def split_user_answer(text):
    """把用户写的一整段答案拆成（最终答案, 后面的补充）。

    从资料练习带过来的答案常常是「2 ∶ 5 换行 解析：…」这种两行，
    第一行当答案，剩下的并进解析里，不然 PDF 里会挤成一行。
    """
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return "", ""
    return lines[0], "\n".join(lines[1:])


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
    if ocr_used and mistake.pk:
        analysis = _OCR_NOTE + "\n" + analysis
    return {"answer": answer, "analysis": analysis, "engine": "local"}


# ---------------------------------------------------------------- 大模型（可选）


def _llm_config():
    key = getattr(settings, "AI_API_KEY", "") or os.environ.get("AI_API_KEY", "")
    if not key:
        return None
    base = (
        getattr(settings, "AI_BASE_URL", "")
        or os.environ.get("AI_BASE_URL", "")
        or "https://ark.cn-beijing.volces.com/api/v3"
    ).rstrip("/")
    model = (
        getattr(settings, "AI_MODEL", "")
        or os.environ.get("AI_MODEL", "")
        or "doubao-seed-1-6-250615"
    )
    return {"key": key, "url": f"{base}/chat/completions", "model": model}


def _llm_solve(mistake):
    """把题干和原图发给大模型，拿回 {answer, analysis}。没配 Key 或失败返回 None。"""
    cfg = _llm_config()
    if not cfg:
        return None

    ask = "你是中小学老师，请给这道错题写参考答案。\n"
    if mistake.subject is not None:
        ask += f"科目：{mistake.subject.name}\n"
    ask += (
        f"题干：{(mistake.stem or '').strip() or '（题干在图片里，请看图）'}\n"
        f"学生之前写的答案：{(mistake.answer or '').strip() or '（没写）'}\n"
        f"学生之前写的解析：{(mistake.analysis or '').strip() or '（没写）'}\n"
        '只输出 JSON：{"answer": "最终答案一行", "analysis": "分步解析，3~6 行，每行以 1) 2) 开头"}'
    )
    content = [{"type": "text", "text": ask}]
    data = _read_image(mistake)
    if data:
        import base64

        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{data[1]};base64,{base64.b64encode(data[0]).decode()}"},
            }
        )

    payload = json.dumps(
        {
            "model": cfg["model"],
            "messages": [{"role": "user", "content": content}],
            "temperature": 0.2,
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
        with urllib.request.urlopen(request, timeout=25) as response:
            body = json.loads(response.read().decode("utf-8"))
        text = body["choices"][0]["message"]["content"]
    except (urllib.error.URLError, KeyError, IndexError, ValueError, TimeoutError, OSError):
        return None

    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            parsed = json.loads(match.group(0))
            answer = str(parsed.get("answer") or "").strip()
            analysis = str(parsed.get("analysis") or "").strip()
            if answer or analysis:
                return {"answer": answer, "analysis": analysis, "engine": "llm"}
        except ValueError:
            pass
    # 模型没按 JSON 回，就把整段当解析
    return {"answer": "", "analysis": text.strip(), "engine": "llm"}


# ---------------------------------------------------------------- 对外入口


def generate_for(mistake):
    """生成一道题的解答：优先大模型，失败退回规则解题器。"""
    result = _llm_solve(mistake) or _local_solve(mistake)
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


def answer_text(result):
    """拼成答案框里的一整段：第一行是结果，后面跟「解析：…」（跟资料练习带过来的格式一致）。"""
    answer = (result.get("answer") or "").strip()
    analysis = (result.get("analysis") or "").strip()
    if analysis:
        return f"{answer}\n解析：{analysis}" if answer else f"解析：{analysis}"
    return answer


def build_answers(paper, mode):
    """按方式生成整卷答案。

    mode=ai     每道题都重新生成；
    mode=custom 已经写过答案的题直接用用户自己的，其余生成。
    """
    out = {}
    mistakes = paper.mistakes.select_related("subject").all()
    for mistake in mistakes:
        if mode == "custom" and (mistake.answer or "").strip():
            head, tail = split_user_answer(mistake.answer)
            extra = (mistake.analysis or "").strip()
            out[str(mistake.id)] = {
                "answer": head,
                "analysis": "\n".join(part for part in (tail, extra) if part),
                "source": "user",
                "engine": "user",
            }
        else:
            out[str(mistake.id)] = generate_for(mistake)
    return out


def answer_of(answers, mistake):
    """从缓存里取某道题的答案。"""
    if not answers:
        return {}
    return answers.get(str(mistake.id)) or {}