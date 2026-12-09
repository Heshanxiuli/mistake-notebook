"""把旧的掌握状态（待复习/复习中/已掌握）改成原型里的三档：略懂/已懂/易错。"""

from django.db import migrations

OLD_TO_NEW = {
    "new": "vague",
    "reviewing": "error",
    "mastered": "known",
}
NEW_TO_OLD = {
    "vague": "new",
    "error": "reviewing",
    "known": "mastered",
}


def forwards(apps, schema_editor):
    Mistake = apps.get_model("notebook", "Mistake")
    for old, new in OLD_TO_NEW.items():
        Mistake.objects.filter(status=old).update(status=new)


def backwards(apps, schema_editor):
    Mistake = apps.get_model("notebook", "Mistake")
    for new, old in NEW_TO_OLD.items():
        Mistake.objects.filter(status=new).update(status=old)


class Migration(migrations.Migration):
    dependencies = [("notebook", "0002_alter_knowledgetag_options_subject_stage_and_more")]

    operations = [migrations.RunPython(forwards, backwards)]
