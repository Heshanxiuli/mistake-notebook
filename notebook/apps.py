from django.apps import AppConfig


class NotebookConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "notebook"
    verbose_name = "错题整理与导出"

    def ready(self):
        from . import signals  # noqa: F401  注册信号
