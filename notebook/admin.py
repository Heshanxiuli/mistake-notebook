"""后台管理配置：管理员在 /admin/ 中维护科目、知识点、错题与错题卷。"""

from django.contrib import admin
from django.utils.html import format_html

from .models import KnowledgeTag, Mistake, Paper, Profile, Subject


@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ("name", "icon", "color", "sort", "mistake_count")
    list_editable = ("sort",)
    search_fields = ("name",)

    @admin.display(description="错题数")
    def mistake_count(self, obj):
        return obj.mistake_count


@admin.register(KnowledgeTag)
class KnowledgeTagAdmin(admin.ModelAdmin):
    list_display = ("name", "subject")
    list_filter = ("subject",)
    search_fields = ("name",)


@admin.register(Mistake)
class MistakeAdmin(admin.ModelAdmin):
    list_display = ("title", "subject", "owner", "grade", "difficulty", "wrong_count", "status", "created_at")
    list_filter = ("subject", "status", "grade", "difficulty")
    search_fields = ("title", "stem", "answer", "source")
    autocomplete_fields = ("owner",)
    filter_horizontal = ("tags",)
    date_hierarchy = "created_at"
    readonly_fields = ("created_at", "updated_at", "image_preview")

    @admin.display(description="图片预览")
    def image_preview(self, obj):
        if not obj.image:
            return "—"
        return format_html('<img src="{}" style="max-height:180px;border-radius:8px" />', obj.image.url)


@admin.register(Paper)
class PaperAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "subject", "mistake_total", "export_count", "created_at")
    list_filter = ("subject",)
    search_fields = ("title", "note")
    filter_horizontal = ("mistakes",)

    @admin.display(description="题目数")
    def mistake_total(self, obj):
        return obj.mistakes.count()


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("display_name", "user", "role", "school", "grade", "created_at")
    list_filter = ("role", "grade")
    search_fields = ("user__username", "nickname", "school")

    @admin.display(description="昵称")
    def display_name(self, obj):
        return obj.display_name
