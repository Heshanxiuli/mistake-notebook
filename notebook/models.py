"""数据模型：科目、知识点、错题、错题卷、用户档案。

关系设计：
    用户(1) —— (n) 错题          一对多（Mistake.owner）
    科目(1) —— (n) 错题          一对多（Mistake.subject）
    科目(1) —— (n) 知识点        一对多（KnowledgeTag.subject）
    错题(n) —— (n) 知识点        多对多（Mistake.tags）
    错题卷(n) —— (n) 错题        多对多（Paper.mistakes）
"""

from django.conf import settings
from django.db import models
from django.urls import reverse

# 原型批注：年级覆盖小学一年级到六年级、初一到初三、高一到高二，学期只有上/下
_GRADE_NAMES = [
    "一年级",
    "二年级",
    "三年级",
    "四年级",
    "五年级",
    "六年级",
    "初一",
    "初二",
    "初三",
    "高一",
    "高二",
]
GRADE_CHOICES = [(f"{g}{s}", f"{g}{s}") for g in _GRADE_NAMES for s in ("上学期", "下学期")]

PRIMARY_GRADES = {"一年级", "二年级", "三年级", "四年级", "五年级", "六年级"}


def grade_stage(grade):
    """返回学段：primary（小学）或 senior（初中/高中）。"""
    if not grade:
        return "primary"
    head = grade.replace("上学期", "").replace("下学期", "")
    return "primary" if head in PRIMARY_GRADES else "senior"

STATUS_CHOICES = [
    ("vague", "略懂"),
    ("known", "已懂"),
    ("error", "易错"),
]

DIFFICULTY_CHOICES = [
    (1, "★ 很基础"),
    (2, "★★ 较基础"),
    (3, "★★★ 中等"),
    (4, "★★★★ 较难"),
    (5, "★★★★★ 压轴"),
]

ROLE_CHOICES = [
    ("student", "学生用户"),
    ("admin", "管理员"),
]

GENDER_CHOICES = [
    ("男", "男"),
    ("女", "女"),
]

# 教材版本：右上角下拉可切换，默认人教版
VERSION_CHOICES = [
    ("renjiao", "人教版"),
    ("beishida", "北师大版"),
    ("sujiao", "苏教版"),
    ("tongbian", "统编版"),
    ("waiyan", "外研版"),
    ("yilin", "译林版"),
]


class Subject(models.Model):
    """科目：语文、数学、英语……错题按科目归档的第一层分类。"""

    name = models.CharField("科目名称", max_length=20, unique=True)
    color = models.CharField("主题色", max_length=7, default="#A78BFA")
    icon = models.CharField("图标", max_length=8, default="📘")
    sort = models.PositiveSmallIntegerField("排序", default=0)
    # 小学只考语数英；初高中再加物化生政史地（对应原型批注②）
    stage = models.CharField(
        "适用学段",
        max_length=10,
        choices=[("common", "小学/初高中通用"), ("senior", "仅初高中")],
        default="common",
    )

    class Meta:
        verbose_name = "科目"
        verbose_name_plural = "科目"
        ordering = ["sort", "id"]

    def __str__(self):
        return self.name

    @property
    def mistake_count(self):
        return self.mistakes.count()


class KnowledgeTag(models.Model):
    """来源标签：练习 / 课外辅导 / 学校作业……与错题多对多，可自定义添加。"""

    name = models.CharField("标签名称", max_length=30)
    subject = models.ForeignKey(
        Subject,
        verbose_name="所属科目",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tags",
    )

    class Meta:
        verbose_name = "来源标签"
        verbose_name_plural = "来源标签"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["name", "subject"], name="uniq_tag_per_subject"),
        ]

    def __str__(self):
        return self.name


class Mistake(models.Model):
    """一条错题：题干、图片、答案、解析、错误次数与掌握状态。"""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="录入人",
        on_delete=models.CASCADE,
        related_name="mistakes",
    )
    subject = models.ForeignKey(
        Subject,
        verbose_name="科目",
        on_delete=models.PROTECT,
        related_name="mistakes",
    )
    tags = models.ManyToManyField(
        KnowledgeTag,
        verbose_name="来源标签",
        blank=True,
        related_name="mistakes",
    )
    title = models.CharField("题干摘要", max_length=80)
    stem = models.TextField("完整题干")
    answer = models.TextField("参考答案", blank=True)
    analysis = models.TextField("解析", blank=True)
    image = models.ImageField("题目图片", upload_to="mistakes/%Y/%m/", blank=True, null=True)
    grade = models.CharField("年级", max_length=20, choices=GRADE_CHOICES, default="六年级上学期")
    difficulty = models.PositiveSmallIntegerField("难度", choices=DIFFICULTY_CHOICES, default=3)
    wrong_count = models.PositiveSmallIntegerField("错误次数", default=1)
    status = models.CharField("掌握程度", max_length=12, choices=STATUS_CHOICES, default="vague")
    source = models.CharField("题目来源", max_length=50, blank=True, help_text="如：第三单元测试卷")
    from_library = models.BooleanField(
        "来自资料练习",
        default=False,
        help_text="从各科资料的章/节练习点「加入错题」进来时为真，拍照/手写录入为假",
    )
    created_at = models.DateTimeField("录入时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "错题"
        verbose_name_plural = "错题"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["owner", "status"]),
            models.Index(fields=["subject", "-created_at"]),
        ]

    def __str__(self):
        return f"[{self.subject}] {self.title}"

    def get_absolute_url(self):
        return reverse("notebook:mistake_detail", args=[self.pk])

    @property
    def status_color(self):
        return {"vague": "#F2A93B", "known": "#2FA97A", "error": "#F0663F"}.get(self.status, "#A78BFA")

    @property
    def has_text_stem(self):
        """题干预填过文字（手打或 OCR 认出来的）。

        这种题照片上的字已经在题干里了，卷子上只排文字，不再把整张照片贴一遍；
        照片里的表格、图形另外挂了补充图，照常排进去。
        """
        return bool((self.stem or "").strip())

    @property
    def stars(self):
        """难度星级，如 ★★★。"""
        return "★" * self.difficulty

    @property
    def short_stem(self):
        text = self.stem.strip().replace("\n", " ")
        return text if len(text) <= 60 else text[:60] + "……"


class MistakeShot(models.Model):
    """题干里补的表格 / 图形截图。

    OCR 只认得出文字，表格和几何图形认不出来，录题时可以再拍几张挂在这道题下面，
    打印和导出时跟原图一起排进去。
    """

    mistake = models.ForeignKey(
        Mistake,
        verbose_name="所属错题",
        on_delete=models.CASCADE,
        related_name="shots",
    )
    image = models.ImageField("补充图片", upload_to="mistakes/%Y/%m/")
    sort = models.PositiveSmallIntegerField("顺序", default=0)
    created_at = models.DateTimeField("添加时间", auto_now_add=True)

    class Meta:
        verbose_name = "题干补充图"
        verbose_name_plural = "题干补充图"
        ordering = ["sort", "id"]

    def __str__(self):
        return f"{self.mistake_id} 的第 {self.sort + 1} 张补充图"


class Chapter(models.Model):
    """教材章节：按「科目 + 教材版本 + 年级」分层，含知识点讲解与随堂习题。

    数据来源可以是老师录入，也可以由管理端在 /admin/ 里补；
    exercises 用 JSON 存，结构：[{"q": 题干, "answer": 答案, "analysis": 解析}, ...]
    """

    subject = models.ForeignKey(
        Subject,
        verbose_name="科目",
        on_delete=models.CASCADE,
        related_name="chapters",
    )
    version = models.CharField("教材版本", max_length=12, choices=VERSION_CHOICES, default="renjiao")
    grade = models.CharField("年级", max_length=20, choices=GRADE_CHOICES, default="六年级上学期")
    title = models.CharField("章节名称", max_length=60)
    summary = models.CharField("章节简介", max_length=120, blank=True)
    content = models.TextField("知识点讲解", help_text="一段一行，空行分段")
    exercises = models.JSONField("随堂习题", default=list, blank=True)
    sort = models.PositiveSmallIntegerField("排序", default=0)
    # 视频讲解：管理员可以填一个视频链接（B 站 / 腾讯视频 / 优酷 / YouTube / 直链 mp4 都行），
    # 也可以直接上传本地视频文件（存在站内、离线也能看，两个都有时优先播上传的文件）。
    # 学生端在「章节总览」里出现视频讲解卡片，点开在应用内的播放页里直接看。
    video_url = models.CharField("视频讲解链接", max_length=300, blank=True)
    video_file = models.FileField(
        "上传的视频", upload_to="videos/chapters/", blank=True, max_length=300
    )

    class Meta:
        verbose_name = "教材章节"
        verbose_name_plural = "教材章节"
        ordering = ["sort", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["subject", "version", "grade", "title"], name="uniq_chapter_per_version"
            )
        ]

    def __str__(self):
        return f"{self.get_version_display()} · {self.subject} · {self.title}"

    @property
    def paragraphs(self):
        """把讲解按空行/换行切成段落，模板里直接循环。"""
        raw = (self.content or "").replace("\r\n", "\n")
        blocks = [p.strip() for p in raw.split("\n") if p.strip()]
        return blocks

    @property
    def exercise_count(self):
        return len(self.exercises or [])

    @property
    def section_count(self):
        return self.sections.count()


class Section(models.Model):
    """章下小节（如 1.1 分数乘整数的意义）。

    资料页的层级是「章 → 节 → 讲解 + 随堂练习」，
    节没有单独建表前只能整章一段讲解，拆开之后可以按小节点进去看。
    """

    chapter = models.ForeignKey(
        Chapter,
        verbose_name="所属章节",
        on_delete=models.CASCADE,
        related_name="sections",
    )
    title = models.CharField("小节名称", max_length=60)
    content = models.TextField("讲解内容", help_text="一行一段，模板里自动编号")
    exercises = models.JSONField("随堂练习", default=list, blank=True)
    sort = models.PositiveSmallIntegerField("排序", default=0)
    # 链接或上传视频文件都行；学生端小节页「相关资料」里给视频讲解卡片，点开在应用内播放；
    # 优先顺序：小节上传的文件 → 小节链接 → 本章上传的文件 → 本章链接
    video_url = models.CharField("视频讲解链接", max_length=300, blank=True)
    video_file = models.FileField(
        "上传的视频", upload_to="videos/sections/", blank=True, max_length=300
    )

    class Meta:
        verbose_name = "教材小节"
        verbose_name_plural = "教材小节"
        ordering = ["sort", "id"]
        constraints = [
            models.UniqueConstraint(fields=["chapter", "title"], name="uniq_section_per_chapter")
        ]

    def __str__(self):
        return f"{self.chapter.title} · {self.title}"

    @property
    def paragraphs(self):
        raw = (self.content or "").replace("\r\n", "\n")
        return [p.strip() for p in raw.split("\n") if p.strip()]

    @property
    def exercise_count(self):
        return len(self.exercises or [])


class GradeNode(models.Model):
    """资料录入里手动建出来的年级：还没往里加章节时，也在年级列表里占一行。

    章节本身还是按「科目 + 年级 + 版本」的字符串归档，这张表只记「这个年级建过」，
    方便管理员先建年级、再一层层往里加版本和章节。
    """

    subject = models.ForeignKey(
        Subject,
        verbose_name="科目",
        on_delete=models.CASCADE,
        related_name="grade_nodes",
    )
    grade = models.CharField("年级", max_length=20, choices=GRADE_CHOICES)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "资料年级"
        verbose_name_plural = "资料年级"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["subject", "grade"], name="uniq_grade_node_per_subject")
        ]

    def __str__(self):
        return f"{self.subject} · {self.grade}"


class VersionNode(models.Model):
    """年级下手动建出来的教材版本。人教版是默认版本，每个年级都自带，不用建。"""

    grade_node = models.ForeignKey(
        GradeNode,
        verbose_name="所属年级",
        on_delete=models.CASCADE,
        related_name="version_nodes",
    )
    version = models.CharField("教材版本", max_length=12, choices=VERSION_CHOICES, default="renjiao")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "资料版本"
        verbose_name_plural = "资料版本"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["grade_node", "version"], name="uniq_version_node_per_grade"
            )
        ]

    def __str__(self):
        return f"{self.grade_node} · {self.get_version_display()}"


class Paper(models.Model):
    """错题卷：把若干错题「试卷重组」成一张可打印/导出的卷子。"""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="创建人",
        on_delete=models.CASCADE,
        related_name="papers",
    )
    title = models.CharField("试卷名称", max_length=60)
    grade = models.CharField("年级", max_length=20, choices=GRADE_CHOICES, default="六年级上学期")
    subject = models.ForeignKey(
        Subject,
        verbose_name="科目",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="papers",
    )
    note = models.CharField("备注", max_length=120, blank=True)
    mistakes = models.ManyToManyField(
        Mistake,
        verbose_name="包含错题",
        blank=True,
        related_name="papers",
    )
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    export_count = models.PositiveIntegerField("导出次数", default=0)
    # 手工排过的分组版式：{"mode": "tag", "groups": [{"name": "...", "ids": [1, 2]}]}
    group_layout = models.JSONField("分组版式", default=dict, blank=True)
    # 「生成答案」选了什么：none=不带答案（默认）、ai=全部系统生成、custom=有自己写的就用自己写的
    answer_mode = models.CharField(
        "答案方式",
        max_length=8,
        choices=[("none", "不带答案"), ("ai", "系统 AI 生成"), ("custom", "自定义生成")],
        default="none",
    )
    # 生成结果缓存：{"<mistake_id>": {"answer": "...", "analysis": "...", "source": "ai|user"}}
    answers = models.JSONField("答案缓存", default=dict, blank=True)

    class Meta:
        verbose_name = "错题卷"
        verbose_name_plural = "错题卷"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("notebook:paper_print", args=[self.pk])

    @property
    def total_difficulty(self):
        return sum(m.difficulty for m in self.mistakes.all())


class Folder(models.Model):
    """文档页里的文件夹：默认文件夹 + 用户自建的文件夹。"""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="所属用户",
        on_delete=models.CASCADE,
        related_name="folders",
    )
    name = models.CharField("文件夹名称", max_length=30)
    is_default = models.BooleanField("默认文件夹", default=False)
    is_paper = models.BooleanField("试题卷文件夹", default=False)
    is_shared = models.BooleanField("教师分享文件夹", default=False)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "文档文件夹"
        verbose_name_plural = "文档文件夹"
        ordering = ["-is_default", "-is_paper", "-is_shared", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="uniq_folder_per_user")
        ]

    def __str__(self):
        return self.name


class Document(models.Model):
    """导出到「文档」页的成品文件：Word / PDF / 纯文本。"""

    FORMAT_CHOICES = [
        ("word", "Word"),
        ("pdf", "PDF"),
        ("txt", "纯文本"),
    ]

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="所属用户",
        on_delete=models.CASCADE,
        related_name="documents",
    )
    folder = models.ForeignKey(
        Folder,
        verbose_name="所在文件夹",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="documents",
    )
    paper = models.ForeignKey(
        Paper,
        verbose_name="来源试卷",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="documents",
    )
    title = models.CharField("文件名", max_length=80)
    grade = models.CharField("年级", max_length=20, choices=GRADE_CHOICES, default="六年级上学期")
    fmt = models.CharField("格式", max_length=8, choices=FORMAT_CHOICES, default="word")
    file = models.FileField("文件", upload_to="documents/%Y/%m/")
    size_bytes = models.PositiveIntegerField("文件大小", default=0)
    share_source = models.ForeignKey(
        "ClassShare",
        verbose_name="来源班级转发",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="delivered_documents",
    )
    created_at = models.DateTimeField("导出时间", auto_now_add=True)

    class Meta:
        verbose_name = "文档"
        verbose_name_plural = "文档"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    @property
    def size_text(self):
        size = self.size_bytes or 0
        if size >= 1024 * 1024:
            return f"{size / 1024 / 1024:.1f} MB"
        if size >= 1024:
            return f"{size / 1024:.0f} KB"
        return f"{size} B"


class DocTrace(models.Model):
    """文档轨迹：每次生成试卷、每次下载文件都留一条记录，形成可查的备份台账。"""

    KIND_CHOICES = [
        ("paper", "试卷生成"),
        ("download", "文件下载"),
    ]

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="所属用户",
        on_delete=models.CASCADE,
        related_name="doc_traces",
    )
    kind = models.CharField("类型", max_length=10, choices=KIND_CHOICES)
    title = models.CharField("名称", max_length=80)
    grade = models.CharField("年级", max_length=20, choices=GRADE_CHOICES, default="六年级上学期")
    subject = models.CharField("科目", max_length=20, blank=True)
    fmt = models.CharField("格式", max_length=8, blank=True)
    size_bytes = models.PositiveIntegerField("文件大小", default=0)
    detail = models.CharField("补充说明", max_length=120, blank=True)
    paper = models.ForeignKey(
        Paper,
        verbose_name="关联试卷",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="traces",
    )
    document = models.ForeignKey(
        Document,
        verbose_name="关联文档",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="traces",
    )
    created_at = models.DateTimeField("记录时间", auto_now_add=True)

    class Meta:
        verbose_name = "文档轨迹"
        verbose_name_plural = "文档轨迹"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} · {self.title}"

    @property
    def size_text(self):
        size = self.size_bytes or 0
        if size >= 1024 * 1024:
            return f"{size / 1024 / 1024:.1f} MB"
        if size >= 1024:
            return f"{size / 1024:.0f} KB"
        return f"{size} B" if size else ""


class Profile(models.Model):
    """扩展用户档案：区分「学生用户」与「管理员」两种角色。"""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name="用户",
        on_delete=models.CASCADE,
        related_name="profile",
    )
    role = models.CharField("角色", max_length=10, choices=ROLE_CHOICES, default="student")
    nickname = models.CharField("昵称", max_length=30, blank=True)
    school = models.CharField("学校", max_length=60, blank=True)
    grade = models.CharField("默认年级", max_length=20, choices=GRADE_CHOICES, default="六年级上学期")
    avatar = models.ImageField("头像", upload_to="avatars/", blank=True, null=True)
    gender = models.CharField(
        "性别", max_length=4, choices=GENDER_CHOICES, blank=True, default=""
    )
    created_at = models.DateTimeField("注册时间", auto_now_add=True)

    class Meta:
        verbose_name = "用户档案"
        verbose_name_plural = "用户档案"

    def __str__(self):
        return f"{self.display_name}（{self.get_role_display()}）"

    @property
    def display_name(self):
        return self.nickname or self.user.username

    @property
    def is_manager(self):
        """超级管理员或角色为 admin 的用户进入管理端。"""
        return self.role == "admin" or self.user.is_superuser


class Classroom(models.Model):
    """教师（管理员）创建的班级：一个班级对应一个科目，学生凭邀请码加入。"""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="创建教师",
        on_delete=models.CASCADE,
        related_name="owned_classrooms",
    )
    subject_name = models.CharField("学科名字", max_length=20)
    school = models.CharField("所属学校", max_length=60)
    name = models.CharField("班级名字", max_length=60)
    teacher_name = models.CharField("教师名字", max_length=30)
    invite_code = models.CharField("邀请码", max_length=8, unique=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "班级"
        verbose_name_plural = "班级"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.name} · {self.subject_name}"


class ClassMember(models.Model):
    """学生加入班级的记录：一个学生可以加入多个班级。"""

    classroom = models.ForeignKey(
        Classroom,
        verbose_name="班级",
        on_delete=models.CASCADE,
        related_name="members",
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="学生",
        on_delete=models.CASCADE,
        related_name="class_memberships",
    )
    joined_at = models.DateTimeField("加入时间", auto_now_add=True)

    class Meta:
        verbose_name = "班级成员"
        verbose_name_plural = "班级成员"
        ordering = ["joined_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["classroom", "student"], name="uniq_class_member"
            )
        ]

    def __str__(self):
        return f"{self.classroom.name} · {self.student.username}"


class ClassShare(models.Model):
    """教师把一份文档转发到自己的班级；班级成员每人都收到一份副本。"""

    classroom = models.ForeignKey(
        Classroom,
        verbose_name="班级",
        on_delete=models.CASCADE,
        related_name="shares",
    )
    document = models.ForeignKey(
        Document,
        verbose_name="原文档",
        on_delete=models.CASCADE,
        related_name="class_shares",
    )
    created_at = models.DateTimeField("转发时间", auto_now_add=True)

    class Meta:
        verbose_name = "班级转发"
        verbose_name_plural = "班级转发"
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["classroom", "document"], name="uniq_class_share"
            )
        ]

    def __str__(self):
        return f"{self.classroom.name} ← {self.document.title}"
