"""自动化测试：覆盖登录注册、页面渲染、拍照录入、标签编辑、组卷导出、接口与权限。

运行：python manage.py test
"""

import base64
import json
import os
import re
import shutil
import tempfile
from datetime import timedelta
from unittest import mock
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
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
    Paper,
    Profile,
    Section,
    Subject,
    VersionNode,
)

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def make_png(width, height):
    """造一张指定尺寸的白底图，用来验导出时的缩放。"""
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (width, height), "#ffffff").save(buffer, format="PNG")
    return buffer.getvalue()


def data_url(raw, mime="image/png"):
    """把图片字节包成前端 canvas.toDataURL() 那种 dataURL。"""
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


class BaseSetUp(TestCase):
    def setUp(self):
        self.subject = Subject.objects.create(name="数学", color="#8B5CF6", icon="📐")
        self.english = Subject.objects.create(name="英语", color="#7C3AED", icon="🔤", sort=3)
        self.physics = Subject.objects.create(
            name="物理", color="#A78BFA", icon="🧲", sort=4, stage="senior"
        )
        self.tag = KnowledgeTag.objects.create(name="练习")
        self.user = User.objects.create_user(username="stu", password="pass12345678")
        self.admin = User.objects.create_user(username="boss", password="pass12345678")
        profile = self.admin.profile
        profile.role = "admin"
        profile.save()
        # 测试环境不读本机 .ai_config.json：默认当成没配大模型，免得没 mock 的用例真去调
        patcher = mock.patch("notebook.ai_answers._llm_config", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def login(self, user=None):
        self.client.login(username=(user or self.user).username, password="pass12345678")

    def make_mistake(self, **kwargs):
        data = {
            "owner": self.user,
            "subject": self.subject,
            "title": "分数除法应用题",
            "stem": "一根绳子剪去 1/4 后还剩 9 米，原长多少米？",
            "answer": "12 米",
            "analysis": "单位 1 是全长",
        }
        data.update(kwargs)
        return Mistake.objects.create(**data)


class AuthTests(BaseSetUp):
    def test_anonymous_redirected_to_login(self):
        resp = self.client.get(reverse("notebook:home"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login/", resp["Location"])

    def test_register_creates_profile(self):
        resp = self.client.post(
            reverse("notebook:register"),
            {
                "username": "newbie",
                "nickname": "小新",
                "grade": "六年级上学期",
                "school": "实验小学",
                "password1": "Zx!20251209",
                "password2": "Zx!20251209",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        user = User.objects.get(username="newbie")
        self.assertEqual(user.profile.nickname, "小新")
        self.assertEqual(user.profile.role, "student")

    def test_login_page_renders(self):
        resp = self.client.get(reverse("notebook:login"))
        self.assertContains(resp, "错题整理")


class PageTests(BaseSetUp):
    def test_all_main_pages_ok(self):
        self.login()
        for name in ["home", "notebook", "documents", "mine", "about", "changelog", "contact", "mistake_create"]:
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(f"notebook:{name}")).status_code, 200)

    def test_mine_about_row_renamed(self):
        """「我的」菜单里「关于」改名为「关于系统」。"""
        self.login()
        html = self.client.get(reverse("notebook:mine")).content.decode()
        self.assertIn("关于系统", html)
        self.assertIn(reverse("notebook:about"), html)

    def test_about_page_intro_and_changelog_link(self):
        """关于系统页只讲系统本身，客服内容不在这一页。"""
        self.login()
        html = self.client.get(reverse("notebook:about")).content.decode()
        for text in ["关于系统", "这个系统是干什么的", "系统有哪些功能", "怎么操作，功能在哪里"]:
            with self.subTest(text=text):
                self.assertIn(text, html)
        self.assertIn(reverse("notebook:changelog"), html)
        # 版本迭代入口在整页最后（文末）
        self.assertGreater(html.index("查看完整版本迭代记录"), html.index("怎么操作，功能在哪里"))
        # 客服、投诉、反馈表单都不该出现在「关于系统」里
        self.assertNotIn("投诉与疑问", html)
        self.assertNotIn("写邮件反馈", html)
        self.assertNotIn(reverse("notebook:feedback"), html)
        self.assertNotIn(reverse("notebook:contact"), html)

    def test_contact_page_is_separate(self):
        """联系客服单独一页，放渠道与问题反馈说明。"""
        self.login()
        resp = self.client.get(reverse("notebook:contact"))
        html = resp.content.decode()
        self.assertEqual(resp.status_code, 200)
        for text in ["联系客服", "客服渠道", "support@mistake.local", "工作日 9:00–18:00", "写邮件反馈"]:
            with self.subTest(text=text):
                self.assertIn(text, html)
        self.assertNotContains(resp, 'class="tabbar"')
        # 客服页不再顺手塞一遍系统功能介绍
        self.assertNotIn("系统有哪些功能", html)

    def test_changelog_page_has_major_and_minor_versions(self):
        self.login()
        resp = self.client.get(reverse("notebook:changelog"))
        html = resp.content.decode()
        self.assertEqual(resp.status_code, 200)
        for text in ["版本迭代记录", "v2.0", "v1.0", "v2.4"]:
            with self.subTest(text=text):
                self.assertIn(text, html)
        self.assertNotContains(resp, 'class="tabbar"')
        self.assertIn(reverse("notebook:about"), html)

    def test_mine_feedback_row_goes_to_form(self):
        """「投诉与疑问」改为「功能反馈」，点了进独立表单页。"""
        self.login()
        html = self.client.get(reverse("notebook:mine")).content.decode()
        self.assertNotIn("投诉与疑问", html)
        self.assertIn("功能反馈", html)
        self.assertIn(reverse("notebook:feedback"), html)
        # 「联系客服」也不再挂锚点，单独一页
        self.assertIn(reverse("notebook:contact"), html)
        self.assertNotIn("#contact", html)

    def test_feedback_form_blocks_without_confirm(self):
        self.login()
        resp = self.client.post(
            reverse("notebook:feedback"),
            {"main_issue": "文档预览", "detail": "PDF 第二页空白"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("请先勾选确认", resp.content.decode())
        self.assertEqual(len(mail.outbox), 0)

    def test_feedback_main_issue_has_no_placeholder_option(self):
        """「主要问题」初次打开不预选任何真实选项，只提示点下拉三角；提示小字在标题下面。"""
        self.login()
        html = self.client.get(reverse("notebook:feedback")).content.decode()
        self.assertNotIn("请选择一个主要问题", html)
        self.assertIn("点击右侧下拉三角选择", html)
        self.assertIn('<option value="" disabled selected>点击右侧下拉三角选择</option>', html)
        for label in ["错题录入", "文档预览", "其他"]:
            with self.subTest(label=label):
                self.assertIn(label, html)
        # 「提交后送达技术」说明排在取消按钮之后
        self.assertLess(html.index("取消</a>"), html.index("提交后会直接送达技术支持"))
        # 提示语排在标题之后、输入控件之前
        for title, hint in [
            ("主要问题", "先选一个最接近的"),
            ("详细描述", "时间 + 在哪个页面"),
            ("期望改进", "选填，你希望它改成什么样"),
        ]:
            with self.subTest(field=title):
                start = html.index(">" + title + "<")
                self.assertLess(start, html.index(hint))
                self.assertLess(html.index(hint), html.index("textarea", start) if title != "主要问题" else html.index("<select", start))

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_feedback_sends_mail_to_tech(self):
        """填完表提交后，反馈发到技术邮箱 3539827264@qq.com。"""
        self.login()
        resp = self.client.post(
            reverse("notebook:feedback"),
            {
                "main_issue": "组卷与导出",
                "detail": "导出 PDF 之后第二页是空白",
                "expectation": "希望能正常显示每一页",
                "confirm": "on",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("反馈已提交", resp.content.decode())
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertIn("3539827264@qq.com", msg.to)
        self.assertIn("组卷与导出", msg.subject)
        self.assertIn("导出 PDF 之后第二页是空白", msg.body)
        self.assertIn("希望能正常显示每一页", msg.body)
        # 技术邮箱只留在服务端，不能出现在页面上
        self.assertNotIn("3539827264", resp.content.decode())

    def test_tech_email_never_shown_on_pages(self):
        """技术邮箱不出现在任何用户可见页面。"""
        self.login()
        for name in ["feedback", "about", "contact", "changelog", "mine"]:
            with self.subTest(page=name):
                html = self.client.get(reverse(f"notebook:{name}")).content.decode()
                self.assertNotIn("3539827264", html)
                self.assertNotIn("feedback_email", html)

    def test_mine_has_no_inline_edit_entry(self):
        """「我的」页右上角不再有「编辑资料」，页内也不再就地展开表单。"""
        self.login()
        resp = self.client.get(reverse("notebook:mine"))
        html = resp.content.decode()
        self.assertNotIn('href="#edit"', html)
        self.assertNotIn("<details", html)
        self.assertNotIn("data-open-edit", html)
        self.assertNotIn(">编辑资料<", html)
        # 铅笔图标改成跳独立编辑页
        self.assertIn(reverse("notebook:profile_edit"), html)

    def test_profile_edit_page_saves(self):
        self.login()
        page = self.client.get(reverse("notebook:profile_edit"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "保存资料")
        self.assertNotContains(page, 'class="tabbar"')
        html = page.content.decode()
        # 顶部预览卡去掉，头像变成表单项第一项，紧跟性别
        self.assertEqual(html.count('class="avatar avatar-sm"'), 1)
        self.assertIn("性别", html)
        self.assertLess(html.index("头像"), html.index("性别"))
        self.assertLess(html.index("性别"), html.index("昵称"))

        resp = self.client.post(
            reverse("notebook:profile_edit"),
            {
                "nickname": "新昵称",
                "gender": "女",
                "grade": "六年级上学期",
                "school": "实验小学",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.redirect_chain[-1][0], reverse("notebook:mine"))
        self.assertContains(resp, "新昵称")
        profile = Profile.objects.get(user=self.user)
        self.assertEqual(profile.gender, "女")

    def test_subject_and_detail_pages_ok(self):
        self.login()
        m = self.make_mistake()
        self.assertEqual(
            self.client.get(reverse("notebook:subject_detail", args=[self.subject.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("notebook:mistake_detail", args=[m.pk])).status_code, 200
        )
        resp = self.client.get(reverse("notebook:subject_detail", args=[self.subject.pk]), {"mode": "select"})
        self.assertContains(resp, "请选择错题")

    def test_subject_detail_folds_extra_mistakes(self):
        """一天超过 3 道：只摆 3 道，剩下的用「更多错题」展开；列表里不出现答案。"""
        self.login()
        for i in range(4):
            self.make_mistake(title=f"第 {i} 题", stem=f"这是第 {i} 道题的题干", answer=f"答案{i}")
        resp = self.client.get(reverse("notebook:subject_detail", args=[self.subject.pk]))
        html = resp.content.decode("utf-8")
        self.assertContains(resp, "更多错题（1）")
        self.assertEqual(html.count("is-hidden-extra"), 1)
        self.assertNotContains(resp, "参考答案")
        self.assertNotContains(resp, "答案0")

    def test_select_mode_keeps_fold_state(self):
        """进选题组卷也不自动展开：没展开过的依旧只摆 3 道 + 更多错题。"""
        self.login()
        for i in range(4):
            self.make_mistake(title=f"第 {i} 题", stem=f"这是第 {i} 道题的题干")
        resp = self.client.get(reverse("notebook:subject_detail", args=[self.subject.pk]), {"mode": "select"})
        self.assertEqual(resp.content.decode("utf-8").count("is-hidden-extra"), 1)
        self.assertContains(resp, "更多错题（1）")

    def test_cannot_open_other_users_mistake(self):
        m = self.make_mistake()
        other = User.objects.create_user(username="other", password="pass12345678")
        self.login(other)
        resp = self.client.get(reverse("notebook:mistake_detail", args=[m.pk]))
        self.assertEqual(resp.status_code, 404)

    def test_manager_page_denied_for_student(self):
        self.login()
        resp = self.client.get(reverse("notebook:manage"), follow=True)
        self.assertContains(resp, "仅管理员可访问")

    def test_manager_page_ok_for_admin(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse("notebook:manage")).status_code, 200)


class GradeAndSubjectTests(BaseSetUp):
    def test_primary_student_only_sees_three_subjects(self):
        self.login()
        resp = self.client.get(reverse("notebook:home"))
        self.assertContains(resp, "数学")
        self.assertNotContains(resp, "物理")

    def test_senior_student_sees_physics(self):
        self.login()
        profile = self.user.profile
        profile.grade = "初二上学期"
        profile.save()
        resp = self.client.get(reverse("notebook:home"))
        self.assertContains(resp, "物理")

    def test_grade_save_updates_profile(self):
        self.login()
        self.client.post(reverse("notebook:grade_save"), {"grade": "五年级下学期"})
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.grade, "五年级下学期")

    def test_other_grade_has_no_data(self):
        """错题只算当前年级：库里是六年级的，切到一年级就该全是 0，文档试卷也一样。"""
        self.make_mistake()  # 默认六年级上学期
        self.login()
        self.client.get(reverse("notebook:documents"))
        paper = Paper.objects.create(
            owner=self.user, title="六年级期末卷", subject=self.subject, grade="六年级上学期"
        )
        paper.mistakes.set([Mistake.objects.first()])
        self.client.post(
            reverse("notebook:paper_download", args=[paper.pk]), {"format": "word"}
        )
        self.client.post(reverse("notebook:grade_save"), {"grade": "一年级上学期"})

        home = self.client.get(reverse("notebook:home")).content.decode()
        self.assertIn("已收录 0 道错题", home)
        nb = self.client.get(reverse("notebook:notebook")).content.decode()
        self.assertIn("共 0 道错题", nb)
        docs = self.client.get(reverse("notebook:documents")).content.decode()
        self.assertIn("当前显示 一年级上学期", docs)
        self.assertIn("0 份试卷", docs)
        self.assertIn("0 个文档", docs)

        folder = Folder.objects.get(owner=self.user, is_default=True)
        detail = self.client.get(
            reverse("notebook:folder_detail", args=[folder.pk])
        ).content.decode()
        self.assertNotIn("六年级期末卷", detail)
        paper_detail = self.client.get(
            reverse(
                "notebook:folder_detail",
                args=[Folder.objects.get(owner=self.user, is_paper=True).pk],
            )
        ).content.decode()
        self.assertNotIn("六年级期末卷", paper_detail)
        traces = self.client.get(reverse("notebook:doc_traces")).content.decode()
        self.assertNotIn("六年级期末卷", traces)
        mine = self.client.get(reverse("notebook:mine")).content.decode()
        self.assertIn('<div><b>0</b><span>错题</span></div>', mine)
        self.assertIn('<div><b>0</b><span>试卷</span></div>', mine)

        # 切回六年级，数据原样回来
        self.client.post(reverse("notebook:grade_save"), {"grade": "六年级上学期"})
        back = self.client.get(reverse("notebook:home")).content.decode()
        self.assertIn("已收录 1 道错题", back)

    def test_paper_records_grade_when_created(self):
        """组卷生成的试卷记下当前年级，切年级后就查不到它。"""
        mistake = self.make_mistake()
        self.login()
        self.client.post(
            reverse("notebook:paper_create"), {"ids": [mistake.pk]}
        )
        paper = Paper.objects.latest("id")
        self.assertEqual(paper.grade, "六年级上学期")
        self.assertEqual(paper.traces.count(), 1)
        self.assertEqual(paper.traces.first().grade, "六年级上学期")


class UploadAndCrudTests(BaseSetUp):
    def test_create_page_has_no_preselected_subject(self):
        """进入录入页时科目一律不预选，且每个 radio 都是单选、最多只能勾选一个。"""
        self.login()
        html = self.client.get(reverse("notebook:mistake_create")).content.decode()
        radios = re.findall(r"<input[^>]*name=\"subject\"[^>]*>", html)
        self.assertTrue(radios, "应渲染出科目单选项")
        for radio in radios:
            self.assertIn('type="radio"', radio)
            self.assertNotIn("checked", radio, "进入页面时不应默认选中任何科目")
        for chip in re.findall(r'<label class="chip[^"]*">\s*<input[^>]*name="subject"', html):
            self.assertNotIn("on", chip, "不应有科目带选中态样式")

    def test_create_mistake_with_image(self):
        self.login()
        image = SimpleUploadedFile("q.png", PNG_1PX, content_type="image/png")
        resp = self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "image": image, "answer": "36"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        m = Mistake.objects.get()
        self.assertTrue(m.image.name.endswith(".png"), m.image.name)
        self.assertEqual(m.status, "vague")

    def test_create_requires_image_or_stem(self):
        self.login()
        resp = self.client.post(reverse("notebook:mistake_create"), {"subject": self.subject.pk})
        self.assertEqual(Mistake.objects.count(), 0)
        self.assertContains(resp, "还差一点")

    def test_detail_edit_saves_status_and_new_tag(self):
        self.login()
        m = self.make_mistake()
        resp = self.client.post(
            reverse("notebook:mistake_detail", args=[m.pk]),
            {"stem": m.stem, "answer": "12 米", "status": "known", "new_tag": "周测卷"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        m.refresh_from_db()
        self.assertEqual(m.status, "known")
        self.assertTrue(m.tags.filter(name="周测卷").exists())

    def test_create_skips_duplicate_stem(self):
        self.login()
        self.make_mistake()
        resp = self.client.post(
            reverse("notebook:mistake_create"),
            {
                "subject": self.subject.pk,
                "stem": "一根绳子剪去 1/4 后还剩 9 米，原长多少米？",
                "answer": "12 米",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Mistake.objects.count(), 1)
        self.assertContains(resp, "没有重复收录")

    def test_capture_page_has_crop_and_rotate(self):
        """拍照页要有九宫格、快门、相册导入、重拍和右转，不能直接塞整张图。"""
        self.login()
        page = self.client.get(reverse("notebook:mistake_capture")).content.decode()
        self.assertIn('id="cam-grid"', page)
        self.assertIn('id="btn-shutter"', page)
        self.assertIn('id="album-input"', page)
        self.assertIn('id="crop-box"', page)
        self.assertIn('id="btn-retake"', page)
        self.assertIn('id="btn-rotate"', page)
        self.assertIn('id="btn-confirm"', page)
        self.assertIn("只选一道题，分类更精准", page)
        self.assertIn("请平行纸面", page)
        self.assertIn("js/capture.js", page)
        # 顶部返回箭头直接回首页（不是回错题录入表单）
        self.assertIn(
            '<a class="back" href="%s" aria-label="返回首页">' % reverse("notebook:home"),
            page,
        )
        self.assertNotIn(
            '<a class="back" href="%s"' % reverse("notebook:mistake_create"), page
        )

        # 录入页的拍照位改成进框选页，不再直接收整张图
        entry = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertIn(reverse("notebook:mistake_capture"), entry)
        self.assertNotIn('id="id_image"', entry)

        # 首页大按钮和底部相机都直接进相机页
        home = self.client.get(reverse("notebook:home")).content.decode()
        self.assertGreaterEqual(home.count(reverse("notebook:mistake_capture")), 2)

    def test_cropped_photo_becomes_mistake(self):
        """框选上传的裁剪图会暂存，确认后作为错题图片存下来。"""
        self.login()
        shot = SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")
        resp = self.client.post(
            reverse("notebook:mistake_capture_upload"), {"image": shot}
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])

        preview = self.client.get(data["url"])
        self.assertEqual(preview.status_code, 200)
        preview.close()

        entry = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertIn('class="shot-full"', entry)
        # 已经框选好了，就不再显示那块「已框选好这道题，重新框选」的提示
        self.assertNotIn("已框选好这道题", entry)

        self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "stem": "框选出来的题"},
            follow=True,
        )
        mistake = Mistake.objects.latest("id")
        self.assertTrue(mistake.image)
        self.assertEqual(self.client.session.get("pending_crops"), [])

    def test_crop_confirm_offers_original_and_clear(self):
        """框好之后弹两个选项：原图录入 / 清晰图片（「提取文字」已经换成「原图录入」）。"""
        self.login()
        page = self.client.get(reverse("notebook:mistake_capture")).content.decode()
        self.assertIn('id="btn-original"', page)
        self.assertIn('id="btn-clear"', page)
        self.assertIn("原图录入", page)
        self.assertIn("清晰图片", page)
        self.assertNotIn("提取文字", page)
        self.assertIn('id="crop-actions"', page)

        from django.contrib.staticfiles import finders

        js = open(finders.find("js/capture.js"), encoding="utf-8").read()
        self.assertIn("btn-original", js)
        self.assertNotIn("ocr=", js)
        self.assertIn("enhance/", js)

    def test_crop_box_edges_can_resize_box(self):
        """框选框除了四个角，四条边也能拖着改大小（n/e/s/w 四条边各一个把手）。"""
        self.login()
        page = self.client.get(reverse("notebook:mistake_capture")).content.decode()
        for side in ["n", "e", "s", "w"]:
            self.assertIn('class="crop-edge edge-%s" data-handle="%s"' % (side, side), page)
        for corner in ["nw", "ne", "sw", "se"]:
            self.assertIn('class="crop-handle %s" data-handle="%s"' % (corner, corner), page)
        # 拖动逻辑按 data-handle 里的 n/e/s/w 决定挪哪条边，四角老能力不受影响
        from django.contrib.staticfiles import finders

        js = open(finders.find("js/capture.js"), encoding="utf-8").read()
        self.assertIn('closest("[data-handle]")', js)
        for key in ['indexOf("w")', 'indexOf("e")', 'indexOf("n")', 'indexOf("s")']:
            self.assertIn(key, js)

    def test_original_entry_drops_stem_box_and_puts_answer_under_photo(self):
        """选「原图录入」进录入页：没有题干框，答案紧跟图片，右边有「AI生成答案」。"""
        self.login()
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        page = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertIn('class="shot-full"', page)
        self.assertIn('id="btn-ai-answer"', page)
        self.assertIn("AI生成答案", page)
        self.assertIn('data-key="' + data["key"] + '"', page)
        # 题干板块整块去掉：题干输入框、题干与答案标题、「+」补图都不在
        self.assertNotIn("题干与答案", page)
        self.assertNotIn('id="id_stem"', page)
        self.assertNotIn('class="stem-add"', page)
        self.assertIn("参考答案", page)
        self.assertIn('id="id_answer"', page)
        # 答案板块在图片下面、科目上面
        shot_at = page.index('class="shot-full"')
        answer_at = page.index("参考答案")
        subject_at = page.index("选择科目")
        self.assertLess(shot_at, answer_at)
        self.assertLess(answer_at, subject_at)

    def test_ai_answer_fills_answer_box_from_photo(self):
        """点「AI生成答案」：照着图片认题再解题，把详细解答填进答案框。"""
        self.login()
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        with mock.patch(
            "notebook.ocr.read_text",
            return_value="一个圆的直径是 8 厘米，周长是多少？（π 取 3.14）",
        ):
            resp = self.client.post(
                reverse("notebook:mistake_ai_answer"),
                {"key": data["key"], "subject": self.subject.pk},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["text"].startswith("25.12 厘米"))
        self.assertIn("解析：", body["text"])
        self.assertIn("3.14 × 8", body["text"])
        # 只是填答案，不会偷偷多出一道错题
        self.assertEqual(Mistake.objects.count(), 0)

    def test_ai_answer_says_so_when_nothing_recognised(self):
        """图上的字认不出来：老实说没认出，别乱填一个答案。"""
        self.login()
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        with mock.patch("notebook.ocr.read_text", return_value=""):
            body = self.client.post(
                reverse("notebook:mistake_ai_answer"),
                {"key": data["key"], "subject": self.subject.pk},
            ).json()
        self.assertTrue(body["ok"])
        self.assertIn("没能从图上认出", body["text"])
        self.assertIn("自己写", body["text"])

    def test_ai_answer_works_without_picking_subject(self):
        """没选科目也能点「AI生成答案」：照样照图认题、解题，不用先选科目。"""
        self.login()
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        with mock.patch(
            "notebook.ocr.read_text",
            return_value="一个圆的直径是 8 厘米，周长是多少？（π 取 3.14）",
        ):
            resp = self.client.post(reverse("notebook:mistake_ai_answer"), {"key": data["key"]})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["text"].startswith("25.12 厘米"))
        self.assertIn("3.14 × 8", body["text"])

        # 认得出题型但规则解不了的：给解题框架，没选科目就只写题型，不能崩
        with mock.patch("notebook.ocr.read_text", return_value="说说你这道题是怎么想的"):
            body = self.client.post(reverse("notebook:mistake_ai_answer"), {"key": data["key"]}).json()
        self.assertTrue(body["ok"])
        self.assertIn("考点：", body["text"])
        self.assertNotIn("None", body["text"])

        # 录入页上也不再拦「先选科目」，有科目就顺带带过去
        page = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertNotIn("先在下面「选择科目」里选一科", page)
        with mock.patch(
            "notebook.ocr.read_text",
            return_value="一个圆的直径是 8 厘米，周长是多少？（π 取 3.14）",
        ):
            picked = self.client.post(
                reverse("notebook:mistake_ai_answer"),
                {"key": data["key"], "subject": self.subject.pk},
            ).json()
        self.assertTrue(picked["ok"])
        self.assertIn("25.12 厘米", picked["text"])

    def test_ai_answer_needs_photo_and_login(self):
        """没有待录入的图、或者没登录：不生成，回一句能看懂的话。"""
        self.login()
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        self.client.post(reverse("notebook:mistake_crop_drop", args=[data["key"]]))
        no_photo = self.client.post(
            reverse("notebook:mistake_ai_answer"), {"subject": self.subject.pk}
        )
        self.assertEqual(no_photo.status_code, 400)
        self.assertFalse(no_photo.json()["ok"])
        self.assertIn("图片", no_photo.json()["error"])

        # 没登录不能白嫖
        self.client.logout()
        denied = self.client.post(
            reverse("notebook:mistake_ai_answer"), {"subject": self.subject.pk}
        )
        self.assertEqual(denied.status_code, 302)

    def test_clear_image_page_only_shows_tool_buttons(self):
        """清晰图片页只摆六个工具按钮 +「确认修改」，原来那一排开关全都撤掉。"""
        self.login()
        key = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()["key"]

        page = self.client.get(reverse("notebook:mistake_enhance", args=[key]))
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        for tool in ["保持原图", "智能高清", "去除手写", "裁剪", "左转", "文字批注"]:
            self.assertIn(tool, html)
        for old in [
            "高清扫描", "自动去彩色笔迹", "文字锐化", "确认，去填答案",
            "enhance-switch", "提亮纸面", "加深文字",
            'name="deskew"', 'name="drop_ink"', 'name="brightness"',
            'name="contrast"', 'name="angle"',
        ]:
            self.assertNotIn(old, html)
        self.assertIn("确认修改", html)
        self.assertIn('id="paint-canvas"', html)
        self.assertIn('id="crop-layer"', html)
        self.assertIn(f"/mistakes/new/enhance/{key}/hd/", html)
        # 裁剪框：四角圆点 + 四条边（n/e/s/w）都能拖
        for corner in ["nw", "ne", "sw", "se"]:
            self.assertIn('class="enh-crop-handle" data-corner="%s"' % corner, html)
        for side in ["n", "e", "s", "w"]:
            self.assertIn('class="enh-crop-edge" data-corner="%s"' % side, html)

    def test_clear_image_page_has_history_buttons_and_draggable_notes(self):
        """清晰图片页：三个历史按钮（全部重置 / 返回上一步 / 返回下一步）+ 批注文字能拖能拉大小。"""
        self.login()
        key = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()["key"]

        html = self.client.get(reverse("notebook:mistake_enhance", args=[key])).content.decode()
        # 三个按钮都在：重置能点，上一步 / 下一步刚进来时是灰的
        for label in ["全部重置", "返回上一步", "返回下一步"]:
            self.assertIn(label, html)
        self.assertIn('id="act-reset"', html)
        self.assertIn('id="act-undo" disabled', html)
        self.assertIn('id="act-redo" disabled', html)
        self.assertIn('<use href="#i-undo"/>', html)
        self.assertIn('<use href="#i-redo"/>', html)
        self.assertIn('<use href="#i-reset"/>', html)
        # 批注层 + 右下角改大小的把手 + 历史快照栈
        self.assertIn('id="text-layer"', html)
        self.assertIn("anno-grip", html)
        self.assertIn('data-role', html)
        for hook in ["stepHistory", "applySnapshot", "commit(", "resizing", "textDrag", "anno-grip"]:
            self.assertIn(hook, html)

    def test_clear_image_page_replaces_crop(self):
        """点「确认修改」：画布上改好的图顶替裁剪图，进录入页（录入页不变）。"""
        self.login()
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        key = data["key"]

        edited = data_url(make_png(240, 160))
        resp = self.client.post(
            reverse("notebook:mistake_enhance", args=[key]), {"image": edited}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("notebook:mistake_create"))
        keys = self.client.session.get("pending_crops")
        self.assertEqual(len(keys), 1)
        self.assertNotEqual(keys[0], key)
        self.assertFalse(default_storage.exists(f"crops/{key}.png"))
        self.assertTrue(default_storage.exists(f"crops/{keys[0]}.png"))

        entry = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertIn('class="shot-full"', entry)
        self.assertNotIn("题干已经按图上的文字填好了", entry)

    def test_clear_image_page_without_canvas_keeps_crop(self):
        """没交画布图（比如页面脚本没跑起来）：不覆盖原图，退回清晰图片页再试。"""
        self.login()
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        key = data["key"]
        resp = self.client.post(reverse("notebook:mistake_enhance", args=[key]), {})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("notebook:mistake_enhance", args=[key]))
        self.assertEqual(self.client.session.get("pending_crops"), [key])
        self.assertTrue(default_storage.exists(f"crops/{key}.png"))

    def test_hd_button_returns_straightened_image(self):
        """「智能高清」：把当前画布交给后端，自动摆正 + 提亮 + 放大，返回能贴回画布的新图。"""
        from io import BytesIO

        from PIL import Image, ImageDraw

        self.login()
        canvas = Image.new("RGB", (900, 700), "#ffffff")
        draw = ImageDraw.Draw(canvas)
        for row in range(80, 640, 40):
            draw.line((60, row, 840, row), fill="#111111", width=4)
        tilted = canvas.rotate(-4, resample=Image.BICUBIC, expand=False, fillcolor="#ffffff")
        buffer = BytesIO()
        tilted.save(buffer, format="PNG")

        key = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", buffer.getvalue(), content_type="image/png")},
        ).json()["key"]
        resp = self.client.post(
            reverse("notebook:mistake_enhance_hd", args=[key]),
            {"image": data_url(buffer.getvalue())},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["image"].startswith("data:image/jpeg;base64,"))
        self.assertAlmostEqual(body["angle"], 4.0, delta=1.2)
        _head, payload = body["image"].split(",", 1)
        fixed = Image.open(BytesIO(base64.b64decode(payload)))
        self.assertGreater(fixed.width, 900)  # 放大 1.5 倍
        # 只是把处理好的图还给前端，还没覆盖裁剪图，也没偷偷建错题
        self.assertEqual(self.client.session.get("pending_crops"), [key])
        self.assertEqual(Mistake.objects.count(), 0)

        # 没带画布就退回用裁剪原图，照样能高清
        fallback = self.client.post(reverse("notebook:mistake_enhance_hd", args=[key]))
        self.assertEqual(fallback.status_code, 200)
        self.assertTrue(fallback.json()["ok"])

        # 只认 POST；没登录不能白蹭
        self.assertEqual(
            self.client.get(reverse("notebook:mistake_enhance_hd", args=[key])).status_code,
            405,
        )
        self.client.logout()
        denied = self.client.post(reverse("notebook:mistake_enhance_hd", args=[key]))
        self.assertEqual(denied.status_code, 302)

    def test_deskew_straightens_rotated_page(self):
        """拍歪的纸：自动摆正要把角度估回来并转正。"""
        from io import BytesIO

        from PIL import Image, ImageDraw

        from .views import _enhance_image

        canvas = Image.new("RGB", (900, 700), "#ffffff")
        draw = ImageDraw.Draw(canvas)
        for row in range(80, 640, 40):
            draw.line((60, row, 840, row), fill="#111111", width=4)
        tilted = canvas.rotate(-4, resample=Image.BICUBIC, expand=False, fillcolor="#ffffff")
        buffer = BytesIO()
        tilted.save(buffer, format="PNG")

        fixed, angle = _enhance_image(
            buffer.getvalue(), brightness=1.0, contrast=1.0, sharpen=0,
            drop_ink=0, scale=1.0, deskew=1,
        )
        self.assertAlmostEqual(angle, 4.0, delta=1.2)
        self.assertGreater(fixed.width, 0)

    def test_painted_canvas_replaces_the_photo(self):
        """手涂 / 裁剪 / 左转这些改完的画布交上来，要真的顶替原图，白刷刷的地方就变白。"""
        from io import BytesIO

        from PIL import Image

        self.login()
        red = BytesIO()
        Image.new("RGB", (200, 160), "#ff2222").save(red, format="PNG")
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", red.getvalue(), content_type="image/png")},
        ).json()
        key = data["key"]

        white = BytesIO()
        Image.new("RGB", (200, 160), "#ffffff").save(white, format="PNG")
        resp = self.client.post(
            reverse("notebook:mistake_enhance", args=[key]),
            {"image": data_url(white.getvalue(), "image/jpeg")},
        )
        self.assertEqual(resp.status_code, 302)

        new_key = self.client.session.get("pending_crops")[0]
        self.assertNotEqual(new_key, key)
        with default_storage.open(f"crops/{new_key}.png", "rb") as fh:
            saved = Image.open(BytesIO(fh.read())).convert("RGB")
        pixel = saved.getpixel((saved.width // 2, saved.height // 2))
        self.assertTrue(all(channel > 240 for channel in pixel), pixel)

    def test_extra_shot_saved_and_printed(self):
        """「+」补拍表格：裁剪图追加到列表，录入后挂成题干补图，导出时一起带上。"""
        self.login()
        first = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        second = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {
                "image": SimpleUploadedFile("extra.png", make_png(1200, 900), content_type="image/png"),
                "append": "1",
            },
        ).json()
        self.assertEqual(len(self.client.session.get("pending_crops")), 2)

        entry = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertIn("题干补图 1 张", entry)
        # 原图录入页不再有题干框和「+」按钮，补图缩略图照样列出来
        self.assertNotIn('class="stem-add"', entry)

        self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "stem": "带表格的题"},
            follow=True,
        )
        mistake = Mistake.objects.latest("id")
        self.assertEqual(mistake.shots.count(), 1)

        page = self.client.get(reverse("notebook:mistake_detail", args=[mistake.pk]))
        self.assertContains(page, mistake.shots.first().image.url)

        self.client.post(reverse("notebook:paper_create"), {"ids": [mistake.pk]})
        paper = Paper.objects.latest("id")
        preview = self.client.get(reverse("notebook:paper_print", args=[paper.pk]))
        self.assertContains(preview, mistake.shots.first().image.url)
        self.assertContains(preview, 'class="sheet-shot"')
        # 卷面统一排照片：题干有字也照样贴原图，题干文字不再重复排一遍
        self.assertContains(preview, mistake.image.url)
        self.assertContains(preview, 'class="sheet-photo"')
        self.assertNotContains(preview, "带表格的题")

        word = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=word")
        html = word.content.decode("utf-8")
        self.assertEqual(html.count("data:image/jpeg;base64,"), 2)
        self.assertNotIn("带表格的题", html)
        # 补图压到 320×240 以内，跟题干一个量级
        self.assertIn('width="320"', html)
        txt = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=txt")
        self.assertIn("补充图", txt.content.decode("utf-8"))

    def test_paper_keeps_photo_only_for_pure_image_question(self):
        """纯图片题（没填题干）照旧把照片排版进卷子。"""
        self.login()
        self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", make_png(800, 600), content_type="image/png")},
        )
        self.client.post(reverse("notebook:mistake_create"), {"subject": self.subject.pk})
        image_q = Mistake.objects.latest("id")
        self.assertEqual(image_q.stem, "")

        self.client.post(reverse("notebook:paper_create"), {"ids": [image_q.pk]})
        paper = Paper.objects.latest("id")
        preview = self.client.get(reverse("notebook:paper_print", args=[paper.pk]))
        self.assertContains(preview, image_q.image.url)

        word = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=word")
        self.assertEqual(word.content.decode("utf-8").count("data:image/jpeg;base64,"), 1)
        pdf = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_paper_print_shows_photo_instead_of_extracted_stem(self):
        """题干有字也统一只排照片：卷面不再一半题目排文字、一半排图片。"""
        self.login()
        shot = SimpleUploadedFile("q.png", make_png(900, 700), content_type="image/png")
        m = self.make_mistake(stem="一件商品先降价 10%，再涨价 10%，现价怎么变？", image=shot)
        self.assertTrue(m.has_text_stem)

        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.latest("id")

        preview = self.client.get(reverse("notebook:paper_print", args=[paper.pk]))
        self.assertContains(preview, 'class="sheet-photo"')
        self.assertContains(preview, m.image.url)
        self.assertNotContains(preview, "一件商品先降价")

        body = self.client.get(
            reverse("notebook:paper_export", args=[paper.pk]) + "?format=word"
        ).content.decode("utf-8")
        self.assertEqual(body.count("data:image/jpeg;base64,"), 1)
        self.assertNotIn("一件商品先降价", body)

        pdf = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_extra_crop_can_be_removed(self):
        self.login()
        self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        )
        extra = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {
                "image": SimpleUploadedFile("extra.png", PNG_1PX, content_type="image/png"),
                "append": "1",
            },
        ).json()
        self.client.post(reverse("notebook:mistake_crop_drop", args=[extra["key"]]))
        self.assertEqual(len(self.client.session.get("pending_crops")), 1)

    def test_extra_shot_delete_is_not_a_nested_form(self):
        """补充图的删除按钮走 AJAX，页面里不能出现套娃 form（浏览器会吃掉内层 form）。"""
        self.login()
        self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        )
        self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {
                "image": SimpleUploadedFile("extra.png", PNG_1PX, content_type="image/png"),
                "append": "1",
            },
        )
        entry = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertIn('class="shot-extra-item"', entry)
        self.assertIn("data-drop-url=", entry)
        self.assertNotIn('<form method="post" action="/mistakes/new/crop/', entry)
        self.assertEqual(entry.count("<form"), 1)

    def test_entry_page_has_optional_source_and_status(self):
        """录入页有「错题来源」「掌握程度」两个选填板块。"""
        self.login()
        KnowledgeTag.objects.create(name="第三单元测试卷")
        entry = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertIn("错题来源", entry)
        self.assertIn("掌握程度", entry)
        self.assertIn("第三单元测试卷", entry)

    def test_optional_source_and_status_saved(self):
        """来源标签和掌握程度按用户选的存下来，成功页也按实际选择说话。"""
        self.login()
        tag = KnowledgeTag.objects.create(name="周测")
        resp = self.client.post(
            reverse("notebook:mistake_create"),
            {
                "subject": self.subject.pk,
                "stem": "12 + 8 = ?",
                "status": "known",
                "tags": [tag.pk],
            },
            follow=True,
        )
        mistake = Mistake.objects.latest("id")
        self.assertEqual(mistake.status, "known")
        self.assertIn(tag, mistake.tags.all())
        body = resp.content.decode()
        self.assertIn("掌握程度：已懂", body)
        self.assertNotIn("掌握程度默认「略懂」", body)

    def test_optional_parts_can_be_skipped(self):
        """两个板块都不填也能提交，掌握程度落到默认值。"""
        self.login()
        self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "stem": "5 × 6 = ?"},
            follow=True,
        )
        mistake = Mistake.objects.latest("id")
        self.assertEqual(mistake.status, "vague")
        self.assertEqual(mistake.tags.count(), 0)

    def test_custom_status_kept(self):
        """自己写在掌握程度里的档位照样存得下，不会被折回「略懂」。"""
        self.login()
        self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "stem": "9 - 4 = ?", "status": "半懂"},
            follow=True,
        )
        self.assertEqual(Mistake.objects.latest("id").status, "半懂")

    def test_entry_sections_order(self):
        """板块顺序：选择科目 → 错题来源 → 掌握程度 → 题干与答案（题干放最后）。"""
        self.login()
        html = self.client.get(reverse("notebook:mistake_create")).content.decode()
        pos = [html.index(t) for t in ("选择科目", "错题来源", "掌握程度", "题干与答案")]
        self.assertEqual(pos, sorted(pos), "板块顺序不对")

    def test_entry_has_add_and_minus(self):
        """两个选填板块右边都有「+ 添加」和减号，添加面板里带取消/确认。"""
        self.login()
        html = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertEqual(html.count('class="label-add"'), 2)
        self.assertEqual(html.count('class="label-del"'), 2)
        self.assertEqual(html.count("data-add-ok="), 2)
        self.assertEqual(html.count("data-add-cancel"), 2)
        self.assertIn("/rename/", html)

    def test_custom_source_and_status(self):
        """自己写的来源和掌握程度都能存下来，来源下次会变成可选标签。"""
        self.login()
        self.client.post(
            reverse("notebook:mistake_create"),
            {
                "subject": self.subject.pk,
                "stem": "7 + 7 = ?",
                "status": "半懂",
                "new_tags": "第三单元测试卷、周测卷",
            },
            follow=True,
        )
        mistake = Mistake.objects.latest("id")
        self.assertEqual(mistake.status, "半懂")
        names = set(mistake.tags.values_list("name", flat=True))
        self.assertEqual(names, {"第三单元测试卷", "周测卷"})

        entry = self.client.get(reverse("notebook:mistake_create")).content.decode()
        self.assertIn("第三单元测试卷", entry)
        self.assertIn("周测卷", entry)

    def test_tag_rename_and_delete_by_fetch(self):
        """双击改名、减号删除都走 fetch，返回 JSON 不动页面。"""
        self.login()
        tag = KnowledgeTag.objects.create(name="练习")
        resp = self.client.post(
            reverse("notebook:tag_rename", args=[tag.pk]),
            {"name": "课后练习"},
            HTTP_X_REQUESTED_WITH="fetch",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["name"], "课后练习")
        tag.refresh_from_db()
        self.assertEqual(tag.name, "课后练习")

        resp = self.client.post(
            reverse("notebook:tag_delete", args=[tag.pk]),
            HTTP_X_REQUESTED_WITH="fetch",
        )
        self.assertTrue(resp.json()["ok"])
        self.assertFalse(KnowledgeTag.objects.filter(pk=tag.pk).exists())

    def test_tag_rename_rejects_empty(self):
        """名字清空不算改，返回 400 让前端还原。"""
        self.login()
        tag = KnowledgeTag.objects.create(name="练习")
        resp = self.client.post(
            reverse("notebook:tag_rename", args=[tag.pk]),
            {"name": "   "},
            HTTP_X_REQUESTED_WITH="fetch",
        )
        self.assertEqual(resp.status_code, 400)
        tag.refresh_from_db()
        self.assertEqual(tag.name, "练习")

    def test_photo_mistake_only_counts_in_total(self):
        """拍照录入算进「已收录」，但不算进各科资料那一行的数字。"""
        self.login()
        image = SimpleUploadedFile("q.png", PNG_1PX, content_type="image/png")
        self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "image": image},
            follow=True,
        )
        home = self.client.get(reverse("notebook:home")).content.decode()
        self.assertIn("已收录 1 道错题", home)
        self.assertIn("0 道错题 · 看教材资料与练习", home)

    def test_library_mistake_counts_in_subject_row(self):
        """从资料练习进来的错题，才算进各科资料那一行。"""
        self.login()
        url = reverse("notebook:mistake_create") + f"?stem=资料里的题&subject={self.subject.pk}&from=library"
        self.assertIn('name="from_library" value="1"', self.client.get(url).content.decode())
        self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "stem": "资料里的题", "from_library": "1"},
            follow=True,
        )
        home = self.client.get(reverse("notebook:home")).content.decode()
        self.assertIn("已收录 1 道错题", home)
        self.assertIn("1 道错题 · 看教材资料与练习", home)

    def test_library_entry_drops_photo_section(self):
        """从资料里的练习题进来：不放图片栏，进来先看到题干与答案；残留的裁剪图不显示也不挂上去。"""
        self.login()
        self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        )
        self.assertEqual(len(self.client.session.get("pending_crops")), 1)

        url = (
            reverse("notebook:mistake_create")
            + f"?stem=边长4厘米的正方形里画一个最大的圆&answer=12.56 平方厘米&subject={self.subject.pk}&from=library"
        )
        page = self.client.get(url).content.decode()
        self.assertNotIn("shot-full", page)
        self.assertNotIn("upload-box", page)
        self.assertNotIn("框选的那一块会原样存下来", page)
        self.assertNotIn('class="stem-add"', page)
        self.assertLess(page.index("题干与答案"), page.index("选择科目"))

        self.client.post(
            reverse("notebook:mistake_create"),
            {
                "subject": self.subject.pk,
                "stem": "边长4厘米的正方形里画一个最大的圆",
                "answer": "12.56 平方厘米",
                "from_library": "1",
            },
        )
        mistake = Mistake.objects.latest("id")
        self.assertFalse(mistake.image)
        self.assertEqual(mistake.shots.count(), 0)
        self.assertEqual(self.client.session.get("pending_crops"), [])

    def test_library_done_page_returns_to_material(self):
        """从资料进来录完：成功页的按钮换成「回到资料」，点了回原来那一节，不再回拍照页。"""
        self.login()
        back = "/library/section/7/"
        url = (
            reverse("notebook:mistake_create")
            + f"?stem=化简比：0.6:1.5&answer=2:5&subject={self.subject.pk}&from=library&back={back}"
        )
        page = self.client.get(url).content.decode()
        self.assertIn(f'name="back" value="{back}"', page)

        done = self.client.post(
            reverse("notebook:mistake_create"),
            {
                "subject": self.subject.pk,
                "stem": "化简比：0.6:1.5",
                "answer": "2:5",
                "from_library": "1",
                "back": back,
            },
        ).content.decode()
        self.assertIn("错题已收录", done)
        self.assertIn("回到资料", done)
        self.assertIn(f'href="{back}"', done)
        self.assertNotIn("继续录题", done)

        # 取消也回资料页，而不是回首页
        page = self.client.get(url).content.decode()
        self.assertIn(f'href="{back}">取消</a>', page)

    def test_library_done_page_falls_back_when_back_is_missing_or_unsafe(self):
        """没带来源页、或者来源不是站内路径：仍按原来的「继续录题」处理，不做站外跳转。"""
        self.login()
        done = self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "stem": "题一", "from_library": "1"},
        ).content.decode()
        self.assertIn("继续录题", done)
        self.assertNotIn("回到资料", done)

        done = self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "stem": "题二", "from_library": "1", "back": "//evil.example/x"},
        ).content.decode()
        self.assertIn("继续录题", done)
        self.assertNotIn("回到资料", done)
        self.assertNotIn("evil.example", done)

        # 拍照录入（非资料）就算带了 back 也不显示「回到资料」
        done = self.client.post(
            reverse("notebook:mistake_create"),
            {"subject": self.subject.pk, "stem": "题三", "back": "/library/section/7/"},
        ).content.decode()
        self.assertNotIn("回到资料", done)

    def test_delete_mistake(self):
        self.login()
        m = self.make_mistake()
        self.client.post(reverse("notebook:mistake_delete", args=[m.pk]))
        self.assertEqual(Mistake.objects.count(), 0)


class LibraryTests(BaseSetUp):
    """各科资料：默认人教版、可切版本、章节详情有讲解和习题。"""

    def setUp(self):
        super().setUp()
        self.renjiao = Chapter.objects.create(
            subject=self.subject,
            version="renjiao",
            grade="六年级上学期",
            title="第一单元 分数乘法",
            summary="分数乘整数",
            content="分数乘整数，分母不变，分子乘整数。\n能约分的先约分。",
            exercises=[{"q": "3/8 × 4 = ?", "answer": "3/2", "analysis": "12/8 约分"}],
            sort=1,
        )
        self.beishida = Chapter.objects.create(
            subject=self.subject,
            version="beishida",
            grade="六年级上学期",
            title="圆的认识（一）",
            summary="半径与直径",
            content="同圆内 d = 2r。",
            exercises=[],
            sort=1,
        )

    def test_library_defaults_to_renjiao(self):
        self.login()
        resp = self.client.get(reverse("notebook:library", args=[self.subject.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "分数乘法")
        self.assertContains(resp, "人教版")
        self.assertNotContains(resp, "圆的认识（一）")
        # 资料列表页不显示底部导航栏（和章节 / 小节 / 总览 / 视频页一致），内容照旧
        self.assertNotContains(resp, 'class="tabbar"')
        self.assertContains(resp, "六年级上学期 · 人教版")

    def test_library_switch_version(self):
        self.login()
        resp = self.client.get(
            reverse("notebook:library", args=[self.subject.pk]), {"version": "beishida"}
        )
        self.assertContains(resp, "圆的认识（一）")
        self.assertNotContains(resp, "分数乘法")

    def test_chapter_detail_shows_content_and_exercises(self):
        """章节页先给「章节总览」一栏；整章的知识点讲解 / 随堂练习都在总览页里。"""
        self.login()
        chapter_page = self.client.get(reverse("notebook:chapter", args=[self.renjiao.pk]))
        self.assertEqual(chapter_page.status_code, 200)
        self.assertContains(chapter_page, "章节总览")
        self.assertContains(chapter_page, reverse("notebook:chapter_overview", args=[self.renjiao.pk]))
        self.assertContains(chapter_page, "有简介")
        self.assertContains(chapter_page, "知识点 2 条")
        self.assertContains(chapter_page, "随堂练习 1 道")
        # 整章讲解和练习不再堆在章节页上，点进章节总览才看
        self.assertNotContains(chapter_page, "3/8 × 4 = ?")

        resp = self.client.get(reverse("notebook:chapter_overview", args=[self.renjiao.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "章节简介")
        self.assertContains(resp, "知识点讲解")
        self.assertContains(resp, "随堂练习")
        self.assertContains(resp, "3/8 × 4 = ?")
        self.assertContains(resp, "3/2")
        self.assertContains(resp, "参考答案")
        self.assertContains(resp, "加入错题")

    def test_library_requires_login(self):
        resp = self.client.get(reverse("notebook:library", args=[self.subject.pk]))
        self.assertEqual(resp.status_code, 302)

    def test_empty_grade_has_hint(self):
        self.login()
        self.user.profile.grade = "三年级上学期"
        self.user.profile.save()
        resp = self.client.get(reverse("notebook:library", args=[self.subject.pk]))
        self.assertContains(resp, "资料还在录入")

    def test_library_lists_every_version(self):
        """版本下拉要罗列全部教材版本，不能只显示有数据的。"""
        self.login()
        resp = self.client.get(reverse("notebook:library", args=[self.subject.pk]))
        for label in ["人教版", "北师大版", "苏教版", "统编版", "外研版", "译林版"]:
            self.assertContains(resp, label)

    def test_library_unknown_version_falls_back_to_renjiao(self):
        self.login()
        resp = self.client.get(
            reverse("notebook:library", args=[self.subject.pk]), {"version": "not-exist"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "分数乘法")

    def test_chapter_lists_sections(self):
        """拆了小节之后，章节页先给小节列表。"""
        Section.objects.create(
            chapter=self.renjiao,
            title="分数乘整数的意义",
            content="求几个相同加数的和。\n也可以看成几倍。",
            exercises=[{"q": "3/10 × 5 表示什么？", "answer": "5 个 3/10 相加"}],
            sort=1,
        )
        self.login()
        resp = self.client.get(reverse("notebook:chapter", args=[self.renjiao.pk]))
        self.assertContains(resp, "本章小节")
        self.assertContains(resp, "1.1")
        self.assertContains(resp, "分数乘整数的意义")

    def test_section_detail_shows_content_and_exercises(self):
        section = Section.objects.create(
            chapter=self.renjiao,
            title="分数乘整数的意义",
            content="求几个相同加数的和。\n也可以看成几倍。",
            exercises=[{"q": "3/10 × 5 表示什么？", "answer": "5 个 3/10 相加"}],
            sort=1,
        )
        self.login()
        resp = self.client.get(reverse("notebook:section", args=[section.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "知识点讲解")
        self.assertContains(resp, "随堂练习")
        self.assertContains(resp, "3/10 × 5 表示什么？")
        self.assertContains(resp, "5 个 3/10 相加")

    def test_section_exercise_buttons(self):
        """练习：加入错题在题干右侧，参考答案在题干下方。"""
        section = Section.objects.create(
            chapter=self.renjiao,
            title="分数乘整数的意义",
            content="求几个相同加数的和。",
            exercises=[{"q": "3/10 × 5 表示什么？", "answer": "5 个 3/10 相加"}],
            sort=1,
        )
        self.login()
        resp = self.client.get(reverse("notebook:section", args=[section.pk]))
        self.assertContains(resp, "加入错题")
        self.assertContains(resp, "data-answer-toggle")
        self.assertContains(resp, "参考答案")
        self.assertNotContains(resp, "看答案")
        self.assertNotContains(resp, "class=\"float-bar no-tab single\"")
        self.assertContains(resp, f"from=library&amp;back=/library/section/{section.pk}/")

    def test_create_page_prefills_stem(self):
        """从练习点「加入错题」，题干、答案和科目带到录入页。"""
        self.login()
        resp = self.client.get(
            reverse("notebook:mistake_create"),
            {
                "stem": "3/10 × 5 表示什么？",
                "answer": "5 个 3/10 相加",
                "analysis": "相同加数 × 个数",
                "subject": self.subject.pk,
            },
        )
        self.assertContains(resp, "3/10 × 5 表示什么？")
        self.assertContains(resp, "5 个 3/10 相加")
        self.assertContains(resp, "相同加数 × 个数")
        self.assertEqual(resp.context["form"].initial["subject"], self.subject.pk)
        self.assertEqual(resp.context["locked_subject"], self.subject.pk)

    def test_locked_subject_cannot_switch(self):
        """从某科资料进来，其他科目按钮不可点。"""
        self.login()
        other = Subject.objects.exclude(pk=self.subject.pk).first()
        if other is None:
            other = Subject.objects.create(name="英语", icon="🔤", color="#7C3AED", sort=3)
        resp = self.client.get(
            reverse("notebook:mistake_create"),
            {"stem": "题干", "subject": self.subject.pk},
        )
        self.assertContains(resp, "is-locked")
        self.assertContains(resp, f'value="{self.subject.pk}"')
        self.assertNotContains(resp, f'value="{other.pk}"')

    def test_chapter_page_echoes_admin_sections_and_totals(self):
        """学生端章节页和后台资料录入章节页一一对应：章节总览一栏 + 小节一栏栏，数字两边对得上。"""
        self.renjiao.video_url = "https://player.bilibili.com/player.html?bvid=BV1SHCszjE97&page=1"
        self.renjiao.save(update_fields=["video_url"])
        # 小节名字自己带了序号（像后台里录的「1.1计算机的基础认识」）就不再叠一层「1.1」
        s1 = Section.objects.create(chapter=self.renjiao, title="1.1 分数乘整数", content="讲解一\n讲解二", exercises=[{"q": "题一", "answer": "答一"}], sort=1)
        s2 = Section.objects.create(chapter=self.renjiao, title="分数乘分数", content="讲解三", exercises=[], sort=2)

        self.login()
        page = self.client.get(reverse("notebook:chapter", args=[self.renjiao.pk])).content.decode()
        # 章节总览在「本章小节」上面
        self.assertIn("章节总览", page)
        self.assertLess(page.index("章节总览"), page.index("本章小节"))
        # 总量 = 整章总览里的 + 各小节里的：2 条 + 3 条 = 5 条知识点；1 道 + 1 道 = 2 道练习
        self.assertIn("2 个小节", page)
        self.assertIn("5 个知识点", page)
        self.assertIn("2 道练习", page)
        self.assertIn("知识点 2 条", page)
        self.assertIn("随堂练习 1 道", page)
        self.assertIn("有视频讲解", page)
        # 小节行：自带序号的只显示名字本身（跟后台长条一致），没带的自动补「1.2」
        self.assertIn("1.1 分数乘整数", page)
        self.assertNotIn("1.1 1.1 分数乘整数", page)
        self.assertIn("1.2", page)
        self.assertIn("分数乘分数", page)
        self.assertIn("2 讲 · 1 练", page)
        self.assertIn("1 讲 · 0 练", page)
        self.assertIn(reverse("notebook:section", args=[s1.pk]), page)
        self.assertIn(reverse("notebook:section", args=[s2.pk]), page)
        # 学科页章节卡片的总数也跟着一起算
        lib = self.client.get(reverse("notebook:library", args=[self.subject.pk])).content.decode()
        self.assertIn("2 个小节", lib)
        self.assertIn("5 个知识点", lib)
        self.assertIn("2 道练习", lib)

    def test_no_section_chapter_points_to_overview(self):
        """没拆小节的章节：章节页也给「章节总览」一栏，不再把整章内容摊在章节页上。"""
        self.login()
        page = self.client.get(reverse("notebook:chapter", args=[self.beishida.pk])).content.decode()
        self.assertIn("章节总览", page)
        self.assertIn(reverse("notebook:chapter_overview", args=[self.beishida.pk]), page)
        self.assertIn("还没拆小节", page)
        self.assertNotIn("同圆内 d = 2r。", page)
        overview = self.client.get(reverse("notebook:chapter_overview", args=[self.beishida.pk]))
        self.assertContains(overview, "同圆内 d = 2r。")
        self.assertContains(overview, "还没有配练习")

    def test_video_player_embeds_bilibili_and_direct_files(self):
        """视频在应用里直接看：B 站链接换成内嵌播放器，mp4 直链用 <video>，没配视频就退回上一页。"""
        sec = Section.objects.create(chapter=self.renjiao, title="1.1 分数乘整数", content="讲解", sort=1)
        self.login()
        # 没配视频：视频播放页退回章节总览 / 小节页
        resp = self.client.get(reverse("notebook:chapter_video", args=[self.renjiao.pk]))
        self.assertEqual(resp["Location"], reverse("notebook:chapter_overview", args=[self.renjiao.pk]))
        resp = self.client.get(reverse("notebook:section_video", args=[sec.pk]))
        self.assertEqual(resp["Location"], reverse("notebook:section", args=[sec.pk]))

        # 后台填了 B 站播放器地址（演示库里就是这种）：原样内嵌
        self.renjiao.video_url = "https://player.bilibili.com/player.html?bvid=BV1SHCszjE97&page=1"
        self.renjiao.save(update_fields=["video_url"])
        player = self.client.get(reverse("notebook:chapter_video", args=[self.renjiao.pk])).content.decode()
        self.assertIn('class="video-stage"', player)
        self.assertIn("<iframe", player)
        self.assertIn("player.bilibili.com/player.html?bvid=BV1SHCszjE97", player)
        self.assertNotIn("点开在新窗口播放", player)

        # 填的是 B 站网页版地址：自动换成内嵌播放器，带上分 P
        self.renjiao.video_url = "https://www.bilibili.com/video/BV1SHCszjE97/?p=2&spm_id_from=333"
        self.renjiao.save(update_fields=["video_url"])
        player = self.client.get(reverse("notebook:chapter_video", args=[self.renjiao.pk])).content.decode()
        self.assertIn("player.bilibili.com/player.html?bvid=BV1SHCszjE97&amp;page=2", player)

        # 腾讯视频 / 优酷 / YouTube
        for url, expect in [
            ("https://v.qq.com/x/page/a0012abc123.html", "v.qq.com/txp/iframe/player.html?vid=a0012abc123"),
            ("https://v.youku.com/v_show/id_XNDk1MjM0NTY=.html", "player.youku.com/embed/XNDk1MjM0NTY="),
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "www.youtube.com/embed/dQw4w9WgXcQ"),
        ]:
            self.renjiao.video_url = url
            self.renjiao.save(update_fields=["video_url"])
            player = self.client.get(reverse("notebook:chapter_video", args=[self.renjiao.pk])).content.decode()
            self.assertIn(expect, player)
            self.assertIn("<iframe", player)

        # mp4 直链：用 <video> 原生播放
        self.renjiao.video_url = "https://cdn.example.com/lessons/ch1.mp4"
        self.renjiao.save(update_fields=["video_url"])
        player = self.client.get(reverse("notebook:chapter_video", args=[self.renjiao.pk])).content.decode()
        self.assertIn("<video", player)
        self.assertIn('src="https://cdn.example.com/lessons/ch1.mp4"', player)
        self.assertNotIn("<iframe", player)

        # 小节自己挂了视频：优先播小节的；从章节页回落进来时返回键回小节
        sec.video_url = "https://cdn.example.com/lessons/sec1.mp4"
        sec.save(update_fields=["video_url"])
        player = self.client.get(reverse("notebook:section_video", args=[sec.pk])).content.decode()
        self.assertIn("sec1.mp4", player)
        self.assertIn("返回小节", player)
        sec.video_url = ""
        sec.save(update_fields=["video_url"])
        player = self.client.get(
            reverse("notebook:chapter_video", args=[self.renjiao.pk]),
            {"from": "section", "sid": str(sec.pk)},
        ).content.decode()
        self.assertIn("返回小节", player)
        self.assertIn(reverse("notebook:section", args=[sec.pk]), player)
        # sid 不是本章的小节就不认，乖乖回章节总览
        player = self.client.get(
            reverse("notebook:chapter_video", args=[self.renjiao.pk]),
            {"from": "section", "sid": "999999"},
        ).content.decode()
        self.assertIn("返回章节总览", player)

        # 学生端这些新页面都要登录；小节详情页头不重复叠序号
        self.client.logout()
        for name, args in [
            ("chapter_overview", [self.renjiao.pk]),
            ("chapter_video", [self.renjiao.pk]),
            ("section_video", [sec.pk]),
        ]:
            resp = self.client.get(reverse("notebook:" + name, args=args))
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/login", resp["Location"])
        self.login()
        page = self.client.get(reverse("notebook:section", args=[sec.pk])).content.decode()
        self.assertIn("1.1 分数乘整数", page)
        self.assertNotIn("1.1 1.1 分数乘整数", page)


class PaperExportTests(BaseSetUp):
    def test_select_then_create_paper_and_export(self):
        self.login()
        m1 = self.make_mistake(title="题一")
        m2 = self.make_mistake(title="题二", difficulty=4)

        resp = self.client.post(
            reverse("notebook:paper_create"), {"ids": [m1.pk, m2.pk]}, follow=True
        )
        self.assertEqual(resp.status_code, 200)
        paper = Paper.objects.get()
        self.assertEqual(paper.mistakes.count(), 2)
        self.assertEqual(paper.subject, self.subject)

        self.assertEqual(
            self.client.get(reverse("notebook:paper_print", args=[paper.pk])).status_code, 200
        )
        word = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=word")
        self.assertEqual(word.status_code, 200)
        self.assertIn("application/msword", word["Content-Type"])
        self.assertIn("一根绳子", word.content.decode("utf-8"))
        txt = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=txt")
        self.assertIn("一根绳子", txt.content.decode("utf-8"))
        self.assertNotIn("参考答案", txt.content.decode("utf-8"))
        paper.refresh_from_db()
        self.assertEqual(paper.export_count, 2)

    def test_answers_ai_mode_adds_answer_section(self):
        """点「系统 AI 生成」后：卷子缓存答案，预览多一块答案区，导出才带答案。"""
        self.login()
        m = self.make_mistake(
            stem="一件商品先降价 10%，再涨价 10%，现价和原价相比是涨了还是降了？"
        )
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()

        preview = self.client.get(reverse("notebook:paper_print", args=[paper.pk]))
        self.assertNotContains(preview, "参考答案与解析")
        self.assertContains(preview, "生成答案")
        self.assertContains(preview, "这份卷子还没生成答案")

        resp = self.client.post(
            reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"}, follow=True
        )
        self.assertEqual(resp.status_code, 200)
        paper.refresh_from_db()
        self.assertEqual(paper.answer_mode, "ai")
        cached = paper.answers[str(m.pk)]
        self.assertEqual(cached["source"], "ai")
        # 大模型每次措辞略有不同：只要答出「降了」或「99%」其一就算答对
        self.assertTrue(
            ("99" in cached["answer"]) or ("降" in cached["answer"]), cached["answer"]
        )

        preview = self.client.get(reverse("notebook:paper_print", args=[paper.pk]))
        self.assertContains(preview, "参考答案与解析")
        self.assertContains(preview, "答案 · 系统")

        word = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=word")
        body = word.content.decode("utf-8")
        self.assertIn("参考答案与解析", body)
        head = cached["answer"].strip().splitlines()[0].strip()[:6]
        self.assertIn(head, body)

        pdf = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=pdf")
        self.assertEqual(pdf.status_code, 200)

        txt = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=txt")
        self.assertIn("参考答案与解析", txt.content.decode("utf-8"))

    def test_answers_custom_mode_uses_user_answer_first(self):
        """自定义生成：写过答案的题原样用，没写的题才由系统补。"""
        self.login()
        written = self.make_mistake(title="写过的", answer="2 ∶ 5\n解析：同乘 10 再同除 3")
        blank = self.make_mistake(
            title="没写的",
            stem="一根绳子剪去全长的 1/4 后还剩 9 米，原来多长？",
            answer="",
            analysis="",
        )
        self.client.post(reverse("notebook:paper_create"), {"ids": [written.pk, blank.pk]})
        paper = Paper.objects.get()

        self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "custom"})
        paper.refresh_from_db()
        self.assertEqual(paper.answer_mode, "custom")

        mine = paper.answers[str(written.pk)]
        self.assertEqual(mine["source"], "user")
        self.assertEqual(mine["answer"], "2 ∶ 5")
        self.assertIn("同乘 10", mine["analysis"])

        auto = paper.answers[str(blank.pk)]
        self.assertEqual(auto["source"], "ai")
        self.assertIn("12", auto["answer"])

        word = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=word")
        body = word.content.decode("utf-8")
        self.assertIn("2 ∶ 5", body)
        self.assertNotIn("你自己写的", body)
        # 答案区另起一页，和 PDF 一致
        self.assertIn(
            '<h2 style="page-break-before: always">二、参考答案与解析</h2>', body
        )

        txt = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=txt")
        txt_body = txt.content.decode("utf-8")
        self.assertIn("2 ∶ 5", txt_body)
        self.assertNotIn("你自己写的", txt_body)

        import pypdfium2 as pdfium

        raw = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=pdf").content
        pdf = pdfium.PdfDocument(raw)
        try:
            pdf_text = "".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
        finally:
            pdf.close()
        self.assertIn("2 ∶ 5", pdf_text)
        self.assertNotIn("你自己写的", pdf_text)

    def test_answers_can_be_cleared(self):
        """再点一次选「清除」，导出就回到只带题目。"""
        self.login()
        m = self.make_mistake(stem="化简比：0.6 ∶ 1.5")
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()

        self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"})
        paper.refresh_from_db()
        self.assertEqual(paper.answer_mode, "ai")

        self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "none"})
        paper.refresh_from_db()
        self.assertEqual(paper.answer_mode, "none")
        self.assertEqual(paper.answers, {})

        word = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=word")
        self.assertNotIn("参考答案与解析", word.content.decode("utf-8"))

    def test_answers_on_empty_paper_warns(self):
        self.login()
        paper = Paper.objects.create(
            owner=self.user,
            title="空卷子",
            grade="六年级上学期",
            subject=self.subject,
        )
        resp = self.client.post(
            reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"}, follow=True
        )
        self.assertContains(resp, "还没有题目")
        paper.refresh_from_db()
        self.assertEqual(paper.answer_mode, "none")


    def test_meta_labels_sit_above_question_in_word_and_pdf(self):
        """卷面标签（科目 / 难度 / 来源）排在题目上面一行，下一排才是题目。"""
        self.login()
        text_q = self.make_mistake(stem="一个圆的直径是10厘米，面积是多少？", difficulty=3)
        image_q = self.make_mistake(
            stem="",
            difficulty=2,
            image=SimpleUploadedFile("q.png", make_png(800, 500), content_type="image/png"),
        )
        self.client.post(reverse("notebook:paper_create"), {"ids": [text_q.pk, image_q.pk]})
        paper = Paper.objects.get()

        html = self.client.get(
            reverse("notebook:paper_export", args=[paper.pk]) + "?format=word"
        ).content.decode("utf-8")
        meta_at = html.index('class="meta"')
        stem_at = html.index("一个圆的直径是10厘米")
        self.assertLess(meta_at, stem_at)
        # 题号在左、题干 / 照片在右的两列表格
        self.assertIn('class="qtable"', html)
        self.assertIn('class="qno"', html)
        self.assertIn('class="qbody"', html)
        # 卷面不写科目；题目没选来源就不写来源（不再出现「来源：—」）
        self.assertNotIn("科目", html)
        self.assertNotIn("来源", html)
        # 图片题：标签也在照片上面
        second_meta = html.index('class="meta"', meta_at + 1)
        photo_at = html.index('class="qphoto"')
        self.assertLess(second_meta, photo_at)
        # Word 用 A4 命名节 + 打印视图（WPS / Word 打开就是一张张 A4 纸，不再拉成网页长条）
        self.assertIn(
            "@page WordSection1 { size: 21.0cm 29.7cm; margin: 1.8cm 1.8cm 1.8cm 1.8cm;",
            html,
        )
        self.assertIn("div.WordSection1 { page: WordSection1; }", html)
        self.assertIn("<w:View>Print</w:View>", html)
        self.assertIn('<div class="WordSection1">', html)
        self.assertTrue(html.rstrip().endswith("</div>\n</body></html>"))
        # 没生成答案就没有答案页
        self.assertNotIn("page-break-before: always", html)

        import pypdfium2 as pdfium

        raw = self.client.get(
            reverse("notebook:paper_export", args=[paper.pk]) + "?format=pdf"
        ).content
        pdf = pdfium.PdfDocument(raw)
        try:
            text = pdf[0].get_textpage().get_text_range()
        finally:
            pdf.close()
        self.assertNotIn("科目", text)
        self.assertNotIn("来源", text)
        first_meta = text.index("难度：★★★")
        stem_text = text.index("圆的直径")
        second_meta = text.index("错误次数：1", stem_text)
        self.assertLess(first_meta, stem_text)
        self.assertLess(stem_text, second_meta)

    def test_export_source_shows_real_tags_or_omits(self):
        """来源：选了来源标签就写具体名字，没选就整项不显示，不再出现「来源：—」。"""
        self.login()
        tagged = self.make_mistake(stem="有标签的题：3/4 的倒数是多少？", difficulty=2)
        unit_tag = KnowledgeTag.objects.create(name="第三单元测试卷")
        tagged.tags.add(unit_tag)
        legacy = self.make_mistake(
            stem="老数据题：2/3 的倒数是多少？", difficulty=1, source="期中复习卷"
        )
        plain = self.make_mistake(stem="没标签的题：5/8 的倒数是多少？", difficulty=3)
        self.client.post(
            reverse("notebook:paper_create"), {"ids": [tagged.pk, legacy.pk, plain.pk]}
        )
        paper = Paper.objects.get()

        html = self.client.get(
            reverse("notebook:paper_export", args=[paper.pk]) + "?format=word"
        ).content.decode("utf-8")
        self.assertNotIn("科目", html)
        self.assertNotIn("来源：—", html)
        metas = re.findall(r'<p class="meta">(.*?)</p>', html)
        self.assertEqual(
            sorted(metas),
            sorted(
                [
                    "难度：★　来源：期中复习卷　错误次数：1",
                    "难度：★★　来源：第三单元测试卷　错误次数：1",
                    "难度：★★★　错误次数：1",
                ]
            ),
        )

        txt = self.client.get(
            reverse("notebook:paper_export", args=[paper.pk]) + "?format=txt"
        ).content.decode("utf-8")
        self.assertNotIn("科目", txt)
        self.assertIn("（来源：第三单元测试卷）", txt)
        self.assertIn("（来源：期中复习卷）", txt)
        self.assertEqual(txt.count("来源"), 2)

        import pypdfium2 as pdfium

        raw = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=pdf").content
        pdf = pdfium.PdfDocument(raw)
        try:
            text = "".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
        finally:
            pdf.close()
        self.assertNotIn("科目", text)
        self.assertNotIn("来源：—", text)
        self.assertEqual(text.count("来源"), 2)
        self.assertIn("第三单元测试卷", text)
        self.assertIn("期中复习卷", text)

    def test_word_image_sizes_capped_like_pdf(self):
        """Word 图片和 PDF 一个量级：宽度不超正文宽、太高的压到 480px。"""
        self.login()
        tall = self.make_mistake(
            stem="",
            image=SimpleUploadedFile("tall.png", make_png(400, 2000), content_type="image/png"),
        )
        self.client.post(reverse("notebook:paper_create"), {"ids": [tall.pk]})
        paper = Paper.objects.get()
        html = self.client.get(
            reverse("notebook:paper_export", args=[paper.pk]) + "?format=word"
        ).content.decode("utf-8")
        self.assertIn('height="480"', html)
        self.assertIn('width="96"', html)

        wide = self.make_mistake(
            stem="",
            image=SimpleUploadedFile("wide.png", make_png(1400, 700), content_type="image/png"),
        )
        wide_paper = Paper.objects.create(owner=self.user, title="宽图卷", subject=self.subject)
        wide_paper.mistakes.set([wide])
        html = self.client.get(
            reverse("notebook:paper_export", args=[wide_paper.pk]) + "?format=word"
        ).content.decode("utf-8")
        self.assertIn('width="600"', html)
        self.assertIn('height="300"', html)


class AnswerSolverTests(BaseSetUp):
    """没配大模型时用的离线解题器，认得出的题型要算出正确结果。"""

    def solve(self, stem, answer="", analysis=""):
        from notebook.ai_answers import _local_solve

        mistake = self.make_mistake(stem=stem, answer=answer, analysis=analysis)
        return _local_solve(mistake)

    def test_percent_up_and_down(self):
        got = self.solve("一件商品先降价 10%，再涨价 10%，现价和原价相比？")
        self.assertIn("99", got["answer"])
        self.assertIn("降", got["answer"])
        self.assertIn("1)", got["analysis"])

    def test_circle_circumference(self):
        got = self.solve("一个圆的直径是 8 厘米，周长是多少？（π 取 3.14）")
        self.assertEqual(got["answer"], "25.12 厘米")
        self.assertIn("C = 3.14 × 8", got["analysis"])

    def test_circle_area_uses_radius(self):
        got = self.solve("一个圆的直径是 10 厘米，面积是多少？")
        self.assertEqual(got["answer"], "78.5 平方厘米")

    def test_ratio_is_reduced(self):
        got = self.solve("化简比：0.6 ∶ 1.5")
        self.assertEqual(got["answer"], "2 ∶ 5")
        self.assertIn("最大公因数", got["analysis"])

    def test_fraction_left_over(self):
        got = self.solve("一根绳子剪去全长的 1/4 后还剩 9 米，原来长多少米？")
        self.assertEqual(got["answer"], "12 米")
        self.assertIn("3/4", got["analysis"])

    def test_image_only_question_falls_back_honestly(self):
        got = self.solve("")
        self.assertIn("图片题", got["answer"])
        self.assertIn("补", got["analysis"])

    def test_user_answer_is_split_from_its_analysis(self):
        got = self.solve("化简比：0.6 ∶ 1.5", answer="2 ∶ 5\n解析：同乘 10 再同除 3")
        self.assertEqual(got["answer"], "2 ∶ 5")
        self.assertNotIn("解析", got["answer"])

    def test_square_with_biggest_circle(self):
        got = self.solve("在一个面积是 20 平方厘米的正方形内画一个最大的圆，圆的面积是多少？")
        self.assertEqual(got["answer"], "15.7 平方厘米")

    def test_circle_area_gives_blank_part(self):
        got = self.solve(
            "如图，如果图中圆的面积是 6.28 平方米，那么整个图形中空白部分的面积是多少平方米？"
        )
        self.assertEqual(got["answer"], "1.72 平方米")
        self.assertIn("4r²", got["analysis"])

    def test_numbers_split_by_spaces_still_parse(self):
        """OCR 常把 6.28 拆成「6 . 28」，要能拼回来。"""
        got = self.solve("如果图中圆的面积是 6 . 28 ，那么空白部分的面积是多少平方米？")
        self.assertEqual(got["answer"], "1.72 平方米")


class AnswerCostPolicyTests(BaseSetUp):
    """省 token 策略：只有「自己录入的图片题 + 用户点了 AI 生成」才调硅基流动，资料题优先用录入答案或本机算法。"""

    def _paper(self, *mistakes):
        paper = Paper.objects.create(
            owner=self.user,
            title="省钱测试卷",
            grade="六年级上学期",
            subject=self.subject,
        )
        paper.mistakes.set(mistakes)
        return paper

    def test_capture_ai_button_calls_model_for_own_photo(self):
        """录入页自己拍/框选的图片题，点「AI生成答案」才真正调大模型。"""
        self.login()
        data = self.client.post(
            reverse("notebook:mistake_capture_upload"),
            {"image": SimpleUploadedFile("crop.png", PNG_1PX, content_type="image/png")},
        ).json()
        fake = {
            "answer": "模型答案",
            "analysis": "模型解析",
            "engine": "llm",
            "stem": "模型认出的题干",
        }
        with mock.patch("notebook.ai_answers._llm_solve", return_value=fake) as solve:
            body = self.client.post(
                reverse("notebook:mistake_ai_answer"),
                {"key": data["key"], "subject": self.subject.pk},
            ).json()
        self.assertTrue(body["ok"])
        solve.assert_called_once()
        self.assertEqual(body["engine"], "llm")
        self.assertIn("模型答案", body["text"])
        self.assertEqual(body["stem"], "模型认出的题干")

    def test_paper_ai_library_saved_answer_reused_without_model(self):
        """首页资料带进来、录题时已经填过答案的题：直接用当时填的，不调模型。"""
        self.login()
        lib = self.make_mistake(
            title="资料题",
            stem="化简比：0.6 : 1.5",
            answer="2 ∶ 5\n解析：同乘 10",
            analysis="",
            from_library=True,
        )
        paper = self._paper(lib)
        with mock.patch("notebook.ai_answers._llm_solve") as solve:
            self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"})
        solve.assert_not_called()
        paper.refresh_from_db()
        cached = paper.answers[str(lib.pk)]
        self.assertEqual(cached["answer"], "2 ∶ 5")
        self.assertIn("同乘 10", cached["analysis"])
        self.assertEqual(cached["source"], "user")
        self.assertEqual(cached["engine"], "user")
        preview = self.client.get(reverse("notebook:paper_print", args=[paper.pk])).content.decode()
        self.assertIn('<span class="answer-mode">录题答案</span>', preview)

    def test_paper_ai_library_blank_answer_uses_local_solver_without_model(self):
        """首页资料带进来、没填答案的题：先跑本机解题器，不调模型。"""
        self.login()
        lib = self.make_mistake(
            title="资料无答案",
            stem="一个圆的直径是 10 厘米，面积是多少？",
            answer="",
            analysis="",
            from_library=True,
        )
        paper = self._paper(lib)
        with mock.patch("notebook.ai_answers._llm_solve") as solve:
            self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"})
        solve.assert_not_called()
        paper.refresh_from_db()
        cached = paper.answers[str(lib.pk)]
        self.assertEqual(cached["answer"], "78.5 平方厘米")
        self.assertEqual(cached["engine"], "local")
        self.assertEqual(cached["source"], "ai")
        preview = self.client.get(reverse("notebook:paper_print", args=[paper.pk])).content.decode()
        self.assertIn('<span class="answer-mode">本地解题生成</span>', preview)

    def test_paper_ai_library_unknown_type_stays_local_no_model(self):
        """资料题本机规则也认不出时仍然不调模型，只给本地解题框架。"""
        self.login()
        lib = self.make_mistake(
            title="资料怪题",
            stem="请你写一段话夸夸春天的校园",
            answer="",
            analysis="",
            from_library=True,
        )
        paper = self._paper(lib)
        with mock.patch("notebook.ai_answers._llm_solve") as solve:
            self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"})
        solve.assert_not_called()
        paper.refresh_from_db()
        cached = paper.answers[str(lib.pk)]
        self.assertEqual(cached["engine"], "local")
        self.assertEqual(cached["source"], "ai")

    def test_paper_ai_own_text_question_never_calls_model(self):
        """用户手打的文字题（不是图片题）也不调模型，走本机规则解题器。"""
        self.login()
        own = self.make_mistake(
            title="文字题",
            stem="一件商品先降价 10%，再涨价 10%，现价和原价相比是涨了还是降了？",
            answer="",
            analysis="",
            from_library=False,
        )
        paper = self._paper(own)
        with mock.patch("notebook.ai_answers._llm_solve") as solve:
            self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"})
        solve.assert_not_called()
        paper.refresh_from_db()
        cached = paper.answers[str(own.pk)]
        self.assertEqual(cached["engine"], "local")
        self.assertTrue("99" in cached["answer"] or "降" in cached["answer"])

    def test_paper_ai_own_image_calls_model_and_preview_badge(self):
        """用户自己录入的图片题 + 点「系统 AI 生成」：这时候才调模型。"""
        self.login()
        shot = SimpleUploadedFile("q.png", PNG_1PX, content_type="image/png")
        own = self.make_mistake(
            title="图片题", stem="", answer="", analysis="", image=shot, from_library=False
        )
        paper = self._paper(own)
        fake = {
            "answer": "模型算出来的答案",
            "analysis": "模型写的解析",
            "engine": "llm",
            "stem": "模型认出的题干",
        }
        with mock.patch("notebook.ai_answers._llm_solve", return_value=fake) as solve:
            self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"})
        solve.assert_called_once()
        paper.refresh_from_db()
        cached = paper.answers[str(own.pk)]
        self.assertEqual(cached["answer"], "模型算出来的答案")
        self.assertEqual(cached["engine"], "llm")
        preview = self.client.get(reverse("notebook:paper_print", args=[paper.pk])).content.decode()
        self.assertIn('<span class="answer-mode">系统 AI 生成</span>', preview)

    def test_custom_mode_and_export_fallback_never_call_model(self):
        """「自定义生成」和导出时的兜底补算都不调模型。"""
        self.login()
        shot = SimpleUploadedFile("q.png", PNG_1PX, content_type="image/png")
        own = self.make_mistake(
            title="图片题", stem="", answer="", analysis="", image=shot, from_library=False
        )
        paper = self._paper(own)
        with mock.patch("notebook.ai_answers._llm_solve") as solve, mock.patch(
            "notebook.ocr.read_text", return_value=""
        ):
            self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "custom"})
            paper.refresh_from_db()
            self.assertEqual(paper.answers[str(own.pk)]["engine"], "local")
            # 缓存被清空、导出时按 ai 模式兜底补算，也不能偷偷调模型
            paper.answers = {}
            paper.answer_mode = "ai"
            paper.save(update_fields=["answers", "answer_mode"])
            resp = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=txt")
        self.assertEqual(resp.status_code, 200)
        solve.assert_not_called()
        paper.refresh_from_db()
        self.assertEqual(paper.answers[str(own.pk)]["engine"], "local")

    def test_group_pick_auto_answer_never_calls_model(self):
        """给已有答案的卷子加题时自动补的那条答案不调模型。"""
        self.login()
        first = self.make_mistake(
            title="已有", stem="化简比：0.6 : 1.5", answer="2 ∶ 5", from_library=True
        )
        paper = self._paper(first)
        paper.answer_mode = "ai"
        paper.answers = {
            str(first.pk): {"answer": "2 ∶ 5", "analysis": "", "source": "user", "engine": "user"}
        }
        paper.save()
        shot = SimpleUploadedFile("q.png", PNG_1PX, content_type="image/png")
        new_img = self.make_mistake(
            title="新图题",
            stem="一个圆的直径是 10 厘米，面积是多少？",
            answer="",
            analysis="",
            image=shot,
            from_library=False,
        )
        with mock.patch("notebook.ai_answers._llm_solve") as solve, mock.patch(
            "notebook.ocr.read_text", return_value="一个圆的直径是 10 厘米，面积是多少？"
        ):
            self.client.post(
                reverse("notebook:paper_group_pick", args=[paper.pk]),
                {
                    "ids": [str(new_img.pk)],
                    "bucket": "0",
                    "bname": "按加入顺序",
                    "group": "order",
                    "sort": "added",
                },
            )
        solve.assert_not_called()
        paper.refresh_from_db()
        self.assertIn(str(new_img.pk), paper.answers)
        self.assertEqual(paper.answers[str(new_img.pk)]["engine"], "local")
        self.assertEqual(paper.answers[str(new_img.pk)]["answer"], "78.5 平方厘米")


class ImageQuestionOcrTests(BaseSetUp):
    """图片题：先用 OCR 把图上的题目认成文字，再照常解题。"""

    def setUp(self):
        super().setUp()
        self.login()

    def _image_mistake(self):
        shot = SimpleUploadedFile("q.png", PNG_1PX, content_type="image/png")
        return self.make_mistake(stem="", answer="", analysis="", image=shot)

    def test_ocr_text_becomes_stem_and_gets_solved(self):
        m = self._image_mistake()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()

        with mock.patch(
            "notebook.ocr.read_text",
            return_value="一个圆的直径是 8 厘米，周长是多少？（π 取 3.14）",
        ):
            self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"})

        m.refresh_from_db()
        self.assertEqual(m.stem, "一个圆的直径是 8 厘米，周长是多少？（π 取 3.14）")
        paper.refresh_from_db()
        cached = paper.answers[str(m.pk)]
        self.assertEqual(cached["answer"], "25.12 厘米")
        self.assertIn("图片里认出来的", cached["analysis"])

    def test_ocr_failure_keeps_honest_hint(self):
        m = self._image_mistake()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()

        with mock.patch("notebook.ocr.read_text", return_value=""):
            self.client.post(reverse("notebook:paper_answers", args=[paper.pk]), {"mode": "ai"})

        m.refresh_from_db()
        self.assertEqual(m.stem, "")
        paper.refresh_from_db()
        self.assertIn("没能从图上认出", paper.answers[str(m.pk)]["analysis"])

    def test_ocr_does_not_overwrite_typed_stem(self):
        from notebook.ai_answers import _ocr_stem

        shot = SimpleUploadedFile("q.png", PNG_1PX, content_type="image/png")
        m = self.make_mistake(stem="我自己打的题干", image=shot)
        with mock.patch("notebook.ocr.read_text", return_value="识别出来的东西"):
            self.assertEqual(_ocr_stem(m), "识别出来的东西")
        m.refresh_from_db()
        self.assertEqual(m.stem, "我自己打的题干")

    def test_clean_text_tightens_ocr_spacing(self):
        from notebook.ocr import clean_text

        self.assertEqual(clean_text("一 个 圆 的 直 径 是 8"), "一个圆的直径是8")
        self.assertEqual(clean_text("面积是 6 . 28 平方米"), "面积是6.28平方米")

    def test_export_keeps_question_image(self):
        """图片题导出后图片要跟着走：Word 内嵌 base64，PDF 里有图片对象。"""
        self.login()
        shot = SimpleUploadedFile("q.png", PNG_1PX, content_type="image/png")
        m = self.make_mistake(stem="", image=shot)
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()

        word = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=word")
        self.assertIn("data:image/jpeg;base64,", word.content.decode("utf-8"))

        pdf = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertIn(b"/Image", pdf.content)

        txt = self.client.get(reverse("notebook:paper_export", args=[paper.pk]) + "?format=txt")
        self.assertIn("图片题", txt.content.decode("utf-8"))

    def test_paper_create_without_ids_warns(self):
        self.login()
        resp = self.client.post(reverse("notebook:paper_create"), {}, follow=True)
        self.assertContains(resp, "还没选错题")
        self.assertEqual(Paper.objects.count(), 0)

    def test_paper_title_numbers_up_within_the_day(self):
        """同一天连着组卷：第一套、第二套、第三套，不再都是第一套。"""
        self.login()
        m = self.make_mistake()
        day = timezone.localtime()
        prefix = f"{day:%Y-%m-%d}_"
        for index, suffix in enumerate(["第一套", "第二套", "第三套"], start=1):
            self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
            paper = Paper.objects.latest("id")
            self.assertEqual(paper.title, prefix + suffix)
            self.assertEqual(Paper.objects.count(), index)

        # 导出的文件名跟着卷名走
        self.client.post(
            reverse("notebook:paper_download", args=[paper.pk]), {"format": "pdf"}
        )
        doc = Document.objects.get()
        self.assertEqual(doc.title, prefix + "第三套.pdf")

    def test_paper_title_ignores_other_days_and_other_users(self):
        self.login()
        m = self.make_mistake()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        old = Paper.objects.get()
        Paper.objects.filter(pk=old.pk).update(
            created_at=timezone.localtime() - timedelta(days=1)
        )

        other = User.objects.create_user(username="other3", password="pass12345678")
        other_m = Mistake.objects.create(
            owner=other, subject=self.subject, stem="别人的题", grade="六年级上学期"
        )
        self.client.login(username="other3", password="pass12345678")
        self.client.post(reverse("notebook:paper_create"), {"ids": [other_m.pk]})
        self.assertEqual(Paper.objects.latest("id").title, f"{timezone.localtime():%Y-%m-%d}_第一套")

        self.login()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        second = Paper.objects.latest("id")
        self.assertEqual(second.title, f"{timezone.localtime():%Y-%m-%d}_第一套")
        self.assertNotEqual(second.pk, old.pk)

    def test_paper_title_avoids_taken_name(self):
        """当天已经手工占了「第二套」这个名字，新卷就顺延到第三套。"""
        self.login()
        m = self.make_mistake()
        Paper.objects.create(
            owner=self.user,
            title=f"{timezone.localtime():%Y-%m-%d}_第二套",
            grade="六年级上学期",
            subject=self.subject,
        )
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        self.assertEqual(
            Paper.objects.latest("id").title, f"{timezone.localtime():%Y-%m-%d}_第三套"
        )

    def test_cn_number_formats(self):
        from notebook.views import _cn_number

        cases = {1: "一", 2: "二", 9: "九", 10: "十", 11: "十一", 20: "二十", 21: "二十一", 99: "九十九"}
        for n, cn in cases.items():
            self.assertEqual(_cn_number(n), cn)
        self.assertEqual(_cn_number(100), "100")

    def test_rename_paper(self):
        self.login()
        m = self.make_mistake()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()
        self.client.post(reverse("notebook:paper_print", args=[paper.pk]), {"title": "期末冲刺卷"})
        paper.refresh_from_db()
        self.assertEqual(paper.title, "期末冲刺卷")

    def test_paper_create_and_export_leave_traces(self):
        """生成试卷、下载导出文件都写进文档轨迹。"""
        self.login()
        m = self.make_mistake()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()
        self.assertEqual(DocTrace.objects.filter(owner=self.user, kind="paper").count(), 1)
        trace = DocTrace.objects.get(kind="paper")
        self.assertEqual(trace.title, paper.title)
        self.assertEqual(trace.paper, paper)
        self.assertIn("1 道错题", trace.detail)

        self.client.post(reverse("notebook:paper_download", args=[paper.pk]), {"format": "pdf"})
        doc = Document.objects.get()
        downloads = DocTrace.objects.filter(kind="download")
        self.assertEqual(downloads.count(), 1)
        self.assertEqual(downloads[0].document, doc)
        self.assertEqual(downloads[0].fmt, "pdf")
        self.assertGreater(downloads[0].size_bytes, 0)

        # 从文档页再下一次，再记一条
        self.client.get(reverse("notebook:document_download", args=[doc.pk]))
        self.assertEqual(DocTrace.objects.filter(kind="download").count(), 2)


class DocTracePageTests(BaseSetUp):
    def test_mine_has_doc_trace_entry(self):
        self.login()
        html = self.client.get(reverse("notebook:mine")).content.decode()
        self.assertIn("文档轨迹", html)
        self.assertIn(reverse("notebook:doc_traces"), html)
        self.assertNotIn("其他设置", html)

    def test_trace_page_lists_both_sections_and_searches(self):
        self.login()
        m = self.make_mistake()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()
        self.client.post(reverse("notebook:paper_download", args=[paper.pk]), {"format": "word"})

        resp = self.client.get(reverse("notebook:doc_traces"))
        html = resp.content.decode()
        self.assertEqual(resp.status_code, 200)
        for text in ["文档轨迹", "试卷生成", "文件下载", paper.title]:
            with self.subTest(text=text):
                self.assertIn(text, html)
        self.assertNotContains(resp, 'class="tabbar"')
        # 右上角不再有放大镜，搜索框常驻
        self.assertNotIn("trace-search-btn", html)
        self.assertNotIn("#i-search", html)
        self.assertIn('class="trace-search"', html)
        # 按日期节点分组
        self.assertIn('class="date-group"', html)
        self.assertIn('class="date-head"', html)
        # 图标沿用文档页的格式徽章（卷 / Word / PDF）
        self.assertIn('class="doc-fmt paper trace-badge"', html)
        self.assertIn('class="doc-fmt word trace-badge"', html)

        hit = self.client.get(reverse("notebook:doc_traces"), {"q": paper.title})
        self.assertIn(paper.title, hit.content.decode())
        miss = self.client.get(reverse("notebook:doc_traces"), {"q": "不存在的卷子名"})
        miss_html = miss.content.decode()
        self.assertIn("没搜到", miss_html)
        self.assertNotIn(paper.title, miss_html)

    def test_trace_day_shows_three_then_more(self):
        """同一天最多先摆 3 条，其余折进「更多记录」。"""
        self.login()
        for i in range(4):
            DocTrace.objects.create(
                owner=self.user, kind="paper", title=f"第 {i + 1} 套测试卷", detail="3 道错题"
            )
        html = self.client.get(reverse("notebook:doc_traces")).content.decode()
        self.assertEqual(html.count("is-hidden-extra"), 1)
        self.assertIn("更多记录（1）", html)
        self.assertIn('data-more-label="更多记录"', html)
        # 不设删除按钮
        self.assertNotIn("删除这条记录", html)
        self.assertNotIn("mistake_delete", html)

    def test_trace_detail_back_returns_to_traces(self):
        """从轨迹点进试卷/文件，左上角返回要回「文档轨迹」而不是文档页或错题本。"""
        self.login()
        m = self.make_mistake()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        paper = Paper.objects.get()
        self.client.post(reverse("notebook:paper_download", args=[paper.pk]), {"format": "word"})
        doc = Document.objects.get()

        traces = self.client.get(reverse("notebook:doc_traces")).content.decode()
        paper_url = reverse("notebook:paper_print", args=[paper.pk]) + "?from=traces"
        doc_url = reverse("notebook:document_view", args=[doc.pk]) + "?from=traces"
        self.assertIn(paper_url, traces)
        self.assertIn(doc_url, traces)

        traces_url = reverse("notebook:doc_traces")
        pr = self.client.get(paper_url).content.decode()
        self.assertIn(f'href="{traces_url}"', pr)
        dv = self.client.get(doc_url).content.decode()
        self.assertIn(f'href="{traces_url}"', dv)

        # 不带 from 的常规入口行为不变
        pr2 = self.client.get(reverse("notebook:paper_print", args=[paper.pk])).content.decode()
        self.assertIn(f'href="{reverse("notebook:documents")}"', pr2)
        dv2 = self.client.get(reverse("notebook:document_view", args=[doc.pk])).content.decode()
        self.assertIn(f'href="{reverse("notebook:folder_detail", args=[doc.folder.pk])}"', dv2)

    def test_trace_page_is_private(self):
        self.login()
        m = self.make_mistake()
        self.client.post(reverse("notebook:paper_create"), {"ids": [m.pk]})
        self.assertEqual(DocTrace.objects.count(), 1)

        self.client.logout()
        other = User.objects.create_user(username="other", password="pass12345678")
        self.client.login(username="other", password="pass12345678")
        html = self.client.get(reverse("notebook:doc_traces")).content.decode()
        self.assertNotIn(Paper.objects.get().title, html)
        self.assertIn("还没有生成过试卷", html)


class ApiTests(BaseSetUp):
    def test_api_requires_login(self):
        resp = self.client.get("/api/mistakes/")
        self.assertIn(resp.status_code, (401, 403))

    def test_api_crud(self):
        self.login()
        created = self.client.post(
            "/api/mistakes/",
            data={"subject": self.subject.pk, "title": "接口题", "stem": "1+1", "difficulty": 2},
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201)
        pk = created.json()["id"]

        listed = self.client.get("/api/mistakes/").json()
        self.assertEqual(listed["count"], 1)

        patched = self.client.patch(
            f"/api/mistakes/{pk}/", data={"status": "known"}, content_type="application/json"
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.json()["status_label"], "已懂")

        stats = self.client.get("/api/stats/").json()
        self.assertEqual(stats["summary"]["total"], 1)

        self.assertEqual(self.client.delete(f"/api/mistakes/{pk}/").status_code, 204)


MEDIA_TMP = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA_TMP)
class PrintPreviewTests(BaseSetUp):
    """打印预览：题型排序、格式·下载、文件夹、文档列表。"""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_TMP, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.login()
        self.easy = self.make_mistake(stem="计算：8/9 ÷ 4 等于多少", difficulty=2)
        self.hard = self.make_mistake(stem="一个圆的直径是 10 厘米，面积是多少？", difficulty=5)
        self.paper = Paper.objects.create(
            owner=self.user, title="期末第一套", subject=self.subject
        )
        self.paper.mistakes.set([self.easy, self.hard])

    def test_group_by_type_and_sort_easy(self):
        resp = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"group": "type", "sort": "easy"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "计算题")
        self.assertContains(resp, "应用题")
        html = resp.content.decode("utf-8")
        self.assertLess(html.index("8/9"), html.index("圆的直径"))

    def test_sort_panel_shows_drawer_and_chips(self):
        resp = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]), {"group": "type"}
        )
        self.assertContains(resp, "分组与排序")
        self.assertContains(resp, "按知识点")
        self.assertContains(resp, "由易到难")
        self.assertContains(resp, 'data-jump="1"')
        self.assertContains(resp, 'data-jump="2"')
        # 题号是链接，必须标 draggable=false，不然长按拖动会被浏览器自带的链接拖拽打断
        self.assertContains(resp, 'draggable="false"')
        # 每组题号最右边都有「＋ 加题」「－ 删题」两个小圆按钮
        self.assertContains(resp, 'class="group-op group-op-add"')
        self.assertContains(resp, 'class="group-op group-op-del"')
        self.assertContains(
            resp,
            f'data-remove-url="{reverse("notebook:paper_group_remove", args=[self.paper.pk])}"',
        )
        self.assertContains(resp, f"add_paper={self.paper.pk}")
        self.assertContains(resp, "bucket=0")
        self.assertContains(resp, "bucket=1")

    def test_layout_saves_group_names_and_order(self):
        url = reverse("notebook:paper_layout", args=[self.paper.pk])
        payload = {
            "mode": "tag",
            "groups": [
                {"name": "老是错的", "ids": [self.hard.pk]},
                {"name": "已经会了", "ids": [self.easy.pk]},
            ],
        }
        resp = self.client.post(
            url, json.dumps(payload), content_type="application/json"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["ok"], True)
        self.paper.refresh_from_db()
        self.assertEqual(self.paper.group_layout["mode"], "tag")

        html = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"group": "tag", "sort": "added"},
        ).content.decode()
        self.assertIn("老是错的", html)
        self.assertIn("已经会了", html)
        # 分组顺序反过来了：「老是错的」里那题（圆的直径）应该排前面
        self.assertLess(html.index("老是错的"), html.index("已经会了"))
        self.assertLess(html.index("圆的直径"), html.index("8/9"))

    def test_moving_chip_to_another_group_reorders_and_renumbers(self):
        """长按题号拖到别的分组后：题号重新排，右侧题目顺序、分组标签和卷面题号一起变。"""
        self.client.post(
            reverse("notebook:paper_layout", args=[self.paper.pk]),
            json.dumps(
                {
                    "mode": "type",
                    "groups": [
                        {"name": "计算题", "ids": [self.hard.pk]},
                        {"name": "应用题", "ids": [self.easy.pk]},
                    ],
                }
            ),
            content_type="application/json",
        )
        html = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"group": "type", "sort": "easy"},
        ).content.decode()
        # 拖过去之后：圆的应用题排第 1 题（在「计算题」组里），8/9 的计算题排第 2 题
        self.assertIn("计算题 · 1", html)
        self.assertIn("应用题 · 1", html)
        first = html[html.index('id="q-1"') : html.index('id="q-2"')]
        second = html[html.index('id="q-2"') : html.index("</div>", html.index('id="q-2"'))]
        self.assertIn("圆的直径", first)
        self.assertIn('<span class="no">1.</span>', first)
        self.assertIn("8/9", second)
        self.assertIn('<span class="no">2.</span>', second)
        # 面板里题号也跟着重排：1 号是原来第 2 题的那道（圆的直径）
        drawer = html[html.index('id="sort-drawer"') : html.index("drawer-hint")]
        chip_one = drawer[drawer.index('data-id="%d"' % self.hard.pk) :][:120]
        self.assertIn(">1</a>", chip_one)
        chip_two = drawer[drawer.index('data-id="%d"' % self.easy.pk) :][:120]
        self.assertIn(">2</a>", chip_two)

    def test_layout_only_applies_to_its_own_mode(self):
        self.client.post(
            reverse("notebook:paper_layout", args=[self.paper.pk]),
            json.dumps({"mode": "tag", "groups": [{"name": "换过的名", "ids": []}]}),
            content_type="application/json",
        )
        by_type = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"group": "type", "sort": "added"},
        ).content.decode()
        self.assertNotIn("换过的名", by_type)
        self.assertIn("计算题", by_type)

    def test_layout_drops_foreign_ids_and_keeps_leftovers(self):
        other = self.make_mistake(stem="别人的题")
        resp = self.client.post(
            reverse("notebook:paper_layout", args=[self.paper.pk]),
            json.dumps(
                {
                    "mode": "type",
                    "groups": [{"name": "只有一道", "ids": [self.easy.pk, other.pk]}],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.paper.refresh_from_db()
        saved = self.paper.group_layout["groups"][0]["ids"]
        self.assertEqual(saved, [self.easy.pk])
        html = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"group": "type", "sort": "added"},
        ).content.decode()
        self.assertIn("只有一道", html)
        self.assertIn("未分组", html)

    def test_layout_rejects_bad_mode_and_anonymous(self):
        url = reverse("notebook:paper_layout", args=[self.paper.pk])
        bad = self.client.post(
            url, json.dumps({"mode": "随便", "groups": []}),
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)
        self.client.logout()
        anon = self.client.post(
            url, json.dumps({"mode": "tag", "groups": []}),
            content_type="application/json",
        )
        self.assertIn(anon.status_code, (302, 403))

    def test_add_group_shows_in_panel_and_preview(self):
        add_url = reverse("notebook:paper_group_add", args=[self.paper.pk])
        resp = self.client.post(
            f"{add_url}?group=type&sort=added", {"name": "自己加的一组"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"],
            f"{reverse('notebook:paper_print', args=[self.paper.pk])}?group=type&sort=added",
        )
        self.paper.refresh_from_db()
        self.assertEqual(self.paper.group_layout["mode"], "type")
        names = [g["name"] for g in self.paper.group_layout["groups"]]
        self.assertIn("自己加的一组", names)

        page = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"group": "type", "sort": "added"},
        )
        html = page.content.decode()
        self.assertIn("自己加的一组", html)
        # 面板里有一条空分组，预览标签也标它 0 道
        self.assertIn("自己加的一组 · 0", html)
        self.assertEqual(html.count('class="sort-group"'), 3)

    def test_add_group_keeps_previous_layout_and_blocks_duplicate(self):
        self.client.post(
            reverse("notebook:paper_layout", args=[self.paper.pk]),
            json.dumps(
                {"mode": "type", "groups": [{"name": "老组", "ids": [self.easy.pk]}]}
            ),
            content_type="application/json",
        )
        add_url = reverse("notebook:paper_group_add", args=[self.paper.pk])
        self.client.post(f"{add_url}?group=type&sort=added", {"name": "新组"})
        self.paper.refresh_from_db()
        groups = self.paper.group_layout["groups"]
        self.assertEqual(groups[0]["name"], "老组")
        self.assertEqual(groups[0]["ids"], [self.easy.pk])
        self.assertEqual(groups[-1], {"name": "新组", "ids": []})

        before = json.dumps(self.paper.group_layout, sort_keys=True)
        again = self.client.post(
            f"{add_url}?group=type&sort=added", {"name": "新组"}, follow=True
        )
        self.assertContains(again, "已经有了")
        self.paper.refresh_from_db()
        self.assertEqual(json.dumps(self.paper.group_layout, sort_keys=True), before)

        blank = self.client.post(f"{add_url}?group=type&sort=added", {"name": "   "})
        self.assertEqual(blank.status_code, 302)
        self.paper.refresh_from_db()
        self.assertEqual(json.dumps(self.paper.group_layout, sort_keys=True), before)

    def test_add_group_requires_login_and_post(self):
        add_url = reverse("notebook:paper_group_add", args=[self.paper.pk])
        self.assertEqual(self.client.get(add_url).status_code, 405)
        self.client.logout()
        anon = self.client.post(f"{add_url}?group=type", {"name": "谁都能加"})
        self.assertIn(anon.status_code, (302, 403))
        self.paper.refresh_from_db()
        self.assertEqual(self.paper.group_layout, {})

    def test_group_plus_goes_to_select_page_and_appends_to_group_end(self):
        """点某组「＋」→ 选题页（按钮叫「加入错题练习」）→ 选中的题接在该组原有题后面。"""
        extra = self.make_mistake(stem="简便计算：1/2 + 1/3 等于多少", difficulty=3)
        select_url = reverse("notebook:subject_detail", args=[self.subject.pk]) + "?" + urlencode(
            {
                "mode": "select",
                "add_paper": self.paper.pk,
                "bucket": 1,
                "bname": "应用题",
                "group": "type",
                "sort": "added",
            }
        )
        page = self.client.get(select_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "加入错题练习")
        self.assertNotContains(page, "生成错题练习")
        self.assertContains(page, "选好后加到")
        # 已经在练习里的两道题不再出现，只剩下还没加的新题
        self.assertNotContains(page, "8/9")
        self.assertNotContains(page, "圆的直径")
        self.assertContains(page, "1/2 + 1/3")
        self.assertContains(
            page, f'action="{reverse("notebook:paper_group_pick", args=[self.paper.pk])}"'
        )
        self.assertContains(page, 'data-add-mode="1"')
        self.assertContains(page, f'name="bname" value="应用题"')

        resp = self.client.post(
            reverse("notebook:paper_group_pick", args=[self.paper.pk]),
            {
                "ids": [str(extra.pk)],
                "bucket": "1",
                "bname": "应用题",
                "group": "type",
                "sort": "added",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"],
            f"{reverse('notebook:paper_print', args=[self.paper.pk])}?group=type&sort=added",
        )
        self.paper.refresh_from_db()
        self.assertEqual(
            set(self.paper.mistakes.values_list("id", flat=True)),
            {self.easy.pk, self.hard.pk, extra.pk},
        )
        groups = self.paper.group_layout["groups"]
        self.assertEqual([g["name"] for g in groups], ["计算题", "应用题"])
        self.assertEqual(groups[0]["ids"], [self.easy.pk])
        # 新题接在「应用题」原来那 1 道后面
        self.assertEqual(groups[1]["ids"], [self.hard.pk, extra.pk])
        self.assertEqual(self.paper.note, "3 道错题")

        preview = self.client.get(resp["Location"]).content.decode()
        self.assertIn("应用题 · 2", preview)
        self.assertIn("计算题 · 1", preview)
        self.assertLess(preview.index("圆的直径"), preview.index("1/2 + 1/3"))
        self.assertIn("1/2 + 1/3", preview[preview.index('id="q-3"') :])
        # 回到预览页时自动把排序面板支起来
        js = open(__import__("django.contrib.staticfiles").contrib.staticfiles.finders.find("js/app.js"), encoding="utf-8").read()
        self.assertIn("data-add-mode", js)

    def test_group_pick_gives_new_question_an_answer_when_answers_on(self):
        extra = self.make_mistake(stem="简便计算：1/5 + 1/5 等于多少", answer="2/5", difficulty=3)
        self.paper.answer_mode = "custom"
        self.paper.answers = {
            str(self.easy.pk): {"answer": "2/9", "analysis": "", "source": "ai"},
            str(self.hard.pk): {"answer": "78.5", "analysis": "", "source": "ai"},
        }
        self.paper.save()
        self.client.post(
            reverse("notebook:paper_group_pick", args=[self.paper.pk]),
            {
                "ids": [str(extra.pk)],
                "bucket": "0",
                "bname": "计算题",
                "group": "type",
                "sort": "added",
            },
        )
        self.paper.refresh_from_db()
        self.assertIn(str(extra.pk), self.paper.answers)
        self.assertEqual(self.paper.answers[str(extra.pk)]["answer"], "2/5")
        self.assertEqual(self.paper.answers[str(extra.pk)]["source"], "user")

    def test_group_pick_ignores_already_in_paper_and_empty_selection(self):
        pick_url = reverse("notebook:paper_group_pick", args=[self.paper.pk])
        base = {"bucket": "1", "bname": "应用题", "group": "type", "sort": "added"}
        empty = self.client.post(pick_url, base, follow=True)
        self.assertContains(empty, "先勾选要加的错题")
        again = self.client.post(pick_url, dict(base, ids=[str(self.easy.pk)]), follow=True)
        self.assertContains(again, "都已经在这份练习里了")
        self.paper.refresh_from_db()
        self.assertEqual(self.paper.mistakes.count(), 2)
        self.assertEqual(self.paper.group_layout, {})

    def test_group_remove_deletes_question_preview_and_answer(self):
        self.paper.group_layout = {
            "mode": "type",
            "groups": [
                {"name": "应用题", "ids": [self.hard.pk]},
                {"name": "计算题", "ids": [self.easy.pk]},
            ],
        }
        self.paper.answer_mode = "ai"
        self.paper.answers = {
            str(self.hard.pk): {"answer": "78.5 平方厘米", "analysis": "面积公式", "source": "ai"},
            str(self.easy.pk): {"answer": "2/9", "analysis": "除以 4 等于乘 1/4", "source": "ai"},
        }
        self.paper.save()
        url = reverse("notebook:paper_print", args=[self.paper.pk])
        before = self.client.get(url, {"group": "type", "sort": "added"}).content.decode()
        self.assertIn("圆的直径", before)
        self.assertIn("78.5 平方厘米", before)
        self.assertIn("应用题 · 1", before)

        resp = self.client.post(
            reverse("notebook:paper_group_remove", args=[self.paper.pk]),
            json.dumps({"id": self.hard.pk, "mode": "type"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "left": 1})
        self.paper.refresh_from_db()
        self.assertEqual(set(self.paper.mistakes.values_list("id", flat=True)), {self.easy.pk})
        self.assertEqual(self.paper.group_layout["groups"][0]["ids"], [])
        self.assertEqual(self.paper.group_layout["groups"][1]["ids"], [self.easy.pk])
        self.assertNotIn(str(self.hard.pk), self.paper.answers)
        self.assertIn(str(self.easy.pk), self.paper.answers)
        self.assertEqual(self.paper.note, "1 道错题")
        # 错题本里的原题还在
        self.assertTrue(Mistake.objects.filter(pk=self.hard.pk).exists())

        after = self.client.get(url, {"group": "type", "sort": "added"}).content.decode()
        self.assertNotIn("圆的直径", after)
        self.assertNotIn("78.5 平方厘米", after)
        self.assertIn("8/9", after)
        self.assertIn("2/9", after)
        self.assertIn("应用题 · 0", after)
        self.assertIn("计算题 · 1", after)
        # 剩下的那道题重新编号成第 1 题，没有第 2 题了
        self.assertIn('<span class="no">1.</span>', after)
        self.assertNotIn('<span class="no">2.</span>', after)
        self.assertNotIn('id="q-2"', after)

    def test_group_pick_and_remove_are_private(self):
        other = User.objects.create_user(username="other", password="pass12345678")
        other_mistake = self.make_mistake(owner=other, stem="别人的题", title="别人的题")
        other_paper = Paper.objects.create(owner=other, title="别人的卷", subject=self.subject)
        other_paper.mistakes.set([other_mistake])

        select_url = reverse("notebook:subject_detail", args=[self.subject.pk]) + "?" + urlencode(
            {
                "mode": "select",
                "add_paper": other_paper.pk,
                "bucket": 0,
                "group": "type",
                "sort": "added",
            }
        )
        self.assertEqual(self.client.get(select_url).status_code, 404)
        self.assertEqual(
            self.client.post(
                reverse("notebook:paper_group_pick", args=[other_paper.pk]),
                {"ids": [str(self.easy.pk)]},
            ).status_code,
            404,
        )
        remove_url = reverse("notebook:paper_group_remove", args=[self.paper.pk])
        self.assertEqual(self.client.get(remove_url).status_code, 405)
        bad = self.client.post(remove_url, "not json", content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        missing = self.client.post(
            remove_url,
            json.dumps({"id": other_mistake.pk, "mode": "type"}),
            content_type="application/json",
        )
        self.assertEqual(missing.status_code, 404)
        self.client.logout()
        anon = self.client.post(
            remove_url,
            json.dumps({"id": self.easy.pk, "mode": "type"}),
            content_type="application/json",
        )
        self.assertIn(anon.status_code, (302, 403))
        self.paper.refresh_from_db()
        self.assertEqual(self.paper.mistakes.count(), 2)

    def test_folder_paper_link_carries_back_to_folder(self):
        self.client.get(reverse("notebook:documents"))
        folder = Folder.objects.get(owner=self.user, is_paper=True)
        html = self.client.get(reverse("notebook:folder_detail", args=[folder.pk])).content.decode()
        self.assertIn(
            f'href="{reverse("notebook:paper_print", args=[self.paper.pk])}?from=folder&amp;back={folder.pk}"',
            html,
        )

    def test_paper_back_button_returns_to_source_folder(self):
        folder = Folder.objects.create(owner=self.user, name="默认文件夹", is_default=True)
        html = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"from": "folder", "back": folder.pk},
        ).content.decode()
        self.assertIn(
            f'<a class="back" href="{reverse("notebook:folder_detail", args=[folder.pk])}" aria-label="返回">',
            html,
        )

    def test_paper_back_ignores_foreign_folder(self):
        other = User.objects.create_user(username="other", password="pass12345678")
        foreign = Folder.objects.create(owner=other, name="别人的文件夹")
        html = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"from": "folder", "back": foreign.pk},
        ).content.decode()
        self.assertIn(
            f'<a class="back" href="{reverse("notebook:documents")}" aria-label="返回">',
            html,
        )

    def test_paper_source_survives_sort_rename_and_download(self):
        folder = Folder.objects.create(owner=self.user, name="默认文件夹", is_default=True)
        base = reverse("notebook:paper_print", args=[self.paper.pk])
        back = f"from=folder&back={folder.pk}"
        html = self.client.get(f"{base}?{back}").content.decode()
        self.assertIn(f"?group=type&amp;sort=added&amp;{back.replace('&', '&amp;')}", html)

        renamed = self.client.post(
            base, {"title": "改名后的卷子", "from": "folder", "back": folder.pk}
        )
        self.assertEqual(renamed["Location"], f"{base}?{back}")

        downloaded = self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]),
            {"format": "word", "from": "folder", "back": folder.pk},
        )
        self.assertIn(f"&{back}", downloaded["Location"])

    def test_download_lands_on_small_success_page(self):
        download = self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]),
            {"format": "pdf", "group": "type", "sort": "easy"},
        )
        doc = Document.objects.get()
        done = reverse("notebook:paper_exported", args=[self.paper.pk, doc.pk])
        self.assertEqual(
            download["Location"], f"{done}?group=type&sort=easy"
        )

        page = self.client.get(download["Location"])
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "已导出到「默认文件夹」")
        self.assertContains(page, doc.title)
        self.assertContains(page, "查看文档")
        self.assertContains(page, "继续打印")
        # 「继续打印」回到错题本里的错题打印页（这张卷子的科目），不是回预览
        self.assertContains(
            page,
            f'<a class="btn btn-primary" href="{reverse("notebook:subject_detail", args=[self.paper.subject_id])}">继续打印</a>',
            html=False,
        )
        self.assertContains(
            page,
            f'<a class="back" href="{reverse("notebook:paper_print", args=[self.paper.pk])}?group=type&amp;sort=easy" aria-label="回打印预览">',
            html=False,
        )
        self.assertContains(page, f'href="{reverse("notebook:folder_detail", args=[doc.folder.pk])}"', html=False)

        preview = self.client.get(
            reverse("notebook:paper_print", args=[self.paper.pk]),
            {"group": "type", "sort": "easy"},
        ).content.decode()
        self.assertNotIn("已导出到", preview)
        self.assertNotIn("result-bar", preview)

    def test_success_page_keeps_source_folder_and_blocks_others(self):
        folder = Folder.objects.create(owner=self.user, name="期末复习")
        self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]),
            {"format": "pdf", "folder": str(folder.pk), "from": "folder", "back": folder.pk},
        )
        doc = Document.objects.get()
        done = reverse("notebook:paper_exported", args=[self.paper.pk, doc.pk])
        page = self.client.get(f"{done}?group=tag&sort=added&from=folder&back={folder.pk}")
        self.assertContains(page, "已导出到「期末复习」")
        self.assertContains(
            page,
            f'{reverse("notebook:paper_print", args=[self.paper.pk])}?group=tag&amp;sort=added&amp;from=folder&amp;back={folder.pk}',
            html=False,
        )

        other = User.objects.create_user(username="other2", password="pass12345678")
        foreign = Document.objects.create(
            owner=other, title="别人的卷子.pdf", fmt="pdf", file="documents/x.pdf"
        )
        self.assertEqual(
            self.client.get(
                reverse("notebook:paper_exported", args=[self.paper.pk, foreign.pk])
            ).status_code,
            404,
        )
        self.client.logout()
        anon = self.client.get(done)
        self.assertIn(anon.status_code, (302, 403))

    def test_download_word_saves_into_default_folder(self):
        resp = self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]),
            {"format": "word", "group": "order", "sort": "added"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "已导出到")
        doc = Document.objects.get()
        self.assertEqual(doc.fmt, "word")
        self.assertTrue(doc.folder.is_default)
        self.assertEqual(doc.folder.name, "默认文件夹")
        self.assertGreater(doc.size_bytes, 100)
        self.assertTrue(doc.file.name.endswith(".doc"))
        self.paper.refresh_from_db()
        self.assertEqual(self.paper.export_count, 1)

    def test_download_pdf_is_real_pdf(self):
        folder = Folder.objects.create(owner=self.user, name="期末复习")
        self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]),
            {"format": "pdf", "folder": str(folder.pk)},
        )
        doc = Document.objects.get()
        self.assertEqual(doc.fmt, "pdf")
        self.assertEqual(doc.folder, folder)
        with doc.file.open("rb") as fh:
            self.assertEqual(fh.read(4), b"%PDF")

    def test_document_download_and_documents_page(self):
        self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]), {"format": "word"}
        )
        doc = Document.objects.get()
        page = self.client.get(reverse("notebook:documents"))
        self.assertContains(page, "默认文件夹")
        detail = self.client.get(reverse("notebook:folder_detail", args=[doc.folder.pk]))
        self.assertContains(detail, doc.title)
        self.assertContains(detail, self.paper.title)
        file_resp = self.client.get(reverse("notebook:document_download", args=[doc.pk]))
        self.assertEqual(file_resp.status_code, 200)
        self.assertIn("attachment", file_resp["Content-Disposition"])

    def test_folder_delete_moves_documents_to_default(self):
        folder = Folder.objects.create(owner=self.user, name="期末复习")
        self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]),
            {"format": "word", "folder": str(folder.pk)},
        )
        doc = Document.objects.get()
        resp = self.client.post(
            reverse("notebook:folder_delete", args=[folder.pk]), follow=True
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Folder.objects.filter(pk=folder.pk).exists())
        doc.refresh_from_db()
        self.assertTrue(doc.folder.is_default)

    def test_default_folder_cannot_be_deleted(self):
        default = Folder.objects.create(owner=self.user, name="默认文件夹", is_default=True)
        resp = self.client.post(
            reverse("notebook:folder_delete", args=[default.pk]), follow=True
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "默认文件夹不能删除")
        self.assertTrue(Folder.objects.filter(pk=default.pk).exists())

    def test_paper_delete(self):
        pk = self.paper.pk
        resp = self.client.post(reverse("notebook:paper_delete", args=[pk]), follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Paper.objects.filter(pk=pk).exists())

    def test_folder_rename(self):
        folder = Folder.objects.create(owner=self.user, name='期末复习')
        resp = self.client.post(
            reverse('notebook:folder_rename', args=[folder.pk]),
            {'name': '寒假复习'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['name'], '寒假复习')
        folder.refresh_from_db()
        self.assertEqual(folder.name, '寒假复习')

    def test_folder_rename_rejects_duplicate(self):
        Folder.objects.create(owner=self.user, name='数学')
        folder = Folder.objects.create(owner=self.user, name='期末复习')
        resp = self.client.post(
            reverse('notebook:folder_rename', args=[folder.pk]),
            {'name': '数学'},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['ok'])

    def test_folder_create(self):
        resp = self.client.post(
            reverse("notebook:folder_create"), {"name": "期末复习"}, follow=True
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Folder.objects.filter(owner=self.user, name="期末复习").exists())

    def test_paper_rename(self):
        resp = self.client.post(
            reverse("notebook:paper_rename", args=[self.paper.pk]),
            {"name": "期末冲刺卷"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["name"], "期末冲刺卷")
        self.paper.refresh_from_db()
        self.assertEqual(self.paper.title, "期末冲刺卷")

    def test_paper_rename_rejects_empty(self):
        resp = self.client.post(
            reverse("notebook:paper_rename", args=[self.paper.pk]), {"name": "  "}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])

    def test_document_rename_and_delete(self):
        self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]), {"format": "word"}
        )
        doc = Document.objects.get()
        resp = self.client.post(
            reverse("notebook:document_rename", args=[doc.pk]), {"name": "改过的文档"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["name"], "改过的文档")
        doc.refresh_from_db()
        self.assertEqual(doc.title, "改过的文档")

        folder_pk = doc.folder.pk
        resp = self.client.post(
            reverse("notebook:document_delete", args=[doc.pk]), follow=True
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Document.objects.filter(pk=doc.pk).exists())
        self.assertEqual(resp.redirect_chain[-1][0], reverse("notebook:folder_detail", args=[folder_pk]))

    def test_rename_paper_syncs_trace_title(self):
        self.client.post(reverse("notebook:paper_create"), {"ids": [self.easy.pk]})
        new_paper = Paper.objects.exclude(pk=self.paper.pk).get()
        self.client.post(
            reverse("notebook:paper_rename", args=[new_paper.pk]), {"name": "期末冲刺卷"}
        )
        trace = DocTrace.objects.get(kind="paper")
        self.assertEqual(trace.title, "期末冲刺卷")
        html = self.client.get(reverse("notebook:doc_traces")).content.decode()
        self.assertIn("期末冲刺卷", html)

    def test_rename_document_syncs_trace_title(self):
        self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]), {"format": "word"}
        )
        doc = Document.objects.get()
        self.client.post(
            reverse("notebook:document_rename", args=[doc.pk]), {"name": "期末冲刺卷.docx"}
        )
        trace = DocTrace.objects.get(kind="download")
        self.assertEqual(trace.title, "期末冲刺卷.docx")
        html = self.client.get(reverse("notebook:doc_traces")).content.decode()
        self.assertIn("期末冲刺卷.docx", html)

    def test_paper_delete_returns_to_folder(self):
        folder = Folder.objects.create(owner=self.user, name="默认文件夹", is_default=True)
        resp = self.client.post(
            reverse("notebook:paper_delete", args=[self.paper.pk]),
            {"next": reverse("notebook:folder_detail", args=[folder.pk])},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], reverse("notebook:folder_detail", args=[folder.pk])
        )

    def test_folder_detail_rows_use_arrow_not_trash(self):
        self.client.get(reverse("notebook:documents"))
        paper_folder = Folder.objects.get(owner=self.user, is_paper=True)
        page = self.client.get(reverse("notebook:folder_detail", args=[paper_folder.pk]))
        html = page.content.decode()
        self.assertIn('data-rename-url="/papers/%d/rename/"' % self.paper.pk, html)
        self.assertNotIn("icon-del", html)
        self.assertIn("doc-swipe", html)
        self.assertIn('class="row-go"', html)
        self.assertIn('class="row-del"', html)
        # 文件夹内部不再显示底部导航
        self.assertNotIn('class="tabbar"', html)

    def test_folder_detail_groups_by_date_and_folds_after_three(self):
        """文件夹里的文件和试卷按日期节点摆，每天最多 3 条，其余折进「更多记录」。"""
        for fmt in ("word", "pdf", "word", "pdf"):
            self.client.post(
                reverse("notebook:paper_download", args=[self.paper.pk]), {"format": fmt}
            )
        for i in range(3):
            Paper.objects.create(owner=self.user, title=f"加练第 {i + 1} 套", subject=self.subject)
        self.client.get(reverse("notebook:documents"))
        default = Folder.objects.get(owner=self.user, is_default=True)
        paper_folder = Folder.objects.get(owner=self.user, is_paper=True)

        docs_html = self.client.get(
            reverse("notebook:folder_detail", args=[default.pk])
        ).content.decode()
        self.assertIn('class="date-group"', docs_html)
        self.assertIn('class="date-head"', docs_html)
        self.assertEqual(docs_html.count("is-hidden-extra"), 1)
        self.assertIn("更多记录（1）", docs_html)
        self.assertIn('data-more-label="更多记录"', docs_html)
        self.assertEqual(docs_html.count('class="row-del"'), 4)

        papers_html = self.client.get(
            reverse("notebook:folder_detail", args=[paper_folder.pk])
        ).content.decode()
        self.assertEqual(papers_html.count("is-hidden-extra"), 1)
        self.assertIn("更多记录（1）", papers_html)
        self.assertEqual(papers_html.count('class="row-del"'), 4)

    def test_paper_folder_holds_all_papers_and_cannot_be_deleted(self):
        """组卷生成的试卷单独收在「试题卷文件夹」，默认文件夹只放文档。"""
        self.client.get(reverse("notebook:documents"))
        paper_folder = Folder.objects.get(owner=self.user, is_paper=True)
        self.assertEqual(paper_folder.name, "试题卷文件夹")

        listing = self.client.get(reverse("notebook:documents")).content.decode()
        self.assertIn("试题卷文件夹", listing)

        default = Folder.objects.get(owner=self.user, is_default=True)
        default_html = self.client.get(
            reverse("notebook:folder_detail", args=[default.pk])
        ).content.decode()
        self.assertNotIn(self.paper.title, default_html)

        paper_html = self.client.get(
            reverse("notebook:folder_detail", args=[paper_folder.pk])
        ).content.decode()
        self.assertIn(self.paper.title, paper_html)
        self.assertIn("份试卷", paper_html)

        resp = self.client.post(
            reverse("notebook:folder_delete", args=[paper_folder.pk]), follow=True
        )
        self.assertTrue(Folder.objects.filter(pk=paper_folder.pk).exists())
        self.assertContains(resp, "试题卷文件夹不能删除")

    def test_expanded_folder_row_keeps_full_width_layout(self):
        """展开后的行必须还是 block：变 flex 会把内容压窄、露出删除条。"""
        from django.contrib.staticfiles import finders

        css = open(finders.find("css/app.css"), encoding="utf-8").read()
        self.assertIn(
            ".date-group.is-expanded .doc-row.doc-swipe.is-hidden-extra { display: block; }",
            css,
        )
        # 隐藏规则必须排在 .doc-row.doc-swipe 之后，否则会被 display:block 盖掉
        self.assertLess(
            css.index(".doc-row.doc-swipe {"), css.index(".doc-row.doc-swipe.is-hidden-extra")
        )

    def test_folder_tools_search_filters_rows(self):
        """文件夹页顶部有搜索框：按名字过滤，其余文件不出现。"""
        self._make_doc("word")
        doc = Document.objects.latest("id")
        doc.title = "力学错题整理"
        doc.save(update_fields=["title"])
        self._make_doc("pdf")
        other = Document.objects.latest("id")
        other.title = "电路错题整理"
        other.save(update_fields=["title"])

        folder = Folder.objects.get(pk=doc.folder_id)
        page = self.client.get(
            reverse("notebook:folder_detail", args=[folder.pk]), {"q": "力学"}
        ).content.decode()
        self.assertIn('name="q"', page)
        self.assertIn("力学错题整理", page)
        self.assertNotIn("电路错题整理", page)

        # 搜不到时给一句提示
        empty = self.client.get(
            reverse("notebook:folder_detail", args=[folder.pk]), {"q": "物理"}
        ).content.decode()
        self.assertIn("没搜到名字里带「物理」的文件", empty)

    def test_folder_tools_batch_trash_marks_each_row(self):
        """垃圾桶入口：每行前面都有独立删除表单，并且要弹「取消/确定」确认。"""
        self._make_doc("word")
        doc = Document.objects.latest("id")
        folder = Folder.objects.get(pk=doc.folder_id)
        page = self.client.get(reverse("notebook:folder_detail", args=[folder.pk])).content.decode()
        self.assertIn('id="folder-batch-toggle"', page)
        self.assertIn("row-batch-del", page)
        self.assertIn(reverse("notebook:document_delete", args=[doc.pk]), page)
        self.assertIn("data-confirm=", page)
        # 确认弹窗按钮文案是“确定”，不是“删除”
        listing = self.client.get(reverse("notebook:documents")).content.decode()
        self.assertIn('id="dlg-confirm-ok">确定<', listing)

    def test_folder_clear_removes_all_documents(self):
        """点垃圾桶 → 确认弹窗 → 确定，清空这个文件夹里的文档。"""
        from django.contrib.staticfiles import finders

        self._make_doc("word")
        self._make_doc("pdf")
        folder = Folder.objects.get(pk=Document.objects.latest("id").folder_id)
        self.assertEqual(folder.documents.count(), 2)

        page = self.client.get(reverse("notebook:folder_detail", args=[folder.pk])).content.decode()
        self.assertIn('id="folder-clear-form"', page)
        self.assertIn(reverse("notebook:folder_clear", args=[folder.pk]), page)
        self.assertIn("会一起删掉，文件也会删掉，确定？", page)

        js = open(finders.find("js/app.js"), encoding="utf-8").read()
        self.assertIn("clearForm.requestSubmit", js)

        resp = self.client.post(
            reverse("notebook:folder_clear", args=[folder.pk]), follow=True
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(folder.documents.count(), 0)
        self.assertContains(resp, "已删除 2 个文档")

    def _make_doc(self, fmt="word"):
        self.client.post(
            reverse("notebook:paper_download", args=[self.paper.pk]), {"format": fmt}
        )
        return Document.objects.latest("id")

    def test_word_document_opens_in_app_with_three_actions(self):
        doc = self._make_doc("word")
        default = Folder.objects.get(owner=self.user, is_default=True)
        detail = self.client.get(reverse("notebook:folder_detail", args=[default.pk]))
        self.assertContains(
            detail, reverse("notebook:document_view", args=[doc.pk])
        )

        page = self.client.get(reverse("notebook:document_view", args=[doc.pk]))
        html = page.content.decode()
        self.assertEqual(page.status_code, 200)
        self.assertIn(reverse("notebook:document_inline", args=[doc.pk]), html)
        self.assertIn("编辑", html)
        self.assertIn("下载", html)
        self.assertIn("转发", html)
        self.assertNotIn('class="tabbar"', html)

    def test_pdf_document_view_has_no_edit_button(self):
        doc = self._make_doc("pdf")
        page = self.client.get(reverse("notebook:document_view", args=[doc.pk]))
        html = page.content.decode()
        self.assertNotIn('id="doc-edit"', html)
        self.assertIn('id="doc-download"', html)
        self.assertIn('id="share-open"', html)
        # PDF 走逐页图片预览，不丢给浏览器插件
        self.assertIn(reverse("notebook:document_page", args=[doc.pk, 1]), html)
        self.assertNotIn("<iframe", html)

    def test_pdf_page_renders_as_image(self):
        doc = self._make_doc("pdf")
        resp = self.client.get(reverse("notebook:document_page", args=[doc.pk, 1]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "image/jpeg")
        self.assertGreater(len(resp.content), 1000)

    def test_pdf_every_page_has_content(self):
        """多页 PDF 的每一页都要渲染出东西（PDFium 并发渲染曾经会返回空白页）。"""
        long_paper = Paper.objects.create(
            owner=self.user, title="多页卷子", subject=self.subject
        )
        long_paper.mistakes.set(
            [
                self.make_mistake(stem=f"第 {i} 题：计算 1/{i} + 1/{i + 1} 等于多少", difficulty=2)
                for i in range(1, 15)
            ]
        )
        self.client.post(
            reverse("notebook:paper_download", args=[long_paper.pk]), {"format": "pdf"}
        )
        doc = Document.objects.latest("id")
        page = self.client.get(reverse("notebook:document_view", args=[doc.pk]))
        total = len(page.context["page_numbers"])
        self.assertGreaterEqual(total, 2)
        bodies = []
        for n in (1, 2):
            resp = self.client.get(reverse("notebook:document_page", args=[doc.pk, n]))
            self.assertEqual(resp.status_code, 200)
            bodies.append(resp.content)
            again = self.client.get(reverse("notebook:document_page", args=[doc.pk, n]))
            self.assertEqual(resp.content, again.content)
        self.assertNotEqual(bodies[0], bodies[1])

    def test_document_inline_is_not_attachment(self):
        doc = self._make_doc("word")
        inline = self.client.get(reverse("notebook:document_inline", args=[doc.pk]))
        self.assertEqual(inline.status_code, 200)
        self.assertIn("text/html", inline["Content-Type"])
        self.assertFalse(inline["Content-Disposition"].startswith("attachment"))
        # Firefox 会按 X-Frame-Options 拦同源 iframe，必须是 SAMEORIGIN
        self.assertEqual(inline["X-Frame-Options"], "SAMEORIGIN")
        download = self.client.get(reverse("notebook:document_download", args=[doc.pk]))
        self.assertTrue(download["Content-Disposition"].startswith("attachment"))

    def test_word_preview_iframe_scales_images_to_screen(self):
        """App 里预览 Word：iframe 版额外补屏幕样式让图片按手机宽度缩放，原文件不动。"""
        doc = self._make_doc("word")
        inline = self.client.get(reverse("notebook:document_inline", args=[doc.pk]))
        body = b"".join(inline.streaming_content).decode("utf-8")
        self.assertIn('id="word-app-preview"', body)
        self.assertIn("max-width: 100% !important", body)
        self.assertIn("</body></html>", body)
        self.assertIn('class="qtable"', body)

        # 下载下来的文件 / 磁盘上的原文件里都没有这段预览样式，Word 打开还是 A4 排版
        download = self.client.get(reverse("notebook:document_download", args=[doc.pk]))
        self.assertNotIn("word-app-preview", b"".join(download.streaming_content).decode("utf-8", "ignore"))
        doc.file.open("rb")
        on_disk = doc.file.read().decode("utf-8", "ignore")
        doc.file.close()
        self.assertNotIn("word-app-preview", on_disk)

    def test_pdf_inline_not_touched_by_word_preview_style(self):
        doc = self._make_doc("pdf")
        inline = self.client.get(reverse("notebook:document_inline", args=[doc.pk]))
        self.assertNotIn(b"word-app-preview", b"".join(inline.streaming_content))

    def test_word_document_edit_saves_back(self):
        doc = self._make_doc("word")
        resp = self.client.post(
            reverse("notebook:document_save", args=[doc.pk]),
            {"html": "<h1>改过的标题</h1><p>改过的正文</p>"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        doc.refresh_from_db()
        doc.file.open("rb")
        content = doc.file.read().decode("utf-8")
        doc.file.close()
        self.assertIn("改过的标题", content)
        self.assertIn("<body", content)
        self.assertIn("</html>", content)



class ManageDashboardTests(BaseSetUp):
    """管理后台五大板块：1 用户管理 / 2 资料录入 / 3 录题详情 / 4 错题卷详情 / 5 使用详情。"""

    def setUp(self):
        super().setUp()
        self.chapter = Chapter.objects.create(
            subject=self.subject,
            version="renjiao",
            grade="六年级上学期",
            title="第一单元 分数乘法",
            summary="分数乘法的意义和计算",
            content="分数乘整数的意义\n分数乘分数的计算方法",
            exercises=[
                {"q": "3/8 × 4 等于多少？", "answer": "3/2", "analysis": "先约分再乘"}
            ],
            sort=1,
        )
        self.section = Section.objects.create(
            chapter=self.chapter,
            title="1.1 分数乘整数",
            content="分子乘整数，分母不变",
            exercises=[{"q": "2/9 × 3", "answer": "2/3", "analysis": ""}],
            sort=1,
        )
        self.login(self.admin)

    # ------------------------------------------------ 页面结构
    def test_manage_home_lists_five_sections_as_rows(self):
        resp = self.client.get(reverse("notebook:manage"))
        html = resp.content.decode()
        # 首页是一板块一栏：5 个入口按顺序排成行卡片
        keys = ["users", "library", "records", "papers", "usage"]
        positions = [html.index(f'data-entry="{k}"') for k in keys]
        self.assertEqual(positions, sorted(positions))
        for word in ["用户管理", "资料录入", "用户录题详情", "用户错题卷详情", "用户使用详情"]:
            self.assertIn(word, html)
        for name in ["manage_users", "manage_library", "manage_records", "manage_papers", "manage_usage"]:
            self.assertIn(f'href="{reverse(f"notebook:{name}")}"', html)
        # 旧的锚点胶囊导航没了，顶部 4 格总览还在
        self.assertNotIn("mg-jump", html)
        for anchor in ["#m-users", "#m-library", "#m-records", "#m-papers", "#m-usage"]:
            self.assertNotIn(f'href="{anchor}"', html)
        for word in ["注册用户", "错题总数", "试卷总数", "已懂占比"]:
            self.assertIn(word, html)
        # 右上角是「浏览器网页查看」，仍指向 /admin/；底部导航栏不显示
        self.assertIn("浏览器网页查看", html)
        self.assertNotIn("Django Admin", html)
        self.assertRegex(html, r'href="/admin/"[^>]*target="_blank"')
        self.assertNotIn('class="tabbar"', html)

    def test_manage_detail_pages_render_and_hide_tabbar(self):
        self.login(self.admin)
        urls = [
            reverse("notebook:manage"),
            reverse("notebook:manage_users"),
            reverse("notebook:manage_library"),
            reverse("notebook:manage_subject", args=[self.subject.pk]),
            reverse("notebook:manage_grade", args=[self.subject.pk, self.chapter.grade]),
            reverse(
                "notebook:manage_version",
                args=[self.subject.pk, self.chapter.grade, self.chapter.version],
            ),
            reverse("notebook:manage_chapter", args=[self.chapter.pk]),
            reverse("notebook:manage_chapter_overview", args=[self.chapter.pk]),
            reverse("notebook:manage_section", args=[self.section.pk]),
            reverse("notebook:manage_records"),
            reverse("notebook:manage_record_user", args=[self.user.pk]),
            reverse("notebook:manage_papers"),
            reverse("notebook:manage_paper_user", args=[self.user.pk]),
            reverse("notebook:manage_usage"),
        ]
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            self.assertNotIn('class="tabbar"', resp.content.decode(), url)

        # 资料录入逐层下钻：学科是一栏一个年级的长条，不再是嵌套折叠树
        lib_html = self.client.get(reverse("notebook:manage_library")).content.decode()
        self.assertIn(reverse("notebook:manage_subject", args=[self.subject.pk]), lib_html)
        self.assertIn("1 章", lib_html)
        # 学科长条可以左滑删除
        self.assertIn("lib-subj-swipe", lib_html)
        self.assertIn('data-swipe', lib_html)
        self.assertIn(
            f'action="{reverse("notebook:manage_subject_delete", args=[self.subject.pk])}"', lib_html
        )
        subject_html = self.client.get(
            reverse("notebook:manage_subject", args=[self.subject.pk])
        ).content.decode()
        self.assertEqual(subject_html.count('class="lib-row"'), 1)
        self.assertIn(self.chapter.grade, subject_html)
        self.assertIn(reverse("notebook:manage_grade", args=[self.subject.pk, self.chapter.grade]), subject_html)
        self.assertIn("删除所有创建的", subject_html)
        self.assertIn("data-lib-open", subject_html)
        self.assertNotIn("<details", subject_html)
        self.assertNotIn(self.section.title, subject_html)

        # 年级页：版本列表，人教版默认就有
        grade_html = self.client.get(
            reverse("notebook:manage_grade", args=[self.subject.pk, self.chapter.grade])
        ).content.decode()
        self.assertEqual(grade_html.count('class="lib-row"'), 1)
        self.assertIn("人教版", grade_html)
        self.assertIn(
            reverse("notebook:manage_version", args=[self.subject.pk, self.chapter.grade, "renjiao"]),
            grade_html,
        )

        # 版本页：章节列表
        version_html = self.client.get(
            reverse("notebook:manage_version", args=[self.subject.pk, self.chapter.grade, "renjiao"])
        ).content.decode()
        self.assertEqual(version_html.count('class="lib-row"'), 1)
        self.assertIn(self.chapter.title, version_html)
        self.assertIn(reverse("notebook:manage_chapter", args=[self.chapter.pk]), version_html)

        # 章节页：小节列表 + 整章内容折叠编辑
        chapter_html = self.client.get(
            reverse("notebook:manage_chapter", args=[self.chapter.pk])
        ).content.decode()
        self.assertEqual(chapter_html.count('class="lib-row"'), 1)
        self.assertIn(self.section.title, chapter_html)
        self.assertIn(reverse("notebook:manage_section", args=[self.section.pk]), chapter_html)
        # 章节总览做成和小节同款的长条，放在所有小节之上；整章内容不再折叠在底部
        self.assertIn("章节总览", chapter_html)
        self.assertIn(
            reverse("notebook:manage_chapter_overview", args=[self.chapter.pk]), chapter_html
        )
        self.assertLess(chapter_html.index("章节总览"), chapter_html.index(self.section.title))
        self.assertNotIn("<details", chapter_html)
        self.assertNotIn('name="chapter_id"', chapter_html)
        self.assertNotIn("整章内容", chapter_html)

        # 章节总览页：录整章简介、知识点讲解、随堂练习、视频讲解
        overview_html = self.client.get(
            reverse("notebook:manage_chapter_overview", args=[self.chapter.pk])
        ).content.decode()
        self.assertIn('name="chapter_id"', overview_html)
        self.assertIn("保存章节内容", overview_html)
        self.assertIn("章节简介", overview_html)
        self.assertIn("知识点讲解", overview_html)

        # 小节页：知识内容录入
        section_html = self.client.get(
            reverse("notebook:manage_section", args=[self.section.pk])
        ).content.decode()
        self.assertIn('name="section_id"', section_html)
        self.assertIn("保存知识内容", section_html)
        self.assertIn(self.section.title, section_html)

        # 录题 / 错题卷列表页一用户一栏，点进去才是该用户的轨迹 / 试卷
        rec_html = self.client.get(reverse("notebook:manage_records")).content.decode()
        self.assertIn(reverse("notebook:manage_record_user", args=[self.user.pk]), rec_html)
        rec_user_html = self.client.get(
            reverse("notebook:manage_record_user", args=[self.user.pk])
        ).content.decode()
        self.assertIn("拍照录入", rec_user_html)
        self.assertIn("资料录入", rec_user_html)
        paper_html = self.client.get(reverse("notebook:manage_papers")).content.decode()
        self.assertIn(reverse("notebook:manage_paper_user", args=[self.user.pk]), paper_html)
        paper_user_html = self.client.get(
            reverse("notebook:manage_paper_user", args=[self.user.pk])
        ).content.decode()
        self.assertIn("生成试卷", paper_user_html)
        self.assertIn("导出文件", paper_user_html)

    def test_manage_detail_pages_denied_for_student(self):
        self.login()  # 学生
        for name, args in [
            ("manage_users", []),
            ("manage_library", []),
            ("manage_subject", [self.subject.pk]),
            ("manage_grade", [self.subject.pk, self.chapter.grade]),
            ("manage_version", [self.subject.pk, self.chapter.grade, "renjiao"]),
            ("manage_chapter", [self.chapter.pk]),
            ("manage_chapter_overview", [self.chapter.pk]),
            ("manage_section", [self.section.pk]),
            ("manage_records", []),
            ("manage_record_user", [self.admin.pk]),
            ("manage_papers", []),
            ("manage_paper_user", [self.admin.pk]),
            ("manage_usage", []),
        ]:
            resp = self.client.get(reverse(f"notebook:{name}", args=args), follow=True)
            self.assertContains(resp, "仅管理员可访问")

    def test_manage_page_permission_for_new_endpoints(self):
        self.login()  # 学生
        before = User.objects.count()
        self.client.post(
            reverse("notebook:manage_user_add"),
            {"username": "hacker", "password": "hack123456"},
        )
        self.assertEqual(User.objects.count(), before)
        self.client.post(
            reverse("notebook:manage_chapter_delete", args=[self.chapter.pk])
        )
        self.assertTrue(Chapter.objects.filter(pk=self.chapter.pk).exists())
        self.client.post(
            reverse("notebook:manage_section_save"),
            {"chapter": self.chapter.pk, "title": "黑客小节"},
        )
        self.assertFalse(Section.objects.filter(title="黑客小节").exists())
        # 资料录入逐层页的建 / 改名 / 删 / 清空接口，学生一律用不了
        pk = self.subject.pk
        self.client.post(reverse("notebook:manage_grade_create", args=[pk]), {"grade": "五年级上学期"})
        self.assertEqual(GradeNode.objects.count(), 0)
        self.client.post(
            reverse("notebook:manage_grade_rename", args=[pk]),
            {"grade": self.chapter.grade, "name": "六年级下学期"},
        )
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.grade, "六年级上学期")
        self.client.post(reverse("notebook:manage_grade_delete", args=[pk]), {"grade": self.chapter.grade})
        self.assertTrue(Chapter.objects.filter(pk=self.chapter.pk).exists())
        self.client.post(reverse("notebook:manage_grades_clear", args=[pk]))
        self.assertTrue(Chapter.objects.filter(pk=self.chapter.pk).exists())
        self.client.post(
            reverse("notebook:manage_version_create", args=[pk]),
            {"grade": self.chapter.grade, "version": "beishida"},
        )
        self.assertEqual(VersionNode.objects.count(), 0)
        self.client.post(
            reverse("notebook:manage_version_rename", args=[pk]),
            {"grade": self.chapter.grade, "version": "renjiao", "name": "beishida"},
        )
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.version, "renjiao")
        self.client.post(
            reverse("notebook:manage_version_delete", args=[pk]),
            {"grade": self.chapter.grade, "version": "renjiao"},
        )
        self.client.post(
            reverse("notebook:manage_versions_clear", args=[pk]), {"grade": self.chapter.grade}
        )
        self.assertTrue(Chapter.objects.filter(pk=self.chapter.pk).exists())
        self.client.post(
            reverse("notebook:manage_chapter_create", args=[pk]),
            {"grade": self.chapter.grade, "version": "renjiao", "title": "黑客章节"},
        )
        self.assertFalse(Chapter.objects.filter(title="黑客章节").exists())
        self.client.post(
            reverse("notebook:manage_chapters_clear", args=[pk]),
            {"grade": self.chapter.grade, "version": "renjiao"},
        )
        self.assertTrue(Chapter.objects.filter(pk=self.chapter.pk).exists())
        self.client.post(reverse("notebook:manage_chapter_rename", args=[self.chapter.pk]), {"name": "黑客改名"})
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.title, "第一单元 分数乘法")
        self.client.post(reverse("notebook:manage_section_create", args=[self.chapter.pk]), {"title": "黑客新节"})
        self.assertFalse(Section.objects.filter(title="黑客新节").exists())
        self.client.post(reverse("notebook:manage_sections_clear", args=[self.chapter.pk]))
        self.assertTrue(Section.objects.filter(pk=self.section.pk).exists())
        self.client.post(reverse("notebook:manage_section_rename", args=[self.section.pk]), {"name": "黑客节"})
        self.section.refresh_from_db()
        self.assertEqual(self.section.title, "1.1 分数乘整数")
        # 学科列表的左滑删除接口，学生同样调不动
        self.client.post(reverse("notebook:manage_subject_delete", args=[pk]))
        self.assertTrue(Subject.objects.filter(pk=pk).exists())

    # ------------------------------------------------ 1 用户管理
    def test_manage_user_add_edit_and_delete(self):
        from django.contrib.auth import authenticate

        resp = self.client.post(
            reverse("notebook:manage_user_add"),
            {
                "username": "newkid",
                "password": "abc123456",
                "role": "student",
                "nickname": "小新",
                "grade": "六年级上学期",
                "school": "实验小学",
                "gender": "女",
                "email": "newkid@example.com",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], reverse("notebook:manage_users"))
        kid = User.objects.get(username="newkid")
        self.assertEqual(kid.profile.nickname, "小新")
        self.assertEqual(kid.profile.school, "实验小学")
        self.assertEqual(kid.profile.gender, "女")
        self.assertEqual(kid.profile.role, "student")
        self.assertEqual(kid.email, "newkid@example.com")
        self.assertIsNotNone(authenticate(username="newkid", password="abc123456"))

        # 重名、短密码都要挡掉
        resp = self.client.post(
            reverse("notebook:manage_user_add"),
            {"username": "newkid", "password": "abc123456"},
            follow=True,
        )
        self.assertContains(resp, "已经被占用")
        self.assertEqual(User.objects.filter(username="newkid").count(), 1)
        resp = self.client.post(
            reverse("notebook:manage_user_add"),
            {"username": "shortpwd", "password": "123"},
            follow=True,
        )
        self.assertContains(resp, "至少")
        self.assertFalse(User.objects.filter(username="shortpwd").exists())

        # 编辑：改账号、昵称、年级、角色、密码
        resp = self.client.post(
            reverse("notebook:manage_user_edit", args=[kid.pk]),
            {
                "username": "newkid2",
                "nickname": "小新改",
                "role": "admin",
                "grade": "初一上学期",
                "gender": "男",
                "school": "新学校",
                "email": "kid2@example.com",
                "password": "newpass123",
            },
        )
        self.assertEqual(resp.status_code, 302)
        kid.refresh_from_db()
        self.assertEqual(kid.username, "newkid2")
        self.assertEqual(kid.email, "kid2@example.com")
        self.assertEqual(kid.profile.nickname, "小新改")
        self.assertEqual(kid.profile.grade, "初一上学期")
        self.assertEqual(kid.profile.school, "新学校")
        self.assertEqual(kid.profile.gender, "男")
        self.assertEqual(kid.profile.role, "admin")
        self.assertIsNotNone(authenticate(username="newkid2", password="newpass123"))
        self.assertIsNone(authenticate(username="newkid2", password="abc123456"))

        # 密码留空不改密码
        self.client.post(
            reverse("notebook:manage_user_edit", args=[kid.pk]),
            {"username": "newkid2", "nickname": "小新再改", "role": "student", "grade": "六年级上学期", "password": ""},
        )
        kid.profile.refresh_from_db()
        self.assertEqual(kid.profile.nickname, "小新再改")
        self.assertEqual(kid.profile.role, "student")
        self.assertIsNotNone(authenticate(username="newkid2", password="newpass123"))

        # 编辑自己：账号、角色都不能被自己改没
        self.client.post(
            reverse("notebook:manage_user_edit", args=[self.admin.pk]),
            {"username": "hacked", "role": "student", "nickname": "老板", "grade": "六年级上学期"},
        )
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.username, "boss")
        self.assertEqual(self.admin.profile.role, "admin")

        # 删除用户：连带错题一起删；不能删自己
        m = self.make_mistake(owner=kid)
        resp = self.client.post(reverse("notebook:manage_user_delete", args=[kid.pk]))
        self.assertEqual(resp["Location"], reverse("notebook:manage_users"))
        self.assertFalse(User.objects.filter(pk=kid.pk).exists())
        self.assertFalse(Mistake.objects.filter(pk=m.pk).exists())
        self.client.post(reverse("notebook:manage_user_delete", args=[self.admin.pk]))
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_manage_page_shows_user_cards_with_edit_and_delete(self):
        resp = self.client.get(reverse("notebook:manage_users"))
        html = resp.content.decode()
        self.assertIn("＋ 新增用户", html)
        self.assertIn("编辑资料", html)
        self.assertIn("删除用户", html)
        self.assertIn("当前登录", html)
        self.assertIn(f'action="{reverse("notebook:manage_user_edit", args=[self.user.pk])}"', html)
        self.assertIn(f'action="{reverse("notebook:manage_user_delete", args=[self.user.pk])}"', html)

    # ------------------------------------------------ 2 资料录入
    def test_manage_chapter_save_parses_fields_and_video(self):
        resp = self.client.post(
            reverse("notebook:manage_chapter_save"),
            {
                "subject": self.subject.pk,
                "grade": "六年级上学期",
                "version": "beishida",
                "title": "第二单元 分数应用题",
                "summary": "应用题专项",
                "content": "段落一\n段落二",
                "exercises": "甲题 | 答案A | 解析A\n乙题｜答案B\n丙题",
                "video_url": "https://example.com/v1",
                "sort": "2",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"],
            reverse("notebook:manage_version", args=[self.subject.pk, "六年级上学期", "beishida"]),
        )
        chapter = Chapter.objects.get(title="第二单元 分数应用题")
        self.assertEqual(chapter.subject_id, self.subject.pk)
        self.assertEqual(chapter.version, "beishida")
        self.assertEqual(chapter.grade, "六年级上学期")
        self.assertEqual(chapter.summary, "应用题专项")
        self.assertEqual(chapter.paragraphs, ["段落一", "段落二"])
        self.assertEqual(chapter.video_url, "https://example.com/v1")
        self.assertEqual(chapter.sort, 2)
        self.assertEqual(
            chapter.exercises,
            [
                {"q": "甲题", "answer": "答案A", "analysis": "解析A"},
                {"q": "乙题", "answer": "答案B", "analysis": ""},
                {"q": "丙题", "answer": "", "analysis": ""},
            ],
        )

        # 视频链接开头不合规要拒绝，不落库
        resp = self.client.post(
            reverse("notebook:manage_chapter_save"),
            {"subject": self.subject.pk, "grade": "六年级上学期", "version": "sujiao", "title": "坏链接章节", "video_url": "javascript:alert(1)"},
            follow=True,
        )
        self.assertContains(resp, "http:// 或 https://")
        self.assertFalse(Chapter.objects.filter(title="坏链接章节").exists())

        # 同科目 + 年级 + 版本 + 同名要挡掉
        resp = self.client.post(
            reverse("notebook:manage_chapter_save"),
            {"subject": self.subject.pk, "grade": "六年级上学期", "version": "beishida", "title": "第二单元 分数应用题"},
            follow=True,
        )
        self.assertContains(resp, "同名章节")
        self.assertEqual(Chapter.objects.filter(title="第二单元 分数应用题").count(), 1)

        # 编辑章节：www 开头自动补 https://；不传 title 就保留原名
        resp = self.client.post(
            reverse("notebook:manage_chapter_save"),
            {
                "chapter_id": self.chapter.pk,
                "content": "新讲解一\n新讲解二",
                "exercises": "改后题 | 改后答案",
                "video_url": "www.bilibili.com/video/BV1xx",
                "sort": "1",
            },
        )
        self.assertEqual(
            resp["Location"], reverse("notebook:manage_chapter_overview", args=[self.chapter.pk])
        )
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.title, "第一单元 分数乘法")
        self.assertEqual(self.chapter.video_url, "https://www.bilibili.com/video/BV1xx")
        self.assertEqual(self.chapter.paragraphs, ["新讲解一", "新讲解二"])
        self.assertEqual(self.chapter.exercises, [{"q": "改后题", "answer": "改后答案", "analysis": ""}])

        # 章节名字靠双击标题改名，save 接口传了 title 也能改
        self.client.post(
            reverse("notebook:manage_chapter_save"),
            {"chapter_id": self.chapter.pk, "title": "第一单元 分数乘法（改）"},
        )
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.title, "第一单元 分数乘法（改）")

        # 删除章节：下面小节一起删，回到这个版本的章节列表
        grade, version = self.chapter.grade, self.chapter.version
        resp = self.client.post(reverse("notebook:manage_chapter_delete", args=[self.chapter.pk]))
        self.assertEqual(
            resp["Location"], reverse("notebook:manage_version", args=[self.subject.pk, grade, version])
        )
        self.assertFalse(Chapter.objects.filter(pk=self.chapter.pk).exists())
        self.assertFalse(Section.objects.filter(pk=self.section.pk).exists())

    def test_manage_section_save_edit_delete(self):
        resp = self.client.post(
            reverse("notebook:manage_section_save"),
            {
                "chapter": self.chapter.pk,
                "title": "1.2 分数乘分数",
                "content": "分子乘分子\n分母乘分母",
                "exercises": "题一 | 答一 | 析一",
                "video_url": "//example.com/v/2",
                "sort": "2",
            },
        )
        self.assertEqual(
            resp["Location"], reverse("notebook:manage_chapter", args=[self.chapter.pk])
        )
        sec = Section.objects.get(title="1.2 分数乘分数")
        self.assertEqual(sec.chapter_id, self.chapter.pk)
        self.assertEqual(sec.paragraphs, ["分子乘分子", "分母乘分母"])
        self.assertEqual(sec.video_url, "https://example.com/v/2")
        self.assertEqual(sec.exercises, [{"q": "题一", "answer": "答一", "analysis": "析一"}])

        # 同名小节挡掉
        resp = self.client.post(
            reverse("notebook:manage_section_save"),
            {"chapter": self.chapter.pk, "title": "1.2 分数乘分数"},
            follow=True,
        )
        self.assertContains(resp, "同名小节")
        self.assertEqual(Section.objects.filter(title="1.2 分数乘分数").count(), 1)

        # 编辑小节：不传 title 就保留原名（名字走双击标题改名）
        resp = self.client.post(
            reverse("notebook:manage_section_save"),
            {
                "section_id": sec.pk,
                "content": "只留一段",
                "video_url": "",
            },
        )
        self.assertEqual(resp["Location"], reverse("notebook:manage_section", args=[sec.pk]))
        sec.refresh_from_db()
        self.assertEqual(sec.title, "1.2 分数乘分数")
        self.assertEqual(sec.video_url, "")
        self.assertEqual(sec.paragraphs, ["只留一段"])

        # 传了 title 也能改
        self.client.post(
            reverse("notebook:manage_section_save"),
            {"section_id": sec.pk, "title": "1.2 分数乘分数（改）", "content": "只留一段"},
        )
        sec.refresh_from_db()
        self.assertEqual(sec.title, "1.2 分数乘分数（改）")

        # 删除小节：回到所属章节的小节列表
        resp = self.client.post(reverse("notebook:manage_section_delete", args=[sec.pk]))
        self.assertEqual(
            resp["Location"], reverse("notebook:manage_chapter", args=[self.chapter.pk])
        )
        self.assertFalse(Section.objects.filter(pk=sec.pk).exists())

    def test_video_card_shown_on_student_pages(self):
        self.login()  # 学生
        # 没配视频：小节页显示整理中的占位；章节页和章节总览里都没有视频卡
        page = self.client.get(reverse("notebook:section", args=[self.section.pk]))
        self.assertContains(page, "视频讲解还在整理")
        self.assertNotContains(page, "video-card")
        chapter_page = self.client.get(reverse("notebook:chapter", args=[self.chapter.pk]))
        self.assertNotContains(chapter_page, "video-card")
        overview_page = self.client.get(reverse("notebook:chapter_overview", args=[self.chapter.pk]))
        self.assertNotContains(overview_page, "video-card")

        # 小节挂了视频：小节页出现卡片，点进去是应用内播放页（不再直接跳浏览器）
        self.section.video_url = "https://example.com/section-video"
        self.section.save(update_fields=["video_url"])
        page = self.client.get(reverse("notebook:section", args=[self.section.pk]))
        self.assertContains(page, 'class="video-card"')
        self.assertContains(page, reverse("notebook:section_video", args=[self.section.pk]))
        self.assertNotContains(page, "点开在新窗口播放")
        self.assertNotContains(page, "视频讲解还在整理")
        # 不认识的网站：播放页给兜底外链按钮
        player = self.client.get(reverse("notebook:section_video", args=[self.section.pk]))
        self.assertContains(player, "https://example.com/section-video")
        self.assertContains(player, "在浏览器里打开")

        # 小节没配、章节配了：小节页回落到本章视频（同样走应用内播放页），章节总览里放视频卡
        self.section.video_url = ""
        self.section.save(update_fields=["video_url"])
        self.chapter.video_url = "https://example.com/chapter-video"
        self.chapter.save(update_fields=["video_url"])
        page = self.client.get(reverse("notebook:section", args=[self.section.pk]))
        self.assertContains(page, "本章视频讲解")
        self.assertContains(
            page,
            reverse("notebook:chapter_video", args=[self.chapter.pk]) + "?from=section&amp;sid=" + str(self.section.pk),
        )
        chapter_page = self.client.get(reverse("notebook:chapter", args=[self.chapter.pk]))
        self.assertNotContains(chapter_page, "video-card")  # 视频收进章节总览，不再单独挂在章节页底下
        self.assertContains(chapter_page, "有视频讲解")
        overview_page = self.client.get(reverse("notebook:chapter_overview", args=[self.chapter.pk]))
        self.assertContains(overview_page, "视频讲解")
        self.assertContains(overview_page, 'class="video-card"')
        self.assertContains(overview_page, reverse("notebook:chapter_video", args=[self.chapter.pk]))
        # 从章节总览进去的播放页，返回键回章节总览
        player = self.client.get(reverse("notebook:chapter_video", args=[self.chapter.pk]))
        self.assertContains(player, "返回章节总览")

    # ------------------------------------------------ 3/4/5 数据与统计
    def test_records_papers_and_usage_blocks_show_real_data(self):
        photo = self.make_mistake(
            owner=self.user, title="拍照录入的错题", stem="", from_library=False
        )
        lib1 = self.make_mistake(
            owner=self.user,
            title="化简比：0.6 ∶ 1.5",
            stem="化简比：0.6 ∶ 1.5",
            from_library=True,
        )
        lib2 = self.make_mistake(
            owner=self.user,
            title="化简比：0.6∶1.5",
            stem="化简比：0.6∶1.5",
            from_library=True,
        )
        paper = Paper.objects.create(
            owner=self.user, title="2026-12-18_第一套", grade="六年级上学期", subject=self.subject
        )
        paper.mistakes.set([photo, lib1])
        doc = Document.objects.create(
            owner=self.user, title="2026-12-18_第一套", grade="六年级上学期", fmt="word", size_bytes=2048
        )
        DocTrace.objects.create(
            owner=self.user, kind="download", title=doc.title, grade="六年级上学期", document=doc
        )

        # 板块 3：录题列表一用户一栏 → 点进用户看拍照 / 资料轨迹
        rec_html = self.client.get(reverse("notebook:manage_records")).content.decode()
        self.assertIn("共 3 条 · 拍照 1 条 · 资料 2 条", rec_html)
        rec_user = self.client.get(
            reverse("notebook:manage_record_user", args=[self.user.pk])
        ).content.decode()
        self.assertIn("拍照录入 <em>1</em>", rec_user)
        self.assertIn("资料录入 <em>2</em>", rec_user)
        self.assertIn("化简比：0.6 ∶ 1.5", rec_user)

        # 板块 4：错题卷列表 → 点进用户看生成试卷 / 导出文件
        papers_html = self.client.get(reverse("notebook:manage_papers")).content.decode()
        self.assertIn("生成试卷 1 份 · 导出文件 1 个", papers_html)
        paper_user = self.client.get(
            reverse("notebook:manage_paper_user", args=[self.user.pk])
        ).content.decode()
        self.assertIn("2026-12-18_第一套", paper_user)
        self.assertIn("生成试卷 <em>1</em>", paper_user)
        self.assertIn("导出文件 <em>1</em>", paper_user)

        # 板块 5：使用详情整页
        resp = self.client.get(reverse("notebook:manage_usage"))
        html = resp.content.decode()
        for word in [
            "今天", "近一周", "近一月", "活跃趋势",
            "高频录入错题", "资料里受青睐的错题",
        ]:
            self.assertIn(word, html)
        # 近 14 天趋势柱 14 根
        self.assertEqual(html.count('class="mg-bar-col"'), 14)

        usage = resp.context["usage"]
        self.assertEqual([w["key"] for w in usage["windows"]], ["today", "week", "month"])
        self.assertEqual(usage["windows"][0]["total"], 3)
        self.assertEqual(usage["windows"][0]["photo"], 1)
        self.assertEqual(usage["windows"][0]["library"], 2)
        self.assertEqual(usage["windows"][0]["papers"], 1)
        self.assertEqual(usage["windows"][0]["exports"], 1)
        self.assertEqual(usage["windows"][1]["total"], 3)
        self.assertEqual(usage["windows"][2]["total"], 3)
        self.assertEqual(len(usage["trend"]), 14)
        self.assertTrue(usage["trend"][-1]["is_today"])
        self.assertEqual(usage["trend"][-1]["total"], 3)
        # 同一道题空格不同也要归成一组，出现 2 次
        hot = {q["text"]: q for q in usage["hot_questions"]}
        ratio_key = next(k for k in hot if k.startswith("化简比：0.6"))
        self.assertEqual(hot[ratio_key]["count"], 2)
        self.assertEqual(hot[ratio_key]["library"], 2)
        self.assertIn("拍照图片题（未识别文字）", hot)
        self.assertEqual(hot["拍照图片题（未识别文字）"]["photo"], 1)
        # 资料青睐榜只算资料录入
        fav = {q["text"]: q for q in usage["favored"]}
        fav_key = next(k for k in fav if k.startswith("化简比：0.6"))
        self.assertEqual(fav[fav_key]["count"], 2)
        self.assertNotIn("拍照图片题（未识别文字）", fav)
        # 每个用户的使用情况
        mine = next(u for u in usage["user_usage"] if u["username"] == "stu")
        self.assertEqual((mine["today"], mine["week"], mine["month"], mine["papers"], mine["exports"]), (3, 3, 3, 1, 1))

    def test_usage_windows_respect_today_week_month_boundaries(self):
        now = timezone.now()

        def backdate(m, days):
            Mistake.objects.filter(pk=m.pk).update(created_at=now - timedelta(days=days))
            return m

        today_m = self.make_mistake(owner=self.user, from_library=False)
        week_m = backdate(self.make_mistake(owner=self.user, from_library=True, title="近一周题", stem="近一周题"), 3)
        prev_m = backdate(self.make_mistake(owner=self.user, from_library=False, title="前七天题", stem="前七天题"), 10)
        month_m = backdate(self.make_mistake(owner=self.user, from_library=True, title="近一月题", stem="近一月题"), 20)
        old_m = backdate(self.make_mistake(owner=self.user, from_library=False, title="老题", stem="老题"), 45)
        resp = self.client.get(reverse("notebook:manage_usage"))
        usage = resp.context["usage"]
        today, week, month = usage["windows"]
        self.assertEqual(today["total"], 1)
        self.assertEqual(week["total"], 2)
        self.assertEqual(month["total"], 4)
        self.assertEqual(month["photo"], 2)   # today_m + prev_m（月内），old_m 不算
        self.assertEqual(month["library"], 2)  # week_m + month_m
        # 趋势里今天 1 条、前 14 天内 3 条，不含 20 天前和 45 天前
        self.assertEqual(usage["trend"][-1]["total"], 1)
        self.assertEqual(sum(t["total"] for t in usage["trend"]), 3)
        # 高频榜只算近 30 天：老题不在里面
        hot_texts = [q["text"] for q in usage["hot_questions"]]
        self.assertNotIn("老题", hot_texts)
        self.assertIn("近一周题", hot_texts)

    def test_parse_exercises_and_group_questions_helpers(self):
        from .views import _group_questions, _parse_exercises

        rows = _parse_exercises("\n  \nA题 | 答案A | 解析A\nB题｜答案B\nC题\n  | 只有答案 ")
        self.assertEqual(
            rows,
            [
                {"q": "A题", "answer": "答案A", "analysis": "解析A"},
                {"q": "B题", "answer": "答案B", "analysis": ""},
                {"q": "C题", "answer": "", "analysis": ""},
            ],
        )

        class Dummy:
            def __init__(self, subject, stem="", title="", from_library=False, owner_id=1):
                self.subject = subject
                self.subject_id = subject.pk
                self.stem = stem
                self.title = title
                self.from_library = from_library
                self.owner_id = owner_id

        subject = self.subject
        groups = _group_questions(
            [
                Dummy(subject, stem="计算：8/9 ÷ 4", from_library=True),
                Dummy(subject, stem="计算： 8/9÷4 ", from_library=False, owner_id=2),
                Dummy(subject, title="拍照录入的错题", owner_id=1),
                Dummy(subject, title="拍照录入的错题", owner_id=2),
                Dummy(self.english, stem="Read the sentence"),
            ]
        )
        by_text = {g["text"]: g for g in groups}
        self.assertEqual(by_text["计算：8/9 ÷ 4"]["count"], 2)
        self.assertEqual(by_text["计算：8/9 ÷ 4"]["library"], 1)
        self.assertEqual(by_text["计算：8/9 ÷ 4"]["user_count"], 2)
        self.assertEqual(by_text["拍照图片题（未识别文字）"]["count"], 2)
        self.assertEqual(by_text["拍照图片题（未识别文字）"]["subject_label"], "数学")
        self.assertIn("Read the sentence", by_text)


class UploadedVideoTests(BaseSetUp):
    """后台上传视频文件：存在站内、学生端应用内 <video> 播放（支持 Range 拖进度条）。"""

    VIDEO = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256))

    def setUp(self):
        super().setUp()
        self._media = tempfile.mkdtemp()
        self._override = override_settings(MEDIA_ROOT=self._media)
        self._override.enable()
        self.addCleanup(self._override.disable)
        self.addCleanup(shutil.rmtree, self._media, True)
        self.chapter = Chapter.objects.create(
            subject=self.subject,
            version="renjiao",
            grade="六年级上学期",
            title="第一单元 分数乘法",
            summary="分数乘整数",
            content="分数乘整数，分母不变。\n能约分的先约分。",
            exercises=[{"q": "3/8 × 4 = ?", "answer": "3/2", "analysis": "12/8 约分"}],
            sort=1,
        )
        self.section = Section.objects.create(
            chapter=self.chapter, title="1.1 分数乘整数", content="讲解一", sort=1
        )

    def _video(self, name="第一章 认识计算机.mp4", data=None):
        return SimpleUploadedFile(name, data if data is not None else self.VIDEO, content_type="video/mp4")

    def _post_chapter(self, **extra):
        follow = extra.pop("follow", False)
        payload = {
            "chapter_id": self.chapter.pk,
            "title": self.chapter.title,
            "grade": self.chapter.grade,
            "version": self.chapter.version,
            "summary": self.chapter.summary,
            "content": self.chapter.content,
            "exercises": "3/8 × 4 = ? | 3/2 | 12/8 约分",
            "video_url": "",
            "sort": "1",
        }
        payload.update(extra)
        return self.client.post(reverse("notebook:manage_chapter_save"), payload, follow=follow)

    def _post_section(self, **extra):
        follow = extra.pop("follow", False)
        payload = {
            "section_id": self.section.pk,
            "title": self.section.title,
            "content": self.section.content,
            "exercises": "",
            "video_url": "",
            "sort": "1",
        }
        payload.update(extra)
        return self.client.post(reverse("notebook:manage_section_save"), payload, follow=follow)

    def test_admin_uploads_chapter_video_and_student_plays_in_app(self):
        self.login(self.admin)
        # 后台章节总览页：表单支持文件上传，有文件选择框
        page = self.client.get(reverse("notebook:manage_chapter_overview", args=[self.chapter.pk]))
        self.assertContains(page, 'enctype="multipart/form-data"')
        self.assertContains(page, 'name="video_file"')
        self.assertContains(page, "直接上传视频文件")

        resp = self._post_chapter(video_file=self._video())
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], reverse("notebook:manage_chapter_overview", args=[self.chapter.pk])
        )
        self.chapter.refresh_from_db()
        self.assertTrue(self.chapter.video_file.name.startswith("videos/chapters/"))
        self.assertTrue(self.chapter.video_file.name.endswith(".mp4"))
        self.assertTrue(os.path.exists(self.chapter.video_file.path))

        # 后台页面能看到「已上传」和移除勾选；列表里的概览也显示有视频
        page = self.client.get(reverse("notebook:manage_chapter_overview", args=[self.chapter.pk]))
        self.assertContains(page, "已上传：videos/chapters/")
        self.assertContains(page, 'name="remove_video_file"')
        ch_list = self.client.get(reverse("notebook:manage_chapter", args=[self.chapter.pk]))
        self.assertContains(ch_list, "有视频")

        # 学生端：章节页提示有视频、章节总览里出现视频卡；不出现第三方外链
        self.login()
        ch_page = self.client.get(reverse("notebook:chapter", args=[self.chapter.pk]))
        self.assertContains(ch_page, "有视频讲解")
        overview = self.client.get(reverse("notebook:chapter_overview", args=[self.chapter.pk]))
        self.assertContains(overview, 'class="video-card"')
        self.assertContains(overview, reverse("notebook:chapter_video", args=[self.chapter.pk]))

        # 应用内播放页：用 <video> 原生播放站内文件，不是 iframe 也不是外链
        player = self.client.get(reverse("notebook:chapter_video", args=[self.chapter.pk])).content.decode()
        self.assertIn("<video", player)
        self.assertNotIn("<iframe", player)
        file_url = reverse("notebook:chapter_video_file", args=[self.chapter.pk])
        self.assertIn('src="' + file_url + '"', player)
        self.assertIn("不依赖第三方网站", player)
        self.assertNotIn("在浏览器里打开", player)

        # 视频流：整段 200、带 Accept-Ranges / Content-Length / video/mp4
        stream = self.client.get(file_url)
        self.assertEqual(stream.status_code, 200)
        self.assertEqual(stream["Content-Type"], "video/mp4")
        self.assertEqual(stream["Accept-Ranges"], "bytes")
        self.assertEqual(stream["Content-Length"], str(len(self.VIDEO)))
        self.assertEqual(b"".join(stream.streaming_content), self.VIDEO)

        # Range 拖进度条：bytes=0-9 返回 206 和正确的片段
        part = self.client.get(file_url, HTTP_RANGE="bytes=0-9")
        self.assertEqual(part.status_code, 206)
        self.assertEqual(part["Content-Range"], f"bytes 0-9/{len(self.VIDEO)}")
        self.assertEqual(part["Content-Length"], "10")
        self.assertEqual(b"".join(part.streaming_content), self.VIDEO[:10])
        # 开区间 bytes=10-
        tail = self.client.get(file_url, HTTP_RANGE="bytes=10-")
        self.assertEqual(tail.status_code, 206)
        self.assertEqual(b"".join(tail.streaming_content), self.VIDEO[10:])
        # 后缀 bytes=-16：最后 16 个字节
        suffix = self.client.get(file_url, HTTP_RANGE="bytes=-16")
        self.assertEqual(suffix.status_code, 206)
        self.assertEqual(b"".join(suffix.streaming_content), self.VIDEO[-16:])
        # 越界的 Range 返回 416，并告诉浏览器文件实际大小
        bad = self.client.get(file_url, HTTP_RANGE="bytes=99999-")
        self.assertEqual(bad.status_code, 416)
        self.assertEqual(bad["Content-Range"], f"bytes */{len(self.VIDEO)}")

        # 没登录不能直接拉视频流
        self.client.logout()
        anon = self.client.get(file_url)
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login", anon["Location"])

    def test_uploaded_file_wins_over_link_and_can_be_replaced_or_removed(self):
        self.login(self.admin)
        # 既有 B 站链接又传了文件：优先播上传的文件
        self._post_chapter(
            video_url="https://www.bilibili.com/video/BV1SHCszjE97/",
            video_file=self._video("lesson-a.mp4", b"AAA" * 40),
        )
        self.chapter.refresh_from_db()
        old_name = self.chapter.video_file.name
        player = self.client.get(reverse("notebook:chapter_video", args=[self.chapter.pk])).content.decode()
        self.assertIn("<video", player)
        self.assertNotIn("<iframe", player)

        # 再传一个新文件：替换旧的，旧文件从磁盘删掉
        self._post_chapter(video_file=self._video("lesson-b.mp4", b"BBB" * 40))
        self.chapter.refresh_from_db()
        self.assertNotEqual(self.chapter.video_file.name, old_name)
        self.assertFalse(os.path.exists(os.path.join(self._media, old_name)))
        stream = self.client.get(reverse("notebook:chapter_video_file", args=[self.chapter.pk]))
        self.assertEqual(b"".join(stream.streaming_content), b"BBB" * 40)

        # 勾选移除且没传新文件：清空上传的视频，回落到视频链接（B 站内嵌）
        self._post_chapter(remove_video_file="1", video_url="https://www.bilibili.com/video/BV1SHCszjE97/")
        self.chapter.refresh_from_db()
        self.assertFalse(self.chapter.video_file)
        player = self.client.get(reverse("notebook:chapter_video", args=[self.chapter.pk])).content.decode()
        self.assertIn("<iframe", player)
        self.assertNotIn("<video", player)
        self.assertEqual(
            self.client.get(reverse("notebook:chapter_video_file", args=[self.chapter.pk])).status_code, 404
        )

    def test_section_upload_and_chapter_file_fallback(self):
        self.login(self.admin)
        self._post_chapter(video_file=self._video("ch.mp4", b"C" * 64))

        # 小节没传视频：小节页卡片回落到「本章视频」，播放页直接用本章上传的文件
        self.login()
        sec_page = self.client.get(reverse("notebook:section", args=[self.section.pk])).content.decode()
        self.assertIn("本章视频讲解", sec_page)
        self.assertIn(
            reverse("notebook:chapter_video", args=[self.chapter.pk]) + "?from=section&amp;sid=" + str(self.section.pk),
            sec_page,
        )
        self.assertNotIn("视频讲解还在整理", sec_page)
        player = self.client.get(reverse("notebook:section_video", args=[self.section.pk])).content.decode()
        self.assertIn("<video", player)
        self.assertIn(reverse("notebook:chapter_video_file", args=[self.chapter.pk]), player)
        stream = self.client.get(reverse("notebook:section_video_file", args=[self.section.pk]))
        self.assertEqual(b"".join(stream.streaming_content), b"C" * 64)

        # 小节自己传了视频：优先播小节的
        self.login(self.admin)
        page = self.client.get(reverse("notebook:manage_section", args=[self.section.pk]))
        self.assertContains(page, 'enctype="multipart/form-data"')
        self.assertContains(page, 'name="video_file"')
        self._post_section(video_file=self._video("sec.mp4", b"S" * 32))
        self.section.refresh_from_db()
        self.assertTrue(self.section.video_file.name.startswith("videos/sections/"))
        ch_list = self.client.get(reverse("notebook:manage_chapter", args=[self.chapter.pk]))
        self.assertContains(ch_list, "有视频")

        self.login()
        sec_page = self.client.get(reverse("notebook:section", args=[self.section.pk])).content.decode()
        self.assertIn(reverse("notebook:section_video", args=[self.section.pk]), sec_page)
        player = self.client.get(reverse("notebook:section_video", args=[self.section.pk])).content.decode()
        self.assertIn("<video", player)
        self.assertIn(reverse("notebook:section_video_file", args=[self.section.pk]), player)
        self.assertIn("小节视频讲解", player)
        stream = self.client.get(reverse("notebook:section_video_file", args=[self.section.pk]))
        self.assertEqual(b"".join(stream.streaming_content), b"S" * 32)
        # 章节那一份流不受影响
        stream = self.client.get(reverse("notebook:chapter_video_file", args=[self.chapter.pk]))
        self.assertEqual(b"".join(stream.streaming_content), b"C" * 64)

        # 移除小节的视频：又回落到本章上传的文件
        self.login(self.admin)
        self._post_section(remove_video_file="1")
        self.section.refresh_from_db()
        self.assertFalse(self.section.video_file)
        self.login()
        stream = self.client.get(reverse("notebook:section_video_file", args=[self.section.pk]))
        self.assertEqual(b"".join(stream.streaming_content), b"C" * 64)

    def test_bad_video_upload_rejected_and_student_cannot_upload(self):
        self.login(self.admin)
        # 不支持的格式：不落库，给出提示
        resp = self._post_chapter(video_file=SimpleUploadedFile("virus.exe", b"MZ", content_type="application/octet-stream"), follow=True)
        self.assertContains(resp, "视频只支持 mp4 / webm / mov")
        self.chapter.refresh_from_db()
        self.assertFalse(self.chapter.video_file)

        # 文件太大：同样拒绝
        with mock.patch("notebook.views._VIDEO_UPLOAD_LIMIT", 10):
            resp = self._post_chapter(video_file=self._video("big.mp4"), follow=True)
        self.assertContains(resp, "视频文件太大了")
        self.chapter.refresh_from_db()
        self.assertFalse(self.chapter.video_file)

        # 新建章节时也能顺带传视频
        resp = self.client.post(
            reverse("notebook:manage_chapter_save"),
            {
                "subject": self.subject.pk,
                "grade": "六年级上学期",
                "version": "beishida",
                "title": "视频章节",
                "video_url": "",
                "video_file": self._video("new-ch.mp4", b"N" * 20),
            },
        )
        self.assertEqual(resp.status_code, 302)
        new_ch = Chapter.objects.get(title="视频章节")
        self.assertTrue(new_ch.video_file.name.endswith(".mp4"))
        self.assertTrue(os.path.exists(new_ch.video_file.path))

        # 学生调不动这两个上传 / 保存接口
        self.login()
        self._post_chapter(video_file=self._video("hack.mp4", b"H" * 20))
        self.chapter.refresh_from_db()
        self.assertFalse(self.chapter.video_file)
        self._post_section(video_file=self._video("hack2.mp4", b"H" * 20))
        self.section.refresh_from_db()
        self.assertFalse(self.section.video_file)


class LibraryDrillDownTests(BaseSetUp):
    """管理后台 2 资料录入：学科 → 年级 → 版本 → 章节 → 小节逐层下钻（新建 / 双击改名 / 单删 / 清空）。"""

    def setUp(self):
        super().setUp()
        self.login(self.admin)
        self.pk = self.subject.pk

    def _subject_page(self):
        return self.client.get(reverse("notebook:manage_subject", args=[self.pk]))

    def _grade_page(self, grade="六年级上学期"):
        return self.client.get(reverse("notebook:manage_grade", args=[self.pk, grade]))

    def _version_page(self, grade="六年级上学期", version="renjiao"):
        return self.client.get(reverse("notebook:manage_version", args=[self.pk, grade, version]))

    # ------------------------------------------------ 第一层：年级
    def test_grade_create_list_and_order(self):
        html = self._subject_page().content.decode()
        self.assertEqual(html.count('class="lib-row"'), 0)
        self.assertIn("还没有创建年级", html)
        self.assertNotIn("删除所有创建的", html)  # 还没建过东西就不显示清空按钮
        self.assertIn("data-lib-open", html)
        self.assertIn("lib-add-btn", html)

        # 右上角「＋」建年级
        resp = self.client.post(
            reverse("notebook:manage_grade_create", args=[self.pk]), {"grade": "六年级上学期"}
        )
        self.assertEqual(resp["Location"], reverse("notebook:manage_subject", args=[self.pk]))
        self.assertTrue(GradeNode.objects.filter(subject=self.subject, grade="六年级上学期").exists())

        # 重复建要拦下来
        resp = self.client.post(
            reverse("notebook:manage_grade_create", args=[self.pk]),
            {"grade": "六年级上学期"},
            follow=True,
        )
        self.assertContains(resp, "已经有「六年级上学期」了")
        self.assertEqual(GradeNode.objects.filter(subject=self.subject).count(), 1)

        # 不在选项里的年级挡掉
        resp = self.client.post(
            reverse("notebook:manage_grade_create", args=[self.pk]), {"grade": "大一上学期"}, follow=True
        )
        self.assertContains(resp, "年级要从列表里选")
        self.assertEqual(GradeNode.objects.filter(subject=self.subject).count(), 1)

        # 再建一个更低的年级；章节里用过的年级也要出现；列表按年级顺序排
        self.client.post(reverse("notebook:manage_grade_create", args=[self.pk]), {"grade": "五年级上学期"})
        Chapter.objects.create(subject=self.subject, grade="四年级上学期", version="renjiao", title="章节甲")
        resp = self._subject_page()
        html = resp.content.decode()
        self.assertEqual(html.count('class="lib-row"'), 3)
        # 列表按年级顺序排（一年级 → 高三）
        self.assertEqual(
            [r["title"] for r in resp.context["rows"]],
            ["四年级上学期", "五年级上学期", "六年级上学期"],
        )
        self.assertIn("删除所有创建的", html)
        self.assertIn(f'action="{reverse("notebook:manage_grade_delete", args=[self.pk])}"', html)
        self.assertIn('data-rename-kind="grade"', html)
        self.assertIn("lib-rename-options", html)
        # 创建弹层只列还没建过的年级
        opts = [g for g, _ in resp.context["grade_options"]]
        for existed in ["四年级上学期", "五年级上学期", "六年级上学期"]:
            self.assertNotIn(existed, opts)
        self.assertIn("三年级上学期", opts)

    # ------------------------------------------------ 第二层：版本
    def test_version_renjiao_default_and_create(self):
        html = self._grade_page().content.decode()
        self.assertEqual(html.count('class="lib-row"'), 1)
        self.assertIn("人教版", html)
        self.assertNotIn("删除所有创建的", html)  # 只有默认的人教版、没章节，不给清空
        self.assertIn(
            reverse("notebook:manage_version", args=[self.pk, "六年级上学期", "renjiao"]), html
        )

        resp = self.client.post(
            reverse("notebook:manage_version_create", args=[self.pk]),
            {"grade": "六年级上学期", "version": "beishida"},
        )
        self.assertEqual(
            resp["Location"], reverse("notebook:manage_grade", args=[self.pk, "六年级上学期"])
        )
        node = GradeNode.objects.get(subject=self.subject, grade="六年级上学期")
        self.assertTrue(node.version_nodes.filter(version="beishida").exists())

        # 重复 / 想建人教版 / 乱填版本代码都挡掉
        resp = self.client.post(
            reverse("notebook:manage_version_create", args=[self.pk]),
            {"grade": "六年级上学期", "version": "beishida"},
            follow=True,
        )
        self.assertContains(resp, "已经有「北师大版」了")
        resp = self.client.post(
            reverse("notebook:manage_version_create", args=[self.pk]),
            {"grade": "六年级上学期", "version": "renjiao"},
            follow=True,
        )
        self.assertContains(resp, "人教版默认就有")
        resp = self.client.post(
            reverse("notebook:manage_version_create", args=[self.pk]),
            {"grade": "六年级上学期", "version": "heiban"},
            follow=True,
        )
        self.assertContains(resp, "版本要从列表里选")
        # 年级不合法退回学科页
        resp = self.client.post(
            reverse("notebook:manage_version_create", args=[self.pk]),
            {"grade": "大一上学期", "version": "sujiao"},
        )
        self.assertEqual(resp["Location"], reverse("notebook:manage_subject", args=[self.pk]))

        # 章节里用过、但没建版本节点的版本也会列出来；顺序按 VERSION_CHOICES，人教版永远第一行
        Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="sujiao", title="章节乙")
        resp = self._grade_page()
        html = resp.content.decode()
        self.assertEqual(html.count('class="lib-row"'), 3)
        # 顺序按 VERSION_CHOICES，人教版永远第一行
        self.assertEqual(
            [r["title"] for r in resp.context["rows"]], ["人教版", "北师大版", "苏教版"]
        )
        self.assertIn("删除所有创建的", html)
        self.assertIn("1 章 · 0 小节", html)
        self.assertIn('data-rename-kind="version"', html)
        codes = [code for code, _ in resp.context["version_options"]]
        for existed in ["renjiao", "beishida", "sujiao"]:
            self.assertNotIn(existed, codes)
        self.assertIn("tongbian", codes)

    # ------------------------------------------------ 第三、四层：章节 / 小节
    def test_chapter_and_section_create_rename_delete(self):
        # 建章节：空名挡掉
        resp = self.client.post(
            reverse("notebook:manage_chapter_create", args=[self.pk]),
            {"grade": "六年级上学期", "version": "renjiao", "title": "  "},
            follow=True,
        )
        self.assertContains(resp, "章节名称不能为空")
        self.assertEqual(Chapter.objects.filter(subject=self.subject).count(), 0)

        resp = self.client.post(
            reverse("notebook:manage_chapter_create", args=[self.pk]),
            {"grade": "六年级上学期", "version": "renjiao", "title": "第一单元 分数乘法"},
        )
        self.assertEqual(
            resp["Location"],
            reverse("notebook:manage_version", args=[self.pk, "六年级上学期", "renjiao"]),
        )
        ch = Chapter.objects.get(title="第一单元 分数乘法")
        self.assertEqual(ch.content, "")
        self.assertEqual(ch.subject_id, self.pk)

        # 同名挡掉；版本页能看到这一章，点进去是章节页地址
        resp = self.client.post(
            reverse("notebook:manage_chapter_create", args=[self.pk]),
            {"grade": "六年级上学期", "version": "renjiao", "title": "第一单元 分数乘法"},
            follow=True,
        )
        self.assertContains(resp, "同名章节")
        self.assertEqual(Chapter.objects.filter(subject=self.subject).count(), 1)
        html = self._version_page().content.decode()
        self.assertEqual(html.count('class="lib-row"'), 1)
        self.assertIn(f'data-href="{reverse("notebook:manage_chapter", args=[ch.pk])}"', html)
        self.assertIn("还没小节", html)

        # 双击章节标题改名（JSON 接口）
        resp = self.client.post(
            reverse("notebook:manage_chapter_rename", args=[ch.pk]), {"name": "第一单元 分数乘法（上）"}
        )
        self.assertEqual(resp.json(), {"ok": True, "name": "第一单元 分数乘法（上）"})
        ch.refresh_from_db()
        self.assertEqual(ch.title, "第一单元 分数乘法（上）")
        resp = self.client.post(reverse("notebook:manage_chapter_rename", args=[ch.pk]), {"name": "  "})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])
        # 同级重名挡掉
        ch2 = Chapter.objects.create(
            subject=self.subject, grade="六年级上学期", version="renjiao", title="第二单元"
        )
        resp = self.client.post(
            reverse("notebook:manage_chapter_rename", args=[ch2.pk]), {"name": "第一单元 分数乘法（上）"}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("同名章节", resp.json()["error"])
        ch2.refresh_from_db()
        self.assertEqual(ch2.title, "第二单元")
        ch2.delete()

        # 建小节
        resp = self.client.post(
            reverse("notebook:manage_section_create", args=[ch.pk]), {"title": "  "}, follow=True
        )
        self.assertContains(resp, "小节名称不能为空")
        resp = self.client.post(
            reverse("notebook:manage_section_create", args=[ch.pk]), {"title": "1.1 分数乘整数"}
        )
        self.assertEqual(resp["Location"], reverse("notebook:manage_chapter", args=[ch.pk]))
        sec = Section.objects.get(chapter=ch, title="1.1 分数乘整数")
        self.assertEqual(sec.content, "")
        resp = self.client.post(
            reverse("notebook:manage_section_create", args=[ch.pk]), {"title": "1.1 分数乘整数"}, follow=True
        )
        self.assertContains(resp, "同名小节")

        # 章节页：小节列表 + 整章内容折叠编辑
        html = self.client.get(reverse("notebook:manage_chapter", args=[ch.pk])).content.decode()
        self.assertEqual(html.count('class="lib-row"'), 1)
        self.assertIn('data-href="' + reverse("notebook:manage_section", args=[sec.pk]) + '"', html)
        self.assertIn("删除所有创建的", html)
        self.assertIn("章节总览", html)

        # 双击小节标题改名
        resp = self.client.post(
            reverse("notebook:manage_section_rename", args=[sec.pk]), {"name": "1.1 分数乘整数（一课时）"}
        )
        self.assertEqual(resp.json(), {"ok": True, "name": "1.1 分数乘整数（一课时）"})
        sec.refresh_from_db()
        self.assertEqual(sec.title, "1.1 分数乘整数（一课时）")
        sec2 = Section.objects.create(chapter=ch, title="1.2 分数乘分数")
        resp = self.client.post(
            reverse("notebook:manage_section_rename", args=[sec2.pk]), {"name": "1.1 分数乘整数（一课时）"}
        )
        self.assertEqual(resp.status_code, 400)
        sec2.refresh_from_db()
        self.assertEqual(sec2.title, "1.2 分数乘分数")

        # 单个删小节（最左的删除按钮）
        resp = self.client.post(reverse("notebook:manage_section_delete", args=[sec2.pk]))
        self.assertEqual(resp["Location"], reverse("notebook:manage_chapter", args=[ch.pk]))
        self.assertFalse(Section.objects.filter(pk=sec2.pk).exists())
        self.assertTrue(Section.objects.filter(pk=sec.pk).exists())

        # 单个删章节：下面的小节一起删，回到版本页
        resp = self.client.post(reverse("notebook:manage_chapter_delete", args=[ch.pk]))
        self.assertEqual(
            resp["Location"],
            reverse("notebook:manage_version", args=[self.pk, "六年级上学期", "renjiao"]),
        )
        self.assertFalse(Chapter.objects.filter(pk=ch.pk).exists())
        self.assertFalse(Section.objects.filter(pk=sec.pk).exists())

    # ------------------------------------------------ 章节总览（整章内容）
    def test_chapter_overview_row_and_page(self):
        ch = Chapter.objects.create(
            subject=self.subject,
            grade="六年级上学期",
            version="renjiao",
            title="第一单元 分数乘法",
            summary="分数乘法的意义和计算",
            content="分数乘整数的意义",
            exercises=[{"q": "3/8 × 4 = ?", "answer": "3/2", "analysis": "先约分再乘"}],
            sort=1,
        )
        sec = Section.objects.create(chapter=ch, title="1.1 分数乘整数", sort=1)

        # 章节页：章节总览长条排在小节上面，样式和小节长条同款（lib-row），但没有删除按钮
        html = self.client.get(reverse("notebook:manage_chapter", args=[ch.pk])).content.decode()
        overview_url = reverse("notebook:manage_chapter_overview", args=[ch.pk])
        self.assertIn(f'href="{overview_url}"', html)
        self.assertIn('class="lib-row lib-row-overview"', html)
        self.assertLess(html.index("章节总览"), html.index(sec.title))
        self.assertIn("有简介", html)
        self.assertIn("随堂练习 1 道", html)
        # 总览行没有删除按钮（页面里只有小节那一个删除表单）
        self.assertEqual(html.count('class="lib-del"'), 1)
        self.assertNotIn("<details", html)

        # 章节总览页：整章简介、知识点讲解、随堂练习、视频讲解都能改
        page = self.client.get(overview_url)
        self.assertEqual(page.status_code, 200)
        page_html = page.content.decode()
        self.assertIn('name="chapter_id"', page_html)
        self.assertIn("保存章节内容", page_html)
        self.assertIn("分数乘法的意义和计算", page_html)
        self.assertIn("3/8 × 4 = ? | 3/2 | 先约分再乘", page_html)

        resp = self.client.post(
            reverse("notebook:manage_chapter_save"),
            {
                "chapter_id": ch.pk,
                "summary": "改过的简介",
                "content": "新知识点一\n新知识点二",
                "exercises": "新题 | 新答案",
                "video_url": "https://example.com/v",
                "sort": "3",
            },
        )
        self.assertEqual(resp["Location"], overview_url)
        ch.refresh_from_db()
        self.assertEqual(ch.summary, "改过的简介")
        self.assertEqual(ch.paragraphs, ["新知识点一", "新知识点二"])
        self.assertEqual(ch.exercises, [{"q": "新题", "answer": "新答案", "analysis": ""}])
        self.assertEqual(ch.video_url, "https://example.com/v")

        # 没填内容时总览行提示还没填
        empty = Chapter.objects.create(
            subject=self.subject, grade="六年级上学期", version="renjiao", title="空章节"
        )
        html = self.client.get(reverse("notebook:manage_chapter", args=[empty.pk])).content.decode()
        self.assertIn("还没填", html)
        self.assertIn("章节总览", html)

        # 学生进不去章节总览页
        self.login()
        resp = self.client.get(overview_url, follow=True)
        self.assertContains(resp, "仅管理员可访问")

    # ------------------------------------------------ 学科列表：左滑删除科目
    def test_library_subject_swipe_delete(self):
        # 正常删除：科目连同年级节点 / 版本节点 / 章节 / 小节一起删掉
        sci = Subject.objects.create(name="科学")
        node = GradeNode.objects.create(subject=sci, grade="六年级上学期")
        VersionNode.objects.create(grade_node=node, version="beishida")
        ch = Chapter.objects.create(subject=sci, grade="六年级上学期", version="beishida", title="第一章")
        sec = Section.objects.create(chapter=ch, title="1.1")

        html = self.client.get(reverse("notebook:manage_library")).content.decode()
        self.assertIn(f'action="{reverse("notebook:manage_subject_delete", args=[sci.pk])}"', html)
        self.assertIn("向左滑动学科长条可以删除科目", html)

        resp = self.client.post(reverse("notebook:manage_subject_delete", args=[sci.pk]), follow=True)
        self.assertContains(resp, "科目已删除")
        self.assertFalse(Subject.objects.filter(pk=sci.pk).exists())
        self.assertFalse(Chapter.objects.filter(pk=ch.pk).exists())
        self.assertFalse(Section.objects.filter(pk=sec.pk).exists())
        self.assertFalse(GradeNode.objects.filter(pk=node.pk).exists())
        self.assertFalse(VersionNode.objects.filter(grade_node_id=node.pk).exists())

        # 科目下还有错题：不能删（错题 → 科目是 PROTECT），给出提示
        phys = self.physics
        self.make_mistake(subject=phys)
        resp = self.client.post(reverse("notebook:manage_subject_delete", args=[phys.pk]), follow=True)
        self.assertContains(resp, "还有错题")
        self.assertTrue(Subject.objects.filter(pk=phys.pk).exists())

        # 清掉错题之后可以删
        Mistake.objects.filter(subject=phys).delete()
        self.client.post(reverse("notebook:manage_subject_delete", args=[phys.pk]))
        self.assertFalse(Subject.objects.filter(pk=phys.pk).exists())

        # 学生调这个接口删不掉
        self.login()
        self.client.post(reverse("notebook:manage_subject_delete", args=[self.pk]))
        self.assertTrue(Subject.objects.filter(pk=self.pk).exists())

    # ------------------------------------------------ 年级 / 版本改名
    def test_grade_and_version_rename_json(self):
        self.client.post(reverse("notebook:manage_grade_create", args=[self.pk]), {"grade": "六年级上学期"})
        self.client.post(reverse("notebook:manage_grade_create", args=[self.pk]), {"grade": "五年级上学期"})
        self.client.post(
            reverse("notebook:manage_version_create", args=[self.pk]),
            {"grade": "六年级上学期", "version": "beishida"},
        )
        ch = Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="beishida", title="第一单元")
        Section.objects.create(chapter=ch, title="1.1", content="讲解")
        self.subject.refresh_from_db()

        rename_grade = reverse("notebook:manage_grade_rename", args=[self.pk])
        # 改成已经存在的年级 → 拒绝
        resp = self.client.post(rename_grade, {"grade": "六年级上学期", "name": "五年级上学期"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("已经有", resp.json()["error"])
        # 不在选项里 → 拒绝
        resp = self.client.post(rename_grade, {"grade": "六年级上学期", "name": "大一上学期"})
        self.assertEqual(resp.status_code, 400)
        # 正常改名：章节、年级节点一起搬过去，返回新年级页地址让前端跳转
        resp = self.client.post(rename_grade, {"grade": "六年级上学期", "name": "六年级下学期"})
        self.assertEqual(
            resp.json(),
            {
                "ok": True,
                "name": "六年级下学期",
                "url": reverse("notebook:manage_grade", args=[self.pk, "六年级下学期"]),
            },
        )
        ch.refresh_from_db()
        self.assertEqual(ch.grade, "六年级下学期")
        self.assertFalse(GradeNode.objects.filter(subject=self.subject, grade="六年级上学期").exists())
        node = GradeNode.objects.get(subject=self.subject, grade="六年级下学期")
        self.assertTrue(node.version_nodes.filter(version="beishida").exists())
        self.assertEqual(Section.objects.filter(chapter=ch).count(), 1)

        rename_version = reverse("notebook:manage_version_rename", args=[self.pk])
        back = reverse("notebook:manage_grade", args=[self.pk, "六年级下学期"])
        # 改成人教版 → 拒绝（默认版本不用改过去）
        resp = self.client.post(rename_version, {"grade": "六年级下学期", "version": "beishida", "name": "renjiao"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("默认版本", resp.json()["error"])
        # 不在选项里 → 拒绝
        resp = self.client.post(rename_version, {"grade": "六年级下学期", "version": "beishida", "name": "heiban"})
        self.assertEqual(resp.status_code, 400)
        # 正常改名：章节和版本节点一起改，返回年级页地址
        resp = self.client.post(rename_version, {"grade": "六年级下学期", "version": "beishida", "name": "sujiao"})
        self.assertEqual(resp.json(), {"ok": True, "name": "苏教版", "url": back})
        ch.refresh_from_db()
        self.assertEqual(ch.version, "sujiao")
        node = GradeNode.objects.get(subject=self.subject, grade="六年级下学期")
        self.assertEqual(list(node.version_nodes.values_list("version", flat=True)), ["sujiao"])
        # 改成已存在的版本 → 拒绝
        self.client.post(
            reverse("notebook:manage_version_create", args=[self.pk]),
            {"grade": "六年级下学期", "version": "beishida"},
        )
        resp = self.client.post(rename_version, {"grade": "六年级下学期", "version": "sujiao", "name": "beishida"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("已经有", resp.json()["error"])
        # 人教版那一行改成已存在的版本也拒绝；改成没人用的版本可以把章节搬过去
        resp = self.client.post(rename_version, {"grade": "六年级下学期", "version": "renjiao", "name": "beishida"})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(rename_version, {"grade": "六年级下学期", "version": "renjiao", "name": "tongbian"})
        self.assertEqual(resp.json(), {"ok": True, "name": "统编版", "url": back})

    # ------------------------------------------------ 单删 / 清空
    def test_delete_and_clear_semantics(self):
        node = GradeNode.objects.create(subject=self.subject, grade="六年级上学期")
        VersionNode.objects.create(grade_node=node, version="beishida")
        ch_a = Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="beishida", title="A")
        sec_a = Section.objects.create(chapter=ch_a, title="A1")
        ch_b = Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="renjiao", title="B")

        # 版本页左上角清空：只清这个版本的章节，版本节点留着
        resp = self.client.post(
            reverse("notebook:manage_chapters_clear", args=[self.pk]),
            {"grade": "六年级上学期", "version": "beishida"},
        )
        self.assertEqual(
            resp["Location"],
            reverse("notebook:manage_version", args=[self.pk, "六年级上学期", "beishida"]),
        )
        self.assertFalse(Chapter.objects.filter(pk=ch_a.pk).exists())
        self.assertFalse(Section.objects.filter(pk=sec_a.pk).exists())
        self.assertTrue(VersionNode.objects.filter(grade_node=node, version="beishida").exists())
        self.assertTrue(Chapter.objects.filter(pk=ch_b.pk).exists())

        # 年级页左上角清空：清掉这个年级的全部版本和章节，年级本身保留
        Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="beishida", title="C")
        resp = self.client.post(
            reverse("notebook:manage_versions_clear", args=[self.pk]), {"grade": "六年级上学期"}
        )
        self.assertEqual(
            resp["Location"], reverse("notebook:manage_grade", args=[self.pk, "六年级上学期"])
        )
        self.assertFalse(Chapter.objects.filter(subject=self.subject, grade="六年级上学期").exists())
        self.assertTrue(GradeNode.objects.filter(subject=self.subject, grade="六年级上学期").exists())
        self.assertFalse(VersionNode.objects.filter(grade_node=node).exists())

        # 单个删版本：该版本章节 + 版本节点删掉，年级还在
        node = GradeNode.objects.get(subject=self.subject, grade="六年级上学期")
        VersionNode.objects.create(grade_node=node, version="sujiao")
        ch_d = Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="sujiao", title="D")
        resp = self.client.post(
            reverse("notebook:manage_version_delete", args=[self.pk]),
            {"grade": "六年级上学期", "version": "sujiao"},
        )
        self.assertEqual(
            resp["Location"], reverse("notebook:manage_grade", args=[self.pk, "六年级上学期"])
        )
        self.assertFalse(Chapter.objects.filter(pk=ch_d.pk).exists())
        self.assertTrue(GradeNode.objects.filter(subject=self.subject, grade="六年级上学期").exists())
        self.assertFalse(VersionNode.objects.filter(grade_node=node, version="sujiao").exists())
        # 人教版那一行也能单删（只删它下面的章节，不报错）
        ch_e = Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="renjiao", title="E")
        self.client.post(
            reverse("notebook:manage_version_delete", args=[self.pk]),
            {"grade": "六年级上学期", "version": "renjiao"},
        )
        self.assertFalse(Chapter.objects.filter(pk=ch_e.pk).exists())
        self.client.post(
            reverse("notebook:manage_version_delete", args=[self.pk]),
            {"grade": "六年级上学期", "version": "renjiao"},
        )
        self.assertTrue(GradeNode.objects.filter(subject=self.subject, grade="六年级上学期").exists())

        # 章节页左上角清空小节；单个删小节
        ch_f = Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="renjiao", title="F")
        Section.objects.create(chapter=ch_f, title="F1")
        Section.objects.create(chapter=ch_f, title="F2")
        resp = self.client.post(reverse("notebook:manage_sections_clear", args=[ch_f.pk]))
        self.assertEqual(resp["Location"], reverse("notebook:manage_chapter", args=[ch_f.pk]))
        self.assertFalse(Section.objects.filter(chapter=ch_f).exists())
        self.assertTrue(Chapter.objects.filter(pk=ch_f.pk).exists())

        s3 = Section.objects.create(chapter=ch_f, title="F3")
        resp = self.client.post(reverse("notebook:manage_section_delete", args=[s3.pk]))
        self.assertEqual(resp["Location"], reverse("notebook:manage_chapter", args=[ch_f.pk]))
        self.assertFalse(Section.objects.filter(pk=s3.pk).exists())

        # 单个删章节：下面的小节一起删
        s4 = Section.objects.create(chapter=ch_f, title="F4")
        resp = self.client.post(reverse("notebook:manage_chapter_delete", args=[ch_f.pk]))
        self.assertEqual(
            resp["Location"],
            reverse("notebook:manage_version", args=[self.pk, "六年级上学期", "renjiao"]),
        )
        self.assertFalse(Chapter.objects.filter(pk=ch_f.pk).exists())
        self.assertFalse(Section.objects.filter(pk=s4.pk).exists())

        # 单个删年级：年级节点 + 章节 + 小节一起删
        ch_g = Chapter.objects.create(subject=self.subject, grade="六年级上学期", version="renjiao", title="G")
        sg = Section.objects.create(chapter=ch_g, title="G1")
        resp = self.client.post(
            reverse("notebook:manage_grade_delete", args=[self.pk]), {"grade": "六年级上学期"}
        )
        self.assertEqual(resp["Location"], reverse("notebook:manage_subject", args=[self.pk]))
        self.assertFalse(Chapter.objects.filter(pk=ch_g.pk).exists())
        self.assertFalse(Section.objects.filter(pk=sg.pk).exists())
        self.assertFalse(GradeNode.objects.filter(subject=self.subject, grade="六年级上学期").exists())

        # 学科页「删除所有创建的」：全部清掉，学科本身还在
        GradeNode.objects.create(subject=self.subject, grade="五年级上学期")
        Chapter.objects.create(subject=self.subject, grade="四年级上学期", version="renjiao", title="H")
        resp = self.client.post(reverse("notebook:manage_grades_clear", args=[self.pk]))
        self.assertEqual(resp["Location"], reverse("notebook:manage_subject", args=[self.pk]))
        self.assertEqual(GradeNode.objects.filter(subject=self.subject).count(), 0)
        self.assertEqual(Chapter.objects.filter(subject=self.subject).count(), 0)
        self.assertTrue(Subject.objects.filter(pk=self.pk).exists())


class ClassroomTests(BaseSetUp):
    """创建班级：管理后台建班 + 邀请码 + 学生加入 + 转发错题文件到班级 + 教师分享文件夹。"""

    @classmethod
    def setUpClass(cls):
        cls._cls_media = tempfile.mkdtemp()
        cls._cls_override = override_settings(MEDIA_ROOT=cls._cls_media)
        cls._cls_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._cls_override.disable()
        shutil.rmtree(cls._cls_media, ignore_errors=True)

    def make_class(self, **kwargs):
        data = {
            "owner": self.admin,
            "subject_name": "数学",
            "school": "重庆三峡科技大学",
            "name": "六年级 3 班",
            "teacher_name": "何老师",
            "invite_code": "ABC234",
        }
        data.update(kwargs)
        return Classroom.objects.create(**data)

    def make_doc(self, owner=None, title="期末错题精选.txt", body=b"hello-share"):
        owner = owner or self.admin
        from .views import default_folder

        return Document.objects.create(
            owner=owner,
            folder=default_folder(owner),
            title=title,
            fmt="txt",
            size_bytes=len(body),
            file=SimpleUploadedFile("share.txt", body),
        )

    def share(self, classroom, doc):
        return self.client.post(
            reverse("notebook:document_share_class", args=[doc.pk]),
            {"classroom": classroom.pk},
        )

    # ------------------------------------------------ 管理后台：创建班级
    def test_manage_home_adds_classes_entry_and_fab_page(self):
        self.login(self.admin)
        home = self.client.get(reverse("notebook:manage")).content.decode()
        keys = ["users", "library", "records", "papers", "usage", "classes"]
        positions = [home.index(f'data-entry="{k}"') for k in keys]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("创建班级", home)
        self.assertIn(f'href="{reverse("notebook:manage_classes")}"', home)

        page = self.client.get(reverse("notebook:manage_classes")).content.decode()
        self.assertIn(f'href="{reverse("notebook:manage_class_create")}"', page)
        self.assertIn('class="fab-add"', page)
        self.assertIn("还没有创建班级", page)
        self.assertNotIn('class="tabbar"', page)

        form = self.client.get(reverse("notebook:manage_class_create")).content.decode()
        for field in ["subject_name", "school", "name", "teacher_name"]:
            self.assertIn(f'name="{field}"', form)
        for label in ["学科名字", "所属学校", "班级名字", "教师名字"]:
            self.assertIn(label, form)
        self.assertNotIn('class="tabbar"', form)

    def test_create_class_validates_and_shows_invite_code(self):
        self.login(self.admin)
        bad = self.client.post(reverse("notebook:manage_class_create"), {"name": "只填了班级"})
        self.assertEqual(bad.status_code, 200)
        self.assertContains(bad, "都要填上")
        self.assertEqual(Classroom.objects.count(), 0)

        resp = self.client.post(
            reverse("notebook:manage_class_create"),
            {
                "subject_name": "数学",
                "school": "重庆三峡科技大学",
                "name": "六年级 3 班",
                "teacher_name": "何老师",
            },
            follow=True,
        )
        self.assertRedirects(resp, reverse("notebook:manage_classes"))
        classroom = Classroom.objects.get()
        self.assertEqual(classroom.owner, self.admin)
        self.assertEqual(len(classroom.invite_code), 6)
        self.assertTrue(classroom.invite_code.isupper())
        self.assertContains(resp, "六年级 3 班")
        self.assertContains(resp, "何老师")
        self.assertContains(resp, classroom.invite_code)
        self.assertContains(resp, f'data-copy-code="{classroom.invite_code}"')

        # 第二个班自动拿到不同邀请码
        self.client.post(
            reverse("notebook:manage_class_create"),
            {"subject_name": "英语", "school": "重庆三峡科技大学", "name": "六年级 4 班", "teacher_name": "李老师"},
        )
        codes = list(Classroom.objects.values_list("invite_code", flat=True))
        self.assertEqual(len(codes), 2)
        self.assertEqual(len(set(codes)), 2)

    def test_only_manager_can_open_class_pages(self):
        self.login(self.user)
        for name in ["manage_classes", "manage_class_create"]:
            resp = self.client.get(reverse(f"notebook:{name}"))
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp["Location"], reverse("notebook:home"))

    # ------------------------------------------------ 学生端：加入班级
    def test_mine_shows_join_class_only_for_student(self):
        self.login(self.user)
        page = self.client.get(reverse("notebook:mine")).content.decode()
        self.assertIn("加入班级", page)
        self.assertIn(f'href="{reverse("notebook:join_class")}"', page)

        self.login(self.admin)
        admin_page = self.client.get(reverse("notebook:mine")).content.decode()
        self.assertIn(f'href="{reverse("notebook:manage")}"', admin_page)
        self.assertNotIn(f'href="{reverse("notebook:join_class")}"', admin_page)

    def test_join_class_with_invite_code(self):
        classroom = self.make_class()
        self.login(self.user)
        page = self.client.get(reverse("notebook:join_class")).content.decode()
        self.assertIn("输入邀请码", page)
        self.assertIn("我加入的班级", page)

        bad = self.client.post(reverse("notebook:join_class"), {"code": "ZZZZ99"}, follow=True)
        self.assertContains(bad, "邀请码不对")
        self.assertEqual(ClassMember.objects.count(), 0)

        ok = self.client.post(reverse("notebook:join_class"), {"code": " abc234 "}, follow=True)
        self.assertContains(ok, "已加入「六年级 3 班」")
        self.assertContains(ok, classroom.name)
        member = ClassMember.objects.get()
        self.assertEqual(member.student, self.user)
        self.assertEqual(member.classroom, classroom)

        mine = self.client.get(reverse("notebook:mine")).content.decode()
        self.assertIn("已加入 1 个", mine)

        again = self.client.post(reverse("notebook:join_class"), {"code": classroom.invite_code}, follow=True)
        self.assertContains(again, "你已经加入了")
        self.assertEqual(ClassMember.objects.count(), 1)

    def test_join_page_class_arrow_goes_straight_to_teacher_shared_folder(self):
        classroom = self.make_class()
        ClassMember.objects.create(classroom=classroom, student=self.user)
        self.login(self.user)
        # 老师还没发文件：箭头先退回文档页
        page = self.client.get(reverse("notebook:join_class")).content.decode()
        self.assertIn(f'href="{reverse("notebook:documents")}"', page)
        self.assertIn("老师分享 0 个文件", page)

        # 老师转发后：箭头直接进「教师分享文件」文件夹详情
        doc = self.make_doc(title="箭头直达的卷子.txt")
        self.login(self.admin)
        self.share(classroom, doc)
        self.login(self.user)
        page = self.client.get(reverse("notebook:join_class")).content.decode()
        folder = Folder.objects.get(owner=self.user, is_shared=True)
        folder_url = reverse("notebook:folder_detail", args=[folder.pk])
        self.assertIn(f'href="{folder_url}"', page)
        self.assertIn("老师分享 1 个文件", page)
        detail = self.client.get(folder_url)
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "箭头直达的卷子.txt")
        # 另一个没有分享文件的班仍退回文档页
        other = self.make_class(name="六年级 5 班", invite_code="QQQ888")
        ClassMember.objects.create(classroom=other, student=self.user)
        page2 = self.client.get(reverse("notebook:join_class")).content.decode()
        self.assertEqual(page2.count(f'href="{folder_url}"'), 1)
        self.assertIn(f'href="{reverse("notebook:documents")}"', page2)

    # ------------------------------------------------ 转发错题文件到班级
    def test_admin_doc_view_shows_class_share_channel(self):
        classroom = self.make_class()
        doc = self.make_doc()
        self.login(self.admin)
        html = self.client.get(reverse("notebook:document_view", args=[doc.pk])).content.decode()
        self.assertIn('data-app="班级"', html)
        self.assertIn(f'data-share-url="{reverse("notebook:document_share_class", args=[doc.pk])}"', html)
        self.assertIn("class-contacts-data", html)
        contacts = self.client.get(reverse("notebook:document_view", args=[doc.pk])).context[
            "class_contacts"
        ]
        self.assertEqual(contacts[0]["label"], "六年级 3 班 · 数学")
        self.assertIn("0 位学生", contacts[0]["sub"])

        # 学生端文档详情不显示「班级」通道
        student_doc = self.make_doc(owner=self.user, title="我的文档.txt", body=b"mine")
        self.login(self.user)
        student_html = self.client.get(
            reverse("notebook:document_view", args=[student_doc.pk])
        ).content.decode()
        self.assertNotIn('data-app="班级"', student_html)

    def test_share_to_class_delivers_copy_into_teacher_shared_folder(self):
        classroom = self.make_class()
        ClassMember.objects.create(classroom=classroom, student=self.user)
        doc = self.make_doc(title="期末错题精选.txt", body=b"hello-share")

        self.login(self.admin)
        resp = self.share(classroom, doc)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["delivered"], 1)
        self.assertIn("1 位学生收到了", data["message"])

        share = ClassShare.objects.get()
        self.assertEqual((share.classroom, share.document), (classroom, doc))
        self.assertEqual(doc.class_shares.count(), 1)

        copy = Document.objects.get(owner=self.user, share_source=share)
        self.assertEqual(copy.title, "期末错题精选.txt")
        self.assertEqual(copy.fmt, "txt")
        self.assertEqual(copy.folder.name, "教师分享文件")
        self.assertTrue(copy.folder.is_shared)
        self.assertEqual(copy.size_bytes, len(b"hello-share"))
        with copy.file.open("rb") as fh:
            self.assertEqual(fh.read(), b"hello-share")
        # 原文档不受影响
        with doc.file.open("rb") as fh:
            self.assertEqual(fh.read(), b"hello-share")

        # 学生端文档页出现「教师分享文件」，排在默认 / 试题卷之后
        self.login(self.user)
        docs_html = self.client.get(reverse("notebook:documents")).content.decode()
        self.assertIn("教师分享文件", docs_html)
        self.assertIn("1 个文档", docs_html)
        self.assertIn("教师分享", docs_html)
        self.assertLess(docs_html.index("默认文件夹"), docs_html.index("教师分享文件"))
        self.assertLess(docs_html.index("试题卷文件夹"), docs_html.index("教师分享文件"))
        self.assertNotIn(
            f'action="{reverse("notebook:folder_delete", args=[copy.folder.pk])}"', docs_html
        )

        # 文件夹详情：能看到文件、可点开，但没有删除 / 改名入口
        detail = self.client.get(
            reverse("notebook:folder_detail", args=[copy.folder.pk])
        ).content.decode()
        self.assertIn("期末错题精选.txt", detail)
        self.assertIn(f'href="{reverse("notebook:document_view", args=[copy.pk])}"', detail)
        self.assertIn("不能删除或改名", detail)
        self.assertNotIn("folder-batch-toggle", detail)
        self.assertNotIn(f'action="{reverse("notebook:document_delete", args=[copy.pk])}"', detail)
        self.assertNotIn(f'data-rename-url="{reverse("notebook:document_rename", args=[copy.pk])}"', detail)

    def test_forward_before_any_student_joins_then_join_receives(self):
        classroom = self.make_class()
        doc = self.make_doc(title="提前转发的卷子.txt")

        self.login(self.admin)
        data = self.share(classroom, doc).json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["delivered"], 0)
        self.assertIn("还没有学生", data["message"])
        self.assertTrue(ClassShare.objects.filter(classroom=classroom, document=doc).exists())
        self.assertEqual(Document.objects.filter(owner=self.user).count(), 0)

        self.login(self.user)
        joined = self.client.post(
            reverse("notebook:join_class"), {"code": classroom.invite_code}, follow=True
        )
        self.assertContains(joined, "已加入「六年级 3 班」")
        self.assertContains(joined, "教师分享文件")
        copy = Document.objects.get(owner=self.user)
        self.assertEqual(copy.share_source.classroom, classroom)
        self.assertTrue(copy.folder.is_shared)

    def test_duplicate_forward_does_not_create_duplicate_copies(self):
        classroom = self.make_class()
        ClassMember.objects.create(classroom=classroom, student=self.user)
        doc = self.make_doc()
        self.login(self.admin)
        self.assertEqual(self.share(classroom, doc).json()["delivered"], 1)
        second = self.share(classroom, doc).json()
        self.assertTrue(second["ok"])
        self.assertEqual(second["delivered"], 0)
        self.assertIn("都已经收到过", second["message"])
        self.assertEqual(ClassShare.objects.count(), 1)
        self.assertEqual(Document.objects.filter(owner=self.user, folder__is_shared=True).count(), 1)

    def test_share_permissions_for_other_classes_and_students(self):
        other_admin = User.objects.create_user(username="other", password="pass12345678")
        other_admin.profile.role = "admin"
        other_admin.profile.save()
        other_class = self.make_class(owner=other_admin, invite_code="XYZ789")
        doc = self.make_doc()
        self.login(self.admin)
        resp = self.share(other_class, doc)
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])
        self.assertEqual(ClassShare.objects.count(), 0)

        self.login(self.user)
        resp = self.share(other_class, doc)
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.json()["ok"])

    # ------------------------------------------------ 教师分享文件夹不能删
    def test_shared_folder_hidden_until_teacher_sends_file(self):
        classroom = self.make_class()
        self.login(self.user)
        before = self.client.get(reverse("notebook:documents")).content.decode()
        self.assertNotIn("教师分享文件", before)
        self.assertFalse(Folder.objects.filter(owner=self.user, is_shared=True).exists())

        # 加入班级但老师还没发文件：仍不显示
        self.client.post(reverse("notebook:join_class"), {"code": classroom.invite_code})
        joined = self.client.get(reverse("notebook:documents")).content.decode()
        self.assertNotIn("教师分享文件", joined)
        self.assertFalse(Folder.objects.filter(owner=self.user, is_shared=True).exists())

        # 老师转发后才出现
        doc = self.make_doc()
        self.login(self.admin)
        self.share(classroom, doc)
        self.login(self.user)
        after = self.client.get(reverse("notebook:documents")).content.decode()
        self.assertIn("教师分享文件", after)
        self.assertTrue(Folder.objects.filter(owner=self.user, is_shared=True).exists())

    def test_shared_folder_and_files_cannot_be_deleted_or_renamed(self):
        classroom = self.make_class()
        ClassMember.objects.create(classroom=classroom, student=self.user)
        doc = self.make_doc(title="老师发的卷子.txt")
        self.login(self.admin)
        self.share(classroom, doc)

        self.login(self.user)
        copy = Document.objects.get(owner=self.user, share_source__isnull=False)
        folder = copy.folder

        # 删文件夹被拦住
        resp = self.client.post(
            reverse("notebook:folder_delete", args=[folder.pk]), follow=True
        )
        self.assertRedirects(resp, reverse("notebook:documents"))
        self.assertContains(resp, "不能删除")
        self.assertTrue(Folder.objects.filter(pk=folder.pk).exists())

        # 清空文件夹被拦住
        resp = self.client.post(
            reverse("notebook:folder_clear", args=[folder.pk]), follow=True
        )
        self.assertRedirects(resp, reverse("notebook:folder_detail", args=[folder.pk]))
        self.assertContains(resp, "不能删除")
        self.assertTrue(Document.objects.filter(pk=copy.pk).exists())

        # 改文件夹名被拦住
        resp = self.client.post(
            reverse("notebook:folder_rename", args=[folder.pk]), {"name": "改成别的"}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])
        folder.refresh_from_db()
        self.assertEqual(folder.name, "教师分享文件")

        # 删除 / 改名里面单个文件也被拦住
        resp = self.client.post(
            reverse("notebook:document_delete", args=[copy.pk]), follow=True
        )
        self.assertRedirects(resp, reverse("notebook:folder_detail", args=[folder.pk]))
        self.assertContains(resp, "老师分享的文件不能删除")
        self.assertTrue(Document.objects.filter(pk=copy.pk).exists())

        resp = self.client.post(
            reverse("notebook:document_rename", args=[copy.pk]), {"name": "偷改名字"}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])
        copy.refresh_from_db()
        self.assertEqual(copy.title, "老师发的卷子.txt")

    def test_shared_folder_docs_visible_when_student_grade_changes(self):
        classroom = self.make_class()
        ClassMember.objects.create(classroom=classroom, student=self.user)
        doc = self.make_doc(title="跨年级也能看的卷子.txt")
        self.login(self.admin)
        self.share(classroom, doc)

        self.login(self.user)
        copy = Document.objects.get(owner=self.user, share_source__isnull=False)
        # 学生把当前年级切成别的，老师分享的文件夹和文件仍然在
        profile = self.user.profile
        profile.grade = "初一上学期"
        profile.save()
        docs_html = self.client.get(reverse("notebook:documents")).content.decode()
        self.assertIn("教师分享文件", docs_html)
        detail = self.client.get(
            reverse("notebook:folder_detail", args=[copy.folder.pk])
        ).content.decode()
        self.assertIn("跨年级也能看的卷子.txt", detail)

    def test_teacher_shared_copies_not_counted_as_student_exports(self):
        classroom = self.make_class()
        ClassMember.objects.create(classroom=classroom, student=self.user)
        doc = self.make_doc()
        self.login(self.admin)
        self.share(classroom, doc)
        # 管理端「导出文件」只算用户自己导出的，不算老师转发的副本
        self.login(self.admin)
        html = self.client.get(reverse("notebook:manage_papers")).content.decode()
        self.assertIn(reverse("notebook:manage_paper_user", args=[self.user.pk]), html)
        self.assertEqual(Document.objects.filter(owner=self.user, share_source__isnull=False).count(), 1)
        # 使用详情里的导出数不计入分享副本
        usage = self.client.get(reverse("notebook:manage_usage")).context["usage"]
        stu_row = next(u for u in usage["user_usage"] if u["username"] == "stu")
        self.assertEqual(stu_row["exports"], 0)
