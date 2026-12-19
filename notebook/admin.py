"""后台管理配置：管理员在 /admin/ 中维护科目、知识点、错题与错题卷。"""

from django.contrib import admin
from django.utils.html import format_html

from .models import (
    Chapter,
    ClassMember,
    Classroom,
    ClassShare,
    GradeNode,
    KnowledgeTag,
    Mistake,
    Paper,
    Profile,
    Section,
    Subject,
    VersionNode,
)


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


@admin.register(Chapter)
class ChapterAdmin(admin.ModelAdmin):
    """教材章节：讲解一段一行，习题用 JSON 数组维护；小节可在此页内直接补。"""

    list_display = ("title", "subject", "version", "grade", "section_count", "exercise_count", "sort")
    list_filter = ("subject", "version", "grade")
    search_fields = ("title", "summary", "content")
    list_editable = ("sort",)
    inlines = []  # 在下方 register 小节内联后再补
    fieldsets = (
        ("基本信息", {"fields": ("subject", "version", "grade", "title", "summary", "sort")}),
        ("整章讲解", {"fields": ("content",), "description": "一行一个知识点；拆了小节之后，这一栏可只写章节总述"}),
        (
            "整章习题",
            {
                "fields": ("exercises",),
                "description": 'JSON 数组，例如 [{"q": "题干", "answer": "答案", "analysis": "解析"}]',
            },
        ),
    )

    @admin.display(description="小节数")
    def section_count(self, obj):
        return obj.section_count

    @admin.display(description="习题数")
    def exercise_count(self, obj):
        return obj.exercise_count


class SectionInline(admin.StackedInline):
    model = Section
    extra = 0
    fields = ("sort", "title", "content", "exercises")


ChapterAdmin.inlines = [SectionInline]


@admin.register(Section)
class SectionAdmin(admin.ModelAdmin):
    list_display = ("title", "chapter", "exercise_count", "sort")
    list_filter = ("chapter__subject", "chapter__version", "chapter__grade")
    search_fields = ("title", "content")
    list_editable = ("sort",)

    @admin.display(description="习题数")
    def exercise_count(self, obj):
        return obj.exercise_count


@admin.register(GradeNode)
class GradeNodeAdmin(admin.ModelAdmin):
    list_display = ("subject", "grade", "created_at")
    list_filter = ("subject", "grade")
    search_fields = ("grade",)


@admin.register(VersionNode)
class VersionNodeAdmin(admin.ModelAdmin):
    list_display = ("grade_node", "version", "created_at")
    list_filter = ("version", "grade_node__subject")
    search_fields = ("version",)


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


@admin.register(Classroom)
class ClassroomAdmin(admin.ModelAdmin):
    list_display = ("name", "subject_name", "school", "teacher_name", "invite_code", "owner", "created_at")
    list_filter = ("subject_name",)
    search_fields = ("name", "subject_name", "school", "teacher_name", "invite_code")


@admin.register(ClassMember)
class ClassMemberAdmin(admin.ModelAdmin):
    list_display = ("classroom", "student", "joined_at")
    search_fields = ("classroom__name", "student__username")


@admin.register(ClassShare)
class ClassShareAdmin(admin.ModelAdmin):
    list_display = ("classroom", "document", "created_at")
    search_fields = ("classroom__name", "document__title")
