"""mailDisco / logger_config の追加回帰テスト（ログ出力内容・フォーマッタ・ファイル読み込み条件）。"""

import logging
import re
import sys
from logging.handlers import TimedRotatingFileHandler
from unittest.mock import MagicMock, patch

import pytest
import requests

import src.logger_config as logger_config
import src.mailDisco as mailDisco
from src.mailDisco import MailDisco

DISCO_LOGGER = "smbc_card_recorder.src.mailDisco"


class TestMailDiscoExtra:
    def test_webhook_url_is_read_at_send_time_not_init(self, monkeypatch):
        monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
        disco = MailDisco("msg")
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.invalid/hook")
        with patch.object(
            mailDisco._default_session, "post", return_value=MagicMock(ok=True)
        ) as post:
            disco.send()
        post.assert_called_once()
        assert post.call_args.args == ("https://example.invalid/hook",)

    def test_send_returns_bool(self, monkeypatch):
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.invalid/hook")
        with patch.object(mailDisco._default_session, "post", return_value=MagicMock(ok=True)):
            assert MailDisco("x").send() is True

    def test_success_logs_nothing(self, monkeypatch, caplog):
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.invalid/hook")
        with (
            patch.object(
                mailDisco._default_session,
                "post",
                return_value=MagicMock(ok=True, status_code=204),
            ),
            caplog.at_level(logging.DEBUG, logger=DISCO_LOGGER),
        ):
            MailDisco("x").send()
        assert caplog.records == []

    def test_missing_url_warning_text(self, monkeypatch, caplog):
        monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
        with caplog.at_level(logging.WARNING, logger=DISCO_LOGGER):
            MailDisco("x").send()
        assert [r.getMessage() for r in caplog.records] == [
            "環境変数 'DISCORD_WEBHOOK_URL' が設定されていません。Discord通知をスキップします。"
        ]

    def test_status_error_text_after_retries(self, monkeypatch, caplog):
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.invalid/hook")
        resp = MagicMock(ok=False, status_code=429, headers={})
        resp.json.side_effect = ValueError("no json")
        with (
            patch.object(mailDisco._default_session, "post", return_value=resp),
            patch("src.mailDisco.time.sleep"),
            caplog.at_level(logging.ERROR, logger=DISCO_LOGGER),
        ):
            assert MailDisco("x").send() is False
        assert [r.getMessage() for r in caplog.records] == [
            "Discord通知の送信に失敗しました。ステータスコード: 429"
        ]

    def test_exception_text_includes_reason(self, monkeypatch, caplog):
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.invalid/hook")
        with (
            patch.object(
                mailDisco._default_session,
                "post",
                side_effect=requests.exceptions.Timeout("read timed out"),
            ),
            caplog.at_level(logging.ERROR, logger=DISCO_LOGGER),
        ):
            assert MailDisco("x").send() is False
        assert [r.getMessage() for r in caplog.records] == [
            "Discord通知の送信中にエラーが発生しました: read timed out"
        ]

    def test_non_request_exceptions_propagate(self, monkeypatch):
        """RequestException 以外（プログラミングエラー等）は握りつぶさない。"""
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.invalid/hook")
        with (
            patch.object(mailDisco._default_session, "post", side_effect=ValueError("bad")),
            pytest.raises(ValueError),
        ):
            MailDisco("x").send()


@pytest.fixture
def isolated_logger(monkeypatch, tmp_path):
    name = "smbc_card_recorder_test_extra"
    monkeypatch.setattr(logger_config, "_ROOT_LOGGER_NAME", name)
    (tmp_path / "src").mkdir()
    monkeypatch.setattr(
        logger_config, "__file__", str(tmp_path / "src" / "logger_config.py")
    )
    root = logging.getLogger(name)
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    root.propagate = True
    yield name, tmp_path
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    root.propagate = True


class TestLoggerConfigExtra:
    def test_all_handlers_share_same_formatter_format(self, isolated_logger):
        logger = logger_config.setup_logger()
        for h in logger.handlers:
            assert h.formatter is not None
            assert (
                h.formatter._fmt == "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
            )
            assert h.formatter.datefmt == "%Y-%m-%d %H:%M:%S"

    def test_rotation_interval_is_daily(self, isolated_logger):
        logger = logger_config.setup_logger()
        rotating = [
            h for h in logger.handlers if isinstance(h, TimedRotatingFileHandler)
        ]
        assert len(rotating) == 2
        for h in rotating:
            assert h.interval == 24 * 60 * 60
            assert h.backupCount == 30

    def test_log_line_format(self, isolated_logger):
        name, tmp_path = isolated_logger
        logger_config.setup_logger("fmt").info("本文")
        for h in logging.getLogger(name).handlers:
            h.flush()
        line = (
            (tmp_path / "logs" / "app.log")
            .read_text(encoding="utf-8")
            .strip()
            .splitlines()[-1]
        )
        assert re.fullmatch(
            rf"\d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}}:\d{{2}} \[INFO\] \[{name}\.fmt\] 本文",
            line,
        ), line

    def test_console_handler_writes_info_to_stderr_with_format(
        self, isolated_logger, capsys
    ):
        name, _ = isolated_logger
        child = logger_config.setup_logger("console")
        console = next(
            h
            for h in logging.getLogger(name).handlers
            if type(h) is logging.StreamHandler
        )
        assert console.level == logging.INFO
        assert console.stream is sys.stderr
        child.debug("見えないデバッグ")
        child.info("コンソール情報")
        err = capsys.readouterr().err
        assert "見えないデバッグ" not in err
        assert f"[INFO] [{name}.console] コンソール情報" in err

    def test_logs_dir_is_created_next_to_src(self, isolated_logger):
        _, tmp_path = isolated_logger
        assert not (tmp_path / "logs").exists()
        logger_config.setup_logger()
        assert (tmp_path / "logs").is_dir()

    def test_existing_logs_dir_is_ok(self, isolated_logger):
        _, tmp_path = isolated_logger
        (tmp_path / "logs").mkdir()
        logger_config.setup_logger()

    def test_child_loggers_propagate_to_root(self, isolated_logger):
        child = logger_config.setup_logger("prop")
        assert child.propagate is True
        assert child.getEffectiveLevel() == logging.DEBUG

    def test_error_log_contains_traceback_when_exc_info(self, isolated_logger):
        name, tmp_path = isolated_logger
        log = logger_config.setup_logger("tb")
        try:
            raise RuntimeError("トレース確認")
        except RuntimeError:
            log.error("失敗", exc_info=True)
        for h in logging.getLogger(name).handlers:
            h.flush()
        text = (tmp_path / "logs" / "error.log").read_text(encoding="utf-8")
        assert "Traceback (most recent call last)" in text
        assert "RuntimeError: トレース確認" in text
