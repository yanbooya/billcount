/**
 * 图表数据装配: 后端 /stats/* → echarts option 结构。
 *
 * 渲染层当前是 utils/canvas_render.js 的 Canvas 2D 自绘(离线可用);
 * 若接入 echarts-for-weixin, 只需把 ec-canvas 的 setOption 接到这里的同名 option,
 * 本文件与页面逻辑零改动。
 */

const PALETTE = ['#2f6bff', '#ff9f43', '#10ac84', '#ee5253', '#8854d0',
  '#f7b731', '#3867d6', '#20bf6b', '#a55eea', '#778ca3'];

function pieOptionFrom(summary) {
  const data = (summary.by_category || [])
    .filter((c) => !c.is_income)
    .map((c, i) => ({
      name: c.category,
      value: c.total,
      count: c.count,
      pct: c.pct,
      color: PALETTE[i % PALETTE.length],
    }));
  return {
    series: [{ type: 'pie', data }],
    center: { title: summary.month + ' 支出', total: summary.expense },
  };
}

function trendOptionFrom(trend) {
  return {
    xAxis: { data: trend.labels || [] },
    series: [
      { name: '支出', color: '#2f6bff', data: trend.expense || [] },
      { name: '收入', color: '#10ac84', data: trend.income || [] },
    ],
  };
}

module.exports = { pieOptionFrom, trendOptionFrom, PALETTE };
