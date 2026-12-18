"""路由表：页面路由 + REST API 路由。"""

from django.contrib.auth import views as auth_views
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views
from .api import MistakeViewSet, PaperViewSet, StatsAPIView, SubjectViewSet
from .forms import LoginForm

app_name = "notebook"

# DRF 路由：/api/subjects/、/api/mistakes/、/api/papers/
router = DefaultRouter()
router.register("subjects", SubjectViewSet, basename="api-subject")
router.register("mistakes", MistakeViewSet, basename="api-mistake")
router.register("papers", PaperViewSet, basename="api-paper")

urlpatterns = [
    # 首页
    path("", views.home, name="home"),
    path("grade/", views.grade_save, name="grade_save"),
    # 认证
    path(
        "login/",
        auth_views.LoginView.as_view(
            template_name="login.html",
            authentication_form=LoginForm,
            redirect_authenticated_user=True,
        ),
        name="login",
    ),
    path("logout/", views.logout_view, name="logout"),
    path("register/", views.register, name="register"),
    # 错题本：科目列表 → 错题打印（按日期） → 错题详情
    path("notebook/", views.notebook, name="notebook"),
    path(
        "notebook/<int:subject_id>/",
        views.subject_detail,
        name="subject_detail",
    ),
    path("mistakes/new/", views.mistake_create, name="mistake_create"),
    path("mistakes/new/capture/", views.mistake_capture, name="mistake_capture"),
    path(
        "mistakes/new/capture/upload/",
        views.mistake_capture_upload,
        name="mistake_capture_upload",
    ),
    path(
        "mistakes/new/crop/<str:key>/",
        views.mistake_crop_photo,
        name="mistake_crop_photo",
    ),
    path(
        "mistakes/new/crop/<str:key>/drop/",
        views.mistake_crop_drop,
        name="mistake_crop_drop",
    ),
    path(
        "mistakes/new/enhance/<str:key>/",
        views.mistake_enhance,
        name="mistake_enhance",
    ),
    path(
        "mistakes/new/enhance/<str:key>/hd/",
        views.mistake_enhance_hd,
        name="mistake_enhance_hd",
    ),
    path("mistakes/new/ai-answer/", views.mistake_ai_answer, name="mistake_ai_answer"),
    path("mistakes/<int:pk>/", views.mistake_detail, name="mistake_detail"),
    path("mistakes/<int:pk>/delete/", views.mistake_delete, name="mistake_delete"),
    path("tags/add/", views.tag_add, name="tag_add"),
    path("tags/<int:pk>/delete/", views.tag_delete, name="tag_delete"),
    path("tags/<int:pk>/rename/", views.tag_rename, name="tag_rename"),
    # 各科资料（教材章节）
    path("library/<int:subject_id>/", views.library, name="library"),
    path("library/chapter/<int:pk>/", views.chapter_detail, name="chapter"),
    path("library/section/<int:pk>/", views.section_detail, name="section"),
    # 文档（试卷）与打印预览
    path("documents/", views.documents, name="documents"),
    path("documents/folders/add/", views.folder_create, name="folder_create"),
    path("documents/folders/<int:pk>/", views.folder_detail, name="folder_detail"),
    path("documents/folders/<int:pk>/delete/", views.folder_delete, name="folder_delete"),
    path("documents/folders/<int:pk>/clear/", views.folder_clear, name="folder_clear"),
    path("documents/folders/<int:pk>/rename/", views.folder_rename, name="folder_rename"),
    path("documents/<int:pk>/file/", views.document_download, name="document_download"),
    path("documents/<int:pk>/inline/", views.document_inline, name="document_inline"),
    path("documents/<int:pk>/view/", views.document_view, name="document_view"),
    path("documents/<int:pk>/pages/<int:page>/", views.document_page, name="document_page"),
    path("documents/<int:pk>/save/", views.document_save, name="document_save"),
    path("documents/<int:pk>/delete/", views.document_delete, name="document_delete"),
    path("documents/<int:pk>/rename/", views.document_rename, name="document_rename"),
    path(
        "documents/<int:pk>/share-class/",
        views.document_share_class,
        name="document_share_class",
    ),
    path("papers/create/", views.paper_create, name="paper_create"),
    path("papers/<int:pk>/print/", views.paper_print, name="paper_print"),
    path("papers/<int:pk>/download/", views.paper_download, name="paper_download"),
    path("papers/<int:pk>/export/", views.paper_export, name="paper_export"),
    path("papers/<int:pk>/delete/", views.paper_delete, name="paper_delete"),
    path("papers/<int:pk>/rename/", views.paper_rename, name="paper_rename"),
    path("papers/<int:pk>/layout/", views.paper_layout, name="paper_layout"),
    path("papers/<int:pk>/answers/", views.paper_answers, name="paper_answers"),
    path(
        "papers/<int:pk>/group/add/",
        views.paper_group_add,
        name="paper_group_add",
    ),
    path(
        "papers/<int:pk>/exported/<int:doc_id>/",
        views.paper_exported,
        name="paper_exported",
    ),
    # 我的
    path("mine/", views.mine, name="mine"),
    path("mine/edit/", views.profile_edit, name="profile_edit"),
    path("mine/traces/", views.doc_traces, name="doc_traces"),
    path("classes/join/", views.join_class, name="join_class"),
    path("about/", views.about, name="about"),
    path("about/changelog/", views.changelog, name="changelog"),
    path("contact/", views.contact, name="contact"),
    path("feedback/", views.feedback, name="feedback"),
    # 管理端
    path("manage/", views.manage_dashboard, name="manage"),
    # 管理后台 5 个板块详情页：一板块一页，列表页再点进具体对象
    path("manage/users/", views.manage_users, name="manage_users"),
    path("manage/library/", views.manage_library, name="manage_library"),
    path("manage/library/<int:pk>/", views.manage_subject, name="manage_subject"),
    path("manage/records/", views.manage_records, name="manage_records"),
    path("manage/records/<int:pk>/", views.manage_record_user, name="manage_record_user"),
    path("manage/papers/", views.manage_papers, name="manage_papers"),
    path("manage/papers/<int:pk>/", views.manage_paper_user, name="manage_paper_user"),
    path("manage/usage/", views.manage_usage, name="manage_usage"),
    path("manage/classes/", views.manage_classes, name="manage_classes"),
    path("manage/classes/new/", views.manage_class_create, name="manage_class_create"),
    path("manage/subjects/save/", views.manage_subject_save, name="manage_subject_save"),
    path(
        "manage/subjects/<int:pk>/delete/",
        views.manage_subject_delete,
        name="manage_subject_delete",
    ),
    path("manage/users/<int:pk>/role/", views.manage_user_role, name="manage_user_role"),
    # 管理后台 5 个板块的增删改：用户 / 章节资料 / 小节资料
    path("manage/users/add/", views.manage_user_add, name="manage_user_add"),
    path("manage/users/<int:pk>/edit/", views.manage_user_edit, name="manage_user_edit"),
    path("manage/users/<int:pk>/delete/", views.manage_user_delete, name="manage_user_delete"),
    path("manage/chapters/save/", views.manage_chapter_save, name="manage_chapter_save"),
    path(
        "manage/chapters/<int:pk>/delete/",
        views.manage_chapter_delete,
        name="manage_chapter_delete",
    ),
    path("manage/sections/save/", views.manage_section_save, name="manage_section_save"),
    path(
        "manage/sections/<int:pk>/delete/",
        views.manage_section_delete,
        name="manage_section_delete",
    ),
    # 轻量统计接口
    path("api/quick-stats/", views.quick_stats, name="api-quick-stats"),
    # REST API
    path("api/stats/", StatsAPIView.as_view(), name="api-stats"),
    path("api/", include(router.urls)),
]
