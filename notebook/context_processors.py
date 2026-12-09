"""全局模板上下文：科目列表、当前用户档案。"""

from .models import Subject


def global_context(request):
    ctx = {"nav_subjects": Subject.objects.all()}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        ctx["profile"] = getattr(user, "profile", None)
    return ctx
