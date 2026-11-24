"""stores 层时间参数消毒回归测试(asyncpg 严格类型, 线上 500 的真实教训)。

背景: /transactions/confirm 曾把规则层产出的 ISO 字符串直接绑给
timestamptz 参数, asyncpg 抛 InvalidInputError → 500。离线 fake-store
测试测不出此类问题, 故把纯函数 _cn_aware 单独纳入回归。
"""
import datetime as dt

from app.services.stores import CN_TZ, _cn_aware


def test_str_naive_iso_treated_as_beijing():
    out = _cn_aware("2026-11-24T12:00:00")
    assert out.tzinfo == CN_TZ
    assert (out.year, out.month, out.day, out.hour) == (2026, 11, 24, 12)


def test_str_with_offset_preserved():
    out = _cn_aware("2026-11-24T12:00:00+08:00")
    assert out.utcoffset() == dt.timedelta(hours=8)


def test_date_becomes_midnight_beijing():
    # stats 边界: parse_month 返回 date, 必须展开成 +08 的月初零点
    out = _cn_aware(dt.date(2026, 11, 1))
    assert out == dt.datetime(2026, 11, 1, tzinfo=CN_TZ)


def test_naive_datetime_assumed_beijing():
    out = _cn_aware(dt.datetime(2026, 11, 24, 4, 0))
    assert out.utcoffset() == dt.timedelta(hours=8)


def test_aware_datetime_untouched():
    src = dt.datetime(2026, 11, 24, 4, 0, tzinfo=dt.timezone.utc)
    assert _cn_aware(src) == src


def test_cn_tz_is_fixed_offset():
    # 中国无夏令时: 任何日期偏移恒为 +8
    assert CN_TZ.utcoffset(dt.datetime(2026, 6, 1)) == dt.timedelta(hours=8)
    assert CN_TZ.utcoffset(dt.datetime(2026, 12, 1)) == dt.timedelta(hours=8)
