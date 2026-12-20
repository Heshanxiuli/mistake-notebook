"""错题卷导出：生成可打印 / 可下载的试卷内容。

支持四种出口：
1. 浏览器打印（模板 paper_print.html + @media print）
2. 导出 Word（.doc，HTML 版式，Word 可直接打开）
3. 导出 PDF（reportlab + 内置中文宋体 STSong-Light）
4. 导出纯文本（.txt，方便粘贴到其他软件）
"""

import base64
from io import BytesIO

from django.utils import timezone
from django.utils.html import escape
from PIL import Image as PILImage
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import (
    Image as RLImage,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
)

# 图片题导出：长边压到这个像素，再按 JPEG 质量 86 存，避免相册原图撑爆文件
IMAGE_MAX_PX = 1600
IMAGE_QUALITY = 86

# PDF 正文可用宽度、单张图最大高度（pt）
PDF_CONTENT_W = A4[0] - 36 * mm
PDF_MAX_IMG_H = 360
# Word（HTML 版 .doc）正文宽度按 96dpi 折算成 px，单张图高度也封顶，免得整页放不下
# 上限跟 PDF 的 360pt 对齐（360pt ≈ 480px @96dpi），两种导出看起来一个量级
WORD_CONTENT_PX = 600
WORD_MAX_IMG_PX = 480
# 题干里的表格 / 图形补图：只占正文一小块，不能跟整页照片一样大
WORD_SHOT_PX = 320
WORD_SHOT_H_PX = 240
PDF_SHOT_W = 200
PDF_SHOT_H = 150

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
    return (
        paper.mistakes.select_related("subject")
        .prefetch_related("tags")
        .order_by("subject__sort", "difficulty", "id")
    )


def _source_text(mistake) -> str:
    """这道题的来源：录题时勾的来源标签（可多个，用顿号连起来）。

    以前读的是 Mistake.source 这个没人填的字段，结果导出的卷面每题都是「来源：—」；
    现在改成读录题时真的选的来源标签，一个都没选就不显示「来源」这一项。
    """
    names = []
    try:
        tags = mistake.tags.all()
    except Exception:
        tags = []
    for tag in tags:
        name = (tag.name or "").strip()
        if name and name not in names:
            names.append(name)
    if not names:
        legacy = (getattr(mistake, "source", "") or "").strip()
        if legacy:
            names.append(legacy)
    return "、".join(names)


def _meta_text(mistake) -> str:
    """题目上面那排灰色标签：难度、来源（有具体来源才写）、错误次数。"""
    parts = [f"难度：{'★' * mistake.difficulty}"]
    source = _source_text(mistake)
    if source:
        parts.append(f"来源：{source}")
    parts.append(f"错误次数：{mistake.wrong_count}")
    return "　".join(parts)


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


def _xml(text: str) -> str:
    """reportlab 的 Paragraph 走的是迷你 HTML，题干里出现 < & 要先转义。"""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _answer_rows(items, answers):
    """把答案缓存整理成 [(序号, 答案, 解析, 是不是用户自己写的)]。

    answers 为空（没点「生成答案」）就返回空列表，导出的卷子就不带答案。
    """
    if not answers:
        return []
    rows = []
    for index, mistake in enumerate(items, start=1):
        item = answers.get(str(mistake.id)) if isinstance(answers, dict) else None
        if not item:
            continue
        rows.append(
            (
                index,
                str(item.get("answer") or "").strip(),
                str(item.get("analysis") or "").strip(),
                item.get("source") == "user",
            )
        )
    return rows


def paper_to_text(title, subject_name, items, answers=None) -> str:
    items = list(items)
    lines = [
        title,
        "=" * 32,
        f"题目数：{len(items)}",
        f"生成时间：{timezone.localtime().strftime('%Y-%m-%d %H:%M')}",
        "",
        "一、题目",
        "",
    ]
    for i, m in enumerate(items, start=1):
        text = m.stem.strip()
        if not text and m.image:
            text = "（图片题，题目见 App 里这条错题的原图）"
        if m.shots.exists():
            text = f"{text or '（图片题）'}（另有 {m.shots.count()} 张补充图，见 App）"
        lines.append(f"{i}. {text or '（未填写题干）'}")
        source = _source_text(m)
        if source:
            lines.append(f"   （来源：{source}）")
        lines.append("")
        lines.append("   答题区：________________________________________")
        lines.append("")

    rows = _answer_rows(items, answers)
    if rows:
        lines += ["", "二、参考答案与解析", ""]
        for no, answer, analysis, _mine in rows:
            lines.append(f"{no}. {answer or '（未生成）'}")
            if analysis:
                for line in analysis.splitlines():
                    lines.append(f"   {line}")
            lines.append("")
    return "\n".join(lines)


def _read_field(field):
    """把 ImageField 读成 (bytes, mime, 宽, 高)，读不出返回 None。"""
    if not field:
        return None
    try:
        field.open("rb")
        raw = field.read()
    except (FileNotFoundError, OSError, ValueError):
        return None
    finally:
        try:
            field.close()
        except Exception:
            pass
    if not raw:
        return None

    try:
        source = PILImage.open(BytesIO(raw))
        source.load()
    except Exception:
        return None

    width, height = source.size
    if max(width, height) > IMAGE_MAX_PX:
        ratio = IMAGE_MAX_PX / float(max(width, height))
        width, height = max(1, int(width * ratio)), max(1, int(height * ratio))
        source = source.resize((width, height), PILImage.LANCZOS)

    # 统一转成白底 RGB 再存 JPEG：带透明通道的 PNG 直接进 PDF/Word 会出问题
    if source.mode in ("RGBA", "LA", "P"):
        source = source.convert("RGBA")
        canvas = PILImage.new("RGB", source.size, "#ffffff")
        canvas.paste(source, mask=source.split()[-1])
        source = canvas
    elif source.mode != "RGB":
        source = source.convert("RGB")

    buffer = BytesIO()
    try:
        source.save(buffer, format="JPEG", quality=IMAGE_QUALITY, optimize=True)
    except Exception:
        return None
    return buffer.getvalue(), "image/jpeg", width, height


def _read_image(mistake):
    """读出题目图片并压到合适尺寸。

    返回 (bytes, mime, 宽, 高)；没图、文件丢了、读不出来都返回 None，
    导出时只是少一张图，不会把整份卷子弄挂。
    """
    return _read_field(getattr(mistake, "image", None))


def _read_shots(mistake):
    """题干里补的表格 / 图形截图，按添加顺序返回。"""
    out = []
    try:
        shots = mistake.shots.all()
    except Exception:
        return out
    for shot in shots:
        data = _read_field(shot.image)
        if data:
            out.append(data)
    return out


def _word_image_tag(data, max_w=WORD_CONTENT_PX, max_h=WORD_MAX_IMG_PX) -> str:
    """Word（HTML 版 .doc）里的内嵌图：base64 直接塞进文件，换台电脑也不会掉图。

    width / height 按正文宽度等比缩放写死（Word 认属性里的像素）；
    App 的 iframe 预览里再由 screen 样式把图片缩到 100% 宽，两边都不撑破。
    """
    raw, mime, width, height = data
    scale = min(1.0, max_w / float(width), max_h / float(height))
    width, height = max(1, int(width * scale)), max(1, int(height * scale))
    payload = base64.b64encode(raw).decode("ascii")
    return (
        f'<img src="data:{mime};base64,{payload}" '
        f'width="{width}" height="{height}" alt="题目图片">'
    )


def _pdf_image(data, max_w=PDF_CONTENT_W, max_h=PDF_MAX_IMG_H) -> RLImage | None:
    """PDF 里的题目图片：按正文宽度等比缩放，太高的再压一档。"""
    raw, _mime, width, height = data
    try:
        flowable = RLImage(BytesIO(raw))
    except Exception:
        return None
    draw_w, draw_h = float(width), float(height)
    if draw_w > max_w:
        draw_h *= max_w / draw_w
        draw_w = max_w
    if draw_h > max_h:
        draw_w *= max_h / draw_h
        draw_h = max_h
    flowable.drawWidth, flowable.drawHeight = draw_w, draw_h
    return flowable


def paper_to_word_html(title, subject_name, items, answers=None) -> str:
    """生成 Word 可识别的 HTML（.doc），图片题把原图 base64 内嵌进去。

    版式和 PDF 对齐：每道题第一排是灰色标签（难度 / 来源 / 错误次数），
    下一排才是题目——题号在左、题干或照片在右，左右两列对齐；
    图片按正文宽度等比缩放、太高的也压一档，不会一张图占掉整页。
    用 Word 的命名节（WordSection1）把页面定成 A4 纵向、四边 1.8cm 页边距
    （和 PDF 一样），并声明打印视图——WPS / Word 打开就是一张张 A4 纸的页面视图，
    不再按「网页」那样拉成一整条；答案另起一页，和 PDF 一致。
    answers 传了才在末尾加「二、参考答案与解析」，没点「生成答案」就只出题目。
    """
    items = list(items)
    rows = []
    for i, m in enumerate(items, start=1):
        # 卷面统一按录入时的题目照片排版：有照片就不排题干文字，没照片才排题干
        data = _read_image(m) if m.image else None
        stem = "" if data else (m.stem.strip() or ("（未填写题干）" if not m.image else ""))
        shots = _read_shots(m)
        body = []
        if data:
            body.append(f'<p class="qphoto">{_word_image_tag(data)}</p>')
        elif stem:
            body.append(f'<p class="qstem">{escape(stem)}</p>')
        for shot in shots:
            body.append(
                f'<p class="qshot">{_word_image_tag(shot, WORD_SHOT_PX, WORD_SHOT_H_PX)}</p>'
            )
        if not body:
            body.append('<p class="qstem">（未填写题干）</p>')
        rows.append(
            f"""
            <p class="meta">{escape(_meta_text(m))}</p>
            <table class="qtable" width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td class="qno" width="26" valign="top"><b>{i}.</b></td>
                <td class="qbody" valign="top">{''.join(body)}</td>
              </tr>
            </table>
            <p class="gap">&nbsp;</p>
            """
        )

    answer_rows = _answer_rows(items, answers)
    answer_html = []
    for no, answer, analysis, mine in answer_rows:
        detail = ""
        if analysis:
            detail = "".join(
                '<p class="ans-step">' + escape(line) + "</p>" for line in analysis.splitlines()
            )
        answer_html.append(
            f'<p class="ans"><b>{no}.</b> {escape(answer or "（未生成）")}</p>{detail}'
        )

    created = timezone.localtime().strftime("%Y-%m-%d")
    answers_block = ""
    if answer_html:
        # 和 PDF 一样：答案区另起一页
        answers_block = (
            '<h2 style="page-break-before: always">二、参考答案与解析</h2>\n  '
            + "".join(answer_html)
        )
    return f"""<html xmlns:o="urn:schemas-microsoft-com:office:office"
      xmlns:w="urn:schemas-microsoft-com:office:word" xmlns="http://www.w3.org/TR/REC-html40">
<head><meta charset="utf-8">
<!--[if gte mso 9]><xml><w:WordDocument><w:View>Print</w:View><w:Zoom>100</w:Zoom></w:WordDocument></xml><![endif]-->
<title>{escape(title)}</title>
<style>
  /* Word 的命名节：A4 纵向 + 四边 1.8cm 页边距（和 PDF 的 18mm 页边距一致），
     div.WordSection1 绑到这一节上，WPS / Word 才会按 A4 纸一页页排 */
  @page WordSection1 {{ size: 21.0cm 29.7cm; margin: 1.8cm 1.8cm 1.8cm 1.8cm; mso-page-orientation: portrait; }}
  div.WordSection1 {{ page: WordSection1; }}
  body {{ font-family: "宋体", SimSun, serif; font-size: 11pt; line-height: 1.8; color: #1e1b2e; }}
  h1 {{ font-family: "黑体", SimHei; font-size: 18pt; text-align: center; margin: 0 0 4pt; }}
  .sub {{ text-align: center; font-size: 9pt; color: #555; margin: 0 0 16pt; }}
  h2 {{ font-family: "黑体", SimHei; font-size: 13pt; margin: 18pt 0 4pt; }}
  .meta {{ font-size: 8.5pt; line-height: 1.4; color: #777; margin: 12pt 0 3pt; }}
  .qtable {{ width: 100%; border-collapse: collapse; margin: 0; }}
  .qno {{ width: 26px; padding: 0; font-weight: bold; }}
  .qbody {{ padding: 0; }}
  .qstem {{ margin: 0; font-size: 11pt; line-height: 1.8; }}
  .qphoto {{ margin: 0 0 4pt; font-size: 1pt; line-height: 1.2; }}
  .qshot {{ margin: 4pt 0 0; font-size: 1pt; line-height: 1.2; }}
  .gap {{ margin: 0 0 8pt; font-size: 5pt; line-height: 5pt; }}
  .ans {{ margin: 10pt 0 2pt; font-size: 10pt; font-weight: bold; }}
  .ans-step {{ margin: 0 0 2pt 14pt; font-size: 9.5pt; color: #333; }}
</style></head>
<body>
<div class="WordSection1">
  <h1>{escape(title)}</h1>
  <p class="sub">题目数：{len(items)}　|　生成日期：{created}</p>
  <h2>一、题目</h2>
  {''.join(rows)}
  {answers_block}
</div>
</body></html>"""


def paper_to_pdf(title, subject_name, items, answers=None) -> bytes:
    """生成真正的 PDF（内置中文 CID 字体，不依赖系统字体文件）。

    answers 传了才加「二、参考答案与解析」那一页，没点「生成答案」就只出题目。
    """
    items = list(items)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))

    base = ParagraphStyle(
        "base", fontName="STSong-Light", fontSize=11, leading=19, wordWrap="CJK"
    )
    head = ParagraphStyle("head", parent=base, fontSize=18, leading=26, alignment=1)
    sub = ParagraphStyle("sub", parent=base, fontSize=9, textColor="#555555", alignment=1)
    part = ParagraphStyle("part", parent=base, fontSize=13, leading=22, spaceBefore=12)
    meta = ParagraphStyle("meta", parent=base, fontSize=8.5, leading=13, textColor="#777777")
    step = ParagraphStyle(
        "step", parent=base, fontSize=9.5, leading=17, leftIndent=12, textColor="#333333"
    )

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
            f"题目数：{len(items)}　|　"
            f"生成日期：{timezone.localtime():%Y-%m-%d}",
            sub,
        ),
        Spacer(1, 8),
        Paragraph("一、题目", part),
    ]
    for i, m in enumerate(items, start=1):
        # 卷面统一按录入时的题目照片排版：有照片就不排题干文字，没照片才排题干
        data = _read_image(m) if m.image else None
        stem = "" if data else (m.stem.strip() or ("（未填写题干）" if not m.image else ""))
        # 标签（难度 / 来源 / 错误次数）放题目上面一行，下一排才是题目
        block = [
            Paragraph(_xml(_meta_text(m)), meta),
            Spacer(1, 3),
            Paragraph(_xml(f"{i}. {stem}".strip()), base),
        ]
        shots = _read_shots(m)
        if data:
            flowable = _pdf_image(data)
            if flowable is not None:
                block.append(Spacer(1, 4))
                block.append(flowable)
        for shot in shots:
            flowable = _pdf_image(shot, PDF_SHOT_W, PDF_SHOT_H)
            if flowable is not None:
                block.append(Spacer(1, 4))
                block.append(flowable)
        block.append(Spacer(1, 14))
        # 题干、备注、图片别被分页拆到两页
        story.append(KeepTogether(block))

    answer_rows = _answer_rows(items, answers)
    if answer_rows:
        story.append(PageBreak())
        story.append(Paragraph("二、参考答案与解析", part))
        for no, answer, analysis, _mine in answer_rows:
            line = f"{no}. {answer or '（未生成）'}"
            block = [Paragraph(_xml(line), base)]
            for text in analysis.splitlines():
                block.append(Paragraph(_xml(text), step))
            block.append(Spacer(1, 8))
            story.append(KeepTogether(block))

    doc.build(story)
    return buffer.getvalue()
