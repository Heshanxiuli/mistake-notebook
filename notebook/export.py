"""错题卷导出：生成可打印 / 可下载的试卷内容。

支持三种出口：
1. 浏览器打印（模板 paper_print.html + @media print）
2. 导出 Word（.doc，HTML 版式，Word 可直接打开）
3. 导出纯文本（.txt，方便粘贴到其他软件）
"""

from django.utils import timezone


def ordered_mistakes(paper):
    """按「科目 → 难度 → 录入顺序」排列试卷题目。"""
    return paper.mistakes.select_related("subject").order_by("subject__sort", "difficulty", "id")


def paper_to_text(paper) -> str:
    lines = [
        paper.title,
        "=" * 32,
        f"科目：{paper.subject.name if paper.subject else '综合'}",
        f"题目数：{paper.mistakes.count()}",
        f"生成时间：{timezone.localtime().strftime('%Y-%m-%d %H:%M')}",
        "",
        "一、题目",
        "",
    ]
    for i, m in enumerate(ordered_mistakes(paper), start=1):
        lines.append(f"{i}. {m.stem.strip()}")
        if m.source:
            lines.append(f"   （来源：{m.source}）")
        lines.append("")
        lines.append("   答题区：________________________________________")
        lines.append("")

    lines += ["", "二、参考答案与解析", ""]
    for i, m in enumerate(ordered_mistakes(paper), start=1):
        lines.append(f"{i}. 答案：{m.answer.strip() or '（未填写）'}")
        if m.analysis.strip():
            lines.append(f"   解析：{m.analysis.strip()}")
        lines.append("")
    return "\n".join(lines)


def paper_to_word_html(paper) -> str:
    """生成 Word 可识别的 HTML（.doc）。"""
    rows = []
    for i, m in enumerate(ordered_mistakes(paper), start=1):
        rows.append(
            f"""
            <p class="q"><b>{i}.</b> {m.stem.strip()}</p>
            <p class="meta">科目：{m.subject.name}　难度：{'★' * m.difficulty}　
            来源：{m.source or '—'}　错误次数：{m.wrong_count}</p>
            <p class="blank">&nbsp;</p>
            """
        )

    answers = []
    for i, m in enumerate(ordered_mistakes(paper), start=1):
        analysis = f"　解析：{m.analysis.strip()}" if m.analysis.strip() else ""
        answers.append(
            f'<p class="ans"><b>{i}.</b> {m.answer.strip() or "（未填写答案）"}{analysis}</p>'
        )

    created = timezone.localtime(paper.created_at).strftime("%Y-%m-%d")
    return f"""<html xmlns:o="urn:schemas-microsoft-com:office:office"
      xmlns:w="urn:schemas-microsoft-com:office:word" xmlns="http://www.w3.org/TR/REC-html40">
<head><meta charset="utf-8">
<title>{paper.title}</title>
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
  <h1>{paper.title}</h1>
  <p class="sub">科目：{paper.subject.name if paper.subject else '综合'}　|　
     题目数：{paper.mistakes.count()}　|　生成日期：{created}</p>
  <h2>一、题目</h2>
  {''.join(rows)}
  <h2>二、参考答案与解析</h2>
  {''.join(answers)}
</body></html>"""
