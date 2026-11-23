"""记账规则层(纯代码裁判)单测: 宽松接收 → 严格归一, 硬违规累积报错。"""
from __future__ import annotations

import datetime as dt
import decimal

import pytest

from app.services.txn_rules import (
    ACCOUNTS,
    CATEGORIES,
    TxnRuleError,
    normalize_record,
    parse_amount,
    parse_occurred_at,
)

NOW = dt.datetime(2026, 11, 23, 15, 30, 0)


def _ok(**over):
    base = dict(amount=35, category="餐饮", occurred_at="2026-11-23 12:30:00",
                description="午饭", account="微信")
    base.update(over)
    return normalize_record(base, now=NOW)


# --------------------------------------------------------------------------- 金额
class TestAmount:
    @pytest.mark.parametrize("raw,expected", [
        ("¥1,234.50", decimal.Decimal("1234.50")),
        ("￥88元", decimal.Decimal("88.00")),
        ("35", decimal.Decimal("35.00")),
        (35, decimal.Decimal("35.00")),
        (35.555, decimal.Decimal("35.56")),   # 四舍五入到分
        ("12，345.6", decimal.Decimal("12345.60")),  # 全角逗号
    ])
    def test_parse(self, raw, expected):
        assert parse_amount(raw) == expected

    def test_negative_rejected(self):
        with pytest.raises(ValueError):
            parse_amount(-5)

    def test_zero_hard_error(self):
        with pytest.raises(TxnRuleError) as e:
            _ok(amount=0)
        assert any("大于 0" in x for x in e.value.errors)

    def test_negative_hard_error(self):
        with pytest.raises(TxnRuleError) as e:
            _ok(amount=-35)
        assert any("金额" in x for x in e.value.errors)

    def test_over_cap(self):
        with pytest.raises(TxnRuleError) as e:
            _ok(amount=1_000_001)
        assert any("上限" in x for x in e.value.errors)

    def test_unparseable(self):
        with pytest.raises(TxnRuleError) as e:
            _ok(amount="很多钱")
        assert any("无法解析" in x for x in e.value.errors)

    def test_bool_is_not_amount(self):
        with pytest.raises(TxnRuleError):
            _ok(amount=True)


# --------------------------------------------------------------------------- 分类
class TestCategory:
    def test_whitelist_pass(self):
        assert _ok(category="交通")["category"] == "交通"

    def test_alias_mapped_with_note(self):
        r = _ok(category="午饭")
        assert r["category"] == "餐饮"
        assert any("归入" in n for n in r["notes"])

    def test_unknown_rejected(self):
        with pytest.raises(TxnRuleError) as e:
            _ok(category="宠物殡葬")
        assert any("白名单" in x for x in e.value.errors)

    def test_empty_rejected(self):
        with pytest.raises(TxnRuleError):
            _ok(category="")

    def test_alias_table_only_targets_whitelist(self):
        from app.services.txn_rules import CATEGORY_ALIAS

        assert set(CATEGORY_ALIAS.values()) <= set(CATEGORIES)
        assert set(ACCOUNTS) and "其他" in ACCOUNTS


# --------------------------------------------------------------------------- 时间
class TestTime:
    def test_datetime_formats(self):
        assert _ok(occurred_at="2026/11/20 08:15")["occurred_at"] == "2026-11-20T08:15:00"
        assert _ok(occurred_at="2026-11-20T08:15:00")["occurred_at"] == "2026-11-20T08:15:00"

    def test_date_only_fills_noon(self):
        assert _ok(occurred_at="2026-11-20")["occurred_at"] == "2026-11-20T12:00:00"

    def test_future_beyond_tolerance_rejected(self):
        with pytest.raises(TxnRuleError) as e:
            _ok(occurred_at="2026-12-25 10:00:00")
        assert any("晚于当前" in x for x in e.value.errors)

    def test_slightly_future_within_tolerance_ok(self):
        # 跨时区补记/服务器时钟误差容忍: now+1h 合法
        _ok(occurred_at=(NOW + dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"))

    def test_year_before_2000_rejected(self):
        with pytest.raises(TxnRuleError) as e:
            _ok(occurred_at="1998-06-01 12:00:00")
        assert any("年份" in x for x in e.value.errors)

    def test_garbage_rejected(self):
        with pytest.raises(TxnRuleError) as e:
            _ok(occurred_at="大前天吧")
        assert any("时间" in x for x in e.value.errors)

    def test_missing_falls_back_to_now_with_note(self):
        r = _ok(occurred_at=None)
        assert r["occurred_at"] == NOW.isoformat(timespec="seconds")
        assert any("当前时间" in n for n in r["notes"])


# --------------------------------------------------------------------------- 账户/描述/置信度
class TestSoftFields:
    def test_account_fuzzy(self):
        assert _ok(account="微信支付")["account"] == "微信"

    def test_account_unknown_soft(self):
        r = _ok(account="火星钱包")
        assert r["account"] == "其他"
        assert any("未识别" in n for n in r["notes"])

    def test_account_missing_soft(self):
        assert _ok(account=None)["account"] == "其他"

    def test_description_trim_collapse(self):
        r = _ok(description="  和  同事\n聚餐  ")
        assert r["description"] == "和 同事 聚餐"

    def test_description_truncated_100(self):
        assert len(_ok(description="长" * 300)["description"]) == 100

    def test_low_confidence_note_only(self):
        r = _ok(confidence=0.1)
        assert any("核对" in n for n in r["notes"])
        assert r["amount"] == 35.0  # 不拦截

    def test_confidence_garbage_ignored(self):
        _ok(confidence="挺确定")


# --------------------------------------------------------------------------- 错误累积
def test_errors_accumulate_once():
    with pytest.raises(TxnRuleError) as e:
        normalize_record(dict(amount=0, category="??", occurred_at="乱码"), now=NOW)
    errs = e.value.errors
    assert len(errs) >= 3                      # 一次性报全, 不挤牙膏
    assert "；".join(errs)                     # str(exc) 可读


def test_happy_path_shape():
    r = _ok()
    assert set(r) == {"amount", "category", "occurred_at", "description", "account", "notes"}
    assert isinstance(r["amount"], float)
