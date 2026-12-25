"""Issue #68: 利用金額が「1,234.00JPY」形式の通知メールから円建ての金額を抽出する。"""

import pytest

from src.mailSystem import parse_mail_body


def _parse_amount(amount_text):
    body = (
        "◇利用日：2026/12/01 12:00\n"
        "◇利用先：EXAMPLE*example.com\n"
        "◇利用取引：買物\n"
        f"◇利用金額：{amount_text}\n"
    )
    parsed = parse_mail_body(body)
    assert parsed["datetime"] == "2026/12/01 12:00"
    assert parsed["location"] == "EXAMPLE*example.com"
    return parsed["amount"]


@pytest.mark.parametrize(
    "amount_text,expected",
    [
        ("1,234.00JPY", 1234),
        ("1234.00 JPY", 1234),
        ("-1,234.00JPY", -1234),
        ("1,234JPY", 1234),
        ("1,234円", 1234),
    ],
)
def test_yen_amount_is_extracted_as_int(amount_text, expected):
    amount = _parse_amount(amount_text)
    assert amount == expected
    assert type(amount) is int


@pytest.mark.parametrize(
    "amount_text",
    [
        "12.34USD",
        # 小数部が 0 だけでも外貨は円として記録しない
        "1,234.00USD",
        # 円に端数はないため、0 以外の小数部は切り捨てずに抽出失敗とする
        "1,234.50JPY",
        "1,234.05JPY",
        # 桁区切りの検証は JPY 形式にも適用する
        "1,23.00JPY",
    ],
)
def test_foreign_currency_or_malformed_amount_stays_na(amount_text):
    assert _parse_amount(amount_text) == "N/A"
