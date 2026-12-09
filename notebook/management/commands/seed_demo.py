"""初始化演示数据：科目、来源标签、两个角色账号、示例错题与试卷。

用法：
    python manage.py seed_demo          # 不存在才创建
    python manage.py seed_demo --reset  # 先清空错题/试卷再重建
"""

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction

from notebook.models import (
    GRADE_CHOICES,
    Chapter,
    KnowledgeTag,
    Mistake,
    Paper,
    Profile,
    Section,
    Subject,
)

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


GRADE = "六年级上学期"

CHAPTERS = [
    # ------------------------------------------------ 数学 · 人教版
    {
        "subject": "数学",
        "version": "renjiao",
        "title": "第一单元 分数乘法",
        "summary": "分数乘整数、分数乘分数，以及求一个数的几分之几",
        "sort": 1,
        "content": """分数乘整数：用分子乘整数的积作分子，分母不变；能约分的先约分再算。例如 3/8 × 4 = 12/8 = 3/2，写成带分数是 1 1/2。
分数乘分数：分子相乘作分子，分母相乘作分母，先交叉约分更省事。例如 4/9 × 3/8，9 和 3 约成 3 和 1，4 和 8 约成 1 和 2，结果是 1/6。
求一个数的几分之几，用乘法：单位「1」就是这个数。例如 120 的 3/4，列式 120 × 3/4 = 90。
整数乘法的交换律、结合律、分配律对分数同样适用。例如 5/6 × 7 + 5/6 × 5 = 5/6 × (7 + 5) = 10，比硬算快得多。
两个易错点：结果一定要化成最简分数；带分数要先化成假分数再乘，不能整数部分、分数部分分开乘。""",
        "exercises": [
            {"q": "计算：3/8 × 4", "answer": "3/2（即 1 1/2）", "analysis": "分子 3×4=12，12/8 约分得 3/2。"},
            {"q": "一根绳子长 12 米，用去全长的 2/3，用去多少米？", "answer": "8 米", "analysis": "求一个数的几分之几用乘法：12 × 2/3 = 8（米）。"},
            {"q": "用简便方法计算：5/6 × 7 + 5/6 × 5", "answer": "10", "analysis": "逆用乘法分配律：5/6 × (7+5) = 5/6 × 12 = 10。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "title": "第三单元 分数除法",
        "summary": "倒数、除以一个数等于乘它的倒数、工程问题",
        "sort": 2,
        "content": """倒数：乘积是 1 的两个数互为倒数。求一个分数的倒数，把分子、分母调换位置，2/5 的倒数是 5/2；整数的倒数是它的几分之一。
分数除法法则：除以一个不等于 0 的数，等于乘这个数的倒数。例如 3/4 ÷ 2/5 = 3/4 × 5/2 = 15/8。
已知一个数的几分之几是多少，求这个数，用除法。单位「1」未知时，用对应量 ÷ 对应分率，别和乘法混。
工程问题：把总工作量看作单位「1」，工作效率 = 1 ÷ 时间；两人合作的时间 = 1 ÷（甲效率 + 乙效率）。
检验习惯：除法算完可以用乘法回代，看看是不是回到原来的被除数。""",
        "exercises": [
            {"q": "求 4/7 的倒数。", "answer": "7/4", "analysis": "分子分母交换位置即可。"},
            {"q": "计算：5/6 ÷ 10", "answer": "1/12", "analysis": "除以 10 等于乘 1/10：5/6 × 1/10 = 5/60 = 1/12。"},
            {"q": "一项工程，甲单独做 6 天完成，乙单独做 12 天完成，两人合作几天完成？", "answer": "4 天", "analysis": "1 ÷ (1/6 + 1/12) = 1 ÷ 1/4 = 4（天）。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "title": "第四单元 比",
        "summary": "比的意义与基本性质、化简比、按比分配",
        "sort": 3,
        "content": """比表示两个数相除：a ∶ b = a ÷ b，a 叫前项，b 叫后项，结果叫比值。
比的基本性质：前项和后项同时乘或除以相同的数（0 除外），比值不变——化简比就靠它。
化简比的结果仍是一个比（如 2 ∶ 5）；求比值的结果是一个数（如 0.4 或 2/5）。题目问哪个，答哪个。
按比分配：先求总份数，再求一份是多少，最后按份数分。也可以用分数法：各部分占总量的几分之几。
易错：0.6 ∶ 1.5 先同乘 10 变成 6 ∶ 15，再同除以 3 得 2 ∶ 5，不要在第一步就写成小数比。""",
        "exercises": [
            {"q": "化简比并求比值：0.6 ∶ 1.5", "answer": "最简整数比 2 ∶ 5，比值 0.4", "analysis": "同乘 10 得 6 ∶ 15，同除 3 得 2 ∶ 5；比值 2÷5=0.4。"},
            {"q": "把 48 本练习本按 3 ∶ 5 分给甲、乙两班，两班各分到多少本？", "answer": "甲 18 本，乙 30 本", "analysis": "总份数 3+5=8，一份 48÷8=6（本），甲 6×3=18，乙 6×5=30。"},
            {"q": "甲数是乙数的 3/4，写出甲与乙的比。", "answer": "3 ∶ 4", "analysis": "把乙数看作 4 份，甲数就是 3 份，所以甲 ∶ 乙 = 3 ∶ 4。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "title": "第五单元 圆",
        "summary": "圆的特征、周长、面积与圆环",
        "sort": 4,
        "content": """圆心决定圆的位置，半径决定圆的大小；同一个圆里 d = 2r，所有半径都相等。
圆的周长 C = πd = 2πr。半圆的周长是 πr + 2r——弧长加上一条直径，千万别漏掉那条直边。
圆的面积 S = πr²。已知直径要先求半径：r = d ÷ 2，再代公式。
圆环面积 S = π(R² − r²)，R 是外圆半径，r 是内圆半径；也可以看成大圆面积减小圆面积。
计算习惯：先写公式再代数，π 取 3.14 时把单位写清楚（周长用 cm，面积用 cm²）。""",
        "exercises": [
            {"q": "一个半圆的半径是 4 厘米，它的周长是多少？（π 取 3.14）", "answer": "20.56 厘米", "analysis": "πr + 2r = 3.14×4 + 8 = 12.56 + 8 = 20.56（厘米）。"},
            {"q": "一个圆的直径是 10 厘米，面积是多少？", "answer": "78.5 平方厘米", "analysis": "r = 5 厘米，S = 3.14×5² = 78.5（平方厘米）。"},
            {"q": "圆环外圆半径 5 厘米、内圆半径 3 厘米，求圆环面积。", "answer": "50.24 平方厘米", "analysis": "S = 3.14×(25−9) = 3.14×16 = 50.24（平方厘米）。"},
        ],
    },
    # ------------------------------------------------ 语文 · 人教版（统编）
    {
        "subject": "语文",
        "version": "renjiao",
        "title": "第一单元 《草原》",
        "summary": "老舍笔下的内蒙古草原，情景交融的写法",
        "sort": 1,
        "content": """课文按「初入草原 — 迎客 — 联欢」的顺序写，线索是作者的行踪，情感从静到动、由景到人。
情景交融：写景的句子都带着情感。「那些小丘的线条是那么柔美，就像只用绿色渲染，不用墨线勾勒的中国画那样」把静景写活了。
比喻与拟人：「像被风吹得波动起来」把草原写成绿色的海；「骏马和大牛都有时候静立不动，好像回味着草原的无限乐趣」是拟人。
要背诵第一自然段，注意「渲染」「勾勒」「迂回」「羞涩」这些词的写法，考试常考按原文填空。
阅读时抓「景 — 人 — 情」三条线：草原的景、蒙古族同胞的待客、蒙汉情深的中心。""",
        "exercises": [
            {"q": "「那些小丘的线条是那么柔美，就像只用绿色渲染，不用墨线勾勒的中国画那样」用了什么修辞？", "answer": "比喻", "analysis": "把草原小丘比作中国画，突出柔美、自然，没有生硬的边界。"},
            {"q": "课文主要写了哪三个场面？", "answer": "初入草原、迎客、联欢", "analysis": "按行踪顺序推进，三个场面层层深入，最后落在「蒙汉情深何忍别」。"},
            {"q": "「回味」在文中是什么意思？", "answer": "细细体会、品味", "analysis": "写牛静立不动，好像还在品味草原的乐趣，是拟人，衬托草原的宁静美好。"},
        ],
    },
    {
        "subject": "语文",
        "version": "renjiao",
        "title": "第二课 《丁香结》",
        "summary": "宗璞由丁香结想到人生结，借物抒情",
        "sort": 2,
        "content": """文章前半部分写丁香花的颜色、气味、姿态，后半部分由「结」引出人生感悟，属于借物抒情。
「丁香结」一语双关：既指丁香的花蕾，也指生活中解不开的愁怨。
关键句：「结，是解不完的；人生中的问题也是解不完的，不然，岂不太平淡无味了吗？」表达的是豁达，不是抱怨。
阅读时按「形 — 神 — 理」三层走：写了什么样子、寄予什么情感、说明什么道理。
写景类散文的答题模板：手法 + 内容 + 情感，三样都要落到原文词句上。""",
        "exercises": [
            {"q": "「丁香结」有哪两层意思？", "answer": "一是指丁香的花蕾；二是指人生中解不开的愁怨。", "analysis": "双关是本文的标题眼，答题要两层都写。"},
            {"q": "本文主要运用了什么写法？", "answer": "借物抒情（托物言志）", "analysis": "借丁香结写人生感悟，物与理对应。"},
            {"q": "结尾句表达了作者怎样的人生态度？", "answer": "坦然面对困难、豁达乐观", "analysis": "「不然，岂不太平淡无味了吗」用反问强调：有结才有趣，接受它。"},
        ],
    },
    {
        "subject": "语文",
        "version": "renjiao",
        "title": "第三课 古诗词三首",
        "summary": "《宿建德江》《六月二十七日望湖楼醉书》《西江月·夜行黄沙道中》",
        "sort": 3,
        "content": """《宿建德江》孟浩然：「野旷天低树，江清月近人」，以景写羁旅之愁，一个「愁」字统摄全诗。
《六月二十七日望湖楼醉书》苏轼：黑云、白雨、卷地风、水如天，四句四景，写出夏日暴雨来得快、去得也快。
《西江月·夜行黄沙道中》辛弃疾：从视觉、听觉、嗅觉写夏夜乡村，「稻花香里说丰年，听取蛙声一片」是名句。
默写注意：「蛙」是虫字旁，不是「娃」；「茅店」不是「毛店」；「路转溪桥忽见」的「见」读 xiàn，通「现」。
这三首的共同点：都借自然景物抒情，但一愁、一快、一喜，情感基调要分清。""",
        "exercises": [
            {"q": "「野旷天低树」的下一句是？", "answer": "江清月近人", "analysis": "出自孟浩然《宿建德江》，以旷野、清江衬托孤独。"},
            {"q": "「黑云翻墨未遮山」的下一句是？", "answer": "白雨跳珠乱入船", "analysis": "「翻墨」「跳珠」两个比喻，写出雨来得急。"},
            {"q": "「稻花香里说丰年」的下一句是？", "answer": "听取蛙声一片", "analysis": "从嗅觉到听觉，写丰收的喜悦；注意「蛙」的偏旁。"},
        ],
    },
    # ------------------------------------------------ 英语 · 人教版 PEP
    {
        "subject": "英语",
        "version": "renjiao",
        "title": "Unit 1 How can I get there?",
        "summary": "问路与指路，地点名词与方位介词",
        "sort": 1,
        "content": """问路句型：Where is the...? / How can I get to...? 回答用 Go straight. / Turn left at the... / It's next to...
地点名词：science museum, post office, bookstore, cinema, hospital, crossing，拼写要准确。
方位介词：next to（紧挨着）、near（附近）、behind（后面）、in front of（前面）、between...and...（在两者之间）。
注意 get to 后面接地点，但 home、here、there 前面不加 to：get home，不是 get to home。
指路时先说方向再说地标，句子短、信息清楚，口语题最容易拿分。""",
        "exercises": [
            {"q": "— How can I get to the cinema? — Go straight and turn left ___ the crossing.", "answer": "at", "analysis": "在十字路口用 at the crossing，固定搭配。"},
            {"q": "The hospital is next ___ the post office.", "answer": "to", "analysis": "next to 表示「紧挨着、在……旁边」。"},
            {"q": "翻译：书店在电影院后面。", "answer": "The bookstore is behind the cinema.", "analysis": "behind 表示在物体后方，注意主语单数用 is。"},
        ],
    },
    {
        "subject": "英语",
        "version": "renjiao",
        "title": "Unit 2 Ways to go to school",
        "summary": "交通方式、频率副词与交通灯用语",
        "sort": 2,
        "content": """交通方式：by bus / by bike / by subway / by plane / on foot。by 后面直接跟交通工具，不加冠词；步行固定用 on foot。
频率副词从高到低：always > usually > often > sometimes > never，放在实义动词前、be 动词后。
问句：How do you come to school? — Usually I come on foot.
交通灯用语：Stop at a red light. Slow down and stop at a yellow light. Go at a green light.
易错：by bike 不能说 by a bike；take a bus 与 by bus 可以互换，但句子结构不同。""",
        "exercises": [
            {"q": "I usually go to school ___ foot.", "answer": "on", "analysis": "步行是固定搭配 on foot，不能用 by。"},
            {"q": "How ___ you come to school?", "answer": "do", "analysis": "实义动词 come 的一般现在时疑问句，主语 you 用 do。"},
            {"q": "同义句转换：We go to Beijing by plane.", "answer": "We take a plane to Beijing.", "analysis": "by plane = take a plane，注意 take 后要加冠词 a。"},
        ],
    },
    {
        "subject": "英语",
        "version": "renjiao",
        "title": "Unit 3 My weekend plan",
        "summary": "be going to 表示计划与打算",
        "sort": 3,
        "content": """be going to + 动词原形，表示打算、计划，常与 this weekend、tomorrow、next week 连用。
疑问句：What are you going to do? — I'm going to visit my grandparents.
be 动词随主语变化：I am / He is / She is / They are going to...
时间表达：this morning / afternoon / evening、tonight、tomorrow、next Monday，前面不加介词。
常见错误：be going to 后面又加 going（× am going to go to）；说「去某地」直接用 go 的原形即可。""",
        "exercises": [
            {"q": "What ___ you going to do this weekend?", "answer": "are", "analysis": "主语 you 搭配 are，构成 be going to 结构。"},
            {"q": "She is going to ___ (see) a film.", "answer": "see", "analysis": "be going to 后接动词原形。"},
            {"q": "翻译：我们打算明天去公园。", "answer": "We are going to the park tomorrow.", "analysis": "主语 we 用 are；go to the park 的 to 不能丢。"},
        ],
    },
    # ------------------------------------------------ 数学 · 北师大版
    {
        "subject": "数学",
        "version": "beishida",
        "title": "圆的认识（一）",
        "summary": "圆的特征、半径与直径、用圆规画圆",
        "sort": 1,
        "content": """圆是平面上到定点距离相等的所有点组成的图形，定点叫圆心，定长叫半径。
同一个圆里，半径都相等，直径是半径的 2 倍：d = 2r，r = d ÷ 2。
圆是轴对称图形，有无数条对称轴，每条对称轴都经过圆心。
用圆规画圆：针尖固定在圆心，两脚间的距离就是半径，旋转一周即可。
北师大版更强调「动手画、动手量」，考试常考给定圆心和半径画圆，并标出 r、d。""",
        "exercises": [
            {"q": "一个圆的直径是 8 厘米，半径是多少？", "answer": "4 厘米", "analysis": "r = d ÷ 2 = 8 ÷ 2 = 4（厘米）。"},
            {"q": "圆有多少条对称轴？", "answer": "无数条", "analysis": "任何一条过圆心的直线都是对称轴。"},
            {"q": "判断：半径 2 厘米的圆比直径 3 厘米的圆大。", "answer": "对", "analysis": "半径 2 厘米即直径 4 厘米，4 > 3，所以更大。"},
        ],
    },
    {
        "subject": "数学",
        "version": "beishida",
        "title": "百分数的认识",
        "summary": "百分数的意义、与分数小数互化",
        "sort": 2,
        "content": """百分数表示一个数是另一个数的百分之几，也叫百分率或百分比，用 % 表示，不写成分数形式。
小数化百分数：小数点向右移两位，加上 %；百分数化小数：去掉 %，小数点向左移两位。
分数化百分数：先化成小数（除不尽一般保留三位小数），再化成百分数。
百分数不能带单位，不能说「60% 米」；百分数也不能写成带分数。
比较大小、求合格率、出勤率、折扣，都是百分数的常见应用。""",
        "exercises": [
            {"q": "把 0.75 化成百分数。", "answer": "75%", "analysis": "小数点右移两位得 75，再加 %。"},
            {"q": "把 45% 化成小数。", "answer": "0.45", "analysis": "去掉 %，小数点左移两位。"},
            {"q": "判断：一条绳子长 60% 米。", "answer": "错", "analysis": "百分数只表示两个数的倍比关系，不能带单位。"},
        ],
    },
    # ------------------------------------------------ 英语 · 外研版
    {
        "subject": "英语",
        "version": "waiyan",
        "title": "Module 1 Unit 1 It's more than four hundred years old.",
        "summary": "描述长度、年龄与数量，more than / about",
        "sort": 1,
        "content": """描述长度和年龄：It's more than four hundred years old. / It's about ten metres long.
数字表达：hundred、thousand 前面有具体数字时不加 s：two hundred students；表示概数才加 s 并接 of：hundreds of。
比较与估计：more than（多于）、less than（少于）、about（大约），常用来介绍名胜古迹。
提问：How long is it? / How old is it? 回答用 It's ... long / ... old。
易错：metres long 的词序是「数量 + 单位 + 形容词」，不要说 long ten metres。""",
        "exercises": [
            {"q": "The Great Wall is more ___ 20,000 kilometres long.", "answer": "than", "analysis": "more than 表示「超过」，固定搭配。"},
            {"q": "翻译：它大约有十米长。", "answer": "It's about ten metres long.", "analysis": "about 表示大约，词序是数词 + 单位 + long。"},
            {"q": "There are two ___ (hundred) students in our grade.", "answer": "hundred", "analysis": "前面有具体数字 two 时，hundred 不加 s。"},
        ],
    },
]


# 章下小节：目前把人教版六年级上册数学的四章按教材节次拆开，
# 语文、英语各章仍是整章编排，后台补完小节后会自动切换成小节列表。
SECTIONS = [
    # ------------------------------------------------ 第一单元 分数乘法
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第一单元 分数乘法",
        "title": "分数乘整数的意义",
        "sort": 1,
        "content": """分数乘整数的意义和整数乘法完全一样：求几个相同加数的和的简便运算。3/8 × 4 就是 4 个 3/8 相加，也可以理解成 3/8 的 4 倍是多少。
看到「几个几相加」的连加算式，先数清有几个相同的分数，再改写成乘法，别一直硬加。
注意乘法算式里整数写在乘号后面，读作「几分之几乘几」。""",
        "exercises": [
            {"q": "把 3/10 + 3/10 + 3/10 + 3/10 + 3/10 改写成乘法算式，并说明意义。", "answer": "3/10 × 5，表示 5 个 3/10 相加的和，也表示 3/10 的 5 倍。", "analysis": "5 个相同加数，改写成「相同加数 × 个数」。"},
            {"q": "2/9 × 3 表示什么意思？", "answer": "3 个 2/9 相加，或 2/9 的 3 倍。", "analysis": "分数乘整数的两种说法都要会，做题时按题意选。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第一单元 分数乘法",
        "title": "分数乘整数的计算",
        "sort": 2,
        "content": """计算方法：用分数的分子和整数相乘的积作分子，分母不变。例如 3/8 × 4 = (3×4)/8 = 12/8 = 3/2。
能约分的要先约分再乘，数字小、不容易算错：3/8 × 4 里 8 和 4 先约成 2 和 1，直接得 3/2。
带分数要先化成假分数再算，绝对不能整数部分、分数部分分开乘；结果要化成最简分数，假分数可以写成带分数。""",
        "exercises": [
            {"q": "计算：5/12 × 8", "answer": "10/3（即 3 1/3）", "analysis": "12 和 8 先约成 3 和 2，5×2/3 = 10/3。"},
            {"q": "计算：2 1/4 × 6", "answer": "13 1/2", "analysis": "先化假分数 9/4 × 6，4 和 6 约成 2 和 3，得 27/2 = 13 1/2。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第一单元 分数乘法",
        "title": "分数乘分数",
        "sort": 3,
        "content": """分数乘分数：分子相乘的积作分子，分母相乘的积作分母。4/9 × 3/8 = (4×3)/(9×8) = 12/72 = 1/6。
算之前先交叉约分更省事：4 和 8 约成 1 和 2，3 和 9 约成 1 和 3，直接得 1/6。
「求一个数的几分之几」也是乘法，被求的那个数就是单位「1」，例如 20 的 3/5 记作 20 × 3/5。""",
        "exercises": [
            {"q": "计算：5/6 × 3/10", "answer": "1/4", "analysis": "5 和 10 约成 1 和 2，3 和 6 约成 1 和 2，得 1/4。"},
            {"q": "一根钢管长 15 米，用去 2/5，用去多少米？", "answer": "6 米", "analysis": "15 × 2/5：15 和 5 约成 3 和 1，3×2 = 6（米）。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第一单元 分数乘法",
        "title": "分数乘法的简便运算",
        "sort": 4,
        "content": """整数乘法的交换律、结合律、分配律，对分数乘法同样适用，凑整、提公因数都能用。
典型题：5/6 × 7 + 5/6 × 5 = 5/6 × (7 + 5) = 5/6 × 12 = 10，比先算两个积再加快得多。
判断能不能简算，就看有没有相同的因数、有没有能凑成 1 或整十的数。""",
        "exercises": [
            {"q": "用简便方法计算：7/9 × 4 + 7/9 × 5", "answer": "7", "analysis": "提公因数 7/9：7/9 × (4+5) = 7/9 × 9 = 7。"},
            {"q": "计算：3/7 × 5/8 + 4/7 × 5/8", "answer": "5/8", "analysis": "提公因数 5/8：(3/7 + 4/7) × 5/8 = 1 × 5/8 = 5/8。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第一单元 分数乘法",
        "title": "求一个数的几分之几是多少",
        "sort": 5,
        "content": """「求 A 的几分之几是多少」统一列成 A × 几分之几，A 就是单位「1」。
「比 A 多几分之几」先算多出来的部分，再加 A；「比 A 少几分之几」先算少的部分，再从 A 里减。
判断单位「1」的口诀：谁的几分之几，谁就是单位「1」，一般跟在「的」后面。""",
        "exercises": [
            {"q": "六年级有 120 人，其中 3/5 是女生，女生有多少人？", "answer": "72 人", "analysis": "单位「1」是 120：120 × 3/5 = 72（人）。"},
            {"q": "一本书 180 页，第一天看了全书的 2/9，还剩多少页？", "answer": "140 页", "analysis": "看了 180 × 2/9 = 40（页），剩下 180 − 40 = 140（页）。"},
        ],
    },
    # ------------------------------------------------ 第三单元 分数除法
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第三单元 分数除法",
        "title": "倒数的认识",
        "sort": 1,
        "content": """乘积是 1 的两个数互为倒数。求分数的倒数，把分子、分母调换位置即可：2/5 的倒数是 5/2。
整数的倒数就是「几分之一」：6 的倒数是 1/6；1 的倒数是 1，0 没有倒数。
倒数是两个数之间的关系，要说「谁是谁的倒数」，不能单独说「5/2 是倒数」。""",
        "exercises": [
            {"q": "求 4/7 的倒数。", "answer": "7/4", "analysis": "分子分母交换位置。"},
            {"q": "0.8 的倒数是多少？", "answer": "5/4（即 1.25）", "analysis": "0.8 = 4/5，倒数是 5/4。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第三单元 分数除法",
        "title": "分数除以整数",
        "sort": 2,
        "content": """分数除以整数（0 除外），等于分数乘这个整数的倒数。3/4 ÷ 2 = 3/4 × 1/2 = 3/8。
如果分子能被整数整除，也可以直接用分子除以整数：6/7 ÷ 3 = 2/7，两条路都行，看哪个好算。
除号变乘号、除数变倒数，这两步要同时做，别只改一半。""",
        "exercises": [
            {"q": "计算：5/6 ÷ 10", "answer": "1/12", "analysis": "5/6 × 1/10 = 5/60 = 1/12。"},
            {"q": "计算：8/9 ÷ 4", "answer": "2/9", "analysis": "分子 8 能被 4 整除，直接 8÷4 = 2，得 2/9。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第三单元 分数除法",
        "title": "一个数除以分数",
        "sort": 3,
        "content": """一个数除以分数，等于乘这个分数的倒数。3/4 ÷ 2/5 = 3/4 × 5/2 = 15/8。
除数是带分数时先化成假分数，再取倒数；除数是小数时化成分数更稳。
算完可以用乘法回代检验：15/8 × 2/5 应该回到 3/4。""",
        "exercises": [
            {"q": "计算：7/8 ÷ 7/12", "answer": "3/2", "analysis": "7/8 × 12/7 = 12/8 = 3/2。"},
            {"q": "计算：5 ÷ 5/6", "answer": "6", "analysis": "5 × 6/5 = 6。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第三单元 分数除法",
        "title": "分数混合运算与工程问题",
        "sort": 4,
        "content": """分数四则混合运算的顺序和整数一样：先乘除后加减，有括号先算括号里的。
已知一个数的几分之几是多少，求这个数，用除法：对应量 ÷ 对应分率，单位「1」是未知的那个数。
工程问题把总工作量看作单位「1」，工作效率 = 1 ÷ 时间，合作时间 = 1 ÷（甲效率 + 乙效率）。""",
        "exercises": [
            {"q": "一项工程，甲单独做 6 天完成，乙单独做 12 天完成，两人合作几天完成？", "answer": "4 天", "analysis": "1 ÷ (1/6 + 1/12) = 1 ÷ 1/4 = 4（天）。"},
            {"q": "一袋大米吃了 2/5，正好是 8 千克，这袋大米原来有多少千克？", "answer": "20 千克", "analysis": "单位「1」未知，用除法：8 ÷ 2/5 = 20（千克）。"},
        ],
    },
    # ------------------------------------------------ 第四单元 比
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第四单元 比",
        "title": "比的意义",
        "sort": 1,
        "content": """两个数相除又叫两个数的比：a ∶ b = a ÷ b，a 是前项，b 是后项，结果叫比值。
比表示两个量之间的关系，比值是一个数，可以是整数、分数或小数。
比的后项不能是 0，因为除法里除数不能为 0。""",
        "exercises": [
            {"q": "甲数是乙数的 3/4，写出甲与乙的比。", "answer": "3 ∶ 4", "analysis": "把乙数看作 4 份，甲数就是 3 份。"},
            {"q": "求 12 ∶ 18 的比值。", "answer": "2/3", "analysis": "12 ÷ 18 = 2/3，比值是一个数，不写成比。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第四单元 比",
        "title": "比的基本性质与化简比",
        "sort": 2,
        "content": """比的前项和后项同时乘或除以相同的数（0 除外），比值不变，这就是比的基本性质。
化简比的结果必须是最简整数比，前项后项互质；求比值的结果是一个数，两者别混。
小数比先同乘 10、100 化成整数比，分数比先同乘分母的最小公倍数。""",
        "exercises": [
            {"q": "化简比：0.6 ∶ 1.5", "answer": "2 ∶ 5", "analysis": "同乘 10 得 6 ∶ 15，再同除 3 得 2 ∶ 5。"},
            {"q": "化简比：2/3 ∶ 4/9", "answer": "3 ∶ 2", "analysis": "同乘 9 得 6 ∶ 4，再同除 2 得 3 ∶ 2。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第四单元 比",
        "title": "按比分配",
        "sort": 3,
        "content": """按比分配三步走：先求总份数，再求一份是多少，最后按各自的份数分。
也可以用分数法：先看各部分占总量的几分之几，再用总量乘这个分率。
分完记得验算：各部分加起来要等于总量。""",
        "exercises": [
            {"q": "把 48 本练习本按 3 ∶ 5 分给甲、乙两班，两班各分到多少本？", "answer": "甲 18 本，乙 30 本", "analysis": "总份数 8，一份 6 本，甲 18 本、乙 30 本。"},
            {"q": "一个长方形周长 40 厘米，长与宽的比是 3 ∶ 2，面积是多少？", "answer": "96 平方厘米", "analysis": "长 + 宽 = 20，按 3 ∶ 2 分得长 12、宽 8，面积 96 平方厘米。"},
        ],
    },
    # ------------------------------------------------ 第五单元 圆
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第五单元 圆",
        "title": "圆的认识",
        "sort": 1,
        "content": """圆心决定圆的位置，半径决定圆的大小；同一个圆里所有的半径都相等，d = 2r。
画圆时圆规两脚间的距离就是半径，针尖扎的那一点是圆心。
圆是轴对称图形，有无数条对称轴，每条对称轴都过圆心。""",
        "exercises": [
            {"q": "一个圆的半径是 3 厘米，直径是多少？", "answer": "6 厘米", "analysis": "d = 2r = 6 厘米。"},
            {"q": "圆有多少条对称轴？", "answer": "无数条", "analysis": "每条过圆心的直线都是对称轴。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第五单元 圆",
        "title": "圆的周长",
        "sort": 2,
        "content": """圆的周长 C = πd = 2πr，π 是周长与直径的比值，计算时一般取 3.14。
已知半径求周长用 2πr，已知直径直接用 πd，别把半径当直径代进去。
半圆的周长是 πr + 2r，弧长之外还要加上一条直径，这是最容易丢分的地方。""",
        "exercises": [
            {"q": "一个圆的直径是 8 厘米，周长是多少？（π 取 3.14）", "answer": "25.12 厘米", "analysis": "C = 3.14 × 8 = 25.12（厘米）。"},
            {"q": "一个半圆的半径是 4 厘米，它的周长是多少？", "answer": "20.56 厘米", "analysis": "πr + 2r = 12.56 + 8 = 20.56（厘米）。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第五单元 圆",
        "title": "圆的面积",
        "sort": 3,
        "content": """圆的面积 S = πr²，先把半径平方，再乘 π，顺序别弄反。
已知直径要先求半径：r = d ÷ 2，再代公式；已知周长可以先求 r = C ÷ 2π。
面积单位是平方厘米、平方米，写答语时别漏了「平方」。""",
        "exercises": [
            {"q": "一个圆的直径是 10 厘米，面积是多少？", "answer": "78.5 平方厘米", "analysis": "r = 5，S = 3.14 × 25 = 78.5（平方厘米）。"},
            {"q": "一个圆的周长是 18.84 分米，面积是多少？", "answer": "28.26 平方分米", "analysis": "r = 18.84 ÷ 6.28 = 3，S = 3.14 × 9 = 28.26。"},
        ],
    },
    {
        "subject": "数学",
        "version": "renjiao",
        "chapter": "第五单元 圆",
        "title": "圆环与组合图形",
        "sort": 4,
        "content": """圆环面积 S = π(R² − r²)，R 是外圆半径，r 是内圆半径，也可以看成大圆面积减小圆面积。
组合图形先拆后算：正方形里挖圆、圆里画正方形，找准能用的半径和边长。
阴影部分常用「整体减空白」，把不方便直接算的部分减掉。""",
        "exercises": [
            {"q": "圆环外圆半径 5 厘米、内圆半径 3 厘米，求圆环面积。", "answer": "50.24 平方厘米", "analysis": "S = 3.14 × (25 − 9) = 50.24（平方厘米）。"},
            {"q": "边长 4 厘米的正方形里画一个最大的圆，圆的面积是多少？", "answer": "12.56 平方厘米", "analysis": "最大圆的直径等于边长 4，r = 2，S = 3.14 × 4 = 12.56。"},
        ],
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

        # 各科资料：教材章节 + 知识点讲解 + 随堂习题
        chapter_count = 0
        chapter_map = {}
        for item in CHAPTERS:
            data = dict(item)
            subject = subjects[data.pop("subject")]
            chapter, _ = Chapter.objects.update_or_create(
                subject=subject,
                version=data["version"],
                grade=GRADE,
                title=data["title"],
                defaults={
                    "summary": data["summary"],
                    "content": data["content"],
                    "exercises": data["exercises"],
                    "sort": data["sort"],
                },
            )
            chapter_map[(subject.name, chapter.version, chapter.title)] = chapter
            chapter_count += 1
        self.stdout.write(f"已导入 {chapter_count} 个教材章节")

        # 章下小节（章 → 节 → 讲解 + 练习）
        section_count = 0
        for item in SECTIONS:
            chapter = chapter_map.get((item["subject"], item["version"], item["chapter"]))
            if not chapter:
                continue
            Section.objects.update_or_create(
                chapter=chapter,
                title=item["title"],
                defaults={
                    "content": item["content"],
                    "exercises": item["exercises"],
                    "sort": item["sort"],
                },
            )
            section_count += 1
        self.stdout.write(f"已导入 {section_count} 个教材小节")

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
