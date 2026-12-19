import math
import os

from google import genai

from src.category_sheet import CategoryDef, CategoryHistory
from src.logger_config import setup_logger

logger = setup_logger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-decision-2"
DEFAULT_CONFIDENCE_THRESHOLD = 0.8
DEFAULT_TIMEOUT_MS = 10000
MAX_DECISION_CHOICES = 255


def parse_confidence_threshold(raw: str | None) -> float:
    """環境変数文字列を 0〜1 のしきい値 float に変換する（不正時は警告して既定値）。"""
    if raw is None or not raw.strip():
        return DEFAULT_CONFIDENCE_THRESHOLD
    try:
        value = float(raw.strip())
    except ValueError:
        logger.warning(
            "GEMINI_CONFIDENCE_THRESHOLD '%s' は数値ではないため既定値 %s を使用します。",
            raw,
            DEFAULT_CONFIDENCE_THRESHOLD,
        )
        return DEFAULT_CONFIDENCE_THRESHOLD
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        logger.warning(
            "GEMINI_CONFIDENCE_THRESHOLD '%s' は 0〜1 の範囲外のため既定値 %s を使用します。",
            raw,
            DEFAULT_CONFIDENCE_THRESHOLD,
        )
        return DEFAULT_CONFIDENCE_THRESHOLD
    return value


def build_decision_input(
    auto_categories: list[CategoryDef], history: CategoryHistory | None = None
) -> str:
    """Decision API の共有入力（分類定義＋過去の分類例）を組み立てる。"""
    lines = ["あなたは個人の家計簿の用途分類を手伝う。用途の定義:"]
    for cat in auto_categories:
        lines.append(f"- {cat.name}: {cat.description}")

    examples = history.format_examples() if history is not None else []
    if examples:
        lines.append(
            "\nこの人が過去に付けた分類（利用先 → 用途と回数）。同じ店でも用途が割れている場合は、"
            "どれか一つに決めきれないことを意味する:"
        )
        lines.extend(examples)

    return "\n".join(lines)


def build_question_instructions(
    location: str, amount: int | str, email_time: str
) -> str:
    """1件のカード利用に対する Decision API の質問文を組み立てる。"""
    if isinstance(amount, int) and not isinstance(amount, bool):
        amount_text = f"¥{amount:,}"
    else:
        amount_text = str(amount)
    return (
        "このクレジットカード利用は、家計簿のどの用途に分類されるか。"
        f"利用先: {location} / 金額: {amount_text} / 日時: {email_time}"
    )


class PurposeClassifier:
    """Gemini Decision 2 を使って利用先の用途カテゴリを自動分類するクラス。"""

    def __init__(
        self,
        api_key: str | None,
        model: str = DEFAULT_GEMINI_MODEL,
        confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
        client=None,
    ):
        self.model = model
        self.confidence_threshold = confidence_threshold
        self.timeout_ms = timeout_ms
        self._error_notified = False

        if client is not None:
            self._client = client
        elif api_key and api_key.strip():
            self._client = genai.Client(
                api_key=api_key.strip(),
                http_options={
                    "api_version": "v1beta",
                    "timeout": timeout_ms,
                    "retry_options": {"attempts": 1},
                },
            )
        else:
            self._client = None

    @classmethod
    def from_env(cls) -> "PurposeClassifier":
        """環境変数から設定を読み込んで分類器を生成する（API キーはログに出さない）。"""
        api_key = os.getenv("GEMINI_API_KEY")
        raw_model = os.getenv("GEMINI_MODEL")
        model = (
            raw_model.strip()
            if raw_model and raw_model.strip()
            else DEFAULT_GEMINI_MODEL
        )
        threshold = parse_confidence_threshold(os.getenv("GEMINI_CONFIDENCE_THRESHOLD"))
        instance = cls(
            api_key=api_key,
            model=model,
            confidence_threshold=threshold,
        )
        if instance.enabled:
            logger.info(
                "Gemini 自動分類を有効化しました（モデル: %s, しきい値: %s）。",
                instance.model,
                instance.confidence_threshold,
            )
        else:
            logger.info("GEMINI_API_KEY が未設定のため、Gemini 自動分類は無効です。")
        return instance

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def classify(
        self,
        location: str,
        amount: int | str,
        email_time: str,
        categories: list[CategoryDef],
        history: CategoryHistory | None = None,
        notify_fn=None,
    ) -> str:
        """
        利用先・金額・日時から用途カテゴリを判定する。

        自動分類が無効・選択肢が2件未満・自信がしきい値未満・API エラー時は空文字 ``""`` を返す。
        """
        if not self.enabled:
            return ""

        auto_categories = [cat for cat in categories if cat.auto_classify]
        if len(auto_categories) < 2:
            logger.info(
                "自動分類オンの分類が %d 件のため、自動分類をスキップします（2件以上必要）。",
                len(auto_categories),
            )
            return ""

        if len(auto_categories) > MAX_DECISION_CHOICES:
            logger.warning(
                "自動分類オンの分類が %d 件あります。上限の %d 件のみを使用します。",
                len(auto_categories),
                MAX_DECISION_CHOICES,
            )
            auto_categories = auto_categories[:MAX_DECISION_CHOICES]

        criteria = {cat.name: cat.description for cat in auto_categories}
        input_text = build_decision_input(auto_categories, history=history)
        instructions = build_question_instructions(location, amount, email_time)

        try:
            result = self._client.decisions.create(
                model=self.model,
                input=input_text,
                questions={
                    "cat": {
                        "type": "choice",
                        "instructions": instructions,
                        "criteria": criteria,
                    }
                },
            )
            answers = getattr(result, "answers", None)
            if not isinstance(answers, dict) or "cat" not in answers:
                raise ValueError("Gemini 応答に 'cat' 回答が含まれていません。")
            ans = answers["cat"]
            choice = getattr(ans, "choice", None)
            confidence = getattr(ans, "confidence", None)
            if choice not in criteria:
                raise ValueError(f"Gemini 応答の choice '{choice}' が選択肢外です。")
            if (
                not isinstance(confidence, (int, float))
                or isinstance(confidence, bool)
                or not math.isfinite(confidence)
            ):
                raise ValueError(
                    f"Gemini 応答の confidence '{confidence}' が不正です。"
                )
        except Exception as e:
            logger.warning(
                "Gemini による用途分類に失敗しました（空欄で記録を続行します）: %s", e
            )
            if notify_fn is not None and not self._error_notified:
                notify_fn(
                    "⚠️ Gemini による用途の自動分類に失敗しました。"
                    f"記録処理は空欄のまま続行します。\nエラー: {e}"
                )
                self._error_notified = True
            return ""

        self._error_notified = False
        if confidence >= self.confidence_threshold:
            logger.info(
                "'%s' を '%s' に分類しました（confidence=%.3f >= %.3f）。",
                location,
                choice,
                confidence,
                self.confidence_threshold,
            )
            return choice

        logger.info(
            "'%s' の候補は '%s' でしたが、しきい値未満のため空欄にします（confidence=%.3f < %.3f）。",
            location,
            choice,
            confidence,
            self.confidence_threshold,
        )
        return ""
