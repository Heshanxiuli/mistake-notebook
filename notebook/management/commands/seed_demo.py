"""初始化演示数据：科目、来源标签、两个角色账号、示例错题与试卷。

用法：
    python manage.py seed_demo          # 不存在才创建
    python manage.py seed_demo --reset  # 先清空错题/试卷再重建
"""

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction

from notebook.models import GRADE_CHOICES, KnowledgeTag, Mistake, Paper, Profile, Subject

SUBJECTS = [
    # 小学通用三科
    ("语文", "📖", "#A78BFA", 1, "common"),
    ("数学", "📐", "#8B5CF6", 2, "common"),
    ("英语", "🔤", "#7C3AED", 3, "common"),
    # 初高中再加的科目（对应原型批注：初中高中语数英物化生政史地）
    ("物理", "🧲", "#A78BFA", 4, "senior"),
    ("化学", "🧪", "#8B5CF6", 5, "senior"),
    ("生物", "🧬", "#A78BFA", 6, "senior"),
    ("政治", "📜", "#8B5CF6", 7, "senior"),
    ("历史", "🏛️", "#A78BFA", 8, "senior"),
    ("地理", "🌏", "#8B5CF6", 9, "senior"),
]

# 原型「来源」标签：练习 / 课外辅导 / 学校作业
SOURCES = ["练习", "课外辅导", "学校作业"]

MISTAKES = [
    {
        "subject": "数学",
        "title": "一根绳子剪去 1/4 后还剩 9 米，原长多少米",
        "stem": "一根绳子剪去全长的 1/4 后还剩 9 米，这根绳子原来长多少米？",
        "answer": "12 米",
        "analysis": "剩下的 9 米对应全长的 3/4，单位「1」是全长，用除法：9 ÷ (1 - 1/4) = 12 米。",
        "source": ["学校作业"],
        "difficulty": 3,
        "wrong_count": 2,
        "status": "error",
    },
    {
        "subject": "数学",
        "title": "半圆周长忘记加直径",
        "stem": "一个半圆的半径是 4 厘米，它的周长是多少厘米？（π 取 3.14）",
        "answer": "20.56 厘米",
        "analysis": "半圆周长 = πr + 2r = 3.14×4 + 8 = 20.56 厘米。只算了弧长，漏了直径那一条直边。",
        "source": ["练习"],
        "difficulty": 4,
        "wrong_count": 3,
        "status": "vague",
    },
    {
        "subject": "数学",
        "title": "比的化简结果写成小数",
        "stem": "把 0.6 : 1.5 化成最简整数比，并求比值。",
        "answer": "最简整数比 2:5，比值 0.4（或 2/5）",
        "analysis": "先同乘 10 变成 6:15，再同除 3 得 2:5。比值是一个数，不能写成比的形式。",
        "source": ["课外辅导"],
        "difficulty": 2,
        "wrong_count": 1,
        "status": "known",
    },
    {
        "subject": "数学",
        "title": "百分数应用题：降价再涨价",
        "stem": "一件商品先降价 10%，再涨价 10%，现价与原价相比是涨了还是降了？",
        "answer": "降了，现价是原价的 99%",
        "analysis": "两次的「1」不同：0.9 × 1.1 = 0.99，所以比原价低 1%。",
        "source": ["学校作业"],
        "difficulty": 5,
        "wrong_count": 2,
        "status": "error",
    },
    {
        "subject": "语文",
        "title": "「通过这次活动，使我明白了……」病句",
        "stem": "修改病句：通过这次社会实践活动，使我明白了合作的重要性。",
        "answer": "删去「通过」或删去「使」。",
        "analysis": "「通过……使……」连用导致句子缺少主语。去掉「通过」后「这次社会实践活动」作主语。",
        "source": ["练习"],
        "difficulty": 2,
        "wrong_count": 2,
        "status": "error",
    },
    {
        "subject": "语文",
        "title": "《西江月·夜行黄沙道中》默写错字",
        "stem": "默写：稻花香里说丰年，__________。",
        "answer": "听取蛙声一片",
        "analysis": "「蛙」是虫字旁，不是「娃」；「听取」不是「听起」。",
        "source": ["练习"],
        "difficulty": 2,
        "wrong_count": 1,
        "status": "known",
    },
    {
        "subject": "语文",
        "title": "概括段落大意抓不住中心",
        "stem": "阅读《草原》第二自然段，用一句话概括段意。",
        "answer": "写草原上的迎客场面，表现蒙古族同胞的热情好客。",
        "analysis": "段意 = 写了什么 + 表现了什么。只写「迎接客人」不完整，要补上情感/中心。",
        "source": ["课外辅导"],
        "difficulty": 4,
        "wrong_count": 1,
        "status": "vague",
    },
    {
        "subject": "英语",
        "title": "第三人称单数动词变形",
        "stem": "My sister often ______ (go) to school by bike.",
        "answer": "goes",
        "analysis": "主语 My sister 是第三人称单数，一般现在时动词加 -es（go → goes）。",
        "source": ["学校作业"],
        "difficulty": 2,
        "wrong_count": 2,
        "status": "vague",
    },
    {
        "subject": "英语",
        "title": "restaurant 拼写总错",
        "stem": "根据中文写单词：餐馆 __________",
        "answer": "restaurant",
        "analysis": "拆成 res-tau-rant 三段记，中间是 au 不是 ua，末尾是 ant 不是 ent。",
        "source": ["练习"],
        "difficulty": 3,
        "wrong_count": 4,
        "status": "error",
    },
    {
        "subject": "英语",
        "title": "完形填空：上下文时态没对齐",
        "stem": "Last weekend I ______ (visit) my grandparents and we had dinner together.",
        "answer": "visited",
        "analysis": "Last weekend 是过去时间标志，整段是过去时，had 也是过去式，前后要一致。",
        "source": ["课外辅导"],
        "difficulty": 3,
        "wrong_count": 1,
        "status": "vague",
    },
]


class Command(BaseCommand):
    help = "初始化演示数据（科目 / 来源标签 / 账号 / 错题 / 试卷）"

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="先删除已有错题与试卷")

    @transaction.atomic
    def handle(self, *args, **options):
        if options["reset"]:
            Paper.objects.all().delete()
            Mistake.objects.all().delete()
            # 清掉早期版本留下的科目 / 标签（如「科学」和知识点标签）
            Subject.objects.exclude(name__in=[s[0] for s in SUBJECTS]).delete()
            KnowledgeTag.objects.exclude(name__in=SOURCES).delete()
            self.stdout.write("已清空错题与试卷")

        subjects = {}
        for name, icon, color, sort, stage in SUBJECTS:
            obj, _ = Subject.objects.update_or_create(
                name=name,
                defaults={"icon": icon, "color": color, "sort": sort, "stage": stage},
            )
            subjects[name] = obj

        tags = {}
        for name in SOURCES:
            tag, _ = KnowledgeTag.objects.get_or_create(name=name, subject=None)
            tags[name] = tag

        # 管理员
        admin, created = User.objects.get_or_create(
            username="admin",
            defaults={"is_staff": True, "is_superuser": True, "email": "admin@example.com"},
        )
        if created:
            admin.set_password("admin123456")
            admin.save()
        profile, _ = Profile.objects.get_or_create(user=admin)
        profile.role = "admin"
        profile.nickname = "何老师"
        profile.school = "重庆三峡科技大学附属中学"
        profile.grade = "六年级上学期"
        profile.save()

        # 学生
        student, created = User.objects.get_or_create(username="student")
        if created:
            student.set_password("student123456")
            student.save()
        sprofile, _ = Profile.objects.get_or_create(user=student)
        sprofile.role = "student"
        sprofile.nickname = "小何"
        sprofile.school = "实验小学"
        sprofile.grade = "六年级上学期" if "六年级上学期" in dict(GRADE_CHOICES) else "六年级下学期"
        sprofile.save()

        if not Mistake.objects.filter(owner=student).exists():
            for item in MISTAKES:
                data = dict(item)
                source_names = data.pop("source")
                subject = subjects[data.pop("subject")]
                data.setdefault("grade", sprofile.grade)
                mistake = Mistake.objects.create(owner=student, subject=subject, **data)
                mistake.tags.set([tags[n] for n in source_names])
            self.stdout.write(f"已创建 {len(MISTAKES)} 道示例错题")

        # 示例试卷（标题按原型「日期_第几套」的命名习惯）
        if not Paper.objects.filter(owner=student).exists():
            math = Mistake.objects.filter(owner=student, subject=subjects["数学"])
            paper = Paper.objects.create(
                owner=student,
                title="2026-12-09_第一套",
                subject=subjects["数学"],
                note="数学错题重练：分数与圆",
            )
            paper.mistakes.set(math)
            Paper.objects.create(
                owner=student,
                title="2026-12-04_第二套",
                subject=subjects["语文"],
                note="语文病句与默写",
            ).mistakes.set(Mistake.objects.filter(owner=student, subject=subjects["语文"]))
            self.stdout.write("已创建 2 份示例试卷")

        self.stdout.write(
            self.style.SUCCESS("演示数据准备完成：admin/admin123456、student/student123456")
        )
