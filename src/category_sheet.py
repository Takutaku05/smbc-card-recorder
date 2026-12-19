import json
import os
import unicodedata
from dataclasses import dataclass

from src.logger_config import setup_logger

logger = setup_logger(__name__)

DEFAULT_CATEGORY_SHEET_NAME = "分類"
MONTH_SHEET_NAMES = frozenset(f"{m}月" for m in range(1, 13))
DEFAULT_CATEGORY_NAMES = ("食費", "外食費", "生活雑貨", "交通費", "その他")
DEFAULT_AUTO_CLASSIFY_NAMES = frozenset(DEFAULT_CATEGORY_NAMES)
DEFAULT_DESCRIPTIONS: dict[str, str] = {
    "食費": "自炊・家で食べる食材や食料品の購入（スーパー、コンビニでの買い物など）",
    "外食費": "飲食店・カフェ・フードコート・テイクアウトなど、外での食事や軽食",
    "生活雑貨": "日用品・衣類・家電・薬・化粧品・通販などの物品の購入",
    "交通費": "電車・新幹線・バス・タクシー・ICカードへのチャージ",
    "その他": "上記以外（サブスク、アプリ・ゲーム課金、サービス料、手数料など）",
}
MAX_HISTORY_STORES = 500
_SHEET_LIST_FIELDS = "sheets(properties(title,sheetId,gridProperties(rowCount)))"
_CATEGORY_ROWS_FIELDS = (
    "sheets(data(rowData(values(formattedValue,effectiveValue,"
    "effectiveFormat(backgroundColorStyle,textFormat(foregroundColorStyle))))))"
)
_DROPDOWN_BOOTSTRAP_FIELDS = (
    "sheets(properties(title),data(rowData(values(dataValidation))))"
)
_CATEGORY_SHEET_HEADERS = ("分類", "説明", "自動分類")


@dataclass(frozen=True)
class CategoryDef:
    """「分類」シートの1行分を表す分類定義。"""

    name: str
    description: str
    auto_classify: bool
    dropdown_style: dict | None = None


@dataclass(frozen=True)
class MonthSheetInfo:
    """月シート（1月〜12月）のメタデータ。"""

    title: str
    sheet_id: int
    row_count: int


def get_category_sheet_name() -> str:
    """環境変数 ``CATEGORY_SHEET_NAME`` から分類シート名を取得する。"""
    raw = os.getenv("CATEGORY_SHEET_NAME")
    if raw and raw.strip():
        return raw.strip()
    return DEFAULT_CATEGORY_SHEET_NAME


def normalize_location(text: str) -> str:
    """比較・集計用に利用先文字列を NFKC 正規化・前後空白除去・小文字化する。"""
    return unicodedata.normalize("NFKC", text).strip().casefold()


def _is_default_bg(style: dict | None) -> bool:
    """背景色スタイルが Sheets のデフォルト（未指定 / BACKGROUND / 白）か判定する。"""
    if not style:
        return True
    if style.get("themeColor") == "BACKGROUND":
        return True
    rgb = style.get("rgbColor")
    if rgb is not None:
        return (
            rgb.get("red", 0) >= 0.999
            and rgb.get("green", 0) >= 0.999
            and rgb.get("blue", 0) >= 0.999
        )
    return False


def _is_default_fg(style: dict | None) -> bool:
    """文字色スタイルが Sheets のデフォルト（未指定 / TEXT / 黒）か判定する。"""
    if not style:
        return True
    if style.get("themeColor") == "TEXT":
        return True
    rgb = style.get("rgbColor")
    if rgb is not None:
        return (
            rgb.get("red", 0) <= 0.001
            and rgb.get("green", 0) <= 0.001
            and rgb.get("blue", 0) <= 0.001
        )
    return False


def _extract_dropdown_style(effective_format: dict | None) -> dict | None:
    """セルの ``effectiveFormat`` からプルダウン用 ``dropdownStyle`` を抽出する。"""
    if not effective_format:
        return None
    bg = effective_format.get("backgroundColorStyle")
    fg = (effective_format.get("textFormat") or {}).get("foregroundColorStyle")
    if _is_default_bg(bg) and _is_default_fg(fg):
        return None
    style: dict = {}
    if bg:
        style["backgroundColorStyle"] = bg
    if fg:
        style["foregroundColorStyle"] = fg
    return style


def _parse_bool_cell(cell: dict) -> bool:
    """チェックボックスセルから真偽値を取得する。"""
    eff = cell.get("effectiveValue") or {}
    if "boolValue" in eff:
        return bool(eff["boolValue"])
    return (cell.get("formattedValue") or "").strip().lower() == "true"


def parse_category_rows(row_data: list[dict]) -> list[CategoryDef]:
    """
    「分類」シートの ``A2:C`` 相当の ``rowData`` から分類定義リストを構築する。

    A 列が空の行は無視し、重複した分類名は先頭を採用して警告ログを出す。
    """
    categories: list[CategoryDef] = []
    seen: set[str] = set()
    for row in row_data:
        values = row.get("values") or []
        cell_a = values[0] if len(values) > 0 else {}
        name = (cell_a.get("formattedValue") or "").strip()
        if not name:
            continue
        if name in seen:
            logger.warning(
                "分類シートに重複した分類名 '%s' があります。最初の行を採用します。",
                name,
            )
            continue
        seen.add(name)

        cell_b = values[1] if len(values) > 1 else {}
        description = (cell_b.get("formattedValue") or "").strip()
        cell_c = values[2] if len(values) > 2 else {}
        auto_classify = _parse_bool_cell(cell_c)
        dropdown_style = _extract_dropdown_style(cell_a.get("effectiveFormat"))

        categories.append(
            CategoryDef(
                name=name,
                description=description,
                auto_classify=auto_classify,
                dropdown_style=dropdown_style,
            )
        )
    return categories


def _extract_one_of_list_items(sheet_data: dict) -> list[tuple[str, dict | None]]:
    """シートメタデータの ``D3`` から ``ONE_OF_LIST`` の (項目名, dropdownStyle) 一覧を抽出する。"""
    data_list = sheet_data.get("data") or []
    if not data_list:
        return []
    row_data = data_list[0].get("rowData") or []
    if not row_data:
        return []
    values = row_data[0].get("values") or []
    if not values:
        return []
    validation = values[0].get("dataValidation") or {}
    condition = validation.get("condition") or {}
    if condition.get("type") != "ONE_OF_LIST":
        return []

    items: list[tuple[str, dict | None]] = []
    for entry in condition.get("values") or []:
        name = (entry.get("userEnteredValue") or "").strip()
        if not name:
            continue
        raw_style = entry.get("dropdownStyle")
        style = raw_style if raw_style else None
        items.append((name, style))
    return items


def extract_bootstrap_categories(sheets_data: list[dict]) -> list[CategoryDef]:
    """
    既存月シートの ``D3`` プルダウンから初回作成用の分類定義を抽出・統合する。

    月ごとに項目数が異なる場合でも既存セルの値を失わないよう、項目数が最多のシートを
    ベースにして他シートにのみ存在する項目を順序維持で末尾追加し、色情報も補完する。
    既存の ``ONE_OF_LIST`` が見つからない場合は既定の 5 分類を返す。
    """
    lists: list[list[tuple[str, dict | None]]] = []
    for sheet_data in sheets_data:
        items = _extract_one_of_list_items(sheet_data)
        if items:
            lists.append(items)

    if not lists:
        return [
            CategoryDef(
                name=name,
                description=DEFAULT_DESCRIPTIONS.get(name, ""),
                auto_classify=name in DEFAULT_AUTO_CLASSIFY_NAMES,
                dropdown_style=None,
            )
            for name in DEFAULT_CATEGORY_NAMES
        ]

    base = max(lists, key=len)
    merged: dict[str, dict | None] = {}
    order: list[str] = []
    for item_list in [base, *lists]:
        for name, style in item_list:
            if name not in merged:
                merged[name] = style
                order.append(name)
            elif merged[name] is None and style is not None:
                merged[name] = style

    return [
        CategoryDef(
            name=name,
            description=DEFAULT_DESCRIPTIONS.get(name, ""),
            auto_classify=name in DEFAULT_AUTO_CLASSIFY_NAMES,
            dropdown_style=merged[name],
        )
        for name in order
    ]


def build_category_sheet_populate_requests(
    sheet_id: int, categories: list[CategoryDef]
) -> list[dict]:
    """「分類」シートに見出し・初期分類・背景/文字色・チェックボックスを設定するリクエストを組み立てる。"""
    header_row = {
        "values": [
            {"userEnteredValue": {"stringValue": text}}
            for text in _CATEGORY_SHEET_HEADERS
        ]
    }
    rows = [header_row]
    for cat in categories:
        cell_a: dict = {"userEnteredValue": {"stringValue": cat.name}}
        if cat.dropdown_style:
            user_format: dict = {}
            if "backgroundColorStyle" in cat.dropdown_style:
                user_format["backgroundColorStyle"] = cat.dropdown_style[
                    "backgroundColorStyle"
                ]
            if "foregroundColorStyle" in cat.dropdown_style:
                user_format["textFormat"] = {
                    "foregroundColorStyle": cat.dropdown_style["foregroundColorStyle"]
                }
            cell_a["userEnteredFormat"] = user_format
        rows.append(
            {
                "values": [
                    cell_a,
                    {"userEnteredValue": {"stringValue": cat.description}},
                    {"userEnteredValue": {"boolValue": cat.auto_classify}},
                ]
            }
        )

    return [
        {
            "updateCells": {
                "start": {"sheetId": sheet_id, "rowIndex": 0, "columnIndex": 0},
                "rows": rows,
                "fields": (
                    "userEnteredValue,"
                    "userEnteredFormat(backgroundColorStyle,textFormat.foregroundColorStyle)"
                ),
            }
        },
        {
            "setDataValidation": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 1,
                    "endRowIndex": max(len(categories) + 1, 100),
                    "startColumnIndex": 2,
                    "endColumnIndex": 3,
                },
                "rule": {
                    "condition": {"type": "BOOLEAN"},
                },
            }
        },
    ]


def _build_dropdown_values(categories: list[CategoryDef]) -> list[dict]:
    """分類定義から ``ONE_OF_LIST`` の ``values`` 配列を組み立てる。"""
    values: list[dict] = []
    for cat in categories:
        entry: dict = {"userEnteredValue": cat.name}
        if cat.dropdown_style:
            entry["dropdownStyle"] = cat.dropdown_style
        values.append(entry)
    return values


def build_dropdown_requests(
    month_sheets: list[MonthSheetInfo], categories: list[CategoryDef]
) -> list[dict]:
    """各月シートの ``D3:D{最終行}`` にチップ表示プルダウンを設定する ``batchUpdate`` リクエスト群を返す。"""
    if not categories:
        return []

    values = _build_dropdown_values(categories)
    rule = {
        "condition": {"type": "ONE_OF_LIST", "values": values},
        "strict": True,
        "showCustomUi": True,
        "customUiMode": "CHIP",
    }

    requests: list[dict] = []
    for sheet in month_sheets:
        if sheet.row_count <= 2:
            continue
        requests.append(
            {
                "setDataValidation": {
                    "range": {
                        "sheetId": sheet.sheet_id,
                        "startRowIndex": 2,
                        "endRowIndex": sheet.row_count,
                        "startColumnIndex": 3,
                        "endColumnIndex": 4,
                    },
                    "rule": rule,
                }
            }
        )
    return requests


def _dropdown_signature(
    month_sheets: list[MonthSheetInfo], categories: list[CategoryDef]
) -> str:
    """プルダウンの内容・対象シート・行数を比較するための正規化文字列を返す。"""
    targets = [[s.sheet_id, s.row_count] for s in month_sheets if s.row_count > 2]
    payload = {
        "values": _build_dropdown_values(categories),
        "targets": targets,
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


class CategoryHistory:
    """過去の分類記録（利用先 → 用途ごとの回数）を保持・整形するクラス。"""

    def __init__(self, allowed_categories: set[str] | frozenset[str]):
        self._allowed_categories = frozenset(allowed_categories)
        self._stores: dict[str, tuple[str, dict[str, int]]] = {}
        self._last_seen: dict[str, int] = {}
        self._seq = 0

    def add(self, location: str, category: str) -> None:
        """1件の記録を集計に加える（空欄・対象外カテゴリは無視）。"""
        loc = str(location).strip()
        cat = str(category).strip()
        if not loc or not cat or cat not in self._allowed_categories:
            return

        key = normalize_location(loc)
        self._seq += 1
        self._last_seen[key] = self._seq
        if key not in self._stores:
            self._stores[key] = (loc, {cat: 1})
        else:
            display_name, counts = self._stores[key]
            counts[cat] = counts.get(cat, 0) + 1
            self._stores[key] = (display_name, counts)

    def format_examples(self, max_stores: int = MAX_HISTORY_STORES) -> list[str]:
        """最近出現した順に最大 ``max_stores`` 店分の例を文字列リストで返す。"""
        keys = sorted(
            self._stores.keys(),
            key=lambda k: self._last_seen[k],
            reverse=True,
        )[:max_stores]

        lines: list[str] = []
        for key in keys:
            display_name, counts = self._stores[key]
            sorted_counts = sorted(
                counts.items(),
                key=lambda item: (-item[1], item[0]),
            )
            breakdown = ", ".join(f"{cat} {cnt}回" for cat, cnt in sorted_counts)
            lines.append(f"- {display_name} → {breakdown}")
        return lines


class CategorySheetManager:
    """「分類」シートの読み取り・初回作成・プルダウン同期・過去履歴読み込みを管理する。"""

    def __init__(self, sheet_name: str = DEFAULT_CATEGORY_SHEET_NAME):
        self.sheet_name = sheet_name
        self._categories: list[CategoryDef] = []
        self._month_sheet_titles: list[str] = []
        self._last_dropdown_signature: str | None = None
        self._sync_error_notified = False

    @classmethod
    def from_env(cls) -> "CategorySheetManager":
        """環境変数から設定を読み込んでインスタンスを生成する。"""
        return cls(sheet_name=get_category_sheet_name())

    @property
    def categories(self) -> list[CategoryDef]:
        return list(self._categories)

    @property
    def auto_categories(self) -> list[CategoryDef]:
        return [cat for cat in self._categories if cat.auto_classify]

    @property
    def month_sheet_titles(self) -> list[str]:
        return list(self._month_sheet_titles)

    def sync(self, spreadsheet) -> list[CategoryDef]:
        """
        「分類」シートを読み取り（無ければ初回作成）、月シートのプルダウンを同期する。
        """
        metadata = spreadsheet.fetch_sheet_metadata(
            params={"fields": _SHEET_LIST_FIELDS}
        )
        month_sheets: list[MonthSheetInfo] = []
        category_sheet_exists = False

        for sheet in metadata.get("sheets") or []:
            props = sheet.get("properties") or {}
            title = props.get("title", "")
            if title == self.sheet_name:
                category_sheet_exists = True
            if title in MONTH_SHEET_NAMES:
                row_count = (props.get("gridProperties") or {}).get("rowCount", 0)
                month_sheets.append(
                    MonthSheetInfo(
                        title=title,
                        sheet_id=props.get("sheetId", 0),
                        row_count=row_count,
                    )
                )

        self._month_sheet_titles = [s.title for s in month_sheets]

        if category_sheet_exists:
            cat_meta = spreadsheet.fetch_sheet_metadata(
                params={
                    "ranges": [f"'{self.sheet_name}'!A2:C"],
                    "fields": _CATEGORY_ROWS_FIELDS,
                }
            )
            sheets = cat_meta.get("sheets") or []
            data_list = sheets[0].get("data") if sheets else None
            row_data = (data_list[0].get("rowData") or []) if data_list else []
            categories = parse_category_rows(row_data)
        else:
            categories = self._create_category_sheet(spreadsheet, month_sheets)

        self._categories = categories

        dropdown_requests = build_dropdown_requests(month_sheets, categories)
        if dropdown_requests:
            signature = _dropdown_signature(month_sheets, categories)
            if signature != self._last_dropdown_signature:
                spreadsheet.batch_update({"requests": dropdown_requests})
                self._last_dropdown_signature = signature
                logger.info(
                    "月シート %d 件の D 列プルダウンを更新しました。",
                    len(dropdown_requests),
                )

        self._sync_error_notified = False
        return list(categories)

    def _create_category_sheet(
        self, spreadsheet, month_sheets: list[MonthSheetInfo]
    ) -> list[CategoryDef]:
        """既存プルダウン（無ければ既定5分類）から「分類」シートを初回作成する。"""
        bootstrap_sheets: list[dict] = []
        if month_sheets:
            dv_meta = spreadsheet.fetch_sheet_metadata(
                params={
                    "ranges": [f"'{s.title}'!D3" for s in month_sheets],
                    "fields": _DROPDOWN_BOOTSTRAP_FIELDS,
                }
            )
            bootstrap_sheets = dv_meta.get("sheets") or []

        categories = extract_bootstrap_categories(bootstrap_sheets)
        add_res = spreadsheet.batch_update(
            {
                "requests": [
                    {
                        "addSheet": {
                            "properties": {
                                "title": self.sheet_name,
                            }
                        }
                    }
                ]
            }
        )
        new_sheet_id = add_res["replies"][0]["addSheet"]["properties"].get("sheetId", 0)
        populate_requests = build_category_sheet_populate_requests(
            new_sheet_id, categories
        )
        spreadsheet.batch_update({"requests": populate_requests})
        logger.info(
            "「%s」シートを %d 件の分類で初回作成しました。",
            self.sheet_name,
            len(categories),
        )
        return categories

    def sync_safe(
        self, spreadsheet=None, notify_fn=None, *, spreadsheet_getter=None
    ) -> bool:
        """
        例外を握り潰して記録処理を止めない ``sync()`` のラッパ。

        連続失敗時は初回のみ ``notify_fn`` で通知する。
        """
        try:
            target = (
                spreadsheet_getter() if spreadsheet_getter is not None else spreadsheet
            )
            self.sync(target)
            return True
        except Exception as e:
            logger.warning("分類シート・プルダウンの同期に失敗しました: %s", e)
            if notify_fn is not None and not self._sync_error_notified:
                notify_fn(
                    f"⚠️ 分類シート '{self.sheet_name}' またはプルダウンの同期に失敗しました。"
                    f"記録処理は続行します。\nエラー: {e}"
                )
                self._sync_error_notified = True
            return False

    def load_history(self, spreadsheet) -> CategoryHistory:
        """各月シートの ``B3:D`` を1回で取得し、自動分類対象のみの過去履歴を返す。"""
        auto_names = {cat.name for cat in self._categories if cat.auto_classify}
        history = CategoryHistory(auto_names)
        if not auto_names or not self._month_sheet_titles:
            return history

        ranges = [f"'{title}'!B3:D" for title in self._month_sheet_titles]
        try:
            response = spreadsheet.values_batch_get(ranges)
            for value_range in response.get("valueRanges") or []:
                for row in value_range.get("values") or []:
                    if len(row) >= 3:
                        history.add(str(row[0]), str(row[2]))
        except Exception as e:
            logger.warning(
                "過去の分類履歴の取得に失敗しました。例なしで分類します: %s", e
            )
            return CategoryHistory(auto_names)
        return history
