"""REST 风格接口（Django REST Framework）。

路由（见 notebook/urls.py，统一前缀 /api/）：
    GET    /api/subjects/                科目列表
    GET    /api/mistakes/                错题列表，支持 ?subject=1&status=new&q=分数&page=2
    POST   /api/mistakes/                新增错题（JSON 或表单）
    GET    /api/mistakes/<id>/           错题详情
    PATCH  /api/mistakes/<id>/           修改错题
    DELETE /api/mistakes/<id>/           删除错题
    POST   /api/mistakes/<id>/toggle_status/  掌握状态流转
    GET    /api/papers/                  错题卷列表
    POST   /api/papers/                  创建错题卷（mistake_ids 传题目 id 列表）
    GET    /api/stats/                   当前用户学习统计
"""

from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import KnowledgeTag, Mistake, Paper, Subject
from .views import user_stats


class SubjectSerializer(serializers.ModelSerializer):
    mistake_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Subject
        fields = ["id", "name", "color", "icon", "sort", "mistake_count"]


class KnowledgeTagSerializer(serializers.ModelSerializer):
    subject_name = serializers.CharField(source="subject.name", read_only=True, default="")

    class Meta:
        model = KnowledgeTag
        fields = ["id", "name", "subject", "subject_name"]


class MistakeSerializer(serializers.ModelSerializer):
    subject_name = serializers.CharField(source="subject.name", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    tags = serializers.PrimaryKeyRelatedField(
        many=True, queryset=KnowledgeTag.objects.all(), required=False
    )
    tag_names = serializers.SerializerMethodField()

    class Meta:
        model = Mistake
        fields = [
            "id",
            "subject",
            "subject_name",
            "title",
            "stem",
            "answer",
            "analysis",
            "image",
            "grade",
            "difficulty",
            "wrong_count",
            "status",
            "status_label",
            "source",
            "tags",
            "tag_names",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def get_tag_names(self, obj):
        return [tag.name for tag in obj.tags.all()]


class PaperSerializer(serializers.ModelSerializer):
    mistake_ids = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Mistake.objects.all(), required=False, source="mistakes"
    )
    item_count = serializers.IntegerField(source="mistakes.count", read_only=True)

    class Meta:
        model = Paper
        fields = [
            "id",
            "title",
            "subject",
            "note",
            "mistake_ids",
            "item_count",
            "export_count",
            "created_at",
        ]
        read_only_fields = ["created_at", "export_count"]


class SubjectViewSet(viewsets.ReadOnlyModelViewSet):
    """科目只读接口，附带各科目错题数。"""

    serializer_class = SubjectSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        from django.db.models import Count, Q

        return Subject.objects.annotate(
            mistake_count=Count("mistakes", filter=Q(mistakes__owner=self.request.user))
        )


class MistakeViewSet(viewsets.ModelViewSet):
    """错题 CRUD，数据按登录用户隔离。"""

    serializer_class = MistakeSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = (
            Mistake.objects.filter(owner=self.request.user)
            .select_related("subject")
            .prefetch_related("tags")
        )
        params = self.request.query_params
        if params.get("subject", "").isdigit():
            qs = qs.filter(subject_id=int(params["subject"]))
        if params.get("status") in ("vague", "known", "error"):
            qs = qs.filter(status=params["status"])
        if params.get("q"):
            qs = qs.filter(title__icontains=params["q"])
        return qs

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)

    @action(detail=True, methods=["post"])
    def toggle_status(self, request, pk=None):
        mistake = self.get_object()
        cycle = {"vague": "known", "known": "error", "error": "vague"}
        # 用户自己写的掌握程度不在三个档里，流转时按「略懂」起步
        mistake.status = cycle.get(mistake.status, "vague")
        mistake.save(update_fields=["status", "updated_at"])
        return Response(
            {"id": mistake.id, "status": mistake.status, "label": mistake.get_status_display()}
        )


class PaperViewSet(viewsets.ModelViewSet):
    serializer_class = PaperSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Paper.objects.filter(owner=self.request.user).select_related("subject")

    def perform_create(self, serializer):
        mistakes = serializer.validated_data.get("mistakes", [])
        if any(m.owner_id != self.request.user.id for m in mistakes):
            raise serializers.ValidationError("只能把属于自己的错题加入试卷")
        serializer.save(owner=self.request.user)

    def perform_update(self, serializer):
        mistakes = serializer.validated_data.get("mistakes", [])
        if any(m.owner_id != self.request.user.id for m in mistakes):
            raise serializers.ValidationError("只能把属于自己的错题加入试卷")
        serializer.save()


class StatsAPIView(APIView):
    """给前端图表/演示用的统计接口。"""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        data = user_stats(request.user)
        by_subject = [
            {
                "subject": subject.name,
                "color": subject.color,
                "total": request.user.mistakes.filter(subject=subject).count(),
            }
            for subject in Subject.objects.all()
        ]
        return Response({"summary": data, "by_subject": by_subject})
