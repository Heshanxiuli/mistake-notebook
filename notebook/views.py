"""视图层：按墨刀原型实现的四个主页面 + 错题录入 / 详情 / 组卷 / 打印导出 + 管理端。

页面与原型画板的对应关系：
    首页        首页（问候语 + 错题录入/导出打印 + 各科资料 + 科目卡）
    错题本      错题本（科目列表）
    错题打印    某科目下的错题，按日期分组
    错题详情    单条错题：图片、来源标签、掌握程度、参考答案
    选集组卷    错题打印页的「选题组卷」模式：全选 / 按日期选 / 单题选
    打印预览    套卷命名、题型排序、格式选择、导出到文档
"""

import json
import base64
import os
import re
import threading
import uuid
from datetime import timedelta
from functools import lru_cache, wraps
from io import BytesIO
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.files.storage import default_storage
from django.db.models import Count, ProtectedError, Q
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import EmailMessage
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_POST

from .ai_answers import answer_of, build_answers
from .export import (
    apply_layout,
    flatten_groups,
    group_items,
    ordered_mistakes,
    paper_to_pdf,
    paper_to_text,
    paper_to_word_html,
)
from .forms import FeedbackForm, LoginForm, MistakeQuickForm, ProfileForm, RegisterForm
from .models import (
    GRADE_CHOICES,
    VERSION_CHOICES,
    Chapter,
    DocTrace,
    Document,
    Folder,
    KnowledgeTag,
    Mistake,
    MistakeShot,
    Paper,
    Profile,
    Section,
    Subject,
    grade_stage,
)


# ---------------------------------------------------------------- 工具函数
def get_profile(user):
    profile, _ = Profile.objects.get_or_create(user=user)
    return profile


def default_folder(user):
    """取用户的「默认文件夹」，没有就建一个。"""
    folder = Folder.objects.filter(owner=user, is_default=True).first()
    if not folder:
        folder = Folder.objects.create(owner=user, name="默认文件夹", is_default=True)
    return folder


def paper_folder(user):
    """取用户的「试题卷文件夹」，没有就建一个：组卷生成的练习卷都归这里。"""
    folder = Folder.objects.filter(owner=user, is_paper=True).first()
    if not folder:
        folder = Folder.objects.create(owner=user, name="试题卷文件夹", is_paper=True)
    return folder


def current_grade(user):
    """当前年级：首页右上角切换的就是它，所有页面的数据都按它分成互不相干的一份。"""
    return get_profile(user).grade


def visible_subjects(user, grade=None):
    """按当前年级的学段决定显示哪些科目：小学只有语数英，初高中再加物化生政史地。

    科目下的错题只算当前年级的：一年级刚建号就该是 0 道，不该把六年级的搬过来。
    """
    profile = get_profile(user)
    grade = grade or profile.grade
    stage = grade_stage(profile.grade)
    qs = Subject.objects.all()
    if stage == "primary":
        qs = qs.filter(stage="common")
    out = []
    for subject in qs:
        own = user.mistakes.filter(subject=subject, grade=grade)
        subject.user_count = own.count()
        # 首页「各科资料」那一行只算从资料练习里点「加入错题」进来的
        subject.library_count = own.filter(from_library=True).count()
        out.append(subject)
    return out


def group_by_date(mistakes):
    """按录入日期分组：[{date, items}]，最新日期在前。"""
    groups = []
    index = {}
    for item in mistakes:
        day = timezone.localtime(item.created_at).strftime("%Y-%m-%d")
        if day not in index:
            index[day] = {"date": day, "items": []}
            groups.append(index[day])
        index[day]["items"].append(item)
    return groups


def user_stats(user, grade=None):
    grade = grade or current_grade(user)
    qs = user.mistakes.filter(grade=grade)
    week_ago = timezone.now() - timedelta(days=7)
    total = qs.count()
    known = qs.filter(status="known").count()
    return {
        "total": total,
        "week": qs.filter(created_at__gte=week_ago).count(),
        "vague": qs.filter(status="vague").count(),
        "error": qs.filter(status="error").count(),
        "known": known,
        "rate": round(known * 100 / total) if total else 0,
        "papers": user.papers.filter(grade=grade).count(),
    }


def manager_required(view_func):
    """仅管理员（角色 admin 或超级用户）可访问。"""

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        profile = getattr(request.user, "profile", None)
        if not (request.user.is_authenticated and profile and profile.is_manager):
            messages.error(request, "该页面仅管理员可访问")
            return redirect("notebook:home")
        return view_func(request, *args, **kwargs)

    return wrapper


def safe_download_name(name: str, ext: str) -> str:
    clean = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "错题卷"
    return f"{clean}.{ext}"


# ---------------------------------------------------------------- 首页
@login_required
def home(request):
    profile = get_profile(request.user)
    return render(
        request,
        "home.html",
        {
            "active_tab": "home",
            "subjects": visible_subjects(request.user),
            "grade": profile.grade,
            "grades": GRADE_CHOICES,
            "total": request.user.mistakes.filter(grade=profile.grade).count(),
        },
    )


@login_required
@require_POST
def grade_save(request):
    """首页 / 错题本右上角的「选择年级」，写入档案后所有页面同步。"""
    grade = request.POST.get("grade", "")
    valid = [g for g, _ in GRADE_CHOICES]
    if grade in valid:
        profile = get_profile(request.user)
        profile.grade = grade
        profile.save(update_fields=["grade"])
        messages.success(request, f"当前年级：{grade}")
    return redirect(request.META.get("HTTP_REFERER") or reverse("notebook:home"))


# ---------------------------------------------------------------- 错题本
@login_required
def notebook(request):
    subjects = visible_subjects(request.user)
    grade = current_grade(request.user)
    return render(
        request,
        "notebook.html",
        {
            "active_tab": "notebook",
            "subjects": subjects,
            "grade": grade,
            "grades": GRADE_CHOICES,
            "total": request.user.mistakes.filter(grade=grade).count(),
        },
    )


@login_required
def subject_detail(request, subject_id):
    """错题打印：某科目错题按日期分组；?mode=select 进入选题组卷。"""
    subject = get_object_or_404(Subject, pk=subject_id)
    grade = current_grade(request.user)
    qs = (
        request.user.mistakes.filter(subject=subject, grade=grade)
        .prefetch_related("tags")
        .order_by("-created_at")
    )
    groups = group_by_date(qs)
    return render(
        request,
        "subject_detail.html",
        {
            "active_tab": "notebook",
            "subject": subject,
            "groups": groups,
            "count": qs.count(),
            "mode": request.GET.get("mode", "print"),
        },
    )


@login_required
def mistake_detail(request, pk):
    """错题详情：图片 + 来源标签 + 掌握程度 + 参考答案，可就地保存。"""
    mistake = get_object_or_404(
        Mistake.objects.select_related("subject").prefetch_related("tags"),
        pk=pk,
        owner=request.user,
    )
    if request.method == "POST":
        mistake.stem = request.POST.get("stem", mistake.stem).strip() or mistake.stem
        mistake.title = (request.POST.get("stem", "").strip() or mistake.title)[:80]
        mistake.answer = request.POST.get("answer", "").strip()
        status = request.POST.get("status", "")
        if status and len(status) <= 12:
            mistake.status = status
        if request.FILES.get("image"):
            mistake.image = request.FILES["image"]
        mistake.save()
        tag_ids = [int(i) for i in request.POST.getlist("tags") if i.isdigit()]
        new_tag = request.POST.get("new_tag", "").strip()[:30]
        if new_tag:
            tag, _ = KnowledgeTag.objects.get_or_create(name=new_tag)
            if tag.id not in tag_ids:
                tag_ids.append(tag.id)
        mistake.tags.set(KnowledgeTag.objects.filter(id__in=tag_ids))
        messages.success(request, "错题已保存")
        return redirect("notebook:mistake_detail", pk=mistake.pk)

    # 自己写的掌握程度不在三档里，也当成一个选项显示出来，别让它没了
    statuses = list(Mistake._meta.get_field("status").choices)
    if mistake.status not in dict(statuses):
        statuses.append((mistake.status, mistake.status))

    return render(
        request,
        "mistake_detail.html",
        {
            "active_tab": "notebook",
            "mistake": mistake,
            "tags": KnowledgeTag.objects.all(),
            "tag_ids": set(mistake.tags.values_list("id", flat=True)),
            "statuses": statuses,
        },
    )


# ---------------------------------------------------------------- 拍照框选
_CROP_KEY_RE = re.compile(r"^[0-9a-f]{32}$")


def pending_crops(request):
    """刚框选好、还没落成错题的裁剪图（存在 session 里的 key 列表）。"""
    keys = request.session.get("pending_crops") or []
    return [
        {"key": k, "url": reverse("notebook:mistake_crop_photo", args=[k])}
        for k in keys
        if _CROP_KEY_RE.match(k)
    ]


@login_required
def mistake_capture(request):
    """拍照 / 相册导入 → 框选旋转 → 确认：裁剪结果暂存，再回录入页填科目和答案。"""
    back = request.GET.get("next") or reverse("notebook:mistake_create")
    if not back.startswith("/") or back.startswith("//"):
        back = reverse("notebook:mistake_create")
    return render(
        request,
        "mistake_capture.html",
        {
            "active_tab": "home",
            "next_url": back,
            "append": request.GET.get("append") == "1",
        },
    )


@login_required
@require_POST
def mistake_capture_upload(request):
    """接收前端裁剪好的图（canvas 导出的 png），存成待录入的临时图。

    append=1 表示这是题干里补的表格 / 图形截图，接着往列表后面加，不替换主图。
    """
    shot = request.FILES.get("image")
    if not shot:
        return JsonResponse({"ok": False, "error": "没有收到图片"}, status=400)
    key = uuid.uuid4().hex
    default_storage.save(f"crops/{key}.png", ContentFile(shot.read()))
    kept = [
        old
        for old in (request.session.get("pending_crops") or [])
        if old != key and _CROP_KEY_RE.match(old)
    ]
    if request.POST.get("append") == "1":
        kept.append(key)
    else:
        # 上一次没落地的裁剪图顺手清掉，不留垃圾文件
        for old in kept:
            default_storage.delete(f"crops/{old}.png")
        kept = [key]
    request.session["pending_crops"] = kept
    return JsonResponse(
        {"ok": True, "key": key, "url": reverse("notebook:mistake_crop_photo", args=[key])}
    )


@login_required
def mistake_crop_photo(request, key):
    """把待录入的裁剪图喂给录入页预览。"""
    if not _CROP_KEY_RE.match(key):
        raise Http404("图片不存在")
    path = f"crops/{key}.png"
    if not default_storage.exists(path):
        raise Http404("图片不存在")
    return FileResponse(
        default_storage.open(path, "rb"), content_type="image/png"
    )


@login_required
@require_POST
def mistake_crop_drop(request, key):
    """录入页里删掉一张还没落地的裁剪图（主图或补充图）。"""
    key = (key or "").strip()
    keys = [k for k in (request.session.get("pending_crops") or []) if k != key]
    request.session["pending_crops"] = keys
    if _CROP_KEY_RE.match(key):
        try:
            default_storage.delete(f"crops/{key}.png")
        except OSError:
            pass
    return JsonResponse({"ok": True, "count": len(keys)})


def _estimate_skew(image, limit=8.0, step=0.5):
    """估一下纸面歪了几度：按不同角度转一圈，文字行越「横平」得分越高。

    没用深度学习，就是投影法：一行字摆正后会挤在同一行上，行方向的墨量方差最大。
    返回值是「需要转过去的角度」（PIL 口径，正数逆时针）。
    """
    from PIL import Image

    gray = image.convert("L")
    if gray.width > 600:
        ratio = 600 / float(gray.width)
        gray = gray.resize((600, max(1, int(gray.height * ratio))), Image.BILINEAR)
    # 先二值化，浅笔迹也能分出行来
    gray = gray.point(lambda value: 0 if value < 150 else 255)

    steps = int(round(limit / step))
    best_angle, best_score = 0.0, -1.0
    for i in range(-steps, steps + 1):
        angle = i * step
        turned = gray.rotate(angle, resample=Image.BILINEAR, fillcolor=255)
        column = turned.resize((1, turned.height), Image.BOX)
        ink = [255 - value for value in column.getdata()]
        total = sum(ink)
        if not total:
            continue
        mean = total / float(len(ink))
        variance = sum((value - mean) ** 2 for value in ink) / float(len(ink))
        score = variance / (mean + 1e-6)
        if score > best_score:
            best_angle, best_score = angle, score
    return best_angle


def _rotate_image(image, angle):
    """按角度把纸面摆正；转出来的白边顺手裁掉，免得留一圈斜三角。"""
    from PIL import Image, ImageChops

    if abs(angle) < 0.6:
        return image, 0.0
    turned = image.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor="#ffffff")
    # 找非白像素的包围盒，把转出来的空白裁掉
    white = Image.new("RGB", turned.size, "#ffffff")
    diff = ImageChops.difference(turned, white).convert("L").point(
        lambda value: 255 if value > 12 else 0
    )
    box = diff.getbbox()
    if box:
        turned = turned.crop(box)
    return turned, angle


def _enhance_image(
    raw,
    brightness=1.0,
    contrast=1.0,
    sharpen=1,
    drop_ink=0,
    scale=1.5,
    deskew=1,
    angle=0.0,
):
    """把框选的题目照片修成「扫描件」：摆正、提亮、压深笔画、可选抹彩色笔迹、放大。

    返回 (图片, 实际转了几度)。
    """
    from PIL import Image, ImageEnhance, ImageFilter

    image = Image.open(BytesIO(raw))
    image.load()
    image = image.convert("RGB")

    used_angle = 0.0
    if deskew:
        target = angle if abs(angle) >= 0.2 else _estimate_skew(image)
        image, used_angle = _rotate_image(image, target)

    if drop_ink:
        # 饱和度高的像素基本是红笔 / 蓝笔 / 荧光笔，直接刷成纸白，黑色印刷字留着
        hsv = image.convert("HSV")
        saturation = hsv.split()[1]
        mask = saturation.point(lambda value: 255 if value > 70 else 0)
        mask = mask.filter(ImageFilter.MaxFilter(3))
        image = Image.composite(Image.new("RGB", image.size, "#ffffff"), image, mask)

    if brightness != 1.0:
        image = ImageEnhance.Brightness(image).enhance(brightness)
    if contrast != 1.0:
        image = ImageEnhance.Contrast(image).enhance(contrast)
    if scale and scale != 1:
        image = image.resize(
            (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
            Image.LANCZOS,
        )
    if sharpen:
        for _ in range(min(int(sharpen), 2)):
            image = image.filter(ImageFilter.UnsharpMask(radius=1.6, percent=160, threshold=2))
    return image, used_angle


def _decode_data_url(raw):
    """前端画布导出的 data:image/...，转成字节。"""
    if not raw or not raw.startswith("data:image/"):
        return None
    try:
        _head, payload = raw.split(",", 1)
        return base64.b64decode(payload)
    except (ValueError, TypeError):
        return None


def _save_as_png(raw):
    """前端交上来的图片字节统一转成 PNG（裁剪图都按 PNG 存）。"""
    from PIL import Image

    image = Image.open(BytesIO(raw))
    image.load()
    if image.mode != "RGB":
        image = image.convert("RGB")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@login_required
def mistake_enhance(request, key):
    """「清晰图片」：保持原图 / 智能高清 / 去除手写 / 裁剪 / 左转 / 文字批注，改完回录入页。"""
    if not _CROP_KEY_RE.match(key):
        raise Http404("图片不存在")
    path = f"crops/{key}.png"
    if not default_storage.exists(path):
        raise Http404("图片不存在")

    back = reverse("notebook:mistake_create")
    if request.method == "POST":
        # 画布上改好的整张图（dataURL）；没带就不能瞎覆盖原图
        raw = _decode_data_url(request.POST.get("image"))
        try:
            if not raw:
                raise ValueError("missing image")
            png = _save_as_png(raw)
        except Exception:
            messages.error(request, "没收到修改后的图片，再点一次「确认修改」试试")
            return redirect(reverse("notebook:mistake_enhance", args=[key]))

        new_key = uuid.uuid4().hex
        default_storage.save(f"crops/{new_key}.png", ContentFile(png))
        # 主图位置换成改好的那张，补充图顺序不动
        keys = [
            new_key if old == key else old
            for old in (request.session.get("pending_crops") or [])
        ] or [new_key]
        request.session["pending_crops"] = keys
        try:
            default_storage.delete(path)
        except OSError:
            pass
        messages.success(request, "图片已经改好了，接着填科目和答案就行")
        return redirect(back)

    return render(
        request,
        "mistake_enhance.html",
        {
            "active_tab": "home",
            "key": key,
            "url": reverse("notebook:mistake_crop_photo", args=[key]),
        },
    )


@login_required
@require_POST
def mistake_enhance_hd(request, key):
    """清晰图片页的「智能高清」：自动摆正 + 提亮 + 放大 + 锐化，处理好的图还给前端贴回画布。

    优先处理前端传来的当前画面（可能已经手涂 / 裁剪 / 左转过）；没带就用裁剪原图。
    """
    if not _CROP_KEY_RE.match(key):
        raise Http404("图片不存在")
    raw = _decode_data_url(request.POST.get("image"))
    if not raw:
        path = f"crops/{key}.png"
        if not default_storage.exists(path):
            return JsonResponse(
                {"ok": False, "error": "题目图片已经不在了，退回去重新拍一张"}, status=400
            )
        with default_storage.open(path, "rb") as fh:
            raw = fh.read()
    try:
        image, used_angle = _enhance_image(
            raw, brightness=1.06, contrast=1.5, sharpen=1, drop_ink=0, scale=1.5, deskew=1
        )
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=88)
    except Exception:
        return JsonResponse(
            {"ok": False, "error": "这张图处理不了（可能格式有问题），换一张试试"}, status=400
        )
    data_url = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    return JsonResponse({"ok": True, "image": data_url, "angle": round(used_angle, 1)})


@login_required
def mistake_create(request):
    """错题录入：拍照 / 相册导入 → 选科目年级 → 填答案 → 确认。"""
    profile = get_profile(request.user)
    subjects = list(visible_subjects(request.user))
    done = None
    locked_subject = None
    from_library = request.GET.get("from") == "library" or request.POST.get("from_library") == "1"
    # 资料页点「加入错题」时把来源页面带过来，录完/取消能回到原来那一节继续看资料
    back_url = (request.GET.get("back") or request.POST.get("back") or "").strip()
    if not back_url.startswith("/") or back_url.startswith("//") or len(back_url) > 300:
        back_url = ""
    all_crops = pending_crops(request)
    # 从资料练习带过来的题本身是纯文字题，不进拍照那条线：不显示、也不挂上残留的裁剪图
    crops = [] if from_library else all_crops
    if request.method == "POST":
        files = request.FILES
        # 拍照页框选好的图还没落到表单里：把它当成这次上传的图片
        if crops and not request.FILES.get("image"):
            crop = crops[0]
            with default_storage.open(f"crops/{crop['key']}.png", "rb") as fh:
                raw = fh.read()
            files = request.FILES.copy()
            files["image"] = SimpleUploadedFile(
                f"crop-{crop['key'][:8]}.png", raw, content_type="image/png"
            )
        form = MistakeQuickForm(request.POST, files)
        if form.is_valid():
            mistake = form.save(commit=False)
            mistake.owner = request.user
            mistake.grade = profile.grade
            # 掌握程度选填：三档固定值，或者用户自己写的那种，统一从 status 进来
            status = (request.POST.get("status") or "").strip()[:12]
            mistake.status = status or "vague"
            # 从资料练习点「加入错题」进来才会带上这个标记，拍照/手写录入不算
            mistake.from_library = request.POST.get("from_library") == "1"
            if not mistake.title:
                mistake.title = (mistake.stem or "拍照录入的错题")[:80]

            # 同一道题（同科目 + 同题干）不重复收录，避免刷两下把数字撑大
            stem = (mistake.stem or "").strip()
            duplicate = None
            if stem and not mistake.image:
                duplicate = (
                    Mistake.objects.filter(
                        owner=request.user, subject=mistake.subject, stem=stem
                    )
                    .order_by("pk")
                    .first()
                )
            if duplicate:
                done = duplicate
                if mistake.from_library and not duplicate.from_library:
                    # 之前拍照录过同一题，这次从资料进来，补上「来自资料」的标记
                    duplicate.from_library = True
                    duplicate.save(update_fields=["from_library", "updated_at"])
                    messages.success(request, "这道题之前录过，已标记为资料练习")
                else:
                    messages.info(request, "这道题已经在错题本里了，没有重复收录")
            else:
                mistake.save()
                form.save_tags(mistake)
                # 框选时额外补的表格 / 图形截图，按顺序挂到这道题下面
                for index, crop in enumerate(crops[1:]):
                    try:
                        with default_storage.open(f"crops/{crop['key']}.png", "rb") as fh:
                            extra_raw = fh.read()
                    except OSError:
                        continue
                    shot = MistakeShot(mistake=mistake, sort=index)
                    shot.image.save(
                        f"extra-{crop['key'][:8]}.png", ContentFile(extra_raw), save=False
                    )
                    shot.save()
                # 录入页「+ 添加」自己写的新来源，顺手建出来挂上，下次就在列表里
                for name in re.split(r"[，,、;；\s]+", request.POST.get("new_tags", "")):
                    name = name.strip()[:30]
                    if name:
                        tag = KnowledgeTag.objects.filter(name=name).first()
                        if tag is None:
                            tag = KnowledgeTag.objects.create(name=name)
                        mistake.tags.add(tag)
                done = mistake
                messages.success(request, "错题已收录")
            # 用掉的裁剪图删掉，只留图片副本在原错题上
            for crop in all_crops:
                try:
                    default_storage.delete(f"crops/{crop['key']}.png")
                except OSError:
                    pass  # 图片正被预览读着，删不掉也不影响（下次上传会再清）
            request.session["pending_crops"] = []
            crops = []
            all_crops = []
        else:
            messages.error(request, "还差一点：选科目，或者拍照/写题干")
    else:
        # 科目默认不选中：由用户按实际情况自行单选，不在进入页面时预选任何科目
        initial = {}
        # 从章节/小节的「加入错题」过来时，把题干、答案、科目一起带进来
        stem = (request.GET.get("stem") or "").strip()
        if stem:
            initial["stem"] = stem[:200]

        answer = (request.GET.get("answer") or "").strip()
        analysis = (request.GET.get("analysis") or "").strip()
        if answer:
            initial["answer"] = answer + (f"\n解析：{analysis}" if analysis else "")

        subject_id = request.GET.get("subject")
        if subject_id and subject_id.isdigit():
            if any(s.pk == int(subject_id) for s in subjects):
                initial["subject"] = int(subject_id)
                locked_subject = int(subject_id)

        form = MistakeQuickForm(initial=initial)

    return render(
        request,
        "mistake_create.html",
        {
            "active_tab": "home",
            "form": form,
            "done": done,
            "subjects": subjects,
            "grade": profile.grade,
            "grades": GRADE_CHOICES,
            "locked_subject": locked_subject,
            "from_library": from_library,
            "back_url": back_url if from_library else "",
            "crops": crops,
            "tags": KnowledgeTag.objects.all(),
            "statuses": Mistake._meta.get_field("status").choices,
            "capture_url": reverse("notebook:mistake_capture"),
        },
    )


@login_required
@require_POST
def mistake_ai_answer(request):
    """录入页「AI生成答案」：照着上面刚框选的那张图，直接写一份详细解答回去填进答案框。

    这时候错题还没保存，拿到的是 session 里待录入的裁剪图（crops/<key>.png）。
    科目只是锦上添花（解析里会写上科目名），没选科目也照样照图认题、生成答案。
    """
    subject = None
    subject_id = (request.POST.get("subject") or "").strip()
    if subject_id.isdigit():
        subject = next(
            (s for s in visible_subjects(request.user) if s.pk == int(subject_id)), None
        )

    keys = [c["key"] for c in pending_crops(request)]
    key = (request.POST.get("key") or "").strip()
    if key not in keys:
        key = keys[0] if keys else ""
    if not key:
        return JsonResponse(
            {"ok": False, "error": "没找到刚才框选的题目图片，退回去重新拍一张"}, status=400
        )
    try:
        with default_storage.open(f"crops/{key}.png", "rb") as fh:
            raw = fh.read()
    except OSError:
        return JsonResponse(
            {"ok": False, "error": "题目图片已经失效了，退回去重新拍一张"}, status=400
        )

    from .ai_answers import PendingQuestion, answer_text, generate_for

    question = PendingQuestion(subject, raw, answer=(request.POST.get("answer") or "").strip())
    result = generate_for(question)
    return JsonResponse(
        {"ok": True, "text": answer_text(result), "engine": result.get("engine", "")}
    )


@login_required
@require_POST
def mistake_delete(request, pk):
    mistake = get_object_or_404(Mistake, pk=pk, owner=request.user)
    subject_id = mistake.subject_id
    mistake.delete()
    messages.success(request, "这条错题已删除")
    return redirect("notebook:subject_detail", subject_id=subject_id)


@login_required
@require_POST
def tag_add(request):
    """错题详情里的「+」：新建来源标签并挂到当前错题上。"""
    name = request.POST.get("name", "").strip()[:30]
    mistake_id = request.POST.get("mistake_id", "")
    if name:
        tag, _ = KnowledgeTag.objects.get_or_create(name=name)
        if mistake_id.isdigit():
            mistake = Mistake.objects.filter(pk=mistake_id, owner=request.user).first()
            if mistake:
                mistake.tags.add(tag)
        messages.success(request, f"已添加标签「{name}」")
    return redirect(request.META.get("HTTP_REFERER") or reverse("notebook:home"))


@login_required
@require_POST
def tag_delete(request, pk):
    """删除来源标签（录入页点标签上的「−」、或长按删除）。"""
    tag = get_object_or_404(KnowledgeTag, pk=pk)
    tag.delete()
    if request.headers.get("x-requested-with") == "fetch":
        return JsonResponse({"ok": True})
    messages.success(request, "标签已删除")
    return redirect(request.META.get("HTTP_REFERER") or reverse("notebook:home"))


@login_required
@require_POST
def tag_rename(request, pk):
    """双击标签改名，录入页和错题详情都走这里。"""
    tag = get_object_or_404(KnowledgeTag, pk=pk)
    name = (request.POST.get("name") or "").strip()[:30]
    if not name:
        return JsonResponse({"ok": False, "error": "标签名不能是空的"}, status=400)
    tag.name = name
    tag.save(update_fields=["name"])
    if request.headers.get("x-requested-with") == "fetch":
        return JsonResponse({"ok": True, "name": tag.name})
    messages.success(request, f"标签已改名为「{tag.name}」")
    return redirect(request.META.get("HTTP_REFERER") or reverse("notebook:home"))


# ---------------------------------------------------------------- 各科资料（教材章节）
@login_required
def library(request, subject_id):
    """科目资料：默认人教版，右上角可切版本；按「章 → 节」列出讲解与练习。

    版本下拉里固定列出全部教材版本（人教版、北师大版、苏教版……），
    没有录数据的版本也能点，进去是空态提示，不会「消失」。
    """
    subject = get_object_or_404(Subject, pk=subject_id)
    grade = get_profile(request.user).grade
    qs = Chapter.objects.filter(subject=subject, grade=grade).prefetch_related("sections")

    counted = {row["version"]: row["n"] for row in qs.values("version").annotate(n=Count("id"))}
    selected = request.GET.get("version") or "renjiao"
    if selected not in dict(VERSION_CHOICES):
        selected = "renjiao"

    versions = [
        {
            "code": code,
            "label": label,
            "count": counted.get(code, 0),
            "active": code == selected,
        }
        for code, label in VERSION_CHOICES
    ]

    rows = []
    for chapter in qs.filter(version=selected).order_by("sort", "id"):
        sections = list(chapter.sections.all())
        if sections:
            kp_count = sum(len(s.paragraphs) for s in sections)
            ex_count = sum(s.exercise_count for s in sections)
        else:
            kp_count = len(chapter.paragraphs)
            ex_count = chapter.exercise_count
        rows.append(
            {
                "chapter": chapter,
                "section_count": len(sections),
                "kp_count": kp_count,
                "ex_count": ex_count,
            }
        )

    return render(
        request,
        "library.html",
        {
            "active_tab": "home",
            "subject": subject,
            "grade": grade,
            "versions": versions,
            "selected": selected,
            "version_label": dict(VERSION_CHOICES).get(selected, "人教版"),
            "rows": rows,
            "filled_versions": [v for v in versions if v["count"]],
        },
    )


@login_required
def chapter_detail(request, pk):
    """章节详情：先列小节，没拆小节的章节直接给整章讲解 + 习题。"""
    chapter = get_object_or_404(Chapter.objects.select_related("subject"), pk=pk)
    siblings = list(
        Chapter.objects.filter(
            subject=chapter.subject,
            version=chapter.version,
            grade=chapter.grade,
        ).order_by("sort", "id")
    )
    index = next((i for i, c in enumerate(siblings) if c.pk == chapter.pk), 0)
    chapter_no = index + 1

    sections = list(chapter.sections.all())
    section_rows = [
        {"section": s, "no": f"{chapter_no}.{i + 1}"} for i, s in enumerate(sections)
    ]

    return render(
        request,
        "chapter.html",
        {
            "active_tab": "home",
            "chapter": chapter,
            "chapter_no": chapter_no,
            "section_rows": section_rows,
            "lesson_count": len(sections),
            "total_kp": sum(len(s.paragraphs) for s in sections),
            "total_ex": sum(s.exercise_count for s in sections),
            "prev": siblings[index - 1] if index > 0 else None,
            "next": siblings[index + 1] if index + 1 < len(siblings) else None,
        },
    )


@login_required
def section_detail(request, pk):
    """小节详情：知识点讲解 + 随堂练习（点开看答案）+ 相关资料占位。"""
    section = get_object_or_404(
        Section.objects.select_related("chapter", "chapter__subject"), pk=pk
    )
    chapter = section.chapter
    sections = list(chapter.sections.all())
    index = next((i for i, s in enumerate(sections) if s.pk == section.pk), 0)

    siblings = list(
        Chapter.objects.filter(
            subject=chapter.subject,
            version=chapter.version,
            grade=chapter.grade,
        ).order_by("sort", "id")
    )
    chapter_no = next((i + 1 for i, c in enumerate(siblings) if c.pk == chapter.pk), 1)

    return render(
        request,
        "section.html",
        {
            "active_tab": "home",
            "chapter": chapter,
            "section": section,
            "section_no": f"{chapter_no}.{index + 1}",
            "prev": sections[index - 1] if index > 0 else None,
            "next": sections[index + 1] if index + 1 < len(sections) else None,
            "prev_no": f"{chapter_no}.{index}" if index > 0 else "",
            "next_no": f"{chapter_no}.{index + 2}" if index + 1 < len(sections) else "",
        },
    )


# ---------------------------------------------------------------- 文档 / 试卷
@login_required
def documents(request):
    grade = current_grade(request.user)
    papers = (
        request.user.papers.filter(grade=grade)
        .select_related("subject")
        .annotate(item_count=Count("mistakes"))
        .order_by("-created_at")
    )
    default_folder(request.user)
    paper_folder(request.user)
    folders = list(
        request.user.folders.annotate(
            doc_count=Count("documents", filter=Q(documents__grade=grade))
        ).order_by("-is_default", "-is_paper", "id")
    )
    docs = list(
        request.user.documents.filter(grade=grade)
        .select_related("folder", "paper")
        .order_by("-created_at")
    )
    docs_by_folder = {}
    for doc in docs:
        docs_by_folder.setdefault(doc.folder_id, []).append(doc)

    subject_folders = []
    for subject in visible_subjects(request.user):
        subject_folders.append(
            {
                "subject": subject,
                "papers": [p for p in papers if p.subject_id == subject.id],
                "paper_count": len([p for p in papers if p.subject_id == subject.id]),
            }
        )
    return render(
        request,
        "documents.html",
        {
            "active_tab": "documents",
            "papers": papers,
            "subject_folders": subject_folders,
            "folders": folders,
            "docs_by_folder": docs_by_folder,
            "doc_total": len(docs),
            "folder_total": len(folders),
            "grade": grade,
            "grades": GRADE_CHOICES,
            "paper_total": papers.count(),
        },
    )


@login_required
@require_POST
def folder_create(request):
    """文档页「新建文件夹」。"""
    name = (request.POST.get("name") or "").strip()[:30]
    if not name:
        messages.warning(request, "文件夹名字不能为空")
        return redirect("notebook:documents")
    if Folder.objects.filter(owner=request.user, name=name).exists():
        messages.warning(request, f"已经有叫「{name}」的文件夹了")
        return redirect("notebook:documents")
    Folder.objects.create(owner=request.user, name=name)
    messages.success(request, f"已新建文件夹「{name}」")
    return redirect("notebook:documents")


def group_rows_by_date(rows):
    """把带 created_at 的记录按本地日期切成节点（顺序沿用入参顺序）。"""
    groups = []
    for row in rows:
        day = timezone.localtime(row.created_at).strftime("%Y-%m-%d")
        if not groups or groups[-1]["date"] != day:
            groups.append({"date": day, "items": []})
        groups[-1]["items"].append(row)
    return groups


@login_required
def folder_detail(request, pk):
    """文件夹详情：普通文件夹放导出的文档，「试题卷文件夹」放组卷生成的练习卷。"""
    folder = get_object_or_404(Folder, pk=pk, owner=request.user)
    q = request.GET.get("q", "").strip()
    grade = current_grade(request.user)

    documents = (
        []
        if folder.is_paper
        else list(folder.documents.filter(grade=grade).order_by("-created_at"))
    )
    papers = []
    if folder.is_paper:
        papers = list(
            request.user.papers.filter(grade=grade)
            .select_related("subject")
            .annotate(item_count=Count("mistakes"))
            .order_by("-created_at")
        )
    total_docs, total_papers = len(documents), len(papers)
    if q:
        documents = [d for d in documents if q.lower() in d.title.lower()]
        papers = [
            p
            for p in papers
            if q.lower() in p.title.lower()
            or (p.subject and q.lower() in p.subject.name.lower())
        ]
    return render(
        request,
        "documents_folder.html",
        {
            "active_tab": "documents",
            "folder": folder,
            "q": q,
            "documents": documents,
            "doc_count": total_docs,
            "doc_groups": group_rows_by_date(documents),
            "papers": papers,
            "paper_groups": group_rows_by_date(papers),
            "paper_total": total_papers,
            "grade": grade,
        },
    )


@login_required
@require_POST
def folder_clear(request, pk):
    """文件夹页的垃圾桶入口：确认后清空这个文件夹（试题卷文件夹清空当前年级的试卷）。"""
    folder = get_object_or_404(Folder, pk=pk, owner=request.user)
    grade = current_grade(request.user)
    if folder.is_paper:
        count = request.user.papers.filter(grade=grade).count()
        request.user.papers.filter(grade=grade).delete()
        messages.success(request, f"已删除 {count} 份试卷")
    else:
        count = 0
        for doc in folder.documents.filter(grade=grade):
            if doc.file:
                doc.file.delete(save=False)
            doc.delete()
            count += 1
        messages.success(request, f"已删除 {count} 个文档")
    return redirect("notebook:folder_detail", pk=folder.pk)


@login_required
@require_POST
def folder_rename(request, pk):
    """双击文件夹名改名（前端 fetch 调用，回 JSON）。"""
    folder = get_object_or_404(Folder, pk=pk, owner=request.user)
    name = (request.POST.get("name") or "").strip()[:30]
    if not name:
        return JsonResponse({"ok": False, "error": "文件夹名字不能为空"}, status=400)
    if (
        Folder.objects.filter(owner=request.user, name=name)
        .exclude(pk=folder.pk)
        .exists()
    ):
        return JsonResponse({"ok": False, "error": f"已经有叫「{name}」的文件夹了"}, status=400)
    folder.name = name
    folder.save(update_fields=["name"])
    return JsonResponse({"ok": True, "name": folder.name})


@login_required
@require_POST
def folder_delete(request, pk):
    """删文件夹：里面的文档挪回默认文件夹，不跟着一起删。"""
    folder = get_object_or_404(Folder, pk=pk, owner=request.user)
    if folder.is_default:
        messages.warning(request, "默认文件夹不能删除")
        return redirect("notebook:documents")
    if folder.is_paper:
        messages.warning(request, "试题卷文件夹不能删除，练习卷都收在这里")
        return redirect("notebook:documents")
    target = default_folder(request.user)
    moved = folder.documents.update(folder=target)
    name = folder.name
    folder.delete()
    if moved:
        messages.success(request, f"已删除文件夹「{name}」，{moved} 个文档挪到默认文件夹")
    else:
        messages.success(request, f"已删除文件夹「{name}」")
    return redirect("notebook:documents")


_CN_DIGITS = "零一二三四五六七八九"


def _cn_number(n):
    """1 → 一，10 → 十，21 → 二十一；上百就退回阿拉伯数字。"""
    if n < 10:
        return _CN_DIGITS[n] if n > 0 else str(n)
    if n > 99:
        return str(n)
    tens, ones = divmod(n, 10)
    head = "十" if tens == 1 else _CN_DIGITS[tens] + "十"
    return head + (_CN_DIGITS[ones] if ones else "")


def _today_paper_title(user, now):
    """默认组卷名：年月日 + 当天第几套，如 2026-12-14_第二套。"""
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    taken = set(
        Paper.objects.filter(
            owner=user,
            created_at__gte=start,
            created_at__lt=start + timedelta(days=1),
        ).values_list("title", flat=True)
    )
    n = len(taken) + 1
    title = f"{now:%Y-%m-%d}_第{_cn_number(n)}套"
    # 当天已有同名（删过卷子、或手工改成同款名字）就往后顺延，别撞名
    while title in taken:
        n += 1
        title = f"{now:%Y-%m-%d}_第{_cn_number(n)}套"
    return title


@login_required
@require_POST
def paper_create(request):
    """选题组卷页点「生成错题练习」：把勾选的错题打成一卷，直接进打印预览。"""
    paper_folder(request.user)
    ids = [int(i) for i in request.POST.getlist("ids") if i.isdigit()]
    mistakes = list(
        Mistake.objects.filter(
            id__in=ids, owner=request.user, grade=current_grade(request.user)
        ).select_related("subject")
    )
    if not mistakes:
        messages.warning(request, "还没选错题，先点题目左边的「+」")
        return redirect(request.META.get("HTTP_REFERER") or reverse("notebook:notebook"))

    today = timezone.localtime()
    paper = Paper.objects.create(
        owner=request.user,
        title=_today_paper_title(request.user, today),
        grade=current_grade(request.user),
        subject=mistakes[0].subject,
        note=f"{len(mistakes)} 道错题",
    )
    paper.mistakes.set(mistakes)
    DocTrace.objects.create(
        owner=request.user,
        kind="paper",
        title=paper.title,
        grade=paper.grade,
        subject=paper.subject.name if paper.subject else "",
        detail=f"{len(mistakes)} 道错题",
        paper=paper,
    )
    messages.success(request, f"已生成《{paper.title}》，共 {len(mistakes)} 道题")
    return redirect("notebook:paper_print", pk=paper.pk)


def _rename_paper(paper, name):
    """改试卷名，并让「文档轨迹」里的试卷记录跟着改。"""
    paper.title = name
    paper.save(update_fields=["title"])
    DocTrace.objects.filter(owner=paper.owner, paper=paper, kind="paper").update(title=name)


def _back_source(user, params):
    """解析打印预览 / 文档查看页的来源，文件夹 id 必须属于当前用户。"""
    source = params.get("from", "")
    if source == "traces":
        return "traces", None
    if source == "folder":
        raw = params.get("back", "")
        if str(raw).isdigit():
            folder = Folder.objects.filter(pk=int(raw), owner=user).first()
            if folder:
                return "folder", folder
    return "", None


def _back_query(user, params):
    """生成带来源参数的查询串（以 & 开头），拼回 URL 时原样使用。"""
    source, folder = _back_source(user, params)
    if source == "traces":
        return "&from=traces"
    if folder:
        return f"&from=folder&back={folder.pk}"
    return ""


def _paper_layout(paper, mode):
    """取这张卷子当前分组方式下手工拖过的版式，没有就返回空。"""
    layout = paper.group_layout or {}
    if isinstance(layout, dict) and layout.get("mode") == mode:
        return layout
    return {}


def _paper_groups(paper, group, sort):
    """按分组方式算好题目；手工排过版式就用版式，导出和预览共用一份。"""
    items = list(ordered_mistakes(paper))
    groups = group_items(items, group, sort)
    groups = apply_layout(items, groups, _paper_layout(paper, group))
    return groups


@login_required
@require_POST
def paper_layout(request, pk):
    """保存手工排的分组版式：分组顺序、分组名、组内题目顺序。"""
    paper = get_object_or_404(Paper, pk=pk, owner=request.user)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "数据格式不对"}, status=400)
    mode = payload.get("mode")
    if mode not in ("order", "type", "tag"):
        return JsonResponse({"ok": False, "error": "分组方式不对"}, status=400)

    valid = set(paper.mistakes.values_list("id", flat=True))
    seen = set()
    groups = []
    for bucket in payload.get("groups") or []:
        if not isinstance(bucket, dict):
            continue
        name = str(bucket.get("name") or "").strip()[:20] or "未命名分组"
        ids = []
        for raw in bucket.get("ids") or []:
            try:
                pk_id = int(raw)
            except (TypeError, ValueError):
                continue
            if pk_id in valid and pk_id not in seen:
                seen.add(pk_id)
                ids.append(pk_id)
        groups.append({"name": name, "ids": ids})

    paper.group_layout = {"mode": mode, "groups": groups}
    paper.save(update_fields=["group_layout"])
    return JsonResponse({"ok": True, "groups": len(groups)})


@login_required
@require_POST
def paper_group_add(request, pk):
    """打印预览左侧的「添加分组」：往这张卷子的版式里加一个空分组。

    以前这个按钮走的是 tag_add，只建了个全局标签，一张卷子里没有哪道题挂它，
    分组列表自然什么都看不到。
    """
    paper = get_object_or_404(Paper, pk=pk, owner=request.user)
    mode = request.GET.get("group", "order")
    if mode not in ("order", "type", "tag"):
        mode = "order"
    sort = request.GET.get("sort", "added")
    if sort not in ("added", "easy"):
        sort = "added"

    back = reverse("notebook:paper_print", args=[paper.pk])
    qs = request.META.get("QUERY_STRING", "")
    where = f"{back}?{qs}" if qs else back

    name = request.POST.get("name", "").strip()[:20]
    if not name:
        messages.error(request, "先给分组起个名字")
        return redirect(where)

    layout = [
        {"name": bucket["name"], "ids": [item.id for item in bucket["items"]]}
        for bucket in _paper_groups(paper, mode, sort)
    ]
    if any(group["name"] == name for group in layout):
        messages.info(request, f"「{name}」这个分组已经有了")
        return redirect(where)

    layout.append({"name": name, "ids": []})
    paper.group_layout = {"mode": mode, "groups": layout}
    paper.save(update_fields=["group_layout"])
    messages.success(request, f"已添加分组「{name}」，长按题号可以拖进去")
    return redirect(where)


@login_required
@require_POST
def paper_answers(request, pk):
    """「生成答案」：系统 AI 生成 / 自定义生成 / 清除答案。

    - ai     每道题都由系统生成详细解答；
    - custom 已经写过答案的题用用户自己的，其余仍然系统生成；
    - none   清掉答案，导出的卷子就不带答案。
    """
    paper = get_object_or_404(
        Paper.objects.select_related("subject"), pk=pk, owner=request.user
    )
    mode = request.POST.get("mode", "ai")
    if mode not in ("ai", "custom", "none"):
        mode = "ai"

    back = reverse("notebook:paper_print", args=[paper.pk])
    qs = request.META.get("QUERY_STRING", "")
    where = f"{back}?{qs}" if qs else back

    if not paper.mistakes.exists():
        messages.error(request, "这张卷子还没有题目，先去选几道错题")
        return redirect(where)

    if mode == "none":
        paper.answer_mode = "none"
        paper.answers = {}
        paper.save(update_fields=["answer_mode", "answers"])
        messages.info(request, "已取消答案，导出的卷子只带题目")
        return redirect(where)

    paper.answer_mode = mode
    paper.answers = build_answers(paper, mode)
    paper.save(update_fields=["answer_mode", "answers"])

    mine = sum(1 for item in paper.answers.values() if item.get("source") == "user")
    if mode == "custom" and mine:
        messages.success(request, f"答案已生成：{mine} 道用你自己写的，其余由系统补全")
    elif mode == "custom":
        messages.success(request, "你还没给题目写过答案，这次都由系统生成")
    else:
        messages.success(request, "答案已生成，导出时会附在卷子后面")
    return redirect(where)


@login_required
def paper_print(request, pk):
    """打印预览：套卷命名、题型排序、格式·下载、分享到第三方。"""
    paper = get_object_or_404(
        Paper.objects.select_related("subject"), pk=pk, owner=request.user
    )
    if request.method == "POST":
        title = request.POST.get("title", "").strip()[:60]
        if title:
            _rename_paper(paper, title)
            messages.success(request, "试卷名称已更新")
        dest = reverse("notebook:paper_print", args=[paper.pk])
        back_qs = _back_query(request.user, request.POST)
        return redirect(f"{dest}{back_qs.replace('&', '?', 1) if back_qs else ''}")

    group = request.GET.get("group", "order")
    if group not in ("order", "type", "tag"):
        group = "order"
    sort = request.GET.get("sort", "added")
    if sort not in ("added", "easy"):
        sort = "added"

    groups = _paper_groups(paper, group, sort)
    items = flatten_groups(groups)
    for index, item in enumerate(items, start=1):
        item.no = index

    # 「生成答案」：只把缓存里的答案贴出来，不重新算，页面打开得快
    answer_rows = []
    if paper.answer_mode != "none":
        for item in items:
            cache = answer_of(paper.answers, item)
            if not cache:
                continue
            answer_rows.append(
                {
                    "no": item.no,
                    "answer": cache.get("answer", ""),
                    "analysis": cache.get("analysis", ""),
                    "mine": cache.get("source") == "user",
                }
            )

    default_folder(request.user)

    back_from, back_folder = _back_source(request.user, request.GET)
    if back_from == "traces":
        back_url = reverse("notebook:doc_traces")
    elif back_folder:
        back_url = reverse("notebook:folder_detail", args=[back_folder.pk])
    else:
        back_url = reverse("notebook:documents")

    return render(
        request,
        "paper_print.html",
        {
            "active_tab": "documents",
            "paper": paper,
            "items": items,
            "groups": groups,
            "group": group,
            "sort": sort,
            "today": timezone.localtime(),
            "fmt": request.GET.get("format", "word"),
            "folders": request.user.folders.order_by("-is_default", "id"),
            "back_from": back_from,
            "back_folder": back_folder,
            "back_url": back_url,
            "extra_qs": _back_query(request.user, request.GET),
            "answer_rows": answer_rows,
        },
    )


def _ensure_answers(paper, items):
    """导出时用的答案：没点过「生成答案」就返回空，这样文件里不带答案。"""
    if paper.answer_mode == "none":
        return {}
    if not paper.answers:
        paper.answers = build_answers(paper, paper.answer_mode)
        paper.save(update_fields=["answers"])
    return paper.answers


def _export_payload(paper, fmt, items):
    """按格式生成 (内容, 扩展名, MIME)。"""
    subject_name = paper.subject.name if paper.subject else "综合"
    answers = _ensure_answers(paper, items)
    if fmt == "pdf":
        return (
            paper_to_pdf(paper.title, subject_name, items, answers),
            "pdf",
            "application/pdf",
        )
    if fmt == "txt":
        return (
            paper_to_text(paper.title, subject_name, items, answers),
            "txt",
            "text/plain; charset=utf-8",
        )
    return (
        paper_to_word_html(paper.title, subject_name, items, answers),
        "doc",
        "application/msword; charset=utf-8",
    )


@login_required
@require_POST
def paper_download(request, pk):
    """「格式·下载」：选定 Word/PDF 与文件夹，导出后存进「文档」页。"""
    paper = get_object_or_404(
        Paper.objects.select_related("subject"), pk=pk, owner=request.user
    )
    fmt = request.POST.get("format", "word")
    if fmt not in ("word", "pdf", "txt"):
        fmt = "word"

    folder = default_folder(request.user)
    folder_id = request.POST.get("folder")
    if folder_id and folder_id.isdigit():
        chosen = Folder.objects.filter(pk=int(folder_id), owner=request.user).first()
        if chosen:
            folder = chosen

    group = request.POST.get("group", "order")
    sort = request.POST.get("sort", "added")
    items = flatten_groups(_paper_groups(paper, group, sort))

    content, ext, mime = _export_payload(paper, fmt, items)
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    filename = f"{paper.title}.{ext}"

    doc = Document(
        owner=request.user,
        folder=folder,
        paper=paper,
        title=filename,
        grade=paper.grade,
        fmt=fmt,
        size_bytes=len(data),
    )
    doc.file.save(filename, ContentFile(data), save=False)
    doc.save()

    paper.export_count += 1
    paper.save(update_fields=["export_count"])
    DocTrace.objects.create(
        owner=request.user,
        kind="download",
        title=filename,
        grade=paper.grade,
        subject=paper.subject.name if paper.subject else "",
        fmt=fmt,
        size_bytes=len(data),
        detail=f"已备份到「{folder.name}」",
        paper=paper,
        document=doc,
    )
    messages.success(request, f"已导出到「{folder.name}」：{filename}")
    back = _back_query(request.user, request.POST)
    mode = request.POST.get("group", "order")
    if mode not in ("order", "type", "tag"):
        mode = "order"
    order = request.POST.get("sort", "added")
    if order not in ("added", "easy"):
        order = "added"
    # 导出成功后先去那个小页面看一眼结果，别把提示条压在题目上面
    done = reverse("notebook:paper_exported", args=[paper.pk, doc.pk])
    return redirect(f"{done}?group={mode}&sort={order}{back}")


@login_required
def paper_exported(request, pk, doc_id):
    """「格式·下载」成功后的那一小页：只看导出结果，再看题目。"""
    paper = get_object_or_404(
        Paper.objects.select_related("subject"), pk=pk, owner=request.user
    )
    doc = get_object_or_404(Document, pk=doc_id, owner=request.user, paper=paper)

    group = request.GET.get("group", "order")
    if group not in ("order", "type", "tag"):
        group = "order"
    sort = request.GET.get("sort", "added")
    if sort not in ("added", "easy"):
        sort = "added"
    back = _back_query(request.user, request.GET)

    preview_url = f"{reverse('notebook:paper_print', args=[paper.pk])}?group={group}&sort={sort}"
    if back:
        preview_url += back

    if doc.folder_id:
        docs_url = reverse("notebook:folder_detail", args=[doc.folder_id])
    else:
        docs_url = reverse("notebook:documents")

    # 「继续打印」回的是错题本里的错题打印页，接着挑错题组下一卷
    if paper.subject_id:
        more_url = reverse("notebook:subject_detail", args=[paper.subject_id])
    else:
        more_url = reverse("notebook:notebook")

    return render(
        request,
        "paper_exported.html",
        {
            "active_tab": "documents",
            "paper": paper,
            "doc": doc,
            "preview_url": preview_url,
            "more_url": more_url,
            "docs_url": docs_url,
            "folder_name": doc.folder.name if doc.folder else "默认文件夹",
        },
    )


@login_required
def document_download(request, pk):
    """从「文档」页把导出的文件下载回来，并在文档轨迹里留一条记录。"""
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    DocTrace.objects.create(
        owner=request.user,
        kind="download",
        title=doc.title,
        grade=doc.grade,
        subject=doc.paper.subject.name if doc.paper and doc.paper.subject else "",
        fmt=doc.fmt,
        size_bytes=doc.size_bytes,
        detail=f"已备份到「{doc.folder.name}」" if doc.folder else "备份在文档页",
        paper=doc.paper,
        document=doc,
    )
    return _document_response(doc, as_attachment=True)


def _document_mime(doc):
    if doc.fmt == "pdf":
        return "application/pdf"
    if doc.fmt == "word":
        return "text/html; charset=utf-8"
    return "text/plain; charset=utf-8"


def _document_response(doc, as_attachment):
    filename = doc.title
    return FileResponse(
        doc.file.open("rb"),
        as_attachment=as_attachment,
        filename=filename,
        content_type=_document_mime(doc),
    )


@login_required
@xframe_options_sameorigin
def document_inline(request, pk):
    """App 内直接渲染用：PDF 走浏览器/pdf.js，Word 是 HTML 版 .doc。"""
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    return _document_response(doc, as_attachment=False)


@login_required
@ensure_csrf_cookie
def document_view(request, pk):
    """App 内预览文档：Word/PDF 都不下载，点右上角「下载」才落盘。"""
    doc = get_object_or_404(
        Document.objects.select_related("folder", "paper"), pk=pk, owner=request.user
    )
    page_numbers = range(1, _pdf_page_count(doc) + 1) if doc.fmt == "pdf" else []
    return render(
        request,
        "document_view.html",
        {
            "active_tab": "documents",
            "doc": doc,
            "is_pdf": doc.fmt == "pdf",
            "is_word": doc.fmt == "word",
            "is_text": doc.fmt == "txt",
            "page_numbers": page_numbers,
            "grade": get_profile(request.user).grade,
        },
    )


_PDF_LOCK = threading.Lock()


def _pdf_doc(path):
    """打开 PDF。PDFium 不是线程安全的，所有调用都要在 _PDF_LOCK 里。"""
    import pypdfium2 as pdfium

    return pdfium.PdfDocument(path)


@lru_cache(maxsize=64)
def _pdf_page_bytes(path, stamp, index):
    """渲染某一页并缓存（stamp 是文件 mtime，文件变了缓存自然失效）。"""
    with _PDF_LOCK:
        pdf = _pdf_doc(path)
        try:
            bitmap = pdf[index].render(scale=2)
            image = bitmap.to_pil().convert("RGB")
        finally:
            pdf.close()
        buffer = BytesIO()
        image.save(buffer, "JPEG", quality=88)
    return buffer.getvalue()


def _pdf_page_count(doc):
    """PDF 页数，读不出来就当 1 页。"""
    try:
        with _PDF_LOCK:
            pdf = _pdf_doc(doc.file.path)
            try:
                return max(1, len(pdf))
            finally:
                pdf.close()
    except Exception:
        return 1


@login_required
def document_page(request, pk, page):
    """把 PDF 的某一页渲染成图片，App 内直接铺着看。"""
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    if doc.fmt != "pdf":
        raise Http404("只有 PDF 支持逐页预览")
    try:
        path = doc.file.path
        stamp = int(os.path.getmtime(path))
    except Exception:
        raise Http404("PDF 打不开")
    total = _pdf_page_count(doc)
    index = max(0, min(int(page) - 1, total - 1))
    try:
        data = _pdf_page_bytes(path, stamp, index)
    except Exception:
        raise Http404("PDF 打不开")
    response = HttpResponse(data, content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=600"
    return response


@login_required
@require_POST
def document_save(request, pk):
    """Word 文档在 App 内改完内容后写回原文件。"""
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    if doc.fmt != "word":
        return JsonResponse({"ok": False, "error": "只有 Word 文档支持编辑"}, status=400)
    body = (request.POST.get("html") or "").strip()
    if not body:
        return JsonResponse({"ok": False, "error": "内容不能为空"}, status=400)

    doc.file.open("rb")
    raw = doc.file.read().decode("utf-8", "ignore")
    doc.file.close()

    start = raw.find("<body")
    if start != -1:
        start = raw.find(">", start) + 1
    end = raw.find("</body>")
    if start == -1 or end == -1 or end < start:
        return JsonResponse({"ok": False, "error": "文档结构异常，无法保存"}, status=400)

    updated = raw[:start] + "\n" + body + "\n" + raw[end:]
    data = updated.encode("utf-8")
    # 直接覆盖原文件，避免 FileSystemStorage 生成 xxx_随机后缀 的副本
    with open(doc.file.path, "wb") as fp:
        fp.write(data)
    doc.size_bytes = len(data)
    doc.save(update_fields=["size_bytes"])
    return JsonResponse({"ok": True})



@login_required
def paper_export(request, pk):
    """兼容旧入口：直接下载，不落库。"""
    paper = get_object_or_404(
        Paper.objects.select_related("subject"), pk=pk, owner=request.user
    )
    fmt = request.GET.get("format", "word")
    if fmt not in ("word", "pdf", "txt"):
        fmt = "word"
    items = flatten_groups(
        group_items(
            list(ordered_mistakes(paper)),
            request.GET.get("group", "order"),
            request.GET.get("sort", "added"),
        )
    )
    content, ext, mime = _export_payload(paper, fmt, items)

    if isinstance(content, bytes):
        resp = HttpResponse(content, content_type=mime)
    else:
        resp = HttpResponse(content, content_type=mime)

    filename = safe_download_name(paper.title, ext)
    resp["Content-Disposition"] = (
        f"attachment; filename=paper.{ext}; filename*=UTF-8''{quote(filename)}"
    )
    paper.export_count += 1
    paper.save(update_fields=["export_count"])
    DocTrace.objects.create(
        owner=request.user,
        kind="download",
        title=filename,
        subject=paper.subject.name if paper.subject else "",
        fmt=fmt,
        size_bytes=len(content) if isinstance(content, bytes) else len(content.encode("utf-8")),
        detail="直接下载，未存入文档页",
        paper=paper,
    )
    return resp


@login_required
@require_POST
def paper_delete(request, pk):
    paper = get_object_or_404(Paper, pk=pk, owner=request.user)
    paper.delete()
    messages.success(request, "试卷已删除")
    return redirect(request.POST.get("next") or "notebook:documents")


@login_required
@require_POST
def paper_rename(request, pk):
    """双击试卷名改名（前端 fetch 调用，回 JSON）。"""
    paper = get_object_or_404(Paper, pk=pk, owner=request.user)
    name = (request.POST.get("name") or "").strip()[:60]
    if not name:
        return JsonResponse({"ok": False, "error": "试卷名字不能为空"}, status=400)
    _rename_paper(paper, name)
    return JsonResponse({"ok": True, "name": paper.title})


@login_required
@require_POST
def document_rename(request, pk):
    """双击文档名改名（前端 fetch 调用，回 JSON）。"""
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    name = (request.POST.get("name") or "").strip()[:60]
    if not name:
        return JsonResponse({"ok": False, "error": "文档名字不能为空"}, status=400)
    doc.title = name
    doc.save(update_fields=["title"])
    # 轨迹里这条文件的记录跟着改名
    DocTrace.objects.filter(owner=doc.owner, document=doc).update(title=name)
    return JsonResponse({"ok": True, "name": doc.title})


@login_required
@require_POST
def document_delete(request, pk):
    """删除导出的文档（连同磁盘上的文件一起删）。"""
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    folder = doc.folder
    if doc.file:
        doc.file.delete(save=False)
    doc.delete()
    messages.success(request, "文档已删除")
    return redirect("notebook:folder_detail", pk=folder.pk)


# ---------------------------------------------------------------- 我的
@login_required
def mine(request):
    """我的：头像 / 昵称、云空间、关于系统、联系客服、投诉与疑问、其他设置。"""
    profile = get_profile(request.user)
    return render(
        request,
        "mine.html",
        {
            "active_tab": "mine",
            "profile": profile,
            "grades": GRADE_CHOICES,
            "stats": user_stats(request.user, profile.grade),
        },
    )


@login_required
def doc_traces(request):
    """文档轨迹：试卷生成 / 文件下载两类记录，按日期成组，右上角可搜索。"""
    q = request.GET.get("q", "").strip()
    grade = current_grade(request.user)
    traces = DocTrace.objects.filter(owner=request.user, grade=grade).select_related(
        "paper", "document", "document__folder"
    )
    if q:
        traces = traces.filter(
            Q(title__icontains=q) | Q(subject__icontains=q) | Q(detail__icontains=q)
        )

    paper_rows = list(traces.filter(kind="paper")[:100])
    download_rows = list(traces.filter(kind="download")[:100])
    return render(
        request,
        "doc_traces.html",
        {
            "active_tab": "mine",
            "q": q,
            "paper_groups": group_rows_by_date(paper_rows),
            "download_groups": group_rows_by_date(download_rows),
            "paper_total": traces.filter(kind="paper").count(),
            "download_total": traces.filter(kind="download").count(),
        },
    )


@login_required
def profile_edit(request):
    """编辑资料：单独的页面，不在「我的」页里就地展开表单。"""
    profile = get_profile(request.user)
    if request.method == "POST":
        form = ProfileForm(request.POST, request.FILES, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, "资料已更新")
            return redirect("notebook:mine")
        messages.error(request, "保存失败，请检查填写内容")
    else:
        form = ProfileForm(instance=profile)
    return render(
        request,
        "profile_edit.html",
        {
            "active_tab": "mine",
            "profile": profile,
            "form": form,
        },
    )


# ---------------------------------------------------------------- 登录 / 注册 / 关于
def login_view(request):
    if request.user.is_authenticated:
        return redirect("notebook:home")
    if request.method == "POST":
        form = LoginForm(request, data=request.POST)
        if form.is_valid():
            login(request, form.get_user())
            messages.success(request, "欢迎回来")
            return redirect(request.GET.get("next") or "notebook:home")
        messages.error(request, "账号或密码不对")
    else:
        form = LoginForm(request)
    return render(request, "login.html", {"form": form})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("notebook:login")


def register(request):
    if request.user.is_authenticated:
        return redirect("notebook:home")
    if request.method == "POST":
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, "注册成功，先录第一道错题吧")
            return redirect("notebook:home")
        messages.error(request, "注册信息有问题，请按提示修改")
    else:
        form = RegisterForm()
    return render(request, "register.html", {"form": form})


def about(request):
    return render(request, "about.html", {"active_tab": "mine"})


def changelog(request):
    """版本迭代记录：大版本 / 小版本各改了什么。"""
    return render(request, "changelog.html", {"active_tab": "mine"})


def contact(request):
    """联系客服：客服渠道 + 问题反馈说明。"""
    return render(request, "contact.html", {"active_tab": "mine"})


@login_required
def feedback(request):
    """功能反馈：填表提交，直接发到技术邮箱。"""
    sent = False
    if request.method == "POST":
        form = FeedbackForm(request.POST, request.FILES)
        if form.is_valid():
            data = form.cleaned_data
            user = request.user
            nickname = getattr(user.profile, "display_name", "") or user.username
            lines = [
                "错题整理与导出工具 · 功能反馈",
                "",
                f"提交人：{nickname}（账号 {user.username}）",
                f"提交时间：{timezone.localtime():%Y-%m-%d %H:%M}",
                f"主要问题：{data['main_issue']}",
                "",
                "【详细描述】",
                data["detail"],
                "",
                "【期望改进】",
                data.get("expectation") or "（未填写）",
            ]
            mail = EmailMessage(
                subject=f"[功能反馈] {data['main_issue']} - {user.username}",
                body="\n".join(lines),
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[settings.FEEDBACK_EMAIL],
                reply_to=[user.email] if user.email else None,
            )
            shot = data.get("screenshot")
            if shot:
                mail.attach(shot.name, shot.read(), shot.content_type or "image/png")
            try:
                mail.send(fail_silently=False)
            except Exception:  # 邮件发不出去不能把用户填的内容吞掉
                form.add_error(
                    None,
                    "发送失败，请稍后再试；也可以先把上面内容和截图存下来，从「联系客服」发邮件反馈。",
                )
            else:
                messages.success(request, "反馈已提交，技术会看邮件并按需修复")
                form = FeedbackForm()
                sent = True
    else:
        form = FeedbackForm()
    return render(
        request,
        "feedback.html",
        {
            "active_tab": "mine",
            "form": form,
            "sent": sent,
        },
    )


# ---------------------------------------------------------------- 管理端
@login_required
@manager_required
def manage_dashboard(request):
    all_mistakes = Mistake.objects.select_related("owner", "subject")
    total = all_mistakes.count()
    subject_rows = []
    for subject in Subject.objects.all():
        subject_rows.append(
            {
                "subject": subject,
                "total": all_mistakes.filter(subject=subject).count(),
                "known": all_mistakes.filter(subject=subject, status="known").count(),
            }
        )
    users = (
        User.objects.select_related("profile")
        .annotate(
            mistake_total=Count("mistakes", distinct=True),
            paper_total=Count("papers", distinct=True),
        )
        .order_by("-date_joined")[:20]
    )
    return render(
        request,
        "manage_dashboard.html",
        {
            "active_tab": "mine",
            "total_users": User.objects.count(),
            "total_mistakes": total,
            "total_papers": Paper.objects.count(),
            "total_subjects": Subject.objects.count(),
            "known_rate": round(
                all_mistakes.filter(status="known").count() * 100 / total
            )
            if total
            else 0,
            "subject_rows": subject_rows,
            "users": users,
            "latest": all_mistakes[:8],
            "colors": ["#A78BFA", "#F0663F", "#2FA97A", "#F2A93B", "#8B5CF6"],
        },
    )


@login_required
@manager_required
@require_POST
def manage_subject_save(request):
    name = request.POST.get("name", "").strip()
    if not name:
        messages.error(request, "科目名称不能为空")
        return redirect("notebook:manage")
    obj, created = Subject.objects.get_or_create(
        name=name,
        defaults={
            "color": request.POST.get("color", "#A78BFA"),
            "icon": request.POST.get("icon", "📘") or "📘",
        },
    )
    messages.success(request, f"科目「{obj.name}」已{'新增' if created else '存在'}")
    return redirect("notebook:manage")


@login_required
@manager_required
@require_POST
def manage_subject_delete(request, pk):
    subject = get_object_or_404(Subject, pk=pk)
    try:
        subject.delete()
        messages.success(request, "科目已删除")
    except ProtectedError:
        messages.error(request, "该科目下还有错题，先转移或删除错题再删科目")
    return redirect("notebook:manage")


@login_required
@manager_required
@require_POST
def manage_user_role(request, pk):
    user = get_object_or_404(User, pk=pk)
    if user.is_superuser:
        messages.warning(request, "超级管理员的角色不能在这里修改")
        return redirect("notebook:manage")
    profile, _ = Profile.objects.get_or_create(user=user)
    profile.role = "student" if profile.role == "admin" else "admin"
    profile.save(update_fields=["role"])
    messages.success(request, f"{profile.display_name} 现在是「{profile.get_role_display()}」")
    return redirect("notebook:manage")


# ---------------------------------------------------------------- 轻量 JSON 接口（自测用）
@login_required
def quick_stats(request):
    return JsonResponse(user_stats(request.user))
