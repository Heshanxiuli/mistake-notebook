"""全局模板上下文：科目列表、当前用户档案、静态资源版本号。"""

import os

from django.conf import settings

from .models import Subject


def _static_stamp():
    """取 css/js 的最近修改时间，作为静态资源版本号，避免浏览器用旧缓存。"""
    stamp = 0
    for rel in ("static/css/app.css", "static/js/app.js"):
        try:
            stamp = max(stamp, int(os.path.getmtime(os.path.join(settings.BASE_DIR, rel))))
        except OSError:
            continue
    return stamp


def global_context(request):
    ctx = {"nav_subjects": Subject.objects.all(), "static_ver": _static_stamp()}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        ctx["profile"] = getattr(user, "profile", None)
    return ctx
