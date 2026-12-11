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
