/**
 * 分类/账户字典 —— 必须与后端 backend/app/services/txn_rules.py 的
 * CATEGORIES / ACCOUNTS 严格同步（后端白名单是唯一裁判，这里只影响展示）。
 */
const CATEGORIES = [
  { name: '餐饮', icon: '🍜' },
  { name: '交通', icon: '🚌' },
  { name: '购物', icon: '🛍️' },
  { name: '住房', icon: '🏠' },
  { name: '娱乐', icon: '🎮' },
  { name: '医疗', icon: '💊' },
  { name: '教育', icon: '📚' },
  { name: '工资', icon: '💰', income: true },
  { name: '理财', icon: '📈', income: true },
  { name: '其他', icon: '🧾' },
];

const ACCOUNTS = ['微信', '支付宝', '信用卡', '借记卡', '现金', '其他'];

// 预算白名单 = ALL + 全部分类（后端 schemas/budget.py 校验同一集合）
const BUDGET_CATS = ['ALL'].concat(CATEGORIES.map((c) => c.name));

const ICON = {};
CATEGORIES.forEach((c) => { ICON[c.name] = c.icon; });

function isIncome(name) {
  const c = CATEGORIES.find((x) => x.name === name);
  return !!(c && c.income);
}

module.exports = { CATEGORIES, ACCOUNTS, BUDGET_CATS, ICON, isIncome };
