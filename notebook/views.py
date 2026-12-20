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
import mimetypes
import os
import re
import secrets
import threading
import uuid
from datetime import datetime, time, timedelta
from functools import lru_cache, wraps
from io import BytesIO
from urllib.parse import parse_qs, quote, urlencode, urlparse

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.files.storage import default_storage
from django.db.models import Count, ProtectedError, Q
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import EmailMessage
from django.http import FileResponse, Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_POST

from .ai_answers import answer_of, build_answers, generate_for, stored_answer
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
    GENDER_CHOICES,
    GRADE_CHOICES,
    ROLE_CHOICES,
    VERSION_CHOICES,
    Chapter,
    ClassMember,
    Classroom,
    ClassShare,
    DocTrace,
    Document,
    Folder,
    GradeNode,
    KnowledgeTag,
    Mistake,
    MistakeShot,
    Paper,
    Profile,
    Section,
    Subject,
    VersionNode,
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


SHARED_FOLDER_NAME = "教师分享文件"
_INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def shared_folder(user):
    """取学生的「教师分享文件」文件夹：收到老师转发的文件时才创建，之前不显示。"""
    folder = Folder.objects.filter(owner=user, is_shared=True).first()
    if folder:
        return folder
    # 学生自己要是先建过同名文件夹，先给它让个路，别把学生自己的文件夹锁了
    conflict = Folder.objects.filter(owner=user, name=SHARED_FOLDER_NAME).first()
    if conflict:
        conflict.name = "我的分享文件"
        conflict.save(update_fields=["name"])
    return Folder.objects.create(owner=user, name=SHARED_FOLDER_NAME, is_shared=True)


def _new_invite_code():
    """生成一个 6 位邀请码（去掉 0/O/1/I 这种容易看混的字符），撞了就重来。"""
    for _ in range(40):
        code = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(6))
        if not Classroom.objects.filter(invite_code=code).exists():
            return code
    return uuid.uuid4().hex[:6].upper()


def _deliver_class_share(share, student):
    """把一份班级转发的文档复制到学生的「教师分享文件」里；已经收到过就跳过。"""
    source = share.document
    if Document.objects.filter(owner=student, share_source=share).exists():
        return None
    if Document.objects.filter(owner=student, share_source__document=source).exists():
        return None
    try:
        with source.file.open("rb") as fh:
            data = fh.read()
    except Exception:
        return None
    folder = shared_folder(student)
    filename = os.path.basename(source.file.name or "") or f"{source.title}.{source.fmt}"
    doc = Document(
        owner=student,
        folder=folder,
        title=source.title,
        grade=get_profile(student).grade,
        fmt=source.fmt,
        size_bytes=source.size_bytes or len(data),
        share_source=share,
    )
    doc.file.save(filename, ContentFile(data), save=False)
    doc.save()
    return doc


def _deliver_share_to_members(share):
    """把刚转发的文件送到班级里现有的每个学生手里，返回这次新送达的人数。"""
    delivered = 0
    for member in share.classroom.members.select_related("student", "student__profile"):
        if _deliver_class_share(share, member.student):
            delivered += 1
    return delivered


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
    """错题打印：某科目错题按日期分组；?mode=select 进入选题组卷。

    带 add_paper 时是打印预览「分组与排序」里点某组加号过来的：列出这个科目下
    还没放进那份练习的错题，底部按钮变成「加入错题练习」。
    """
    subject = get_object_or_404(Subject, pk=subject_id)
    grade = current_grade(request.user)
    mode = request.GET.get("mode", "print")
    group = request.GET.get("group", "order")
    if group not in ("order", "type", "tag"):
        group = "order"
    sort = request.GET.get("sort", "added")
    if sort not in ("added", "easy"):
        sort = "added"

    qs = (
        request.user.mistakes.filter(subject=subject, grade=grade)
        .prefetch_related("tags")
        .order_by("-created_at")
    )
    add_paper = None
    add_bucket = 0
    add_bucket_name = ""
    add_back_url = ""
    if mode == "select" and request.GET.get("add_paper", "").isdigit():
        add_paper = get_object_or_404(
            Paper, pk=int(request.GET["add_paper"]), owner=request.user
        )
        if not add_paper.subject_id:
            messages.error(request, "这份练习还没有科目，没法按科目加题")
            return redirect("notebook:paper_print", pk=add_paper.pk)
        if add_paper.subject_id != subject.id:
            target = reverse("notebook:subject_detail", args=[add_paper.subject_id])
            return redirect(f"{target}?{request.GET.urlencode()}")
        add_back_url = _paper_print_url(add_paper, group, sort, request.GET)
        paper_groups = _paper_groups(add_paper, group, sort)
        raw_bucket = request.GET.get("bucket", "0")
        add_bucket = int(raw_bucket) if raw_bucket.isdigit() else 0
        if add_bucket < 0 or add_bucket >= len(paper_groups):
            messages.error(request, "这个分组好像已经变了，回打印预览重新点一下加号")
            return redirect(add_back_url)
        add_bucket_name = (
            request.GET.get("bname", "").strip()[:20] or paper_groups[add_bucket]["name"]
        )
        qs = qs.exclude(id__in=add_paper.mistakes.values_list("id", flat=True))

    groups = group_by_date(qs)
    return render(
        request,
        "subject_detail.html",
        {
            "active_tab": "notebook",
            "subject": subject,
            "groups": groups,
            "count": qs.count(),
            "mode": mode,
            "add_mode": bool(add_paper),
            "add_paper": add_paper,
            "add_bucket": add_bucket,
            "add_bucket_name": add_bucket_name,
            "add_back_url": add_back_url,
            "group": group,
            "sort": sort,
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
        request.session.pop("pending_ai_stem", None)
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
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    image = Image.open(BytesIO(raw))
    image.load()
    image = image.convert("RGB")

    used_angle = 0.0
    if deskew:
        target = angle if abs(angle) >= 0.2 else _estimate_skew(image)
        image, used_angle = _rotate_image(image, target)

    # 新算法（notebook/imaging.py，需要 numpy + opencv-python-headless）：
    # 纸面白平衡 → 压黑提白 → 局部对比 → 放大 → 锐化；没装依赖就退回下面纯 Pillow 的老路
    try:
        from . import imaging as _imaging
    except Exception:
        _imaging = None
    has_cv = bool(_imaging and _imaging.available())

    if has_cv and not drop_ink and (
        sharpen or scale != 1 or contrast != 1.0 or brightness != 1.0
    ):
        return _imaging.enhance_hd(image, scale=scale or 1.0), used_angle

    if has_cv and drop_ink:
        cleaned, _ratio = _imaging.erase_handwriting(image)
        if scale and scale != 1:
            cleaned = cleaned.resize(
                (max(1, int(cleaned.width * scale)), max(1, int(cleaned.height * scale))),
                Image.LANCZOS,
            )
        return cleaned, used_angle

    if drop_ink:
        # 饱和度高的像素基本是红笔 / 蓝笔 / 荧光笔，直接刷成纸白，黑色印刷字留着
        hsv = image.convert("HSV")
        saturation = hsv.split()[1]
        mask = saturation.point(lambda value: 255 if value > 70 else 0)
        mask = mask.filter(ImageFilter.MaxFilter(3))
        image = Image.composite(Image.new("RGB", image.size, "#ffffff"), image, mask)
        # 剩下的纸面再拉一下对比度，让底子白一点
        image = ImageOps.autocontrast(image.convert("L"), cutoff=1).convert("RGB")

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


def _erase_handwriting_image(image):
    """「去除手写」的成像：优先走 imaging.erase_handwriting（彩笔 + 大字黑笔 + 白底黑字），
    没装 numpy / opencv 就只做纯 Pillow 的彩色笔迹擦除 + 拉白对比。

    返回 (图片, 自动擦除比例, engine)；engine 为 "cv" 表示走完整算法，"pil" 表示降级基础擦除。
    """
    try:
        from . import imaging as _imaging
    except Exception:
        _imaging = None
    if _imaging and _imaging.available():
        cleaned, ratio = _imaging.erase_handwriting(image)
        return cleaned, ratio, "cv"

    from PIL import Image, ImageFilter, ImageOps

    hsv = image.convert("HSV")
    saturation = hsv.split()[1]
    mask = saturation.point(lambda value: 255 if value > 70 else 0).filter(ImageFilter.MaxFilter(3))
    cleaned = Image.composite(Image.new("RGB", image.size, "#ffffff"), image, mask)
    cleaned = ImageOps.autocontrast(cleaned.convert("L"), cutoff=1).convert("RGB")
    return cleaned, 0.0, "pil"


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
@login_required
@require_POST
def mistake_enhance_hd(request, key):
    """清晰图片页的「智能高清」：自动摆正 + 纸面白平衡 + 压黑提白 + 放大 + 锐化，
    处理好的图还给前端贴回画布。

    优先处理前端传来的当前画面（可能已经手涂 / 裁剪 / 左转过）；没带就用裁剪原图。
    POST 里带 mode=original 时走「保持原图」的轻度美化：只做纸面白平衡，不摆正、不放大、
    手写和红笔原样保留。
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
    mode = (request.POST.get("mode") or "hd").strip()
    engine = "pil"
    try:
        from PIL import Image

        if mode == "original":
            # 「保持原图」：不动排版、不摆正，只把灰暗的纸面提亮成白色
            image = Image.open(BytesIO(raw))
            image.load()
            image = image.convert("RGB")
            try:
                from . import imaging as _imaging

                if _imaging.available():
                    image = _imaging.enhance_original(image)
                    engine = "cv"
            except Exception:
                pass
            used_angle = 0.0
        else:
            try:
                from . import imaging as _imaging

                if _imaging and _imaging.available():
                    engine = "cv"
            except Exception:
                pass
            image, used_angle = _enhance_image(
                raw, brightness=1.06, contrast=1.5, sharpen=1, drop_ink=0, scale=1.5, deskew=1
            )
        buffer = BytesIO()
        # 清晰图片页要返回给画布继续编辑：q95 + 4:4:4 不抽色度，避免二次压缩把题干压糊
        image.save(buffer, format="JPEG", quality=95, subsampling=0)
    except Exception:
        return JsonResponse(
            {"ok": False, "error": "这张图处理不了（可能格式有问题），换一张试试"}, status=400
        )
    data_url = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    return JsonResponse(
        {"ok": True, "image": data_url, "angle": round(used_angle, 1), "engine": engine}
    )


@login_required
@require_POST
def mistake_enhance_erase(request, key):
    """清晰图片页的「去除手写」：把当前画面交给后端，自动擦掉彩色笔迹和明显的手写黑笔，
    压成白底黑字的扫描件还回前端；漏掉的还能接着用白笔手涂。

    只把处理结果还给前端，不覆盖裁剪图，也不建错题。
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
        from PIL import Image

        image = Image.open(BytesIO(raw))
        image.load()
        image = image.convert("RGB")
        cleaned, ratio, engine = _erase_handwriting_image(image)
        buffer = BytesIO()
        cleaned.save(buffer, format="JPEG", quality=95, subsampling=0)
    except Exception:
        return JsonResponse(
            {"ok": False, "error": "这张图处理不了（可能格式有问题），换一张试试"}, status=400
        )
    data_url = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    percent = int(round(max(0.0, min(1.0, float(ratio))) * 100))
    return JsonResponse({"ok": True, "image": data_url, "erased": percent, "engine": engine})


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
            # 拍照录入时表单里没有题干框：若刚才用视觉大模型认出了题干，就顺手存进这道题
            if not (mistake.stem or "").strip():
                ai_stem = (request.session.pop("pending_ai_stem", "") or "").strip()
                if ai_stem:
                    mistake.stem = ai_stem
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
            request.session.pop("pending_ai_stem", None)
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

    request.session.pop("pending_ai_stem", None)
    question = PendingQuestion(subject, raw, answer=(request.POST.get("answer") or "").strip())
    result = generate_for(question, allow_llm=True)
    new_stem = (result.get("stem") or "").strip()
    if new_stem:
        request.session["pending_ai_stem"] = new_stem[:2000]
    return JsonResponse(
        {
            "ok": True,
            "text": answer_text(result),
            "engine": result.get("engine", ""),
            "stem": new_stem,
        }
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
_VIDEO_FILE_EXTS = (".mp4", ".webm", ".ogv", ".ogg", ".mov", ".m4v")
# 小节名字自己带了序号（「1.1 分数乘整数」「1.1计算机的基础认识」「一、」「第1节」），就不再叠一层自动编号
_NUMBERED_TITLE_RE = re.compile(
    r"^\s*(?:\d+(?:\.\d+)+\s*|\d+\s*[、.．)）]|[一二三四五六七八九十]+、|第\s*[一二三四五六七八九十\d]+\s*[节讲课章单元])"
)


def _has_own_number(title):
    return bool(_NUMBERED_TITLE_RE.match(title or ""))


def _video_embed(url):
    """把后台录的视频链接转成应用内可播放的形态。

    返回 {"kind": "iframe" | "file" | "link", "src": 内嵌/直链地址, "url": 原始链接}：
    - B 站（player.bilibili.com 播放器地址或 www.bilibili.com/video/BV… 页面地址）、
      YouTube、腾讯视频、优酷：换成对应的站内嵌播放器，学生端不用跳浏览器；
    - mp4 / webm 等视频文件直链：用 <video> 原生播放；
    - 其它网页链接没法可靠内嵌，kind="link"，播放页给「在浏览器里打开」的兜底按钮。
    """
    raw = (url or "").strip()
    if not raw:
        return {"kind": "link", "src": "", "url": ""}
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"kind": "link", "src": raw, "url": raw}
    host = parsed.netloc.lower()
    path = parsed.path or ""

    if host.endswith("player.bilibili.com"):
        return {"kind": "iframe", "src": raw, "url": raw}
    if host.endswith("bilibili.com"):
        m = re.search(r"(BV[0-9A-Za-z]{10})", raw)
        if m:
            page = parse_qs(parsed.query).get("p", ["1"])[0]
            if not page.isdigit():
                page = "1"
            src = (
                f"https://player.bilibili.com/player.html?bvid={m.group(1)}"
                f"&page={page}&high_quality=1&autoplay=0"
            )
            return {"kind": "iframe", "src": src, "url": raw}
    if host in ("youtu.be", "www.youtu.be"):
        vid = path.strip("/").split("/")[0]
        if vid:
            return {"kind": "iframe", "src": f"https://www.youtube.com/embed/{vid}", "url": raw}
    if host.endswith("youtube.com"):
        vid = parse_qs(parsed.query).get("v", [""])[0]
        if not vid and path.startswith("/embed/"):
            vid = path.split("/embed/")[1].split("/")[0]
        if not vid and path.startswith("/shorts/"):
            vid = path.split("/shorts/")[1].split("/")[0]
        if vid:
            return {"kind": "iframe", "src": f"https://www.youtube.com/embed/{vid}", "url": raw}
    if host.endswith("v.qq.com"):
        m = re.search(r"/([A-Za-z0-9]{8,})\.html", path)
        if m:
            return {"kind": "iframe", "src": f"https://v.qq.com/txp/iframe/player.html?vid={m.group(1)}", "url": raw}
    if host.endswith("youku.com"):
        m = re.search(r"id_([A-Za-z0-9=]+)\.html", path)
        if m:
            return {"kind": "iframe", "src": f"https://player.youku.com/embed/{m.group(1)}", "url": raw}
    if path.lower().endswith(_VIDEO_FILE_EXTS):
        return {"kind": "file", "src": raw, "url": raw}
    return {"kind": "link", "src": raw, "url": raw}


# 后台直接上传的视频文件：浏览器 <video> 原生能播的格式；单个上限 300MB
_VIDEO_UPLOAD_EXTS = (".mp4", ".webm", ".mov", ".m4v", ".ogv", ".ogg")
_VIDEO_UPLOAD_LIMIT = 300 * 1024 * 1024
_VIDEO_CONTENT_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".ogv": "video/ogg",
    ".ogg": "video/ogg",
}


def _video_upload_error(upload):
    """检查后台上传的视频文件，合格返回 None，否则返回给学生/管理员看的错误提示。"""
    if not upload:
        return None
    ext = os.path.splitext(upload.name or "")[1].lower()
    if ext not in _VIDEO_UPLOAD_EXTS:
        return "视频只支持 mp4 / webm / mov / m4v / ogv 格式，B 站下载或手机拍的视频建议先转成 mp4 再传"
    if (upload.size or 0) > _VIDEO_UPLOAD_LIMIT:
        return f"视频文件太大了（{upload.size / 1024 / 1024:.0f}MB），单个视频请控制在 300MB 以内"
    return None


def _apply_video_upload(instance, request):
    """把后台表单里上传的视频文件 / 「移除已上传的视频」勾选落到 instance 上（调用前先校验）。

    新传了文件就替换掉旧的（旧文件顺手从磁盘删掉）；勾了移除且没传新文件就清空。
    """
    uploaded = request.FILES.get("video_file")
    storage = instance.video_file.storage if instance.video_file else None
    old_name = instance.video_file.name if instance.video_file else ""
    if uploaded is not None:
        instance.video_file = uploaded
        instance.save(update_fields=["video_file"])
        if old_name and old_name != instance.video_file.name and storage:
            storage.delete(old_name)
    elif (request.POST.get("remove_video_file") or "") == "1" and old_name:
        instance.video_file = ""
        instance.save(update_fields=["video_file"])
        if storage:
            storage.delete(old_name)


def _chapter_video(chapter):
    """这一章的视频来源：后台上传的视频文件优先（站内、稳定、离线可用），其次才是外部链接。"""
    if chapter.video_file:
        return {
            "kind": "file",
            "src": reverse("notebook:chapter_video_file", args=[chapter.pk]),
            "url": "",
        }
    if chapter.video_url:
        return _video_embed(chapter.video_url)
    return None


def _stream_field_file(request, field_file):
    """把上传的视频按支持 Range（能拖进度条）的方式流式返回给 <video>。"""
    if not field_file:
        raise Http404("还没有上传视频")
    try:
        f = field_file.open("rb")
    except (FileNotFoundError, ValueError, OSError):
        raise Http404("视频文件不存在")
    name = field_file.name or ""
    ext = os.path.splitext(name)[1].lower()
    content_type = (
        _VIDEO_CONTENT_TYPES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream"
    )
    try:
        size = field_file.size
    except (FileNotFoundError, ValueError, OSError):
        size = 0

    range_header = (request.headers.get("Range") or "").strip()
    m = re.match(r"^bytes=(\d*)-(\d*)$", range_header)
    start, end = 0, max(size - 1, 0)
    partial = False
    if m and size > 0 and (m.group(1) or m.group(2)):
        if m.group(1) == "":
            # bytes=-N：最后 N 个字节
            start = max(size - int(m.group(2)), 0)
            end = size - 1
        else:
            start = int(m.group(1))
            end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
        if start >= size or start > end:
            f.close()
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{size}"
            return resp
        partial = True

    def chunks():
        try:
            f.seek(start)
            remaining = (end - start + 1) if size else 0
            while remaining > 0:
                data = f.read(min(64 * 1024, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data
        finally:
            f.close()

    if request.method == "HEAD":
        f.close()
        resp = HttpResponse(status=206 if partial else 200, content_type=content_type)
    else:
        resp = StreamingHttpResponse(chunks(), status=206 if partial else 200, content_type=content_type)
    resp["Accept-Ranges"] = "bytes"
    resp["Content-Length"] = str((end - start + 1) if size else 0)
    resp["Content-Disposition"] = "inline"
    resp["Cache-Control"] = "private, max-age=3600"
    if partial:
        resp["Content-Range"] = f"bytes {start}-{end}/{size}"
    return resp


@login_required
def chapter_video_file(request, pk):
    """学生端播放后台上传到章节里的视频文件（支持 Range）。"""
    chapter = get_object_or_404(Chapter, pk=pk)
    if not chapter.video_file:
        raise Http404("这一章还没有上传视频")
    return _stream_field_file(request, chapter.video_file)


@login_required
def section_video_file(request, pk):
    """学生端播放后台上传到小节里的视频文件；小节没传就用本章上传的视频。"""
    section = get_object_or_404(Section.objects.select_related("chapter"), pk=pk)
    if section.video_file:
        return _stream_field_file(request, section.video_file)
    if section.chapter.video_file:
        return _stream_field_file(request, section.chapter.video_file)
    raise Http404("这一节还没有上传视频")


def _chapter_overview_parts(chapter):
    """章节总览里已经录了哪些东西：有简介 / 知识点 N 条 / 随堂练习 N 道 / 有视频讲解。"""
    filled = []
    if chapter.summary:
        filled.append("有简介")
    if chapter.paragraphs:
        filled.append(f"知识点 {len(chapter.paragraphs)} 条")
    if chapter.exercise_count:
        filled.append(f"随堂练习 {chapter.exercise_count} 道")
    if chapter.video_file or chapter.video_url:
        filled.append("有视频讲解")
    return filled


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
        # 整章「章节总览」里的知识点 / 练习 + 各小节里的，一起算进这一章的总数
        kp_count = len(chapter.paragraphs) + sum(len(s.paragraphs) for s in sections)
        ex_count = chapter.exercise_count + sum(s.exercise_count for s in sections)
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
    """章节详情：最上面一栏是「章节总览」（整章简介 / 知识点讲解 / 随堂练习 / 视频讲解），
    下面列本章小节，点进小节看每一节自己的讲解和练习。

    两个入口一一对应后台资料录入的章节页：后台「章节总览」长条 + 小节长条。
    """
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
    section_rows = []
    for i, s in enumerate(sections):
        # 小节名字自己带了序号（比如「1.1计算机的基础认识」）就不重复叠「1.1」
        no = "" if _has_own_number(s.title) else f"{chapter_no}.{i + 1}"
        section_rows.append({"section": s, "no": no})

    filled = _chapter_overview_parts(chapter)
    overview_meta = (
        " · ".join(filled) + " · 点开查看"
        if filled
        else "整章简介 · 知识点讲解 · 随堂练习 · 视频讲解 · 还没录入"
    )

    return render(
        request,
        "chapter.html",
        {
            "active_tab": "home",
            "chapter": chapter,
            "chapter_no": chapter_no,
            "section_rows": section_rows,
            "lesson_count": len(sections),
            "total_kp": len(chapter.paragraphs) + sum(len(s.paragraphs) for s in sections),
            "total_ex": chapter.exercise_count + sum(s.exercise_count for s in sections),
            "overview_meta": overview_meta,
            "prev": siblings[index - 1] if index > 0 else None,
            "next": siblings[index + 1] if index + 1 < len(siblings) else None,
        },
    )


@login_required
def chapter_overview(request, pk):
    """学生端「章节总览」：整章简介 + 知识点讲解 + 随堂练习 + 视频讲解都收在这一页。

    后台把视频放进了「章节总览」里，学生端也不再在章节页单独挂一张视频面板。
    """
    chapter = get_object_or_404(Chapter.objects.select_related("subject"), pk=pk)
    video = _chapter_video(chapter)
    return render(
        request,
        "chapter_overview.html",
        {
            "active_tab": "home",
            "chapter": chapter,
            "video": video,
        },
    )


@login_required
def chapter_video(request, pk):
    """应用内视频播放页：整章视频（后台上传的文件用 <video> 播放，外部链接内嵌 iframe）。"""
    chapter = get_object_or_404(Chapter.objects.select_related("subject"), pk=pk)
    video = _chapter_video(chapter)
    if not video:
        messages.info(request, "这一章还没有配视频讲解")
        return redirect("notebook:chapter_overview", pk=chapter.pk)

    back_url = reverse("notebook:chapter_overview", args=[chapter.pk])
    back_label = "返回章节总览"
    # 从某个小节页回落到本章视频时，返回键带回那个小节
    sid = request.GET.get("sid", "")
    if request.GET.get("from") == "section" and sid.isdigit():
        sec = Section.objects.filter(pk=int(sid), chapter=chapter).first()
        if sec:
            back_url = reverse("notebook:section", args=[sec.pk])
            back_label = "返回小节"
    return render(
        request,
        "video.html",
        {
            "active_tab": "home",
            "video": video,
            "video_title": f"{chapter.title} · 视频讲解",
            "video_crumb": f"{chapter.subject.name} · {chapter.grade} · {chapter.get_version_display()}",
            "video_source": "章节总览 · 视频讲解",
            "back_url": back_url,
            "back_label": back_label,
        },
    )


@login_required
def section_video(request, pk):
    """应用内视频播放页：小节视频；小节没配就用本章视频。

    顺序：小节上传的文件 → 小节视频链接 → 本章上传的文件 → 本章视频链接。
    """
    section = get_object_or_404(
        Section.objects.select_related("chapter", "chapter__subject"), pk=pk
    )
    chapter = section.chapter
    if section.video_file:
        video = {
            "kind": "file",
            "src": reverse("notebook:section_video_file", args=[section.pk]),
            "url": "",
        }
        source = "小节视频讲解 · 站内上传"
    elif section.video_url:
        video = _video_embed(section.video_url)
        source = "小节视频讲解"
    elif chapter.video_file:
        video = {
            "kind": "file",
            "src": reverse("notebook:chapter_video_file", args=[chapter.pk]),
            "url": "",
        }
        source = "本章视频讲解 · 站内上传（这一节没单独配，先用整章的）"
    elif chapter.video_url:
        video = _video_embed(chapter.video_url)
        source = "本章视频讲解（这一节没单独配，先用整章的）"
    else:
        messages.info(request, "这一节还没有配视频讲解，先看文字讲解和随堂练习吧")
        return redirect("notebook:section", pk=section.pk)
    is_own = bool(section.video_file or section.video_url)
    return render(
        request,
        "video.html",
        {
            "active_tab": "home",
            "video": video,
            "video_title": (
                f"{section.title} · 视频讲解" if is_own else f"{chapter.title} · 本章视频讲解"
            ),
            "video_crumb": f"{chapter.subject.name} · {chapter.title} · {section.title}",
            "video_source": source,
            "back_url": reverse("notebook:section", args=[section.pk]),
            "back_label": "返回小节",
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
    section_no = f"{chapter_no}.{index + 1}"
    # 小节名字自己带序号时，页头只显示名字，不叠成「1.1 1.1计算机的基础认识」
    section_heading = (
        section.title if _has_own_number(section.title) else f"{section_no} {section.title}"
    )

    return render(
        request,
        "section.html",
        {
            "active_tab": "home",
            "chapter": chapter,
            "section": section,
            "section_no": section_no,
            "section_heading": section_heading,
            "has_section_video": bool(section.video_file or section.video_url),
            "has_chapter_video": bool(chapter.video_file or chapter.video_url),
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
            grade_count=Count("documents", filter=Q(documents__grade=grade)),
            total_count=Count("documents"),
        ).order_by("-is_default", "-is_paper", "-is_shared", "id")
    )
    # 「教师分享文件」按收到的全部文件计数，不跟当前年级走；
    # 老师还没发过文件时（列表为空）不显示这个文件夹。
    visible_folders = []
    for folder in folders:
        if folder.is_shared:
            folder.doc_count = folder.total_count
            if not folder.total_count:
                continue
        else:
            folder.doc_count = folder.grade_count
        visible_folders.append(folder)
    folders = visible_folders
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

    if folder.is_paper:
        documents = []
    elif folder.is_shared:
        # 老师分享的文件不按学生当前年级过滤，收到什么就都能看到
        documents = list(folder.documents.order_by("-created_at"))
    else:
        documents = list(folder.documents.filter(grade=grade).order_by("-created_at"))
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
    if folder.is_shared:
        messages.warning(request, "「教师分享文件」是老师发来的资料，不能删除")
        return redirect("notebook:folder_detail", pk=folder.pk)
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
    if folder.is_shared:
        return JsonResponse({"ok": False, "error": "「教师分享文件」不能改名"}, status=400)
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
    if folder.is_shared:
        messages.warning(request, "「教师分享文件」是老师发来的资料，不能删除")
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


def _paper_query_params(paper, group, sort, params=None):
    """打印预览的查询参数：分组方式、组内排序，外加 from/back 来源。"""
    q = {"group": group, "sort": sort}
    if params is not None:
        source, folder = _back_source(paper.owner, params)
        if source == "traces":
            q["from"] = "traces"
        elif folder:
            q["from"] = "folder"
            q["back"] = str(folder.pk)
    return q


def _paper_print_url(paper, group, sort, params=None):
    q = _paper_query_params(paper, group, sort, params)
    return reverse("notebook:paper_print", args=[paper.pk]) + "?" + urlencode(q)


def _paper_add_url(paper, bucket, bucket_name, group, sort, params=None):
    """打印预览某分组右边「＋」的地址：跳到选题页，挑完接在这组题后面。"""
    q = {
        "mode": "select",
        "add_paper": str(paper.pk),
        "bucket": str(bucket),
        "bname": bucket_name,
        "group": group,
        "sort": sort,
    }
    if params is not None:
        source, folder = _back_source(paper.owner, params)
        if source == "traces":
            q["from"] = "traces"
        elif folder:
            q["from"] = "folder"
            q["back"] = str(folder.pk)
    return reverse("notebook:subject_detail", args=[paper.subject_id]) + "?" + urlencode(q)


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
def paper_group_pick(request, pk):
    """分组右边「＋」→ 选题页「加入错题练习」：把挑中的错题接在该分组题目后面。"""
    paper = get_object_or_404(
        Paper.objects.select_related("subject"), pk=pk, owner=request.user
    )
    group = request.POST.get("group", "order")
    if group not in ("order", "type", "tag"):
        group = "order"
    sort = request.POST.get("sort", "added")
    if sort not in ("added", "easy"):
        sort = "added"
    add_back_url = _paper_print_url(paper, group, sort, request.POST)

    def back_to_pick():
        if not paper.subject_id:
            return redirect(add_back_url)
        q = {
            "mode": "select",
            "add_paper": str(paper.pk),
            "bucket": request.POST.get("bucket", "0"),
            "bname": request.POST.get("bname", ""),
            "group": group,
            "sort": sort,
        }
        source, folder = _back_source(paper.owner, request.POST)
        if source == "traces":
            q["from"] = "traces"
        elif folder:
            q["from"] = "folder"
            q["back"] = str(folder.pk)
        return redirect(
            reverse("notebook:subject_detail", args=[paper.subject_id]) + "?" + urlencode(q)
        )

    ids = [int(i) for i in request.POST.getlist("ids") if str(i).isdigit()]
    if not ids:
        messages.warning(request, "先勾选要加的错题，再点「加入错题练习」")
        return back_to_pick()

    candidates = Mistake.objects.filter(
        id__in=ids, owner=request.user, grade=current_grade(request.user)
    )
    if paper.subject_id:
        candidates = candidates.filter(subject_id=paper.subject_id)
    candidates = candidates.exclude(id__in=paper.mistakes.values_list("id", flat=True))
    by_id = {m.id: m for m in candidates}
    picked = []
    for mid in ids:
        mistake = by_id.get(mid)
        if mistake and mistake not in picked:
            picked.append(mistake)
    if not picked:
        messages.info(request, "选的题都已经在这份练习里了")
        return back_to_pick()

    layout = [
        {"name": bucket["name"], "ids": [item.id for item in bucket["items"]]}
        for bucket in _paper_groups(paper, group, sort)
    ]
    raw_bucket = request.POST.get("bucket", "0")
    bucket_index = int(raw_bucket) if str(raw_bucket).isdigit() else -1
    wanted = request.POST.get("bname", "").strip()[:20]
    target = None
    if wanted:
        for i, bucket in enumerate(layout):
            if bucket["name"] == wanted:
                target = i
                break
    if target is None and 0 <= bucket_index < len(layout):
        target = bucket_index
    if target is None:
        messages.error(request, "这个分组好像已经变了，回打印预览重新点一下加号")
        return redirect(add_back_url)

    for mistake in picked:
        if mistake.id not in layout[target]["ids"]:
            layout[target]["ids"].append(mistake.id)

    paper.mistakes.add(*picked)
    paper.group_layout = {"mode": group, "groups": layout}
    paper.note = f"{paper.mistakes.count()} 道错题"
    update_fields = ["group_layout", "note"]

    # 之前生成过答案的卷子：给新加的题顺手补上答案，答案区题号才不会对不上。
    # 这里不是用户点「AI生成」，所以不调大模型：录题填过答案的直接用，其余只用本机解题器。
    if paper.answer_mode != "none" and paper.answers:
        answers = dict(paper.answers)
        changed = False
        for mistake in picked:
            if str(mistake.id) in answers:
                continue
            saved = stored_answer(mistake)
            if saved:
                answers[str(mistake.id)] = saved
            else:
                answers[str(mistake.id)] = generate_for(mistake, allow_llm=False)
            changed = True
        if changed:
            paper.answers = answers
            update_fields.append("answers")

    paper.save(update_fields=update_fields)
    DocTrace.objects.filter(owner=paper.owner, paper=paper, kind="paper").update(
        detail=paper.note
    )
    messages.success(
        request,
        f"已把 {len(picked)} 道题加到「{layout[target]['name']}」后面",
    )
    return redirect(add_back_url)


@login_required
@require_POST
def paper_group_remove(request, pk):
    """分组题号上的「－」：确认后把这道题从练习里删掉，版式与答案缓存一起清。"""
    paper = get_object_or_404(Paper, pk=pk, owner=request.user)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "数据格式不对"}, status=400)
    try:
        mistake_id = int(payload.get("id"))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "题号不对"}, status=400)

    mistake = paper.mistakes.filter(pk=mistake_id).first()
    if not mistake:
        return JsonResponse({"ok": False, "error": "这道题已经不在练习里了"}, status=404)

    paper.mistakes.remove(mistake)
    layout = paper.group_layout
    if isinstance(layout, dict) and layout.get("groups"):
        groups = []
        for bucket in layout["groups"]:
            if not isinstance(bucket, dict):
                continue
            ids = []
            for raw in bucket.get("ids") or []:
                try:
                    if int(raw) == mistake_id:
                        continue
                except (TypeError, ValueError):
                    continue
                ids.append(raw)
            groups.append({"name": bucket.get("name", ""), "ids": ids})
        paper.group_layout = {"mode": layout.get("mode"), "groups": groups}
    answers = paper.answers
    if isinstance(answers, dict) and str(mistake_id) in answers:
        answers = dict(answers)
        answers.pop(str(mistake_id), None)
        paper.answers = answers
    paper.note = f"{paper.mistakes.count()} 道错题"
    paper.save(update_fields=["group_layout", "answers", "note"])
    DocTrace.objects.filter(owner=paper.owner, paper=paper, kind="paper").update(
        detail=paper.note
    )
    return JsonResponse({"ok": True, "left": paper.mistakes.count()})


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
    # 只有点「系统 AI 生成」才允许大模型出手；它内部也只会给用户自己录入的图片题调模型，
    # 首页资料带进来的题优先用录题时填的答案，没填的用本机解题器算。
    paper.answers = build_answers(paper, mode, allow_llm=(mode == "ai"))
    paper.save(update_fields=["answer_mode", "answers"])

    reused = sum(1 for item in paper.answers.values() if item.get("engine") == "user")
    local_count = sum(1 for item in paper.answers.values() if item.get("engine") == "local")
    llm_count = sum(1 for item in paper.answers.values() if item.get("engine") == "llm")
    parts = []
    if reused:
        parts.append(f"{reused} 道用录题时填的答案")
    if local_count:
        parts.append(f"{local_count} 道由本机解题器算出")
    if llm_count:
        parts.append(f"{llm_count} 道由大模型生成")
    summary = "，".join(parts)
    if summary:
        messages.success(request, f"答案已生成：{summary}（会附在卷子后面）")
    else:
        messages.success(request, "答案已生成，导出时会附在卷子后面")
    return redirect(where)


@login_required
def paper_print(request, pk):
    """打印预览：套卷命名、题型排序、格式·下载、分享到。"""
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
    if paper.subject_id:
        for index, bucket in enumerate(groups):
            bucket["add_url"] = _paper_add_url(
                paper, index, bucket["name"], group, sort, request.GET
            )
    items = flatten_groups(groups)
    for index, item in enumerate(items, start=1):
        item.no = index

    # 「生成答案」：只把缓存里的答案贴出来，不重新算，页面打开得快
    answer_rows = []
    answer_engine_label = ""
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
                    "engine": cache.get("engine", ""),
                }
            )
        if paper.answer_mode == "custom":
            answer_engine_label = "自定义生成"
        elif answer_rows:
            engines = [row["engine"] for row in answer_rows]
            if "llm" in engines:
                answer_engine_label = "系统 AI 生成"
            elif "local" in engines:
                answer_engine_label = "本地解题生成"
            else:
                answer_engine_label = "录题答案"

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
            "answer_engine_label": answer_engine_label,
        },
    )


def _ensure_answers(paper, items):
    """导出时用的答案：没点过「生成答案」就返回空，这样文件里不带答案。"""
    if paper.answer_mode == "none":
        return {}
    if not paper.answers:
        paper.answers = build_answers(paper, paper.answer_mode, allow_llm=False)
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


# App 内 Word 预览补充样式：磁盘上的 .doc 是按 A4 纸排版的（图片宽度写死 600px），
# 手机屏的 iframe 只有 400 出头，直接塞进去图片会撑破横向被裁掉；
# 只给 iframe 预览补一段屏幕样式（图片自适应宽度），不改原文件——下载到 Word 打开还是 A4 版式。
_WORD_PREVIEW_STYLE = """<style id="word-app-preview">
  html, body { background: #fff; }
  body { margin: 0 !important; padding: 16px 16px 28px !important; max-width: none !important; }
  h1 { font-size: 21px !important; line-height: 1.4 !important; margin: 4px 0 6px !important; }
  h2 { font-size: 16px !important; line-height: 1.5 !important; margin: 18px 0 6px !important; }
  .sub { font-size: 12px !important; line-height: 1.7 !important; margin: 0 0 14px !important; }
  .meta { font-size: 11.5px !important; line-height: 1.5 !important; margin: 12px 0 4px !important; color: #7b6a94 !important; }
  .q { font-size: 15px !important; line-height: 1.75 !important; margin: 8px 0 3px !important; }
  .qstem { font-size: 15px !important; line-height: 1.75 !important; }
  .blank { display: none !important; }
  .qtable { width: 100% !important; table-layout: fixed !important; border-collapse: collapse !important; }
  .qno { width: 24px !important; padding: 0 !important; font-size: 15px !important; }
  .qbody { padding: 0 !important; font-size: 15px !important; }
  .qphoto { margin: 0 0 4px !important; line-height: 1.2 !important; }
  .qshot { margin: 4px 0 0 !important; line-height: 1.2 !important; }
  .gap { font-size: 4px !important; line-height: 4px !important; margin: 0 0 8px !important; }
  .ans { font-size: 14px !important; line-height: 1.6 !important; margin: 12px 0 3px !important; }
  .ans-step { font-size: 13px !important; line-height: 1.7 !important; margin: 0 0 3px 12px !important; }
  img { max-width: 100% !important; height: auto !important; }
</style>
"""


def _word_preview_html(raw):
    """给 Word 文档的 App 预览版塞一段只在 iframe 里生效的样式（磁盘上的原文件不动）。"""
    lower = raw.lower()
    pos = lower.find("</head>")
    if pos != -1:
        return raw[:pos] + _WORD_PREVIEW_STYLE + raw[pos:]
    return _WORD_PREVIEW_STYLE + raw


@login_required
@xframe_options_sameorigin
def document_inline(request, pk):
    """App 内直接渲染用：PDF 走浏览器/pdf.js，Word 是 HTML 版 .doc。

    Word 版在 iframe 里预览时额外补一段屏幕样式，让图片按手机宽度缩放；
    原文件不动，下载下来用 Word 打开仍是 A4 排版。
    """
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    if doc.fmt != "word":
        return _document_response(doc, as_attachment=False)
    try:
        doc.file.open("rb")
        raw = doc.file.read().decode("utf-8", "ignore")
    except (FileNotFoundError, OSError, ValueError):
        raise Http404("文档打不开")
    finally:
        try:
            doc.file.close()
        except Exception:
            pass
    html = _word_preview_html(raw).encode("utf-8")
    return FileResponse(
        BytesIO(html),
        as_attachment=False,
        filename=doc.title,
        content_type="text/html; charset=utf-8",
    )


@login_required
@ensure_csrf_cookie
def document_view(request, pk):
    """App 内预览文档：Word/PDF 都不下载，点右上角「下载」才落盘。"""
    doc = get_object_or_404(
        Document.objects.select_related("folder", "paper"), pk=pk, owner=request.user
    )
    profile = get_profile(request.user)
    is_manager = profile.is_manager
    class_contacts = []
    if is_manager:
        for clazz in (
            Classroom.objects.filter(owner=request.user)
            .annotate(member_count=Count("members"))
            .order_by("-created_at", "-id")
        ):
            class_contacts.append(
                {
                    "id": clazz.pk,
                    "label": f"{clazz.name} · {clazz.subject_name}",
                    "sub": f"{clazz.school} · {clazz.member_count} 位学生 · {clazz.teacher_name}",
                }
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
            "is_manager": is_manager,
            "class_contacts": class_contacts,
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
def document_share_class(request, pk):
    """转发弹层里的「班级」通道：把管理员的文档转发到自己创建的某个班级。"""
    if not get_profile(request.user).is_manager:
        return JsonResponse({"ok": False, "error": "只有管理员可以转发到班级"}, status=403)
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    raw_id = request.POST.get("classroom") or ""
    classroom = (
        Classroom.objects.filter(pk=int(raw_id), owner=request.user).first()
        if raw_id.isdigit()
        else None
    )
    if not classroom:
        return JsonResponse({"ok": False, "error": "请先选择一个你创建的班级"}, status=400)
    share, _ = ClassShare.objects.get_or_create(classroom=classroom, document=doc)
    delivered = _deliver_share_to_members(share)
    total = classroom.members.count()
    if not total:
        msg = f"已转发到「{classroom.name}」，班级里还没有学生，等学生用邀请码加入后会自动收到"
    elif delivered:
        msg = f"已转发到「{classroom.name}」，{delivered} 位学生收到了「{doc.title}」"
    else:
        msg = f"「{classroom.name}」的学生都已经收到过「{doc.title}」了"
    return JsonResponse({"ok": True, "message": msg, "delivered": delivered})


@login_required
@require_POST
def document_rename(request, pk):
    """双击文档名改名（前端 fetch 调用，回 JSON）。"""
    doc = get_object_or_404(Document, pk=pk, owner=request.user)
    if doc.share_source_id or (doc.folder and doc.folder.is_shared):
        return JsonResponse({"ok": False, "error": "老师分享的文件不能改名"}, status=400)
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
    if doc.share_source_id or (folder and folder.is_shared):
        messages.warning(request, "老师分享的文件不能删除")
        if folder:
            return redirect("notebook:folder_detail", pk=folder.pk)
        return redirect("notebook:documents")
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
            "my_class_count": request.user.class_memberships.count(),
        },
    )


@login_required
def join_class(request):
    """学生端「加入班级」：输入老师给的邀请码进班，并收到老师之前发过的文件。"""
    if request.method == "POST":
        code = re.sub(r"\s+", "", request.POST.get("code") or "").upper()[:8]
        if not code:
            messages.warning(request, "请输入老师给的邀请码")
            return redirect("notebook:join_class")
        classroom = Classroom.objects.filter(invite_code=code).first()
        if not classroom:
            messages.warning(request, "邀请码不对，再和老师确认一下")
            return redirect("notebook:join_class")
        member, created = ClassMember.objects.get_or_create(
            classroom=classroom, student=request.user
        )
        if created:
            shared_count = 0
            for share in classroom.shares.select_related("document"):
                if _deliver_class_share(share, request.user):
                    shared_count += 1
            msg = f"已加入「{classroom.name}」（{classroom.subject_name} · {classroom.teacher_name}）"
            if shared_count:
                msg += f"，老师分享的 {shared_count} 个文件已放进「{SHARED_FOLDER_NAME}」"
            messages.success(request, msg)
        else:
            messages.info(request, f"你已经加入了「{classroom.name}」")
        return redirect("notebook:join_class")
    classrooms = list(
        Classroom.objects.filter(members__student=request.user)
        .annotate(
            member_count=Count("members", distinct=True),
            shared_count=Count("shares", distinct=True),
        )
        .order_by("-id")
    )
    # 每个班点箭头直接进「教师分享文件」文件夹；这个班还没收到文件时退回文档页
    received_by_class = {}
    folder_by_class = {}
    for class_id, folder_id in request.user.documents.filter(
        share_source__isnull=False
    ).values_list("share_source__classroom_id", "folder_id"):
        received_by_class[class_id] = received_by_class.get(class_id, 0) + 1
        if folder_id:
            folder_by_class[class_id] = folder_id
    for clazz in classrooms:
        clazz.received_count = received_by_class.get(clazz.pk, 0)
        folder_id = folder_by_class.get(clazz.pk)
        if clazz.received_count and folder_id:
            clazz.files_url = reverse("notebook:folder_detail", args=[folder_id])
        else:
            clazz.files_url = reverse("notebook:documents")
    return render(
        request,
        "join_class.html",
        {
            "active_tab": "mine",
            "classrooms": classrooms,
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
PHOTO_TITLE_STD = "拍照录入的错题"


def _manage_users_url():
    return reverse("notebook:manage_users")


def _manage_library_url():
    return reverse("notebook:manage_library")


def _parse_exercises(raw):
    """把「每行一题：题干 | 答案 | 解析」解析成 exercises JSON 列表。"""
    rows = []
    for line in (raw or "").replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        parts = re.split(r"[|｜]", line, maxsplit=2)
        q = parts[0].strip()
        if not q:
            continue
        rows.append(
            {
                "q": q,
                "answer": parts[1].strip() if len(parts) > 1 else "",
                "analysis": parts[2].strip() if len(parts) > 2 else "",
            }
        )
    return rows


def _exercises_to_text(exercises):
    """把 exercises JSON 还原成一行一题的文本，编辑表单里预填。"""
    lines = []
    for item in exercises or []:
        if not isinstance(item, dict):
            continue
        q = str(item.get("q", "")).strip()
        answer = str(item.get("answer", "")).strip()
        analysis = str(item.get("analysis", "")).strip()
        if not q:
            continue
        parts = [q]
        if answer or analysis:
            parts.append(answer)
        if analysis:
            parts.append(analysis)
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def _clean_video_url(raw):
    """整理视频讲解链接：空串返回 ""，非法返回 None。"""
    url = (raw or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    elif url.lower().startswith("www."):
        url = "https://" + url
    if not re.match(r"^https?://\S+$", url, re.I):
        return None
    return url[:300]


def _day_start(day):
    """某天 00:00 的带时区时间，用于「今天 / 近一周 / 近一月」的起止判断。"""
    naive = datetime.combine(day, time.min)
    if settings.USE_TZ:
        return timezone.make_aware(naive, timezone.get_current_timezone())
    return naive


def _build_manage_users(current_user):
    """板块 1：全部用户 + 各自的错题 / 试卷 / 导出计数。"""
    users = list(
        User.objects.select_related("profile")
        .annotate(
            mistake_total=Count("mistakes", distinct=True),
            photo_total=Count("mistakes", filter=Q(mistakes__from_library=False), distinct=True),
            library_total=Count("mistakes", filter=Q(mistakes__from_library=True), distinct=True),
            paper_total=Count("papers", distinct=True),
            # 导出文件只算自己导出的，不算老师转发来的副本
            export_total=Count(
                "documents", filter=Q(documents__share_source__isnull=True), distinct=True
            ),
        )
        .order_by("id")
    )
    rows = []
    for u in users:
        profile = getattr(u, "profile", None) or get_profile(u)
        rows.append(
            {
                "user": u,
                "profile": profile,
                "is_self": current_user.pk == u.pk,
                "is_root": u.is_superuser,
                "role_label": "超级管理员" if u.is_superuser else profile.get_role_display(),
                "mistake_total": u.mistake_total,
                "photo_total": u.photo_total,
                "library_total": u.library_total,
                "paper_total": u.paper_total,
                "export_total": u.export_total,
                "joined": timezone.localtime(u.date_joined),
                "email": u.email,
            }
        )
    return rows


def _build_library_tree():
    """板块 2：学科 → 年级 → 版本 → 章节（含小节、讲解、练习、视频）的整棵树。"""
    grade_order = {g: i for i, (g, _) in enumerate(GRADE_CHOICES)}
    version_order = {code: i for i, (code, _) in enumerate(VERSION_CHOICES)}
    version_labels = dict(VERSION_CHOICES)
    subjects = list(Subject.objects.all().order_by("sort", "id"))
    chapters = list(
        Chapter.objects.select_related("subject")
        .prefetch_related("sections")
        .order_by("sort", "id")
    )
    grouped = {}
    for chapter in chapters:
        chapter.exercises_text = _exercises_to_text(chapter.exercises)
        chapter.sections_list = list(chapter.sections.all())
        chapter.kp_count = sum(len(s.paragraphs) for s in chapter.sections_list) or len(
            chapter.paragraphs
        )
        chapter.ex_total = sum(s.exercise_count for s in chapter.sections_list) or chapter.exercise_count
        for section in chapter.sections_list:
            section.exercises_text = _exercises_to_text(section.exercises)
        grouped.setdefault(chapter.subject_id, {}).setdefault(chapter.grade, {}).setdefault(
            chapter.version, []
        ).append(chapter)

    tree = []
    for subject in subjects:
        grades_map = grouped.get(subject.pk, {})
        grade_rows = []
        chapter_total = 0
        for grade in sorted(grades_map.keys(), key=lambda g: (grade_order.get(g, 99), g)):
            versions_map = grades_map[grade]
            version_rows = []
            for code in sorted(versions_map.keys(), key=lambda c: (version_order.get(c, 99), c)):
                chs = sorted(versions_map[code], key=lambda c: (c.sort, c.pk))
                chapter_total += len(chs)
                version_rows.append(
                    {
                        "code": code,
                        "label": version_labels.get(code, code),
                        "chapters": chs,
                        "chapter_count": len(chs),
                    }
                )
            grade_rows.append(
                {
                    "grade": grade,
                    "versions": version_rows,
                    "chapter_count": sum(v["chapter_count"] for v in version_rows),
                }
            )
        tree.append(
            {
                "subject": subject,
                "grades": grade_rows,
                "chapter_count": chapter_total,
            }
        )
    return tree


def _mistake_brief(m):
    text = m.short_stem if m.has_text_stem else ""
    if not text:
        title = (m.title or "").strip()
        text = title if title and title != PHOTO_TITLE_STD else "拍照图片题（未识别文字）"
    return {
        "id": m.pk,
        "when": timezone.localtime(m.created_at),
        "subject": m.subject.name,
        "color": m.subject.color,
        "text": text,
        "status": m.get_status_display(),
        "tone": {"known": "ok", "vague": "warn", "error": "bad"}.get(m.status, "soft"),
        "from_library": bool(m.from_library),
        "wrong_count": m.wrong_count,
        "has_image": bool(m.image),
    }


def _build_manage_records(user_rows):
    """板块 3：每个用户的录题轨迹，拆成拍照录入 / 资料录入两条线。"""
    by_owner = {}
    for mistake in Mistake.objects.select_related("subject").order_by("-created_at", "-id"):
        by_owner.setdefault(mistake.owner_id, []).append(_mistake_brief(mistake))
    out = []
    for row in user_rows:
        items = by_owner.get(row["user"].pk, [])
        out.append(
            {
                "row": row,
                "photo": [x for x in items if not x["from_library"]],
                "library": [x for x in items if x["from_library"]],
                "photo_count": sum(1 for x in items if not x["from_library"]),
                "library_count": sum(1 for x in items if x["from_library"]),
                "total_count": len(items),
            }
        )
    return out


def _build_manage_papers(user_rows):
    """板块 4：每个用户生成的错题卷 + 导出的文件。"""
    papers_by_owner = {}
    paper_qs = (
        Paper.objects.select_related("subject")
        .annotate(item_count=Count("mistakes"))
        .order_by("-created_at", "-id")
    )
    for paper in paper_qs:
        papers_by_owner.setdefault(paper.owner_id, []).append(
            {
                "id": paper.pk,
                "title": paper.title,
                "subject": paper.subject.name if paper.subject else "",
                "grade": paper.grade,
                "when": timezone.localtime(paper.created_at),
                "item_count": paper.item_count,
                "export_count": paper.export_count,
                "answer_mode": paper.get_answer_mode_display(),
            }
        )
    docs_by_owner = {}
    for doc in (
        Document.objects.filter(share_source__isnull=True)
        .select_related("folder", "paper")
        .order_by("-created_at", "-id")
    ):
        docs_by_owner.setdefault(doc.owner_id, []).append(
            {
                "id": doc.pk,
                "title": doc.title,
                "fmt": doc.get_fmt_display(),
                "fmt_code": doc.fmt,
                "size": doc.size_text,
                "when": timezone.localtime(doc.created_at),
                "folder": doc.folder.name if doc.folder else "",
                "paper": doc.paper.title if doc.paper else "",
            }
        )
    download_counts = {
        row["owner_id"]: row["n"]
        for row in DocTrace.objects.filter(kind="download")
        .values("owner_id")
        .annotate(n=Count("id"))
    }
    out = []
    for row in user_rows:
        uid = row["user"].pk
        out.append(
            {
                "row": row,
                "papers": papers_by_owner.get(uid, []),
                "documents": docs_by_owner.get(uid, []),
                "download_total": download_counts.get(uid, 0),
            }
        )
    return out


def _group_questions(mistakes):
    """按题干把重复录入的同一道题聚成一组（拍照题没文字时按图片题归一类）。"""
    groups = {}
    for m in mistakes:
        stem_norm = re.sub(r"\s+", "", m.stem or "")
        if stem_norm:
            key = ("stem", m.subject_id, stem_norm[:60])
            text = re.sub(r"\s+", " ", m.stem).strip()
        else:
            title = (m.title or "").strip()
            if title and title != PHOTO_TITLE_STD:
                key = ("title", m.subject_id, title[:60])
                text = title
            else:
                key = ("photo", 0, "photo")
                text = "拍照图片题（未识别文字）"
        g = groups.get(key)
        if not g:
            g = groups[key] = {
                "text": text,
                "count": 0,
                "photo": 0,
                "library": 0,
                "users": set(),
                "subjects": set(),
            }
        g["count"] += 1
        g["users"].add(m.owner_id)
        g["subjects"].add(m.subject.name)
        if m.from_library:
            g["library"] += 1
        else:
            g["photo"] += 1
    out = []
    for g in groups.values():
        text = g["text"]
        g["short"] = text if len(text) <= 36 else text[:36] + "…"
        g["subject_label"] = " / ".join(sorted(g["subjects"]))
        g["user_count"] = len(g["users"])
        out.append(g)
    out.sort(key=lambda x: (-x["count"], -x["library"], x["text"]))
    return out


def _build_usage_overview(user_rows):
    """板块 5：今天 / 近一周 / 近一月 的录入分析、活跃趋势与高频错题。"""
    today = timezone.localdate()
    today_start = _day_start(today)
    week_start = _day_start(today - timedelta(days=6))
    month_start = _day_start(today - timedelta(days=29))

    def window(since):
        qs = Mistake.objects.filter(created_at__gte=since)
        total = qs.count()
        photo = qs.filter(from_library=False).count()
        return {
            "total": total,
            "photo": photo,
            "library": total - photo,
            "active_users": qs.values("owner_id").distinct().count(),
            "papers": Paper.objects.filter(created_at__gte=since).count(),
            "exports": Document.objects.filter(
                created_at__gte=since, share_source__isnull=True
            ).count(),
        }

    windows = [
        {"key": "today", "label": "今天", "note": today.strftime("%m月%d日"), **window(today_start)},
        {"key": "week", "label": "近一周", "note": "含今天 7 天", **window(week_start)},
        {"key": "month", "label": "近一月", "note": "含今天 30 天", **window(month_start)},
    ]

    # 近 14 天每日柱状趋势（拍照 / 资料双色堆叠）
    days = [today - timedelta(days=i) for i in range(13, -1, -1)]
    daily = {}
    for created, from_library in Mistake.objects.filter(
        created_at__gte=_day_start(days[0])
    ).values_list("created_at", "from_library"):
        d = timezone.localtime(created).date()
        bucket = daily.setdefault(d, {"photo": 0, "library": 0})
        bucket["library" if from_library else "photo"] += 1
    peak = max((v["photo"] + v["library"] for v in daily.values()), default=0) or 1
    trend = []
    for d in days:
        c = daily.get(d, {"photo": 0, "library": 0})
        total = c["photo"] + c["library"]
        trend.append(
            {
                "day": d.day,
                "label": f"{d.month}/{d.day}",
                "total": total,
                "photo": c["photo"],
                "library": c["library"],
                "pct": round(total * 100 / peak) if total else 0,
                "is_today": d == today,
            }
        )
    last7 = sum(t["total"] for t in trend[7:])
    prev7 = sum(t["total"] for t in trend[:7])
    delta = last7 - prev7
    delta_pct = (round(abs(delta) * 100 / prev7) if prev7 else (100 if last7 else 0))
    trend_cmp = {
        "last7": last7,
        "prev7": prev7,
        "delta": delta,
        "delta_pct": delta_pct,
        "up": delta > 0,
        "down": delta < 0,
        "flat": delta == 0,
        "first_label": trend[0]["label"],
        "last_label": trend[-1]["label"],
    }

    month_mistakes = list(
        Mistake.objects.filter(created_at__gte=month_start).select_related("subject")
    )
    hot_questions = _group_questions(month_mistakes)[:6]
    favored = _group_questions([m for m in month_mistakes if m.from_library])[:6]

    all_mistakes = Mistake.objects.all()
    total_all = all_mistakes.count()
    subject_rows = []
    for subject in Subject.objects.all().order_by("sort", "id"):
        total = all_mistakes.filter(subject=subject).count()
        subject_rows.append(
            {
                "name": subject.name,
                "color": subject.color,
                "total": total,
                "known": all_mistakes.filter(subject=subject, status="known").count(),
                "pct": round(total * 100 / total_all) if total_all else 0,
            }
        )
    subject_rows.sort(key=lambda r: (-r["total"], r["name"]))
    subject_rows = [r for r in subject_rows if r["total"]]

    user_usage = []
    for row in user_rows:
        mine = Mistake.objects.filter(owner_id=row["user"].pk)
        user_usage.append(
            {
                "name": row["profile"].display_name,
                "username": row["user"].username,
                "role_label": row["role_label"],
                "today": mine.filter(created_at__gte=today_start).count(),
                "week": mine.filter(created_at__gte=week_start).count(),
                "month": mine.filter(created_at__gte=month_start).count(),
                "papers": row["paper_total"],
                "exports": row["export_total"],
            }
        )

    return {
        "today_date": today,
        "windows": windows,
        "trend": trend,
        "trend_cmp": trend_cmp,
        "hot_questions": hot_questions,
        "favored": favored,
        "subject_rows": subject_rows,
        "user_usage": user_usage,
    }


@login_required
@manager_required
def manage_dashboard(request):
    """管理后台首页：4 格总览 + 5 个板块入口（一板块一栏，点进对应详情页）。"""
    all_mistakes = Mistake.objects.all()
    total = all_mistakes.count()
    known = all_mistakes.filter(status="known").count()
    photo_total = all_mistakes.filter(from_library=False).count()
    user_rows = _build_manage_users(request.user)
    usage = _build_usage_overview(user_rows)
    week_total = usage["windows"][1]["total"]
    paper_total = Paper.objects.count()
    doc_total = Document.objects.filter(share_source__isnull=True).count()
    subject_total = Subject.objects.count()
    class_total = Classroom.objects.filter(owner=request.user).count()
    entries = [
        {
            "key": "users",
            "title": "用户管理",
            "sub": f"{len(user_rows)} 位用户 · 增删用户，修改基本信息、角色和密码",
            "icon": "i-user",
            "url": reverse("notebook:manage_users"),
        },
        {
            "key": "library",
            "title": "资料录入",
            "sub": f"{subject_total} 个学科 · 按年级 / 版本 / 章节维护资料",
            "icon": "i-book",
            "url": reverse("notebook:manage_library"),
        },
        {
            "key": "records",
            "title": "用户录题详情",
            "sub": f"共 {total} 条 · 拍照 {photo_total} · 资料 {total - photo_total}，按用户看轨迹",
            "icon": "i-camera",
            "url": reverse("notebook:manage_records"),
        },
        {
            "key": "papers",
            "title": "用户错题卷详情",
            "sub": f"试卷 {paper_total} 份 · 导出文件 {doc_total} 个，看每次组卷导出",
            "icon": "i-print",
            "url": reverse("notebook:manage_papers"),
        },
        {
            "key": "usage",
            "title": "用户使用详情",
            "sub": f"近 7 天录入 {week_total} 条 · 趋势、高频错题与使用分析",
            "icon": "i-sparkle",
            "url": reverse("notebook:manage_usage"),
        },
        {
            "key": "classes",
            "title": "创建班级",
            "sub": f"已创建 {class_total} 个班级 · 学科建班、生成邀请码、转发文件",
            "icon": "i-class",
            "url": reverse("notebook:manage_classes"),
        },
    ]
    return render(
        request,
        "manage_dashboard.html",
        {
            "active_tab": "mine",
            "total_users": len(user_rows),
            "total_mistakes": total,
            "total_papers": paper_total,
            "total_subjects": subject_total,
            "known_rate": round(known * 100 / total) if total else 0,
            "entries": entries,
        },
    )


@login_required
@manager_required
def manage_classes(request):
    """板块 6：创建班级——列出当前管理员创建的班级，右下角「＋」进创建页。"""
    classrooms = list(
        Classroom.objects.filter(owner=request.user)
        .annotate(
            member_count=Count("members", distinct=True),
            shared_count=Count("shares", distinct=True),
        )
        .order_by("-created_at", "-id")
    )
    for clazz in classrooms:
        clazz.member_names = [
            member.student.profile.display_name
            for member in clazz.members.select_related("student", "student__profile").order_by(
                "joined_at", "id"
            )[:6]
        ]
    return render(
        request,
        "manage/classes.html",
        {
            "active_tab": "mine",
            "classrooms": classrooms,
        },
    )


@login_required
@manager_required
def manage_class_create(request):
    """创建班级：填学科名字、所属学校、班级名字、教师名字，建好就生成邀请码。"""
    data = {"subject_name": "", "school": "", "name": "", "teacher_name": ""}
    if request.method == "POST":
        data = {
            "subject_name": (request.POST.get("subject_name") or "").strip()[:20],
            "school": (request.POST.get("school") or "").strip()[:60],
            "name": (request.POST.get("name") or "").strip()[:60],
            "teacher_name": (request.POST.get("teacher_name") or "").strip()[:30],
        }
        if not all(data.values()):
            messages.warning(request, "学科名字、所属学校、班级名字、教师名字都要填上")
        else:
            classroom = Classroom.objects.create(
                owner=request.user, invite_code=_new_invite_code(), **data
            )
            messages.success(
                request,
                f"班级「{classroom.name}」创建好了，邀请码：{classroom.invite_code}，发给学生就能加入",
            )
            return redirect("notebook:manage_classes")
    return render(
        request,
        "manage/class_create.html",
        {
            "active_tab": "mine",
            "form": data,
        },
    )


@login_required
@manager_required
def manage_users(request):
    """板块 1：用户列表 + 新增 / 编辑 / 删除用户。"""
    user_rows = _build_manage_users(request.user)
    return render(
        request,
        "manage/users.html",
        {
            "active_tab": "mine",
            "user_rows": user_rows,
            "grade_choices": GRADE_CHOICES,
            "role_choices": ROLE_CHOICES,
            "gender_choices": GENDER_CHOICES,
        },
    )


@login_required
@manager_required
def manage_library(request):
    """板块 2：学科列表（一科一栏），点进学科维护年级 / 版本 / 章节资料。"""
    subjects = []
    for node in _build_library_tree():
        chapters = [
            ch
            for grade in node["grades"]
            for version in grade["versions"]
            for ch in version["chapters"]
        ]
        subjects.append(
            {
                "subject": node["subject"],
                "chapter_count": node["chapter_count"],
                "section_count": sum(len(ch.sections_list) for ch in chapters),
                "kp_count": sum(ch.kp_count for ch in chapters),
            }
        )
    return render(
        request,
        "manage/library.html",
        {"active_tab": "mine", "subjects": subjects},
    )


def _lib_rename_options():
    """双击标题改名时，年级 / 版本用下拉选（都是固定选项），章节 / 小节用文本框。"""
    return {
        "grade": [[code, label] for code, label in GRADE_CHOICES],
        "version": [[code, label] for code, label in VERSION_CHOICES],
    }


def _lib_row(
    title,
    meta,
    href,
    delete_action,
    delete_payload,
    delete_confirm,
    rename_action,
    rename_value,
    rename_kind="text",
    rename_extra=None,
):
    """资料录入逐层列表里的一行长条：左单个删除、中间名字+副标题、右箭头。"""
    return {
        "title": title,
        "meta": meta,
        "href": href,
        "delete_action": delete_action,
        "delete_payload": delete_payload,
        "delete_confirm": delete_confirm,
        "rename_action": rename_action,
        "rename_kind": rename_kind,
        "rename_value": rename_value,
        "rename_extra": urlencode(rename_extra or {}),
    }


def _subject_grade_names(subject):
    """某学科下出现过的年级：手动建过的年级节点 + 章节里用过的年级。"""
    grades = set(GradeNode.objects.filter(subject=subject).values_list("grade", flat=True))
    grades |= set(Chapter.objects.filter(subject=subject).values_list("grade", flat=True))
    grade_order = {g: i for i, (g, _) in enumerate(GRADE_CHOICES)}
    return sorted(grades, key=lambda g: (grade_order.get(g, 99), g))


def _grade_version_codes(subject, grade):
    """某年级下的教材版本：人教版默认就有，再加上手动建过 / 章节里用过的其他版本。"""
    codes = {"renjiao"}
    codes |= set(
        Chapter.objects.filter(subject=subject, grade=grade).values_list("version", flat=True)
    )
    node = GradeNode.objects.filter(subject=subject, grade=grade).first()
    if node:
        codes |= set(node.version_nodes.values_list("version", flat=True))
    version_order = {c: i for i, (c, _) in enumerate(VERSION_CHOICES)}
    return sorted(codes, key=lambda c: (version_order.get(c, 99), c))


def _delete_grade_data(subject, grade):
    """删掉某学科某年级下的全部章节（连带小节）和建过的年级 / 版本节点。"""
    chapters = Chapter.objects.filter(subject=subject, grade=grade)
    count = chapters.count()
    chapters.delete()
    GradeNode.objects.filter(subject=subject, grade=grade).delete()
    return count


def _delete_version_data(subject, grade, version):
    """删掉某年级某版本下的全部章节（连带小节）和建过的版本节点，年级节点保留。"""
    chapters = Chapter.objects.filter(subject=subject, grade=grade, version=version)
    count = chapters.count()
    chapters.delete()
    node = GradeNode.objects.filter(subject=subject, grade=grade).first()
    if node:
        node.version_nodes.filter(version=version).delete()
    return count


@login_required
@manager_required
def manage_subject(request, pk):
    """板块 2 第一层：某个学科的年级列表（一栏一个年级，点进去看版本）。"""
    subject = get_object_or_404(Subject, pk=pk)
    chapters = list(Chapter.objects.filter(subject=subject).values_list("grade", "version"))
    node_versions = {}
    for node in GradeNode.objects.filter(subject=subject).prefetch_related("version_nodes"):
        node_versions.setdefault(node.grade, set()).update(
            v.version for v in node.version_nodes.all()
        )
    rows = []
    for grade in _subject_grade_names(subject):
        versions = {v for g, v in chapters if g == grade} | node_versions.get(grade, set()) | {"renjiao"}
        chapter_count = sum(1 for g, _ in chapters if g == grade)
        rows.append(
            _lib_row(
                title=grade,
                meta=f"{len(versions)} 个版本 · {chapter_count} 章",
                href=reverse("notebook:manage_grade", args=[subject.pk, grade]),
                delete_action=reverse("notebook:manage_grade_delete", args=[subject.pk]),
                delete_payload={"grade": grade},
                delete_confirm=f"确定删除年级「{grade}」吗？里面的版本、章节、小节会一起删掉。",
                rename_action=reverse("notebook:manage_grade_rename", args=[subject.pk]),
                rename_value=grade,
                rename_kind="grade",
                rename_extra={"grade": grade},
            )
        )
    existing = set(_subject_grade_names(subject))
    grade_options = [(g, label) for g, label in GRADE_CHOICES if g not in existing]
    return render(
        request,
        "manage/subject.html",
        {
            "active_tab": "mine",
            "subject": subject,
            "rows": rows,
            "grade_options": grade_options,
            "rename_options": _lib_rename_options(),
        },
    )


@login_required
@manager_required
def manage_grade(request, pk, grade):
    """板块 2 第二层：某个年级的教材版本列表（人教版默认就有，右上角「＋」建其他版本）。"""
    subject = get_object_or_404(Subject, pk=pk)
    if grade not in dict(GRADE_CHOICES):
        raise Http404("没有这个年级")
    labels = dict(VERSION_CHOICES)
    chapter_versions = list(
        Chapter.objects.filter(subject=subject, grade=grade).values_list("version", flat=True)
    )
    section_versions = list(
        Section.objects.filter(chapter__subject=subject, chapter__grade=grade).values_list(
            "chapter__version", flat=True
        )
    )
    codes = _grade_version_codes(subject, grade)
    rows = []
    for code in codes:
        chapter_count = chapter_versions.count(code)
        section_count = section_versions.count(code)
        meta = f"{chapter_count} 章 · {section_count} 小节" if chapter_count else "0 章 · 还没录章节"
        rows.append(
            _lib_row(
                title=labels.get(code, code),
                meta=meta,
                href=reverse("notebook:manage_version", args=[subject.pk, grade, code]),
                delete_action=reverse("notebook:manage_version_delete", args=[subject.pk]),
                delete_payload={"grade": grade, "version": code},
                delete_confirm=f"确定删除版本「{labels.get(code, code)}」吗？里面的章节、小节会一起删掉。",
                rename_action=reverse("notebook:manage_version_rename", args=[subject.pk]),
                rename_value=code,
                rename_kind="version",
                rename_extra={"grade": grade, "version": code},
            )
        )
    version_options = [
        (code, label) for code, label in VERSION_CHOICES if code != "renjiao" and code not in codes
    ]
    return render(
        request,
        "manage/grade.html",
        {
            "active_tab": "mine",
            "subject": subject,
            "grade": grade,
            "rows": rows,
            "has_clear": bool(chapter_versions) or len(codes) > 1,
            "version_options": version_options,
            "rename_options": _lib_rename_options(),
        },
    )


@login_required
@manager_required
def manage_version(request, pk, grade, version):
    """板块 2 第三层：某年级某版本下的章节列表（右上角「＋」建章节）。"""
    subject = get_object_or_404(Subject, pk=pk)
    labels = dict(VERSION_CHOICES)
    if grade not in dict(GRADE_CHOICES) or version not in labels:
        raise Http404("没有这个年级或版本")
    rows = []
    chapters = (
        Chapter.objects.filter(subject=subject, grade=grade, version=version)
        .prefetch_related("sections")
        .order_by("sort", "id")
    )
    for chapter in chapters:
        sections = list(chapter.sections.all())
        kp_count = sum(len(s.paragraphs) for s in sections) or len(chapter.paragraphs)
        ex_count = sum(s.exercise_count for s in sections) or chapter.exercise_count
        parts = [f"{len(sections)} 小节" if sections else "还没小节", f"{kp_count} 知识点", f"{ex_count} 练习"]
        if chapter.video_file or chapter.video_url:
            parts.append("有视频")
        rows.append(
            _lib_row(
                title=chapter.title,
                meta=" · ".join(parts),
                href=reverse("notebook:manage_chapter", args=[chapter.pk]),
                delete_action=reverse("notebook:manage_chapter_delete", args=[chapter.pk]),
                delete_payload={},
                delete_confirm=f"确定删除章节「{chapter.title}」吗？里面的小节会一起删掉。",
                rename_action=reverse("notebook:manage_chapter_rename", args=[chapter.pk]),
                rename_value=chapter.title,
            )
        )
    return render(
        request,
        "manage/version.html",
        {
            "active_tab": "mine",
            "subject": subject,
            "grade": grade,
            "version": version,
            "version_label": labels[version],
            "rows": rows,
            "rename_options": _lib_rename_options(),
        },
    )


@login_required
@manager_required
def manage_chapter(request, pk):
    """板块 2 第四层：某章节的小节列表（右上角「＋」建小节）；最上面一行「章节总览」点进去录整章内容。"""
    chapter = get_object_or_404(Chapter.objects.select_related("subject"), pk=pk)
    labels = dict(VERSION_CHOICES)
    filled = []
    if chapter.summary:
        filled.append("有简介")
    if chapter.paragraphs:
        filled.append(f"知识点 {len(chapter.paragraphs)} 条")
    if chapter.exercises:
        filled.append(f"随堂练习 {len(chapter.exercises)} 道")
    if chapter.video_file or chapter.video_url:
        filled.append("有视频")
    if filled:
        overview_meta = " · ".join(filled) + " · 点进来修改"
    else:
        overview_meta = "整章简介 · 知识点讲解 · 随堂练习 · 视频讲解 · 还没填，点进来录"
    rows = []
    for section in chapter.sections.all().order_by("sort", "id"):
        meta = f"{len(section.paragraphs)} 讲 · {section.exercise_count} 练"
        if section.video_file or section.video_url:
            meta += " · 有视频"
        rows.append(
            _lib_row(
                title=section.title,
                meta=meta,
                href=reverse("notebook:manage_section", args=[section.pk]),
                delete_action=reverse("notebook:manage_section_delete", args=[section.pk]),
                delete_payload={},
                delete_confirm=f"确定删除小节「{section.title}」吗？",
                rename_action=reverse("notebook:manage_section_rename", args=[section.pk]),
                rename_value=section.title,
            )
        )
    return render(
        request,
        "manage/chapter.html",
        {
            "active_tab": "mine",
            "chapter": chapter,
            "version_label": labels.get(chapter.version, chapter.version),
            "rows": rows,
            "overview_meta": overview_meta,
            "rename_options": _lib_rename_options(),
        },
    )


@login_required
@manager_required
def manage_chapter_overview(request, pk):
    """板块 2：章节总览录入页（整章简介、知识点讲解、随堂练习、视频讲解链接）。"""
    chapter = get_object_or_404(Chapter.objects.select_related("subject"), pk=pk)
    chapter.exercises_text = _exercises_to_text(chapter.exercises)
    return render(
        request,
        "manage/chapter_overview.html",
        {
            "active_tab": "mine",
            "chapter": chapter,
            "version_label": dict(VERSION_CHOICES).get(chapter.version, chapter.version),
        },
    )


@login_required
@manager_required
def manage_section(request, pk):
    """板块 2 第五层：某个小节的知识内容录入页（讲解、随堂练习、视频讲解链接）。"""
    section = get_object_or_404(
        Section.objects.select_related("chapter", "chapter__subject"), pk=pk
    )
    section.exercises_text = _exercises_to_text(section.exercises)
    chapter = section.chapter
    return render(
        request,
        "manage/section.html",
        {
            "active_tab": "mine",
            "section": section,
            "chapter": chapter,
            "version_label": dict(VERSION_CHOICES).get(chapter.version, chapter.version),
            "rename_options": _lib_rename_options(),
        },
    )


@login_required
@manager_required
def manage_records(request):
    """板块 3：用户列表（一用户一栏），点进用户看拍照 / 资料录题轨迹。"""
    user_rows = _build_manage_users(request.user)
    return render(
        request,
        "manage/records.html",
        {"active_tab": "mine", "items": _build_manage_records(user_rows)},
    )


@login_required
@manager_required
def manage_record_user(request, pk):
    """板块 3 详情：某个用户的拍照录入 / 资料录入轨迹。"""
    user = get_object_or_404(User, pk=pk)
    user_rows = [r for r in _build_manage_users(request.user) if r["user"].pk == user.pk]
    item = _build_manage_records(user_rows)[0]
    return render(
        request,
        "manage/records_user.html",
        {"active_tab": "mine", "item": item},
    )


@login_required
@manager_required
def manage_papers(request):
    """板块 4：用户列表（一用户一栏），点进用户看生成试卷 / 导出文件。"""
    user_rows = _build_manage_users(request.user)
    return render(
        request,
        "manage/papers.html",
        {"active_tab": "mine", "items": _build_manage_papers(user_rows)},
    )


@login_required
@manager_required
def manage_paper_user(request, pk):
    """板块 4 详情：某个用户生成的错题卷和导出的文件。"""
    user = get_object_or_404(User, pk=pk)
    user_rows = [r for r in _build_manage_users(request.user) if r["user"].pk == user.pk]
    item = _build_manage_papers(user_rows)[0]
    return render(
        request,
        "manage/papers_user.html",
        {"active_tab": "mine", "item": item},
    )


@login_required
@manager_required
def manage_usage(request):
    """板块 5：使用详情（今天 / 近一周 / 近一月、趋势、高频错题、资料青睐）。"""
    user_rows = _build_manage_users(request.user)
    return render(
        request,
        "manage/usage.html",
        {"active_tab": "mine", "usage": _build_usage_overview(user_rows)},
    )


@login_required
@manager_required
@require_POST
def manage_subject_save(request):
    name = request.POST.get("name", "").strip()
    if not name:
        messages.error(request, "科目名称不能为空")
        return redirect(_manage_library_url())
    obj, created = Subject.objects.get_or_create(
        name=name,
        defaults={
            "color": request.POST.get("color", "#A78BFA"),
            "icon": request.POST.get("icon", "📘") or "📘",
        },
    )
    messages.success(request, f"科目「{obj.name}」已{'新增' if created else '存在'}")
    return redirect(_manage_library_url())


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
    return redirect(_manage_library_url())


@login_required
@manager_required
@require_POST
def manage_user_role(request, pk):
    user = get_object_or_404(User, pk=pk)
    if user.is_superuser:
        messages.warning(request, "超级管理员的角色不能在这里修改")
        return redirect(_manage_users_url())
    profile, _ = Profile.objects.get_or_create(user=user)
    profile.role = "student" if profile.role == "admin" else "admin"
    profile.save(update_fields=["role"])
    messages.success(request, f"{profile.display_name} 现在是「{profile.get_role_display()}」")
    return redirect(_manage_users_url())


@login_required
@manager_required
@require_POST
def manage_user_add(request):
    """板块 1：新增用户（账号 + 初始密码 + 角色 + 基本资料）。"""
    username = (request.POST.get("username") or "").strip()
    password = (request.POST.get("password") or "").strip()
    role = request.POST.get("role") or "student"
    grade = request.POST.get("grade") or GRADE_CHOICES[0][0]
    gender = request.POST.get("gender") or ""
    email = (request.POST.get("email") or "").strip()
    if not username:
        messages.error(request, "用户名不能为空")
        return redirect(_manage_users_url())
    if len(username) > 150 or re.search(r"[\s/@]", username):
        messages.error(request, "用户名不能带空格、斜杠或 @，最多 150 个字符")
        return redirect(_manage_users_url())
    if User.objects.filter(username__iexact=username).exists():
        messages.error(request, f"用户名「{username}」已经被占用了，换一个吧")
        return redirect(_manage_users_url())
    if len(password) < 6:
        messages.error(request, "新增用户的初始密码至少要 6 位")
        return redirect(_manage_users_url())
    user = User.objects.create_user(username=username, password=password, email=email)
    profile, _ = Profile.objects.get_or_create(user=user)
    profile.nickname = (request.POST.get("nickname") or "").strip()[:30]
    profile.school = (request.POST.get("school") or "").strip()[:60]
    profile.role = role if role in dict(ROLE_CHOICES) else "student"
    profile.grade = grade if grade in dict(GRADE_CHOICES) else GRADE_CHOICES[0][0]
    profile.gender = gender if gender in dict(GENDER_CHOICES) else ""
    profile.save()
    messages.success(
        request,
        f"已添加{profile.get_role_display()}「{profile.display_name}」，登录账号：{username}",
    )
    return redirect(_manage_users_url())


@login_required
@manager_required
@require_POST
def manage_user_edit(request, pk):
    """板块 1：编辑用户基本信息，密码留空就不改。"""
    user = get_object_or_404(User, pk=pk)
    profile, _ = Profile.objects.get_or_create(user=user)
    username = (request.POST.get("username") or "").strip()
    if username and username != user.username:
        if user.pk == request.user.pk:
            messages.warning(request, "不能在这里改自己的登录账号，账号名保持原样")
        elif len(username) > 150 or re.search(r"[\s/@]", username):
            messages.error(request, "用户名不能带空格、斜杠或 @，修改没有保存")
            return redirect(_manage_users_url())
        elif User.objects.filter(username__iexact=username).exclude(pk=user.pk).exists():
            messages.error(request, f"用户名「{username}」已经被占用了，修改没有保存")
            return redirect(_manage_users_url())
        else:
            user.username = username
    role = request.POST.get("role")
    if role in dict(ROLE_CHOICES) and not user.is_superuser and user.pk != request.user.pk:
        profile.role = role
    grade = request.POST.get("grade")
    if grade in dict(GRADE_CHOICES):
        profile.grade = grade
    gender = request.POST.get("gender") or ""
    profile.gender = gender if gender in dict(GENDER_CHOICES) else ""
    profile.nickname = (request.POST.get("nickname") or "").strip()[:30]
    profile.school = (request.POST.get("school") or "").strip()[:60]
    profile.save()
    user.email = (request.POST.get("email") or "").strip()
    user.save()
    password = (request.POST.get("password") or "").strip()
    if password and len(password) < 6:
        messages.warning(
            request, f"「{profile.display_name}」的资料已更新，但新密码不足 6 位，密码没有改"
        )
        return redirect(_manage_users_url())
    if password:
        user.set_password(password)
        user.save(update_fields=["password"])
        if user.pk == request.user.pk:
            update_session_auth_hash(request, user)
        messages.success(request, f"「{profile.display_name}」的资料和登录密码已更新")
    else:
        messages.success(request, f"「{profile.display_name}」的资料已更新")
    return redirect(_manage_users_url())


@login_required
@manager_required
@require_POST
def manage_user_delete(request, pk):
    """板块 1：删除用户（连带他名下的错题、试卷、文档、轨迹一起删）。"""
    user = get_object_or_404(User, pk=pk)
    if user.pk == request.user.pk:
        messages.warning(request, "不能删除当前登录的账号")
        return redirect(_manage_users_url())
    if user.is_superuser:
        messages.warning(request, "超级管理员账号不能在这里删除")
        return redirect(_manage_users_url())
    profile = getattr(user, "profile", None)
    name = profile.display_name if profile else user.username
    user.delete()
    messages.success(request, f"已删除用户「{name}」以及他名下的错题、试卷和文档")
    return redirect(_manage_users_url())


# ------------------------------------------------ 板块 2：逐层建 / 改名 / 单删 / 清空
def _lib_grade_redirect(subject, grade):
    """年级页的地址，年级不合法就退回学科页。"""
    if grade in dict(GRADE_CHOICES):
        return reverse("notebook:manage_grade", args=[subject.pk, grade])
    return reverse("notebook:manage_subject", args=[subject.pk])


def _lib_version_redirect(subject, grade, version):
    """版本页（章节列表）的地址，年级 / 版本不合法就退回学科页。"""
    if grade in dict(GRADE_CHOICES) and version in dict(VERSION_CHOICES):
        return reverse("notebook:manage_version", args=[subject.pk, grade, version])
    return reverse("notebook:manage_subject", args=[subject.pk])


@login_required
@manager_required
@require_POST
def manage_grade_create(request, pk):
    """学科页右上角「＋」：新建一个年级。"""
    subject = get_object_or_404(Subject, pk=pk)
    grade = (request.POST.get("grade") or "").strip()
    if grade not in dict(GRADE_CHOICES):
        messages.error(request, "年级要从列表里选（比如 六年级上学期）")
        return redirect("notebook:manage_subject", pk=subject.pk)
    exists = (
        GradeNode.objects.filter(subject=subject, grade=grade).exists()
        or Chapter.objects.filter(subject=subject, grade=grade).exists()
    )
    if exists:
        messages.warning(request, f"「{subject.name}」下已经有「{grade}」了")
    else:
        GradeNode.objects.create(subject=subject, grade=grade)
        messages.success(request, f"已创建年级「{grade}」，点进去添加版本和章节吧")
    return redirect("notebook:manage_subject", pk=subject.pk)


@login_required
@manager_required
@require_POST
def manage_grade_rename(request, pk):
    """双击年级名字改名（前端 fetch 调用，回 JSON）。"""
    subject = get_object_or_404(Subject, pk=pk)
    old = (request.POST.get("grade") or "").strip()
    new = (request.POST.get("name") or "").strip()
    if old not in dict(GRADE_CHOICES):
        return JsonResponse({"ok": False, "error": "没有找到要改名的年级"}, status=400)
    if new not in dict(GRADE_CHOICES):
        return JsonResponse({"ok": False, "error": "年级要从列表里选（比如 六年级下学期）"}, status=400)
    url = reverse("notebook:manage_grade", args=[subject.pk, new])
    if new == old:
        return JsonResponse({"ok": True, "name": new, "url": url})
    exists = (
        GradeNode.objects.filter(subject=subject, grade=new).exists()
        or Chapter.objects.filter(subject=subject, grade=new).exists()
    )
    if exists:
        return JsonResponse({"ok": False, "error": f"「{subject.name}」下已经有「{new}」了"}, status=400)
    Chapter.objects.filter(subject=subject, grade=old).update(grade=new)
    GradeNode.objects.filter(subject=subject, grade=old).update(grade=new)
    return JsonResponse({"ok": True, "name": new, "url": url})


@login_required
@manager_required
@require_POST
def manage_grade_delete(request, pk):
    """年级长条最左边的单个删除：删掉这个年级下的全部内容。"""
    subject = get_object_or_404(Subject, pk=pk)
    grade = (request.POST.get("grade") or "").strip()
    if not grade:
        messages.error(request, "没有指定要删除的年级")
        return redirect("notebook:manage_subject", pk=subject.pk)
    count = _delete_grade_data(subject, grade)
    tail = f"，连同 {count} 章一起删掉" if count else ""
    messages.success(request, f"已删除年级「{grade}」{tail}")
    return redirect("notebook:manage_subject", pk=subject.pk)


@login_required
@manager_required
@require_POST
def manage_grades_clear(request, pk):
    """学科页左上角「删除所有创建的」：把学科下建过的年级和资料全清掉。"""
    subject = get_object_or_404(Subject, pk=pk)
    count = Chapter.objects.filter(subject=subject).count()
    Chapter.objects.filter(subject=subject).delete()
    GradeNode.objects.filter(subject=subject).delete()
    tail = f"（共 {count} 章）" if count else ""
    messages.success(request, f"已删除「{subject.name}」下创建的全部年级资料{tail}")
    return redirect("notebook:manage_subject", pk=subject.pk)


@login_required
@manager_required
@require_POST
def manage_version_create(request, pk):
    """年级页右上角「＋」：新建一个教材版本（人教版默认就有，不用建）。"""
    subject = get_object_or_404(Subject, pk=pk)
    grade = (request.POST.get("grade") or "").strip()
    version = (request.POST.get("version") or "").strip()
    labels = dict(VERSION_CHOICES)
    back = _lib_grade_redirect(subject, grade)
    if grade not in dict(GRADE_CHOICES):
        messages.error(request, "没有找到要添加版本的年级")
        return redirect("notebook:manage_subject", pk=subject.pk)
    if version not in labels or version == "renjiao":
        messages.error(request, "版本要从列表里选（人教版默认就有，不用创建）")
        return redirect(back)
    node, _ = GradeNode.objects.get_or_create(subject=subject, grade=grade)
    exists = (
        VersionNode.objects.filter(grade_node=node, version=version).exists()
        or Chapter.objects.filter(subject=subject, grade=grade, version=version).exists()
    )
    if exists:
        messages.warning(request, f"「{grade}」下已经有「{labels[version]}」了")
    else:
        VersionNode.objects.create(grade_node=node, version=version)
        messages.success(request, f"已给「{grade}」创建版本「{labels[version]}」，点进去添加章节吧")
    return redirect(back)


@login_required
@manager_required
@require_POST
def manage_version_rename(request, pk):
    """双击版本名字改名：换成列表里的另一个版本（前端 fetch 调用，回 JSON）。"""
    subject = get_object_or_404(Subject, pk=pk)
    grade = (request.POST.get("grade") or "").strip()
    old = (request.POST.get("version") or "").strip()
    new = (request.POST.get("name") or "").strip()
    labels = dict(VERSION_CHOICES)
    back = _lib_grade_redirect(subject, grade)
    if grade not in dict(GRADE_CHOICES) or old not in labels:
        return JsonResponse({"ok": False, "error": "没有找到要改名的版本"}, status=400)
    if new not in labels:
        return JsonResponse({"ok": False, "error": "版本要从列表里选（人教版、北师大版、苏教版……）"}, status=400)
    if new == old:
        return JsonResponse({"ok": True, "name": labels[new], "url": back})
    if new == "renjiao":
        return JsonResponse({"ok": False, "error": "「人教版」是默认版本，每个年级都自带，不用改过去"}, status=400)
    node = GradeNode.objects.filter(subject=subject, grade=grade).first()
    exists = Chapter.objects.filter(subject=subject, grade=grade, version=new).exists()
    if not exists and node:
        exists = VersionNode.objects.filter(grade_node=node, version=new).exists()
    if exists:
        return JsonResponse({"ok": False, "error": f"「{grade}」下已经有「{labels[new]}」了"}, status=400)
    Chapter.objects.filter(subject=subject, grade=grade, version=old).update(version=new)
    if node:
        node.version_nodes.filter(version=old).update(version=new)
    return JsonResponse({"ok": True, "name": labels[new], "url": back})


@login_required
@manager_required
@require_POST
def manage_version_delete(request, pk):
    """版本长条最左边的单个删除：删掉这个版本下的全部章节，年级保留。"""
    subject = get_object_or_404(Subject, pk=pk)
    grade = (request.POST.get("grade") or "").strip()
    version = (request.POST.get("version") or "").strip()
    labels = dict(VERSION_CHOICES)
    if grade not in dict(GRADE_CHOICES):
        messages.error(request, "没有找到要删除的版本")
        return redirect("notebook:manage_subject", pk=subject.pk)
    count = _delete_version_data(subject, grade, version)
    tail = f"，连同 {count} 章一起删掉" if count else ""
    messages.success(request, f"已删除版本「{labels.get(version, version)}」{tail}")
    return redirect("notebook:manage_grade", pk=subject.pk, grade=grade)


@login_required
@manager_required
@require_POST
def manage_versions_clear(request, pk):
    """年级页左上角「删除所有创建的」：清掉这个年级下所有版本和章节，年级本身留着。"""
    subject = get_object_or_404(Subject, pk=pk)
    grade = (request.POST.get("grade") or "").strip()
    if grade not in dict(GRADE_CHOICES):
        messages.error(request, "没有找到要清空的年级")
        return redirect("notebook:manage_subject", pk=subject.pk)
    count = Chapter.objects.filter(subject=subject, grade=grade).count()
    Chapter.objects.filter(subject=subject, grade=grade).delete()
    node = GradeNode.objects.filter(subject=subject, grade=grade).first()
    if node:
        node.version_nodes.all().delete()
    tail = f"（共 {count} 章）" if count else ""
    messages.success(request, f"已删除「{grade}」下创建的全部版本资料{tail}")
    return redirect("notebook:manage_grade", pk=subject.pk, grade=grade)


@login_required
@manager_required
@require_POST
def manage_chapter_create(request, pk):
    """版本页右上角「＋」：新建一个章节（只要名字，内容进去再录）。"""
    subject = get_object_or_404(Subject, pk=pk)
    grade = (request.POST.get("grade") or "").strip()
    version = (request.POST.get("version") or "").strip()
    title = (request.POST.get("title") or "").strip()[:60]
    labels = dict(VERSION_CHOICES)
    if grade not in dict(GRADE_CHOICES) or version not in labels:
        messages.error(request, "没有找到所属的年级或版本")
        return redirect("notebook:manage_subject", pk=subject.pk)
    back = reverse("notebook:manage_version", args=[subject.pk, grade, version])
    if not title:
        messages.error(request, "章节名称不能为空")
        return redirect(back)
    if Chapter.objects.filter(subject=subject, grade=grade, version=version, title=title).exists():
        messages.error(request, f"「{labels[version]}」下已经有同名章节「{title}」了")
        return redirect(back)
    Chapter.objects.create(subject=subject, grade=grade, version=version, title=title, content="")
    messages.success(request, f"已创建章节「{title}」，点进去添加小节或录入整章内容吧")
    return redirect(back)


@login_required
@manager_required
@require_POST
def manage_chapter_save(request):
    """板块 2：保存章节内容（简介、知识点讲解、随堂练习、视频讲解链接）。"""
    chapter_id = (request.POST.get("chapter_id") or "").strip()
    chapter = get_object_or_404(Chapter, pk=chapter_id) if chapter_id.isdigit() else None
    if chapter:
        subject = chapter.subject
        back = reverse("notebook:manage_chapter", args=[chapter.pk])
    else:
        try:
            subject = Subject.objects.get(pk=int(request.POST.get("subject") or 0))
        except (ValueError, Subject.DoesNotExist):
            messages.error(request, "请选择所属科目")
            return redirect(_manage_library_url())
        back = reverse("notebook:manage_subject", args=[subject.pk])
    title = (request.POST.get("title") or "").strip()[:60]
    if chapter and not title:
        title = chapter.title
    if not title:
        messages.error(request, "章节名称不能为空")
        return redirect(back)
    grade = request.POST.get("grade") or (chapter.grade if chapter else GRADE_CHOICES[0][0])
    if grade not in dict(GRADE_CHOICES):
        messages.error(request, "请选择有效的年级")
        return redirect(back)
    version = request.POST.get("version") or (chapter.version if chapter else "renjiao")
    if version not in dict(VERSION_CHOICES):
        messages.error(request, "请选择有效的教材版本")
        return redirect(back)
    video_url = _clean_video_url(request.POST.get("video_url"))
    if video_url is None:
        messages.error(request, "视频讲解链接要以 http:// 或 https:// 开头")
        return redirect(back)
    upload_err = _video_upload_error(request.FILES.get("video_file"))
    if upload_err:
        messages.error(request, upload_err)
        return redirect(back)
    dup = Chapter.objects.filter(subject=subject, version=version, grade=grade, title=title)
    if chapter:
        dup = dup.exclude(pk=chapter.pk)
    if dup.exists():
        messages.error(
            request,
            f"「{grade} · {dict(VERSION_CHOICES)[version]}」下已经有同名章节「{title}」了",
        )
        return redirect(back)
    sort_raw = (request.POST.get("sort") or "").strip()
    sort = int(sort_raw) if sort_raw.isdigit() else (chapter.sort if chapter else 0)
    fields = {
        "title": title,
        "grade": grade,
        "version": version,
        "summary": (request.POST.get("summary") or "").strip()[:120],
        "content": (request.POST.get("content") or "").strip(),
        "exercises": _parse_exercises(request.POST.get("exercises")),
        "video_url": video_url,
        "sort": sort,
    }
    if chapter:
        for key, value in fields.items():
            setattr(chapter, key, value)
        chapter.save()
        _apply_video_upload(chapter, request)
        messages.success(request, f"章节「{title}」的内容已保存")
        return redirect("notebook:manage_chapter_overview", pk=chapter.pk)
    chapter = Chapter.objects.create(subject=subject, **fields)
    _apply_video_upload(chapter, request)
    messages.success(request, f"已添加章节「{title}」，可以在章节里继续添加小节")
    return redirect("notebook:manage_version", pk=subject.pk, grade=grade, version=version)


@login_required
@manager_required
@require_POST
def manage_chapter_rename(request, pk):
    """双击章节名字改名（前端 fetch 调用，回 JSON）。"""
    chapter = get_object_or_404(Chapter.objects.select_related("subject"), pk=pk)
    name = (request.POST.get("name") or "").strip()[:60]
    if not name:
        return JsonResponse({"ok": False, "error": "章节名称不能为空"}, status=400)
    dup = Chapter.objects.filter(
        subject=chapter.subject, grade=chapter.grade, version=chapter.version, title=name
    ).exclude(pk=chapter.pk)
    if dup.exists():
        return JsonResponse({"ok": False, "error": f"这个版本下已经有同名章节「{name}」了"}, status=400)
    chapter.title = name
    chapter.save(update_fields=["title"])
    return JsonResponse({"ok": True, "name": chapter.title})


@login_required
@manager_required
@require_POST
def manage_chapter_delete(request, pk):
    """章节长条最左边的单个删除（下面的小节一起删）。"""
    chapter = get_object_or_404(Chapter, pk=pk)
    subject_id, grade, version, title = (
        chapter.subject_id,
        chapter.grade,
        chapter.version,
        chapter.title,
    )
    chapter.delete()
    messages.success(request, f"章节「{title}」连同小节一起删掉了")
    return redirect("notebook:manage_version", pk=subject_id, grade=grade, version=version)


@login_required
@manager_required
@require_POST
def manage_chapters_clear(request, pk):
    """版本页左上角「删除所有创建的」：清掉这个版本下的全部章节。"""
    subject = get_object_or_404(Subject, pk=pk)
    grade = (request.POST.get("grade") or "").strip()
    version = (request.POST.get("version") or "").strip()
    labels = dict(VERSION_CHOICES)
    back = _lib_version_redirect(subject, grade, version)
    count = Chapter.objects.filter(subject=subject, grade=grade, version=version).count()
    Chapter.objects.filter(subject=subject, grade=grade, version=version).delete()
    tail = f"（共 {count} 章）" if count else ""
    messages.success(request, f"已删除「{labels.get(version, version)}」下创建的全部章节{tail}")
    return redirect(back)


@login_required
@manager_required
@require_POST
def manage_section_create(request, pk):
    """章节页右上角「＋」：新建一个小节（只要名字，内容点进去再录）。"""
    chapter = get_object_or_404(Chapter, pk=pk)
    back = reverse("notebook:manage_chapter", args=[chapter.pk])
    title = (request.POST.get("title") or "").strip()[:60]
    if not title:
        messages.error(request, "小节名称不能为空")
        return redirect(back)
    if Section.objects.filter(chapter=chapter, title=title).exists():
        messages.error(request, f"这一章下面已经有同名小节「{title}」了")
        return redirect(back)
    Section.objects.create(chapter=chapter, title=title, content="")
    messages.success(request, f"已添加小节「{title}」，点进去录入知识内容吧")
    return redirect(back)


@login_required
@manager_required
@require_POST
def manage_section_save(request):
    """板块 2：保存小节的知识内容（讲解、随堂练习、视频讲解链接）。"""
    section_id = (request.POST.get("section_id") or "").strip()
    section = get_object_or_404(Section, pk=section_id) if section_id.isdigit() else None
    if section:
        chapter = section.chapter
        back = reverse("notebook:manage_section", args=[section.pk])
    else:
        try:
            chapter = Chapter.objects.select_related("subject").get(
                pk=int(request.POST.get("chapter") or 0)
            )
        except (ValueError, Chapter.DoesNotExist):
            messages.error(request, "没有找到所属章节")
            return redirect(_manage_library_url())
        back = reverse("notebook:manage_chapter", args=[chapter.pk])
    title = (request.POST.get("title") or "").strip()[:60]
    if section and not title:
        title = section.title
    if not title:
        messages.error(request, "小节名称不能为空")
        return redirect(back)
    video_url = _clean_video_url(request.POST.get("video_url"))
    if video_url is None:
        messages.error(request, "视频讲解链接要以 http:// 或 https:// 开头")
        return redirect(back)
    upload_err = _video_upload_error(request.FILES.get("video_file"))
    if upload_err:
        messages.error(request, upload_err)
        return redirect(back)
    dup = Section.objects.filter(chapter=chapter, title=title)
    if section:
        dup = dup.exclude(pk=section.pk)
    if dup.exists():
        messages.error(request, f"这一章下面已经有同名小节「{title}」了")
        return redirect(back)
    sort_raw = (request.POST.get("sort") or "").strip()
    sort = int(sort_raw) if sort_raw.isdigit() else (section.sort if section else 0)
    fields = {
        "title": title,
        "content": (request.POST.get("content") or "").strip(),
        "exercises": _parse_exercises(request.POST.get("exercises")),
        "video_url": video_url,
        "sort": sort,
    }
    if section:
        for key, value in fields.items():
            setattr(section, key, value)
        section.save()
        _apply_video_upload(section, request)
        messages.success(request, f"小节「{title}」的知识内容已保存")
        return redirect("notebook:manage_section", pk=section.pk)
    section = Section.objects.create(chapter=chapter, **fields)
    _apply_video_upload(section, request)
    messages.success(request, f"已给「{chapter.title}」添加小节「{title}」")
    return redirect("notebook:manage_chapter", pk=chapter.pk)


@login_required
@manager_required
@require_POST
def manage_section_rename(request, pk):
    """双击小节名字改名（前端 fetch 调用，回 JSON）。"""
    section = get_object_or_404(Section.objects.select_related("chapter"), pk=pk)
    name = (request.POST.get("name") or "").strip()[:60]
    if not name:
        return JsonResponse({"ok": False, "error": "小节名称不能为空"}, status=400)
    dup = Section.objects.filter(chapter=section.chapter, title=name).exclude(pk=section.pk)
    if dup.exists():
        return JsonResponse({"ok": False, "error": f"这一章下面已经有同名小节「{name}」了"}, status=400)
    section.title = name
    section.save(update_fields=["title"])
    return JsonResponse({"ok": True, "name": section.title})


@login_required
@manager_required
@require_POST
def manage_section_delete(request, pk):
    """小节长条最左边的单个删除。"""
    section = get_object_or_404(Section, pk=pk)
    chapter_id = section.chapter_id
    title = section.title
    section.delete()
    messages.success(request, f"小节「{title}」已删除")
    return redirect("notebook:manage_chapter", pk=chapter_id)


@login_required
@manager_required
@require_POST
def manage_sections_clear(request, pk):
    """章节页左上角「删除所有创建的」：清掉这一章下的全部小节。"""
    chapter = get_object_or_404(Chapter, pk=pk)
    count = chapter.sections.count()
    chapter.sections.all().delete()
    tail = f"（共 {count} 节）" if count else ""
    messages.success(request, f"已删除「{chapter.title}」下创建的全部小节{tail}")
    return redirect("notebook:manage_chapter", pk=chapter.pk)


# ---------------------------------------------------------------- 轻量 JSON 接口（自测用）
@login_required
def quick_stats(request):
    return JsonResponse(user_stats(request.user))
