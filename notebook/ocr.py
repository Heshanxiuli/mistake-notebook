"""图片题识别题干：借 Windows 自带的 OCR 引擎，离线、免费、不用任何 Key。

拍照 / 裁剪录进来的错题只有一张图，没有文字题干，规则解题器就读不到题面。
这里把图片丢给 Windows 的 OCR（系统里「中文（简体）」的识别语言包），
拿到文字后清洗一下（OCR 会在汉字之间插空格），当作题干用。

拿不到引擎（不是 Windows、或者没装中文识别包）时返回空字符串，
上层就照旧走「先补个文字题干」的提示，不会抛异常。
"""

import asyncio
import re

_CJK = r"\u4e00-\u9fff"


def available():
    """这台机器能不能用 Windows OCR。"""
    try:
        from winrt.windows.media.ocr import OcrEngine  # noqa: F401
    except Exception:
        return False
    return True


def _engine():
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    for tag in ("zh-Hans", "zh-Hans-CN", "zh-CN", "zh-Hant"):
        try:
            engine = OcrEngine.try_create_from_language(Language(tag))
        except Exception:
            engine = None
        if engine is not None:
            return engine
    try:
        return OcrEngine.try_create_from_user_profile_languages()
    except Exception:
        return None


async def _recognize(raw, engine):
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(raw)
    await writer.store_async()
    await writer.flush_async()
    stream.seek(0)

    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    result = await engine.recognize_async(bitmap)
    return result.text


def clean_text(text):
    """把 OCR 的原始文字整理成像人写的题干。"""
    text = text or ""
    # OCR 会把「一 个 圆 的 直 径」逐字加空格，汉字之间的空白直接去掉
    text = re.sub(rf"(?<=[{_CJK}）】」])\s+(?=[{_CJK}（【「])", "", text)
    # 汉字和数字之间的空格也去掉：「直径 是 8 厘米」→「直径是8厘米」
    text = re.sub(rf"(?<=[{_CJK}）】」])\s+(?=\d)", "", text)
    text = re.sub(rf"(?<=\d)\s+(?=[{_CJK}（【「])", "", text)
    # 「6 . 28 平方米」这种数字被拆开的，拼回去
    text = re.sub(r"(?<=\d)\s+(?=\d)", "", text)
    text = re.sub(r"(?<=\d)\s+(?=[.．])", "", text)
    text = re.sub(r"(?<=[.．])\s+(?=\d)", "", text)
    text = text.replace("．", ".")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def read_text(raw):
    """图片字节 → 文字。识别不了就返回空字符串。"""
    if not raw:
        return ""
    engine = _engine()
    if engine is None:
        return ""
    try:
        text = asyncio.run(_recognize(raw, engine))
    except Exception:
        return ""
    return clean_text(text)