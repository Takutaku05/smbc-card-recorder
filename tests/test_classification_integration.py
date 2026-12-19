import types
from unittest.mock import MagicMock, patch

import src.mailSystem as mailSystem
from src.category_sheet import CategoryDef, CategorySheetManager
from src.classifier import PurposeClassifier
from tests.conftest import encode_b64url


def _cat_mgr(categories):
    mgr = CategorySheetManager()
    mgr._categories = list(categories)
    mgr._month_sheet_titles = ["11月"]
    return mgr


class TestClassificationIntegration:
    def test_initialize_services_initializes_category_and_classifier_even_if_sync_fails(
        self, tmp_path
    ):
        (tmp_path / "gmailtoken.json").write_text("{}", encoding="utf-8")
        creds = MagicMock(valid=True)
        gc_mock = MagicMock()
        spreadsheet = MagicMock()
        spreadsheet.fetch_sheet_metadata.side_effect = RuntimeError("sync error")
        gc_mock.open_by_key.return_value = spreadsheet

        with (
            patch(
                "src.mailSystem.GmailCredentials.from_authorized_user_file",
                return_value=creds,
            ),
            patch("src.mailSystem.build", return_value=MagicMock()),
            patch("src.mailSystem.gspread.service_account", return_value=gc_mock),
            patch("src.mailSystem.mailDisco.MailDisco") as mock_disco,
        ):
            assert mailSystem.initialize_services() is True

        assert mailSystem._category_manager is not None
        assert mailSystem._classifier is not None
        assert mailSystem._classifier.enabled is False
        mock_disco.assert_called_once()
        assert "同期に失敗しました" in mock_disco.call_args.args[0]

    def test_classify_purpose_returns_empty_when_uninitialized_or_few_categories(self):
        spreadsheet = MagicMock()
        assert (
            mailSystem._classify_purpose(spreadsheet, "2026/11/01 10:00", "店", 100)
            == ""
        )

        mailSystem._category_manager = _cat_mgr([CategoryDef("食費", "", True)])
        mailSystem._classifier = PurposeClassifier(api_key=None, client=MagicMock())
        assert (
            mailSystem._classify_purpose(spreadsheet, "2026/11/01 10:00", "店", 100)
            == ""
        )
        spreadsheet.values_batch_get.assert_not_called()

    def test_check_mail_job_loads_history_once_and_updates_in_memory_after_write(self):
        msg1_body = (
            "ご利用日時：2026/11/27 10:00\n"
            "ご利用場所：ライフ\n"
            "ご利用金額：1,000円\n"
        )
        msg2_body = (
            "ご利用日時：2026/11/27 11:00\n"
            "ご利用場所：ライフ\n"
            "ご利用金額：500円\n"
        )
        gmail = MagicMock()
        gmail.users().messages().list().execute.return_value = {
            "messages": [{"id": "m2"}, {"id": "m1"}]
        }
        gmail.users().messages().get().execute.side_effect = [
            {
                "payload": {
                    "headers": [{"name": "Subject", "value": "通知"}],
                    "body": {"data": encode_b64url(msg1_body)},
                }
            },
            {
                "payload": {
                    "headers": [{"name": "Subject", "value": "通知"}],
                    "body": {"data": encode_b64url(msg2_body)},
                }
            },
        ]

        ws = MagicMock()
        ws.get_all_values.return_value = [["日時", "場所", "金額", "用途"], []]
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value = ws
        spreadsheet.values_batch_get.return_value = {"valueRanges": []}
        gc = MagicMock()
        gc.open_by_key.return_value = spreadsheet

        mgr = _cat_mgr([CategoryDef("食費", "食材", True), CategoryDef("外食費", "外食", True)])
        mgr.sync_safe = MagicMock(return_value=True)

        fake_client = MagicMock()
        fake_client.decisions.create.return_value = types.SimpleNamespace(
            answers={"cat": types.SimpleNamespace(choice="食費", confidence=0.95)}
        )

        mailSystem.gmail_service = gmail
        mailSystem.gc = gc
        mailSystem._category_manager = mgr
        mailSystem._classifier = PurposeClassifier(api_key=None, client=fake_client)

        with patch("src.mailSystem.mailDisco.MailDisco") as mock_disco:
            mailSystem.check_mail_job()

        mgr.sync_safe.assert_called_once()
        spreadsheet.values_batch_get.assert_called_once_with(["'11月'!B3:D"])
        assert fake_client.decisions.create.call_count == 2
        second_input = fake_client.decisions.create.call_args_list[1].kwargs["input"]
        assert "- ライフ → 食費 1回" in second_input
        assert mailSystem._current_history is None
        assert mailSystem._history_loaded_for_job is False
        assert mock_disco.call_count == 2
        assert (
            mock_disco.call_args_list[0].args[0]
            == "【正常に書き込みました】\n利用先: ライフ"
        )

    def test_classify_purpose_without_history_on_empty_result_does_not_update_history(
        self,
    ):
        ws = MagicMock()
        ws.get_all_values.return_value = [["日時", "場所", "金額", "用途"], []]
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value = ws
        spreadsheet.values_batch_get.return_value = {"valueRanges": []}
        gc = MagicMock()
        gc.open_by_key.return_value = spreadsheet

        mgr = _cat_mgr([CategoryDef("食費", "食材", True), CategoryDef("外食費", "外食", True)])
        fake_client = MagicMock()
        fake_client.decisions.create.return_value = types.SimpleNamespace(
            answers={"cat": types.SimpleNamespace(choice="食費", confidence=0.5)}
        )

        mailSystem.gc = gc
        mailSystem._category_manager = mgr
        mailSystem._classifier = PurposeClassifier(api_key=None, client=fake_client)

        with patch("src.mailSystem.mailDisco.MailDisco"):
            assert mailSystem.sheet("2026/11/27 12:00", "コンビニ", 300) is True

        ws.append_row.assert_called_once_with(["2026/11/27 12:00", "コンビニ", 300, None])
        assert mailSystem._current_history.format_examples() == []
