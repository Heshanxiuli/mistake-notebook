"""错题卷导出：生成可打印 / 可下载的试卷内容。

支持四种出口：
1. 浏览器打印（模板 paper_print.html + @media print）
2. 导出 Word（.doc，HTML 版式，Word 可直接打开）
3. 导出 PDF（reportlab + 内置中文宋体 STSong-Light）
4. 导出纯文本（.txt，方便粘贴到其他软件）
"""

from io import BytesIO

from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

# 题型关键词：命中即归到对应题型，都没有就归「解答题」
TYPE_RULES = [
    ("选择题", ("选择", "A.", "A．", "下列选项中")),
    ("判断题", ("判断", "对错", "打√", "打×")),
    ("填空题", ("填空", "____", "（ ）", "( )")),
    ("计算题", ("计算", "简算", "解方程", "化简", "求值", "口算")),
    ("应用题", ("应用题", "多少", "一共", "还剩", "平均", "面积", "周长")),
]
TYPE_FALLBACK = "解答题"


def ordered_mistakes(paper):
    """按「科目 → 难度 → 录入顺序」排列试卷题目。"""
    return paper.mistakes.select_related("subject").order_by("subject__sort", "difficulty", "id")


def guess_type(mistake):
    """按题干关键词猜题型，用于「按题型」分组。"""
    stem = (mistake.stem or "").strip()
    for name, words in TYPE_RULES:
        if any(word in stem for word in words):
            return name
    return TYPE_FALLBACK


def group_items(items, group="order", sort="added"):
    """把题目分组：group=order(加入顺序)/type(题型)/tag(知识点)，sort=added/easy。

    返回 [{"name": 分组名, "items": [题目...]}]，顺序即试卷里的呈现顺序。
    """
    items = list(items)
    if sort == "easy":
        items.sort(key=lambda m: (m.difficulty, m.id))
    else:
        items.sort(key=lambda m: m.id)

    if group not in ("type", "tag"):
        return [{"name": "按加入顺序", "items": items}]

    buckets = {}
    order = []
    for mistake in items:
        if group == "type":
            name = guess_type(mistake)
        else:
            first = next(iter(mistake.tags.all()), None)
            name = first.name if first else "未标注知识点"
        if name not in buckets:
            buckets[name] = []
            order.append(name)
        buckets[name].append(mistake)
    return [{"name": name, "items": buckets[name]} for name in order]


def flatten_groups(groups):
    out = []
    for bucket in groups:
        out.extend(bucket["items"])
    return out


def apply_layout(items, groups, layout):
    """有手工拖过的版式就按它来：分组顺序、分组名、组内题目顺序。

    layout 形如 {"mode": "tag", "groups": [{"name": "练习", "ids": [3, 1]}]}，
    只认这张卷子里真实存在的题；版式之后又加进来的题放到「未分组」。
    """
    if not isinstance(layout, dict) or not layout.get("groups"):
        return groups
    by_id = {m.id: m for m in items}
    used = set()
    out = []
    for bucket in layout["groups"]:
        ids = []
        for raw in bucket.get("ids") or []:
            try:
                pk = int(raw)
            except (TypeError, ValueError):
                continue
            if pk in by_id and pk not in used:
                used.add(pk)
                ids.append(pk)
        name = str(bucket.get("name") or "").strip()[:20] or "未命名分组"
        out.append({"name": name, "items": [by_id[pk] for pk in ids]})
    rest = [m for m in items if m.id not in used]
    if rest:
        out.append({"name": "未分组", "items": rest})
    return out


def paper_to_text(title, subject_name, items) -> str:
    items = list(items)
    lines = [
        title,
        "=" * 32,
        f"科目：{subject_name or '综合'}",
        f"题目数：{len(items)}",
        f"生成时间：{timezone.localtime().strftime('%Y-%m-%d %H:%M')}",
        "",
        "一、题目",
        "",
    ]
    for i, m in enumerate(items, start=1):
        lines.append(f"{i}. {m.stem.strip()}")
        if m.source:
            lines.append(f"   （来源：{m.source}）")
        lines.append("")
        lines.append("   答题区：________________________________________")
        lines.append("")

    lines += ["", "二、参考答案与解析", ""]
    for i, m in enumerate(items, start=1):
        lines.append(f"{i}. 答案：{m.answer.strip() or '（未填写）'}")
        if m.analysis.strip():
            lines.append(f"   解析：{m.analysis.strip()}")
        lines.append("")
    return "\n".join(lines)


def paper_to_word_html(title, subject_name, items) -> str:
    """生成 Word 可识别的 HTML（.doc）。"""
    items = list(items)
    rows = []
    for i, m in enumerate(items, start=1):
        rows.append(
            f"""
            <p class="q"><b>{i}.</b> {m.stem.strip()}</p>
            <p class="meta">科目：{m.subject.name}　难度：{'★' * m.difficulty}　
            来源：{m.source or '—'}　错误次数：{m.wrong_count}</p>
            <p class="blank">&nbsp;</p>
            """
        )

    answers = []
    for i, m in enumerate(items, start=1):
        analysis = f"　解析：{m.analysis.strip()}" if m.analysis.strip() else ""
        answers.append(
            f'<p class="ans"><b>{i}.</b> {m.answer.strip() or "（未填写答案）"}{analysis}</p>'
        )

    created = timezone.localtime().strftime("%Y-%m-%d")
    return f"""<html xmlns:o="urn:schemas-microsoft-com:office:office"
      xmlns:w="urn:schemas-microsoft-com:office:word" xmlns="http://www.w3.org/TR/REC-html40">
<head><meta charset="utf-8">
<title>{title}</title>
<style>
  @page {{ size: A4; margin: 2cm 1.8cm; }}
  body {{ font-family: "宋体", SimSun, serif; font-size: 11pt; line-height: 1.8; }}
  h1 {{ font-family: "黑体", SimHei; font-size: 18pt; text-align: center; margin-bottom: 4pt; }}
  .sub {{ text-align: center; font-size: 9pt; color: #555; margin-bottom: 18pt; }}
  .q {{ margin: 14pt 0 4pt; }}
  .meta {{ font-size: 9pt; color: #666; margin: 0 0 6pt; }}
  .blank {{ border-bottom: 1px dotted #999; margin: 0 0 10pt; }}
  h2 {{ font-family: "黑体", SimHei; font-size: 13pt; margin-top: 22pt; }}
  .ans {{ margin: 6pt 0; font-size: 10pt; }}
</style></head>
<body>
  <h1>{title}</h1>
  <p class="sub">科目：{subject_name or '综合'}　|　
     题目数：{len(items)}　|　生成日期：{created}</p>
  <h2>一、题目</h2>
  {''.join(rows)}
  <h2>二、参考答案与解析</h2>
  {''.join(answers)}
</body></html>"""


def paper_to_pdf(title, subject_name, items) -> bytes:
    """生成真正的 PDF（内置中文 CID 字体，不依赖系统字体文件）。"""
    items = list(items)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))

    base = ParagraphStyle(
        "base", fontName="STSong-Light", fontSize=11, leading=19, wordWrap="CJK"
    )
    head = ParagraphStyle("head", parent=base, fontSize=18, leading=26, alignment=1)
    sub = ParagraphStyle("sub", parent=base, fontSize=9, textColor="#555555", alignment=1)
    part = ParagraphStyle("part", parent=base, fontSize=13, leading=22, spaceBefore=12)
    meta = ParagraphStyle("meta", parent=base, fontSize=8.5, textColor="#777777")

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=title,
    )

    story = [
        Paragraph(title, head),
        Paragraph(
            f"科目：{subject_name or '综合'}　|　题目数：{len(items)}　|　"
            f"生成日期：{timezone.localtime():%Y-%m-%d}",
            sub,
        ),
        Spacer(1, 8),
        Paragraph("一、题目", part),
    ]
    for i, m in enumerate(items, start=1):
        story.append(Paragraph(f"{i}. {m.stem.strip()}", base))
        story.append(
            Paragraph(
                f"科目：{m.subject.name}　难度：{'★' * m.difficulty}　来源：{m.source or '—'}",
                meta,
            )
        )
        story.append(Spacer(1, 14))

    story.append(PageBreak())
    story.append(Paragraph("二、参考答案与解析", part))
    for i, m in enumerate(items, start=1):
        answer = m.answer.strip() or "（未填写答案）"
        analysis = f"　解析：{m.analysis.strip()}" if m.analysis.strip() else ""
        story.append(Paragraph(f"{i}. {answer}{analysis}", base))
        story.append(Spacer(1, 6))

    doc.build(story)
    return buffer.getvalue()
