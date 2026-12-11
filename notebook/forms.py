"""表单：注册、登录、错题录入、错题详情编辑、资料维护。"""

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User

from .models import GRADE_CHOICES, KnowledgeTag, Mistake, Profile, Subject


class RegisterForm(UserCreationForm):
    """注册：用户名 + 昵称 + 年级 + 密码，注册后默认「学生用户」角色。"""

    nickname = forms.CharField(label="昵称", max_length=30, required=False)
    grade = forms.ChoiceField(label="年级", choices=GRADE_CHOICES)
    school = forms.CharField(label="学校", max_length=60, required=False)

    class Meta:
        model = User
        fields = ("username",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        placeholders = {
            "username": "登录账号，如 xiaoming",
            "nickname": "在软件里显示的名字",
            "school": "选填",
            "password1": "至少 8 位，别用纯数字",
            "password2": "再输入一次密码",
        }
        for name, field in self.fields.items():
            field.widget.attrs.update(
                {"class": "input", "placeholder": placeholders.get(name, "")}
            )

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            profile = user.profile
            profile.nickname = self.cleaned_data.get("nickname", "")
            profile.grade = self.cleaned_data["grade"]
            profile.school = self.cleaned_data.get("school", "")
            profile.save()
        return user


class LoginForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update(
            {"class": "input", "placeholder": "用户名", "autofocus": True}
        )
        self.fields["password"].widget.attrs.update(
            {"class": "input", "placeholder": "密码"}
        )


class MistakeQuickForm(forms.ModelForm):
    """错题录入：拍一张 / 传一张，或者直接写题干，二选一即可。"""

    tags = forms.ModelMultipleChoiceField(
        label="来源",
        queryset=KnowledgeTag.objects.all(),
        required=False,
    )

    class Meta:
        model = Mistake
        fields = ["subject", "image", "stem", "answer", "tags"]
        widgets = {
            "subject": forms.Select(attrs={"class": "input", "id": "id_subject"}),
            "stem": forms.Textarea(
                attrs={
                    "class": "input textarea",
                    "rows": 3,
                    "placeholder": "拍照识别不稳定时，可以手动敲题干（选填）",
                }
            ),
            "answer": forms.Textarea(
                attrs={"class": "input textarea", "rows": 2, "placeholder": "参考答案（选填）"}
            ),
            "image": forms.ClearableFileInput(
                attrs={"class": "file-input", "accept": "image/*", "id": "id_image"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subject"].queryset = Subject.objects.all()
        self.fields["subject"].empty_label = "选择科目"
        # 题干允许留空：只要传了图片就能存
        self.fields["stem"].required = False

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("image") and not (cleaned.get("stem") or "").strip():
            raise forms.ValidationError("上传一张错题照片，或者写一下题干")
        return cleaned

    def save_tags(self, mistake):
        mistake.tags.set(self.cleaned_data.get("tags") or [])


class ProfileForm(forms.ModelForm):
    gender = forms.ChoiceField(
        label="性别",
        required=False,
        choices=[("", "未填写"), ("男", "男"), ("女", "女")],
        widget=forms.Select(attrs={"class": "input"}),
    )

    class Meta:
        model = Profile
        fields = ["nickname", "gender", "school", "grade", "avatar"]
        widgets = {
            "nickname": forms.TextInput(attrs={"class": "input", "placeholder": "昵称"}),
            "school": forms.TextInput(attrs={"class": "input", "placeholder": "学校"}),
            "grade": forms.Select(attrs={"class": "input"}),
            "avatar": forms.ClearableFileInput(
                attrs={"class": "file-input", "accept": "image/*"}
            ),
        }


class FeedbackForm(forms.Form):
    """功能反馈：主要问题 / 详细描述 / 期望改进 / 相关截图 / 确认反馈。"""

    ISSUE_CHOICES = [
        ("错题录入", "错题录入：传图失败、保存报错、字段不对"),
        ("错题本与检索", "错题本与检索：翻不到、分组或计数不对"),
        ("组卷与导出", "组卷与导出：选题、排序、Word / PDF 格式错乱"),
        ("文档预览", "文档预览：Word 打不开、PDF 空白页、下载异常"),
        ("页面与样式", "页面与样式：排版错位、按钮点不动、手机端适配"),
        ("账号与资料", "账号与资料：登录、注册、头像或资料保存"),
        ("其他", "其他，下面详细说"),
    ]

    main_issue = forms.ChoiceField(
        label="主要问题",
        choices=ISSUE_CHOICES,
        error_messages={"required": "请先选一个主要问题", "invalid_choice": "请从列表里选一个问题"},
        widget=forms.Select(attrs={"class": "input"}),
    )
    detail = forms.CharField(
        label="详细描述",
        max_length=1000,
        widget=forms.Textarea(
            attrs={
                "class": "input textarea",
                "rows": 5,
                "placeholder": "什么时候、在哪个页面、点了什么、看到什么，越具体越好",
            }
        ),
    )
    expectation = forms.CharField(
        label="期望改进",
        max_length=500,
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "input textarea",
                "rows": 3,
                "placeholder": "比如：希望 PDF 每页都能正常显示、希望支持批量删除",
            }
        ),
    )
    screenshot = forms.ImageField(
        label="相关截图",
        required=False,
        widget=forms.ClearableFileInput(
            attrs={"class": "file-input", "accept": "image/*"}
        ),
    )
    confirm = forms.BooleanField(
        label="确认反馈",
        error_messages={"required": "请先勾选确认，反馈才能提交"},
    )
