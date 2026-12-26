import argparse
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from x_importer.main import parse_args, resolve_period

JST = ZoneInfo("Asia/Tokyo")
UTC = ZoneInfo("UTC")


def _make_args(
    date: str | None = None,
    end: str | None = None,
    refresh: bool = False,
    archive: str | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(date=date, end=end, refresh=refresh, archive=archive)


class TestResolvePeriod:
    def test_specific_date(self):
        args = _make_args(date="2026-02-20")
        start, end = resolve_period(args)
        assert start is not None and end is not None
        start_jst = start.astimezone(JST)
        end_jst = end.astimezone(JST)
        assert start_jst.strftime("%Y-%m-%d") == "2026-02-20"
        assert end_jst.strftime("%Y-%m-%d") == "2026-02-21"

    def test_date_range(self):
        args = _make_args(date="2026-02-15", end="2026-02-20")
        start, end = resolve_period(args)
        assert start is not None and end is not None
        start_jst = start.astimezone(JST)
        end_jst = end.astimezone(JST)
        assert start_jst.strftime("%Y-%m-%d") == "2026-02-15"
        assert end_jst.strftime("%Y-%m-%d") == "2026-02-20"

    def test_default_is_yesterday(self):
        args = _make_args()
        start, end = resolve_period(args)
        assert start is not None and end is not None
        start_jst = start.astimezone(JST)
        end_jst = end.astimezone(JST)
        today = datetime.now(JST).replace(hour=0, minute=0, second=0, microsecond=0)
        assert end_jst.date() == today.date()
        assert (end_jst - start_jst).days == 1

    def test_returns_utc(self):
        args = _make_args(date="2026-02-20")
        start, end = resolve_period(args)
        assert start is not None and end is not None
        assert start.tzinfo == UTC
        assert end.tzinfo == UTC


class TestParseArgs:
    def test_likes_defaults(self):
        with patch("sys.argv", ["x-importer"]):
            args = parse_args()
        assert args.no_likes is False
        assert args.likes_only is False
        assert args.likes_limit == 1000

    def test_likes_flags(self):
        with patch("sys.argv", ["x-importer", "--likes-only", "--likes-limit", "50"]):
            args = parse_args()
        assert args.likes_only is True
        assert args.likes_limit == 50

    def test_no_likes_flag(self):
        with patch("sys.argv", ["x-importer", "--no-likes"]):
            args = parse_args()
        assert args.no_likes is True
