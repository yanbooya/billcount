"""记账规则校验层(纯代码, LLM 产物落库前的唯一裁判)。

recorder 节点与 POST /transactions/confirm 共用本模块 —— 单一裁判,
确认接口重新全量校验, 绝不信任客户端(含被篡改的卡片数据)回传的值。

设计: 宽松接收(字符串金额/别名分类/多种日期写法) → 严格归一 →
任何硬性违规累积为 errors 一次性抛出; 软性问题(账户兜底/低置信)以 notes 提示。
"""
from __future__ import annotations

import datetime as dt
import decimal
import re
from typing import Any

from app.core.config import get_settings

CATEGORIES = (
    "餐饮", "交通", "购物", "住房", "娱乐",
    "医疗", "教育", "工资", "理财", "其他",
)
INCOME_CATEGORIES = ("工资", "理财")
ACCOUNTS = ("微信", "支付宝", "信用卡", "借记卡", "现金", "其他")

# 常见口语词 → 受控分类(白名单外先映射, 映射不到才报错)
CATEGORY_ALIAS: dict[str, str] = {
    "午饭": "餐饮", "晚餐": "餐饮", "早餐": "餐饮", "早饭": "餐饮", "中餐": "餐饮",
    "外卖": "餐饮", "咖啡": "餐饮", "奶茶": "餐饮", "食堂": "餐饮", "餐厅": "餐饮",
    "吃饭": "餐饮", "夜宵": "餐饮", "水果": "餐饮", "买菜": "餐饮", "零食": "餐饮",
    "打车": "交通", "滴滴": "交通", "地铁": "交通", "公交": "交通", "高铁": "交通",
    "火车": "交通", "机票": "交通", "加油": "交通", "停车": "交通", "共享单车": "交通",
    "衣服": "购物", "买衣服": "购物", "淘宝": "购物", "京东": "购物", "拼多多": "购物",
    "超市": "购物", "便利店": "购物", "数码": "购物", "日用品": "购物",
    "房租": "住房", "水电": "住房", "物业费": "住房", "房贷": "住房", "宽带": "住房",
    "电影": "娱乐", "游戏": "娱乐", "KTV": "娱乐", "健身": "娱乐", "会员": "娱乐",
    "演出": "娱乐", "旅游": "娱乐",
    "看病": "医疗", "挂号": "医疗", "买药": "医疗", "药": "医疗", "体检": "医疗",
    "学费": "教育", "书本": "教育", "课程": "教育", "培训": "教育", "考试": "教育",
    "薪水": "工资", "薪资": "工资", "发工资": "工资", "年终奖": "工资",
    "基金": "理财", "股票": "理财", "利息": "理财", "分红": "理财",
}

_AMOUNT_CLEAN_RE = re.compile(r"[¥￥,，\s]|元$|块钱$|块$|圆$")


class TxnRuleError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("；".join(errors))


# ---------------------------------------------------------------------------
def parse_amount(v: Any) -> decimal.Decimal:
    if isinstance(v, decimal.Decimal):
        d = v
    elif isinstance(v, bool):
        raise ValueError("金额类型非法")
    elif isinstance(v, (int, float)):
        d = decimal.Decimal(str(v))
    else:
        s = _AMOUNT_CLEAN_RE.sub("", str(v or "").strip()) or "."
        # "35块5" 这类口语尾数: 前面清洗已去掉单位, 特殊处理一次
        m = re.fullmatch(r"(\d+)点(\d+)", s)
        if m:
            s = f"{m.group(1)}.{m.group(2)}"
        d = decimal.Decimal(s)
    d = d.quantize(decimal.Decimal("0.01"))
    if d != d.copy_abs():
        raise ValueError("金额不能为负")
    return d


def parse_occurred_at(v: Any, *, now: dt.datetime) -> dt.datetime:
    if isinstance(v, dt.datetime):
        parsed = v
    else:
        s = str(v or "").strip().replace("/", "-").replace("T", " ").rstrip("Z")
        if not s:
            raise ValueError("时间为空")
        fmts = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y-%m %H:%M")
        parsed = None
        for f in fmts:
            try:
                parsed = dt.datetime.strptime(s, f)
                break
            except ValueError:
                continue
        if parsed is None:
            try:
                parsed = dt.datetime.fromisoformat(s)
            except ValueError:
                raise ValueError(f"时间无法解析: {v!r}")
        if len(s) <= 10:  # 仅日期 → 中午, 避免默认零点把当天白天支出算进昨天(时区偏移)
            parsed = parsed.replace(hour=12)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone()  # 统一为服务器本地比较
    return parsed


def normalize_record(raw: dict[str, Any], *, now: dt.datetime | None = None) -> dict:
    """校验并归一一条记账记录; 违规抛 TxnRuleError(errors)。

    返回: {amount: float, category, occurred_at: iso, description, account, notes: [..]}
    """
    s = get_settings()
    now = now or dt.datetime.now()
    errors: list[str] = []
    notes: list[str] = []

    # -- 金额: 必抽、>0、有上限 --------------------------------------------
    try:
        amount = parse_amount(raw.get("amount"))
        if amount == 0:
            errors.append("金额必须大于 0")
        elif amount > decimal.Decimal(str(s.record_max_amount)):
            errors.append(f"金额超过单笔上限 {s.record_max_amount:g} 元")
    except Exception:
        amount = None
        errors.append("金额缺失或无法解析(请给出具体数字, 单位元)")

    # -- 分类: 别名映射后必须在白名单 ---------------------------------------
    category = str(raw.get("category") or "").strip()
    if category in CATEGORY_ALIAS:
        notes.append(f"分类「{category}」已归入「{CATEGORY_ALIAS[category]}」")
        category = CATEGORY_ALIAS[category]
    if category not in CATEGORIES:
        errors.append(
            f"分类「{category or '空'}」不在白名单, 可选: {'/'.join(CATEGORIES)}"
        )

    # -- 时间: 可解析、不晚于现在(容差1天)、不早于2000年 ---------------------
    occurred_at: dt.datetime | None = None
    if raw.get("occurred_at") in (None, ""):
        occurred_at = now
        notes.append("未提供时间, 按当前时间记录")
    else:
        try:
            occurred_at = parse_occurred_at(raw["occurred_at"], now=now)
            if occurred_at > now + dt.timedelta(days=1):
                errors.append("发生时间不能晚于当前时间")
            if occurred_at.year < 2000:
                errors.append("发生时间过早, 请确认年份")
        except ValueError as e:
            occurred_at = None
            errors.append(str(e))

    # -- 描述: 截断 ------------------------------------------------------------
    description = re.sub(r"\s+", " ", str(raw.get("description") or "")).strip()[:100]

    # -- 账户: 非关键字段, 白名单外兜底为「其他」(软处理) ---------------------
    account = str(raw.get("account") or "").strip()
    if not account:
        account = "其他"
    elif account not in ACCOUNTS:
        for known in ACCOUNTS:
            if known in account or account in known:
                account = known
                break
        else:
            notes.append(f"账户「{account}」未识别, 已记为其他")
            account = "其他"

    # -- 置信度: 只提示不拦截 ---------------------------------------------------
    conf = raw.get("confidence")
    if conf is not None:
        try:
            if float(conf) < s.record_min_confidence:
                notes.append("识别把握较低, 请在卡片上核对")
        except (TypeError, ValueError):
            pass

    if errors:
        raise TxnRuleError(errors)

    assert occurred_at is not None and amount is not None
    return {
        "amount": float(amount),
        "category": category,
        "occurred_at": occurred_at.isoformat(timespec="seconds"),
        "description": description,
        "account": account,
        "notes": notes,
    }
