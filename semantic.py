"""Offline latent semantic analysis for short Chinese reimbursement requests."""
import json
import re
import unicodedata
from pathlib import Path

from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import Normalizer


CORPUS = Path(__file__).resolve().parent / "data/intent_examples.json"
MIN_SCORE = 0.62
MIN_MARGIN = 0.08
MONTH = re.compile(r"本月|这个?月|当月")
# Do not let unseen words disappear during projection, e.g. a new payee's name.
PARTICLES = "麻烦请问帮忙看看下呢吗呀吧啊可得能查阅统计加起来块合计总共给本人想知道有是,、"
REVIEW = re.compile(
    r"不|没|无|否|别|禁止|勿|取消|导出|卡|账户|发送|转发|下载|我们|"
    r"(?<!本)人|人数|给公司|公司(?!(?:应?该)?给我)"
)
AMOUNT = re.compile(r"多少钱|多少元|多少块|多少报销|金额|总额|合计|一共|汇总|总数|总计|总共|共计")


def clean(text):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).strip("。?.!")
    return MONTH.sub("本月", text)


class Matcher:
    """Compare sentences with the three closest references in each intent group."""

    def __init__(self):
        groups = json.loads(CORPUS.read_text(encoding="utf-8"))
        self.vocabulary = set(clean("".join(groups["query_total"])) + PARTICLES)
        self.examples = [(label, text) for label, items in groups.items() for text in items]
        self.encoder = make_pipeline(
            TfidfVectorizer(analyzer="char", ngram_range=(1, 3), sublinear_tf=True),
            TruncatedSVD(n_components=12, random_state=42),
            Normalizer(),
        )
        self.vectors = self.encoder.fit_transform([clean(t) for _, t in self.examples])

    def match(self, task):
        if len(task) > 100:
            return {"accepted": False, "reason": "任务过长，需人工复核"}
        text = clean(task)
        if text.count("本月") != 1 or "报销" not in text or not AMOUNT.search(text):
            return {"accepted": False, "reason": "未明确提及本月、报销和金额，需人工复核"}
        if REVIEW.search(text) or not set(text) <= self.vocabulary:
            return {"accepted": False, "reason": "含范围外表达或未覆盖的字符，需人工复核"}
        vector = self.encoder.transform([text])[0]
        similarities = self.vectors @ vector
        by_label = {}
        for (label, example), score in zip(self.examples, similarities):
            by_label.setdefault(label, []).append((float(score), example))
        top = {k: sorted(items, reverse=True)[:3] for k, items in by_label.items()}
        scores = {k: sum(s for s, _ in items) / len(items) for k, items in top.items()}
        first, second = sorted(scores, key=scores.get, reverse=True)[:2]
        score = scores[first]
        margin = score - scores[second]
        accepted = first == "query_total" and score >= MIN_SCORE and margin >= MIN_MARGIN
        return {
            "accepted": accepted,
            "candidate": first,
            "nearest_example": top[first][0][1],
            "similarity": round(score, 4),
            "runner_up": second,
            "margin": round(margin, 4),
            "min_similarity": MIN_SCORE,
            "min_margin": MIN_MARGIN,
            "reason": "匹配本月报销总额查询" if accepted else "未能确认查询意图，需人工复核",
        }
