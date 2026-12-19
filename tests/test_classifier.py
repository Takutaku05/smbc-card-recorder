import logging
import types
from unittest.mock import MagicMock, patch

import pytest

from src.category_sheet import CategoryDef, CategoryHistory
from src.classifier import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_TIMEOUT_MS,
    MAX_DECISION_CHOICES,
    PurposeClassifier,
    build_decision_input,
    build_question_instructions,
    parse_confidence_threshold,
)


def _cats(*names, auto=True):
    return [CategoryDef(n, f"{n}の説明", auto) for n in names]


def _make_client(choice="食費", confidence=0.9):
    client = MagicMock()
    client.decisions.create.return_value = types.SimpleNamespace(
        answers={"cat": types.SimpleNamespace(choice=choice, confidence=confidence)}
    )
    return client


class TestClassifierHelpers:
    @pytest.mark.parametrize("raw", [None, "", "   "])
    def test_parse_confidence_threshold_defaults(self, raw):
        assert parse_confidence_threshold(raw) == DEFAULT_CONFIDENCE_THRESHOLD

    @pytest.mark.parametrize("raw,expected", [("0", 0.0), ("0.8", 0.8), ("1.0", 1.0)])
    def test_parse_confidence_threshold_valid(self, raw, expected):
        assert parse_confidence_threshold(raw) == expected

    @pytest.mark.parametrize("raw", ["abc", "-0.1", "1.1", "nan", "inf"])
    def test_parse_confidence_threshold_invalid_falls_back(self, raw, caplog):
        with caplog.at_level(
            logging.WARNING, logger="smbc_card_recorder.src.classifier"
        ):
            assert parse_confidence_threshold(raw) == DEFAULT_CONFIDENCE_THRESHOLD
        assert "GEMINI_CONFIDENCE_THRESHOLD" in caplog.text

    def test_build_decision_input_with_and_without_history(self):
        cats = _cats("食費", "外食費")
        text_no_hist = build_decision_input(cats, history=None)
        assert "- 食費: 食費の説明" in text_no_hist
        assert "過去に付けた分類" not in text_no_hist

        history = CategoryHistory({"食費"})
        history.add("ライフ", "食費")
        text_with_hist = build_decision_input(cats, history=history)
        assert "過去に付けた分類" in text_with_hist
        assert "- ライフ → 食費 1回" in text_with_hist

    def test_build_question_instructions_formats_amount(self):
        assert "¥1,234" in build_question_instructions(
            "店", 1234, "2026/12/19 10:00"
        )
        assert "金額: True" in build_question_instructions(
            "店", True, "2026/12/19 10:00"
        )
        assert "金額: N/A" in build_question_instructions(
            "店", "N/A", "2026/12/19 10:00"
        )


class TestPurposeClassifier:
    def test_init_with_api_key_sets_timeout_and_disables_retry(self):
        with patch("src.classifier.genai.Client") as mock_client_cls:
            clf = PurposeClassifier(api_key="  secret-key  ")
        assert clf.enabled is True
        mock_client_cls.assert_called_once_with(
            api_key="secret-key",
            http_options={
                "api_version": "v1beta",
                "timeout": DEFAULT_TIMEOUT_MS,
                "retry_options": {"attempts": 1},
            },
        )

    def test_from_env_disabled_and_enabled_without_logging_key(
        self, monkeypatch, caplog
    ):
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        with caplog.at_level(logging.INFO, logger="smbc_card_recorder.src.classifier"):
            clf = PurposeClassifier.from_env()
        assert clf.enabled is False
        assert clf.model == DEFAULT_GEMINI_MODEL
        assert "無効です" in caplog.text

        caplog.clear()
        monkeypatch.setenv("GEMINI_API_KEY", "SUPER_SECRET_KEY_VALUE")
        monkeypatch.setenv("GEMINI_MODEL", " custom-model ")
        monkeypatch.setenv("GEMINI_CONFIDENCE_THRESHOLD", "0.9")
        with (
            patch("src.classifier.genai.Client") as mock_client_cls,
            caplog.at_level(logging.INFO, logger="smbc_card_recorder.src.classifier"),
        ):
            clf2 = PurposeClassifier.from_env()
        assert clf2.enabled is True
        assert clf2.model == "custom-model"
        assert clf2.confidence_threshold == 0.9
        mock_client_cls.assert_called_once()
        assert "SUPER_SECRET_KEY_VALUE" not in caplog.text
        assert "有効化しました" in caplog.text

    def test_classify_disabled_returns_empty(self):
        clf = PurposeClassifier(api_key=None)
        assert clf.classify("店", 500, "2026/12/19 10:00", _cats("食費", "外食費")) == ""

    def test_classify_fewer_than_two_auto_categories_skips(self):
        client = _make_client()
        clf = PurposeClassifier(api_key=None, client=client)
        cats = [CategoryDef("食費", "", True), CategoryDef("給与", "", False)]
        assert clf.classify("店", 500, "2026/12/19 10:00", cats) == ""
        client.decisions.create.assert_not_called()

    def test_classify_threshold_above_and_below(self):
        client = _make_client(choice="食費", confidence=0.8)
        clf = PurposeClassifier(api_key=None, confidence_threshold=0.8, client=client)
        cats = _cats("食費", "外食費")
        assert clf.classify("ライフ", 1000, "2026/12/19 12:00", cats) == "食費"

        client.decisions.create.return_value = types.SimpleNamespace(
            answers={"cat": types.SimpleNamespace(choice="食費", confidence=0.799)}
        )
        assert clf.classify("コンビニ", 500, "2026/12/19 12:00", cats) == ""

    def test_classify_truncates_over_max_choices(self, caplog):
        cats = _cats(*(f"カテゴリ{i}" for i in range(MAX_DECISION_CHOICES + 3)))
        client = _make_client(choice="カテゴリ0", confidence=0.95)
        clf = PurposeClassifier(api_key=None, client=client)
        with caplog.at_level(
            logging.WARNING, logger="smbc_card_recorder.src.classifier"
        ):
            result = clf.classify("店", 100, "2026/12/19 10:00", cats)
        assert result == "カテゴリ0"
        sent_criteria = client.decisions.create.call_args.kwargs["questions"]["cat"][
            "criteria"
        ]
        assert len(sent_criteria) == MAX_DECISION_CHOICES
        assert "上限" in caplog.text

    @pytest.mark.parametrize(
        "response",
        [
            types.SimpleNamespace(answers=None),
            types.SimpleNamespace(answers={}),
            types.SimpleNamespace(
                answers={"cat": types.SimpleNamespace(choice="未知", confidence=0.95)}
            ),
            types.SimpleNamespace(
                answers={"cat": types.SimpleNamespace(choice="食費", confidence=True)}
            ),
            types.SimpleNamespace(
                answers={
                    "cat": types.SimpleNamespace(
                        choice="食費", confidence=float("nan")
                    )
                }
            ),
        ],
    )
    def test_classify_invalid_response_returns_empty(self, response):
        client = MagicMock()
        client.decisions.create.return_value = response
        clf = PurposeClassifier(api_key=None, client=client)
        assert clf.classify("店", 500, "2026/12/19 10:00", _cats("食費", "外食費")) == ""

    def test_classify_error_notifies_once_and_resets_on_recovery(self):
        client = MagicMock()
        client.decisions.create.side_effect = TimeoutError("timed out")
        clf = PurposeClassifier(api_key=None, client=client)
        cats = _cats("食費", "外食費")
        notified = []

        assert (
            clf.classify("店", 500, "2026/12/19 10:00", cats, notify_fn=notified.append)
            == ""
        )
        assert (
            clf.classify("店", 500, "2026/12/19 10:00", cats, notify_fn=notified.append)
            == ""
        )
        assert len(notified) == 1
        assert "自動分類に失敗しました" in notified[0]

        # notify_fn=None でも例外を出さない
        clf2 = PurposeClassifier(api_key=None, client=client)
        assert clf2.classify("店", 500, "2026/12/19 10:00", cats, notify_fn=None) == ""

        # 成功後にエラーが再発したら再度通知する
        client.decisions.create.side_effect = None
        client.decisions.create.return_value = types.SimpleNamespace(
            answers={"cat": types.SimpleNamespace(choice="食費", confidence=0.95)}
        )
        assert (
            clf.classify("店", 500, "2026/12/19 10:00", cats, notify_fn=notified.append)
            == "食費"
        )
        client.decisions.create.side_effect = RuntimeError("503")
        assert (
            clf.classify("店", 500, "2026/12/19 10:00", cats, notify_fn=notified.append)
            == ""
        )
        assert len(notified) == 2
