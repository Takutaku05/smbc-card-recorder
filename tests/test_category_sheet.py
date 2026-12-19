import logging
from unittest.mock import MagicMock

import src.category_sheet as category_sheet
from src.category_sheet import (
    DEFAULT_AUTO_CLASSIFY_NAMES,
    DEFAULT_CATEGORY_NAMES,
    DEFAULT_CATEGORY_SHEET_NAME,
    CategoryDef,
    CategoryHistory,
    CategorySheetManager,
    MonthSheetInfo,
    build_category_sheet_populate_requests,
    build_dropdown_requests,
    extract_bootstrap_categories,
    get_category_sheet_name,
    normalize_location,
    parse_category_rows,
)


def _cell(value=None, bool_value=None, bg=None, fg=None):
    cell = {}
    if value is not None:
        cell["formattedValue"] = value
    if bool_value is not None:
        cell["effectiveValue"] = {"boolValue": bool_value}
    if bg is not None or fg is not None:
        fmt = {}
        if bg is not None:
            fmt["backgroundColorStyle"] = bg
        if fg is not None:
            fmt["textFormat"] = {"foregroundColorStyle": fg}
        cell["effectiveFormat"] = fmt
    return cell


def _sheet_meta(title, sheet_id, row_count=50):
    return {
        "properties": {
            "title": title,
            "sheetId": sheet_id,
            "gridProperties": {"rowCount": row_count},
        }
    }


def _dv_sheet(title, entries=None, condition_type="ONE_OF_LIST", shape="full"):
    if shape == "no_data":
        return {"properties": {"title": title}}
    if shape == "no_rows":
        return {"properties": {"title": title}, "data": [{}]}
    if shape == "no_values":
        return {"properties": {"title": title}, "data": [{"rowData": [{}]}]}
    if shape == "no_dv":
        return {"properties": {"title": title}, "data": [{"rowData": [{"values": [{}]}]}]}
    return {
        "properties": {"title": title},
        "data": [
            {
                "rowData": [
                    {
                        "values": [
                            {
                                "dataValidation": {
                                    "condition": {
                                        "type": condition_type,
                                        "values": entries or [],
                                    }
                                }
                            }
                        ]
                    }
                ]
            }
        ],
    }


class TestHelpers:
    def test_get_category_sheet_name(self, monkeypatch):
        monkeypatch.delenv("CATEGORY_SHEET_NAME", raising=False)
        assert get_category_sheet_name() == DEFAULT_CATEGORY_SHEET_NAME
        monkeypatch.setenv("CATEGORY_SHEET_NAME", "   ")
        assert get_category_sheet_name() == DEFAULT_CATEGORY_SHEET_NAME
        monkeypatch.setenv("CATEGORY_SHEET_NAME", " カスタム分類 ")
        assert get_category_sheet_name() == "カスタム分類"

    def test_normalize_location(self):
        assert normalize_location("  ＡＢＣ セブン  ") == "abc セブン"

    def test_extract_dropdown_style_variants(self):
        # None / default white+black / theme colors
        assert category_sheet._extract_dropdown_style(None) is None
        assert (
            category_sheet._extract_dropdown_style(
                {
                    "backgroundColorStyle": {
                        "rgbColor": {"red": 1, "green": 1, "blue": 1}
                    },
                    "textFormat": {"foregroundColorStyle": {"rgbColor": {}}},
                }
            )
            is None
        )
        assert (
            category_sheet._extract_dropdown_style(
                {
                    "backgroundColorStyle": {"themeColor": "BACKGROUND"},
                    "textFormat": {"foregroundColorStyle": {"themeColor": "TEXT"}},
                }
            )
            is None
        )
        # Non-default themeColor
        bg_theme = {"themeColor": "ACCENT1"}
        fg_theme = {"themeColor": "ACCENT2"}
        assert category_sheet._extract_dropdown_style(
            {
                "backgroundColorStyle": bg_theme,
                "textFormat": {"foregroundColorStyle": fg_theme},
            }
        ) == {
            "backgroundColorStyle": bg_theme,
            "foregroundColorStyle": fg_theme,
        }
        # Only bg non-default
        bg_red = {"rgbColor": {"red": 0.7, "green": 0.1, "blue": 0.1}}
        assert category_sheet._extract_dropdown_style(
            {"backgroundColorStyle": bg_red}
        ) == {"backgroundColorStyle": bg_red}
        # Only fg non-default
        fg_blue = {"rgbColor": {"red": 0.0, "green": 0.0, "blue": 0.9}}
        assert category_sheet._extract_dropdown_style(
            {"textFormat": {"foregroundColorStyle": fg_blue}}
        ) == {"foregroundColorStyle": fg_blue}
        # Only bg non-default with missing fg
        assert category_sheet._extract_dropdown_style(
            {
                "backgroundColorStyle": bg_red,
                "textFormat": {},
            }
        ) == {"backgroundColorStyle": bg_red}
        # Non-default fg with unknown dict (neither themeColor nor rgbColor)
        assert category_sheet._extract_dropdown_style(
            {"textFormat": {"foregroundColorStyle": {"other": 1}}}
        ) == {"foregroundColorStyle": {"other": 1}}
        # Default bg with missing fg
        assert (
            category_sheet._extract_dropdown_style(
                {
                    "backgroundColorStyle": {
                        "rgbColor": {"red": 1, "green": 1, "blue": 1}
                    }
                }
            )
            is None
        )

    def test_parse_category_rows(self, caplog):
        red_bg = {"rgbColor": {"red": 0.69, "green": 0.0078, "blue": 0.0078}}
        pink_fg = {"rgbColor": {"red": 1, "green": 0.81, "blue": 0.79}}
        rows = [
            {},  # empty row
            {"values": [_cell("   ")]},  # whitespace name
            {
                "values": [
                    _cell("食費", bg=red_bg, fg=pink_fg),
                    _cell("食材の購入"),
                    _cell(bool_value=True),
                ]
            },
            {
                "values": [
                    _cell("食費"),
                    _cell("重複行"),
                    _cell(bool_value=False),
                ]
            },
            {
                "values": [
                    _cell("給与"),
                    _cell("給料振込"),
                    _cell(value="FALSE"),
                ]
            },
            {
                "values": [
                    _cell("その他"),
                ]
            },
            {
                "values": [
                    _cell("交通費"),
                    _cell("電車など"),
                    _cell(value="true"),
                ]
            },
        ]
        with caplog.at_level(
            logging.WARNING, logger="smbc_card_recorder.src.category_sheet"
        ):
            parsed = parse_category_rows(rows)

        assert len(parsed) == 4
        assert parsed[0] == CategoryDef(
            name="食費",
            description="食材の購入",
            auto_classify=True,
            dropdown_style={
                "backgroundColorStyle": red_bg,
                "foregroundColorStyle": pink_fg,
            },
        )
        assert parsed[1] == CategoryDef(
            name="給与", description="給料振込", auto_classify=False, dropdown_style=None
        )
        assert parsed[2] == CategoryDef(
            name="その他", description="", auto_classify=False, dropdown_style=None
        )
        assert parsed[3] == CategoryDef(
            name="交通費", description="電車など", auto_classify=True, dropdown_style=None
        )
        assert "重複した分類名 '食費'" in caplog.text

    def test_extract_bootstrap_categories_fallback_when_no_list(self):
        sheets = [
            _dv_sheet("4月", shape="no_data"),
            _dv_sheet("5月", shape="no_rows"),
            _dv_sheet("6月", shape="no_values"),
            _dv_sheet("7月", shape="no_dv"),
            _dv_sheet("8月", condition_type="NUMBER_GREATER"),
        ]
        result = extract_bootstrap_categories(sheets)
        assert [c.name for c in result] == list(DEFAULT_CATEGORY_NAMES)
        assert all(c.auto_classify for c in result)
        assert all(c.dropdown_style is None for c in result)
        assert all(c.description for c in result)

    def test_extract_bootstrap_categories_merges_union_and_styles(self):
        style_food = {
            "backgroundColorStyle": {"rgbColor": {"red": 0.7, "green": 0, "blue": 0}}
        }
        style_other = {
            "backgroundColorStyle": {"rgbColor": {"red": 0.2, "green": 0.2, "blue": 0.8}}
        }
        sheets = [
            _dv_sheet(
                "4月",
                [
                    {"userEnteredValue": "食費", "dropdownStyle": style_food},
                    {"userEnteredValue": "   "},
                    {"userEnteredValue": "外食費"},
                    {"userEnteredValue": "生活雑貨", "dropdownStyle": style_other},
                ],
            ),
            _dv_sheet(
                "11月",
                [
                    {"userEnteredValue": "食費", "dropdownStyle": style_food},
                    {"userEnteredValue": "外食費"},
                    {"userEnteredValue": "生活雑貨"},
                    {"userEnteredValue": "交通費"},
                    {"userEnteredValue": "その他"},
                    {"userEnteredValue": "生活費"},
                    {"userEnteredValue": "給与"},
                ],
            ),
            _dv_sheet(
                "10月",
                [
                    {"userEnteredValue": "食費"},
                    {"userEnteredValue": "特別費"},
                ],
            ),
        ]
        result = extract_bootstrap_categories(sheets)
        assert [c.name for c in result] == [
            "食費",
            "外食費",
            "生活雑貨",
            "交通費",
            "その他",
            "生活費",
            "給与",
            "特別費",
        ]
        by_name = {c.name: c for c in result}
        # 4月シートから生活雑貨の色が補完される
        assert by_name["生活雑貨"].dropdown_style == style_other
        assert by_name["食費"].dropdown_style == style_food
        for name, cat in by_name.items():
            assert cat.auto_classify == (name in DEFAULT_AUTO_CLASSIFY_NAMES)
        assert by_name["給与"].description == ""

    def test_build_category_sheet_populate_requests(self):
        bg = {"rgbColor": {"red": 0.69, "green": 0.01, "blue": 0.01}}
        fg = {"rgbColor": {"red": 1, "green": 0.81, "blue": 0.79}}
        cats = [
            CategoryDef(
                "食費",
                "説明1",
                True,
                {"backgroundColorStyle": bg, "foregroundColorStyle": fg},
            ),
            CategoryDef("外食費", "説明2", True, {"backgroundColorStyle": bg}),
            CategoryDef("生活雑貨", "説明3", True, {"foregroundColorStyle": fg}),
            CategoryDef("その他", "", True, None),
        ]
        reqs = build_category_sheet_populate_requests(42, cats)
        assert len(reqs) == 2
        rows = reqs[0]["updateCells"]["rows"]
        assert [c["userEnteredValue"]["stringValue"] for c in rows[0]["values"]] == [
            "分類",
            "説明",
            "自動分類",
        ]
        assert rows[1]["values"][0]["userEnteredFormat"] == {
            "backgroundColorStyle": bg,
            "textFormat": {"foregroundColorStyle": fg},
        }
        assert rows[2]["values"][0]["userEnteredFormat"] == {
            "backgroundColorStyle": bg
        }
        assert rows[3]["values"][0]["userEnteredFormat"] == {
            "textFormat": {"foregroundColorStyle": fg}
        }
        assert "userEnteredFormat" not in rows[4]["values"][0]
        assert rows[1]["values"][2]["userEnteredValue"] == {"boolValue": True}
        assert reqs[1]["setDataValidation"]["rule"]["condition"] == {"type": "BOOLEAN"}
        assert reqs[1]["setDataValidation"]["range"]["sheetId"] == 42

    def test_build_dropdown_requests(self):
        months = [
            MonthSheetInfo("1月", 1, 2),  # skipped (header only)
            MonthSheetInfo("2月", 2, 100),
        ]
        assert build_dropdown_requests(months, []) == []

        style = {"backgroundColorStyle": {"rgbColor": {"red": 0.5}}}
        cats = [
            CategoryDef("食費", "食材", True, style),
            CategoryDef("その他", "", True, None),
        ]
        reqs = build_dropdown_requests(months, cats)
        assert len(reqs) == 1
        dv = reqs[0]["setDataValidation"]
        assert dv["range"] == {
            "sheetId": 2,
            "startRowIndex": 2,
            "endRowIndex": 100,
            "startColumnIndex": 3,
            "endColumnIndex": 4,
        }
        rule = dv["rule"]
        assert rule["strict"] is True
        assert rule["showCustomUi"] is True
        assert rule["customUiMode"] == "CHIP"
        assert rule["condition"]["values"] == [
            {"userEnteredValue": "食費", "dropdownStyle": style},
            {"userEnteredValue": "その他"},
        ]


class TestCategoryHistory:
    def test_add_normalization_filtering_and_ordering(self):
        history = CategoryHistory({"食費", "外食費"})
        history.add("", "食費")
        history.add("店A", "")
        history.add("店A", "給与")  # not in allowed
        history.add("セブン－イレブン", "食費")
        history.add("セブン-イレブン", "外食費")
        history.add("  ｾﾌﾞﾝ-ｲﾚﾌﾞﾝ ", "食費")
        history.add("ライフ", "食費")
        history.add("セブン－イレブン", "外食費")  # makes seven most recent

        examples = history.format_examples()
        # 同数（食費2回, 外食費2回）ならカテゴリ名昇順
        assert examples == [
            "- セブン－イレブン → 外食費 2回, 食費 2回",
            "- ライフ → 食費 1回",
        ]

    def test_format_examples_respects_max_stores(self):
        history = CategoryHistory({"食費"})
        for i in range(5):
            history.add(f"店{i}", "食費")
        examples = history.format_examples(max_stores=2)
        assert examples == ["- 店4 → 食費 1回", "- 店3 → 食費 1回"]


class TestCategorySheetManager:
    def test_from_env(self, monkeypatch):
        monkeypatch.setenv("CATEGORY_SHEET_NAME", "カテゴリ")
        mgr = CategorySheetManager.from_env()
        assert mgr.sheet_name == "カテゴリ"

    def test_sync_handles_omitted_sheet_id_zero(self):
        spreadsheet = MagicMock()
        list_meta = {
            "sheets": [
                {
                    "properties": {
                        "title": "4月",
                        "gridProperties": {"rowCount": 30},
                    }
                },
                _sheet_meta("分類", 99, 20),
            ]
        }
        cat_meta = {
            "sheets": [
                {
                    "data": [
                        {
                            "rowData": [
                                {
                                    "values": [
                                        _cell("食費"),
                                        _cell("食材"),
                                        _cell(bool_value=True),
                                    ]
                                }
                            ]
                        }
                    ]
                }
            ]
        }
        spreadsheet.fetch_sheet_metadata.side_effect = [list_meta, cat_meta]
        mgr = CategorySheetManager()
        mgr.sync(spreadsheet)
        dv_req = spreadsheet.batch_update.call_args.args[0]["requests"][0]
        assert dv_req["setDataValidation"]["range"]["sheetId"] == 0

    def test_sync_existing_sheet_and_skips_unchanged_dropdown(self):
        spreadsheet = MagicMock()
        list_meta = {
            "sheets": [
                _sheet_meta("UFJ", 0, 50),
                _sheet_meta("4月", 4, 30),
                _sheet_meta("分類", 99, 20),
            ]
        }
        cat_meta = {
            "sheets": [
                {
                    "data": [
                        {
                            "rowData": [
                                {
                                    "values": [
                                        _cell("食費"),
                                        _cell("食材"),
                                        _cell(bool_value=True),
                                    ]
                                },
                                {
                                    "values": [
                                        _cell("給与"),
                                        _cell("給料"),
                                        _cell(bool_value=False),
                                    ]
                                },
                            ]
                        }
                    ]
                }
            ]
        }
        spreadsheet.fetch_sheet_metadata.side_effect = [
            list_meta,
            cat_meta,
            list_meta,
            cat_meta,
        ]

        mgr = CategorySheetManager()
        cats = mgr.sync(spreadsheet)
        assert [c.name for c in cats] == ["食費", "給与"]
        assert [c.name for c in mgr.auto_categories] == ["食費"]
        assert mgr.month_sheet_titles == ["4月"]
        assert spreadsheet.batch_update.call_count == 1

        # 2回目: 同じ内容・同じ対象なら batch_update を呼ばない
        mgr.sync(spreadsheet)
        assert spreadsheet.batch_update.call_count == 1

    def test_sync_creates_sheet_from_existing_dropdowns(self):
        spreadsheet = MagicMock()
        list_meta = {
            "sheets": [
                _sheet_meta("4月", 4, 30),
                _sheet_meta("11月", 11, 40),
            ]
        }
        dv_meta = {
            "sheets": [
                _dv_sheet("4月", [{"userEnteredValue": "食費"}]),
                _dv_sheet(
                    "11月",
                    [
                        {"userEnteredValue": "食費"},
                        {"userEnteredValue": "交通費"},
                    ],
                ),
            ]
        }
        spreadsheet.fetch_sheet_metadata.side_effect = [list_meta, dv_meta]
        spreadsheet.batch_update.side_effect = [
            {"replies": [{"addSheet": {"properties": {"sheetId": 100}}}]},
            {},
            {},
        ]

        mgr = CategorySheetManager()
        cats = mgr.sync(spreadsheet)
        assert [c.name for c in cats] == ["食費", "交通費"]
        assert spreadsheet.batch_update.call_count == 3
        add_req = spreadsheet.batch_update.call_args_list[0].args[0]["requests"][0]
        assert add_req == {"addSheet": {"properties": {"title": "分類"}}}

    def test_sync_creates_sheet_with_defaults_when_no_month_sheets(self):
        spreadsheet = MagicMock()
        spreadsheet.fetch_sheet_metadata.return_value = {"sheets": []}
        spreadsheet.batch_update.side_effect = [
            {"replies": [{"addSheet": {"properties": {"sheetId": 101}}}]},
            {},
        ]

        mgr = CategorySheetManager()
        cats = mgr.sync(spreadsheet)
        assert [c.name for c in cats] == list(DEFAULT_CATEGORY_NAMES)
        assert mgr.month_sheet_titles == []
        # 対象月シートが無いためプルダウン更新の batch_update は呼ばれない
        assert spreadsheet.batch_update.call_count == 2

    def test_sync_existing_sheet_with_empty_response(self):
        spreadsheet = MagicMock()
        spreadsheet.fetch_sheet_metadata.side_effect = [
            {"sheets": [_sheet_meta("分類", 99, 20), _sheet_meta("4月", 4, 30)]},
            {"sheets": []},
        ]
        mgr = CategorySheetManager()
        assert mgr.sync(spreadsheet) == []
        spreadsheet.batch_update.assert_not_called()

    def test_sync_safe_notifies_once_on_consecutive_failures_and_resets(self):
        mgr = CategorySheetManager()
        spreadsheet = MagicMock()
        spreadsheet.fetch_sheet_metadata.side_effect = RuntimeError("boom")
        notified = []

        assert (
            mgr.sync_safe(
                spreadsheet_getter=lambda: spreadsheet, notify_fn=notified.append
            )
            is False
        )
        assert mgr.sync_safe(spreadsheet, notify_fn=notified.append) is False
        assert len(notified) == 1
        assert "同期に失敗しました" in notified[0]

        # notify_fn=None でも例外を出さない
        mgr2 = CategorySheetManager()
        assert mgr2.sync_safe(spreadsheet, notify_fn=None) is False

        # 成功するとリセットされ、再失敗時にまた通知される
        spreadsheet.fetch_sheet_metadata.side_effect = [
            {"sheets": [_sheet_meta("分類", 99, 20)]},
            {"sheets": []},
        ]
        assert mgr.sync_safe(spreadsheet, notify_fn=notified.append) is True
        spreadsheet.fetch_sheet_metadata.side_effect = RuntimeError("boom2")
        assert mgr.sync_safe(spreadsheet, notify_fn=notified.append) is False
        assert len(notified) == 2

    def test_load_history_reads_batch_and_handles_edges(self):
        spreadsheet = MagicMock()
        mgr = CategorySheetManager()

        # カテゴリ・月シートが空のときは API を呼ばない
        empty = mgr.load_history(spreadsheet)
        assert empty.format_examples() == []
        spreadsheet.values_batch_get.assert_not_called()

        mgr._categories = [
            CategoryDef("食費", "食材", True),
            CategoryDef("給与", "給料", False),
        ]
        mgr._month_sheet_titles = ["4月", "5月"]
        spreadsheet.values_batch_get.return_value = {
            "valueRanges": [
                {
                    "values": [
                        ["ライフ", "1,000", "食費"],
                        ["短い行", "500"],
                        ["会社", "200,000", "給与"],
                    ]
                }
            ]
        }
        history = mgr.load_history(spreadsheet)
        spreadsheet.values_batch_get.assert_called_once_with(["'4月'!B3:D", "'5月'!B3:D"])
        assert history.format_examples() == ["- ライフ → 食費 1回"]

        # 取得失敗時は空の履歴を返す
        spreadsheet.values_batch_get.side_effect = RuntimeError("read failed")
        fallback = mgr.load_history(spreadsheet)
        assert fallback.format_examples() == []
