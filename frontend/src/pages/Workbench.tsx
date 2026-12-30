import React, { useMemo, useState } from 'react'
import ReactECharts from 'echarts-for-react'
import { useNavigate } from 'react-router-dom'
import { Button, Card, Space, Table, Tag, Alert, Segmented, Row, Col, Tooltip } from 'antd'
import { ArrowRightOutlined, DownloadOutlined, WarningOutlined } from '@ant-design/icons'
import { api, downloadCsv, num, pct } from '../api'
import type { Filters, Insight, SellerRow } from '../types'
import { CHART_COLORS, ChartCard, EmptyScope, ErrorState, MetricCard, SourceTag, useResource } from '../components'

const METRIC_OPTIONS = [
  { label: '订单量', value: 'n_orders' },
  { label: '成交金额', value: 'item_sales_brl' },
  { label: '差评率', value: 'negative_rate_pct' },
  { label: '延迟率', value: 'delayed_rate_pct' },
] as const

export function Workbench({ filters, onReset }: { filters: Filters; onReset: () => void }) {
  const navigate = useNavigate()
  const [trendMetric, setTrendMetric] = useState<string>('n_orders')
  const ov = useResource(() => api.overview(filters), [JSON.stringify(filters)])
  const trends = useResource(() => api.trends(filters), [JSON.stringify(filters)])
  const bad = useResource(() => api.badReviews(filters, 'is_delayed'), [JSON.stringify(filters)])
  const sellers = useResource(() => api.sellerRanking(filters, 5), [JSON.stringify(filters)])

  const o = ov.data
  const search = useMemo(() => {
    const sp = new URLSearchParams()
    Object.entries(filters).forEach(([k, v]) => { if (v) sp.set(k, v) })
    return sp.toString()
  }, [filters])
  const go = (path: string) => {
    const [pathname, rawQuery = ''] = path.split('?')
    const sp = new URLSearchParams(rawQuery)
    const global = new URLSearchParams(search)
    global.forEach((v, k) => { if (!sp.has(k)) sp.set(k, v) })
    const qs = sp.toString()
    navigate(pathname + (qs ? `?${qs}` : ''))
  }

  const trendOption = useMemo(() => {
    const rows = trends.data?.rows || []
    const isRate = trendMetric.endsWith('_pct')
    const bars = rows.map(r => ({
      value: r[trendMetric as keyof typeof r] as number | null,
      itemStyle: { color: !r.is_complete_month ? CHART_COLORS.warn : r.is_low_sample ? '#93B0F5' : CHART_COLORS.primary },
    }))
    return {
      tooltip: {
        trigger: 'axis',
        formatter: (ps: any[]) => {
          const i = ps[0]?.dataIndex ?? 0
          const r = rows[i]
          if (!r) return ''
          const v = r[trendMetric as keyof typeof r]
          const tags = [!r.is_complete_month ? ' <span style="color:#D97706">（疑似截断）</span>' : '',
            r.is_low_sample ? ' <span style="color:#64748B">（小样本）</span>' : ''].join('')
          return `<b>${r.month}</b>${tags}<br/>
            ${METRIC_OPTIONS.find(x => x.value === trendMetric)?.label}：${v === null || v === undefined ? '暂无有效评价' : (isRate ? Number(v).toFixed(2) + '%' : num(Number(v), 2))}<br/>
            订单量：${num(r.n_orders)} · 当前范围活跃 ${r.active_days}/${r.days_in_month} 天 · 数据覆盖：${r.coverage_status}`
        },
      },
      grid: { left: 56, right: 20, top: 24, bottom: 36 },
      xAxis: { type: 'category', data: rows.map(r => r.month), axisLabel: { rotate: 35, fontSize: 11, color: CHART_COLORS.muted } },
      yAxis: { type: 'value', axisLabel: { fontSize: 11, color: CHART_COLORS.muted, formatter: (v: number) => isRate ? v + '%' : num(v) }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
      series: [{
        type: 'bar', data: bars, barMaxWidth: 22,
        markPoint: rows.length ? { data: rows.map((r, i) => r.is_complete_month ? null : { coord: [i, r[trendMetric as keyof typeof r] || 0], symbol: 'pin', symbolSize: 22, label: { formatter: '截', fontSize: 9 }, itemStyle: { color: CHART_COLORS.warn } }).filter(Boolean) } : undefined,
      }],
    }
  }, [trends.data, trendMetric])

  const badOption = useMemo(() => {
    const rows = bad.data?.rows || []
    const rateRows = [...rows].reverse()
    const shareRows = [...rows].reverse()
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { data: ['差评率', '差评贡献度'], top: 0, textStyle: { color: CHART_COLORS.muted, fontSize: 11 } },
      grid: { left: 60, right: 20, top: 34, bottom: 28 },
      xAxis: { type: 'value', axisLabel: { formatter: '{value}%', fontSize: 11, color: CHART_COLORS.muted }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
      yAxis: [{ type: 'category', data: rateRows.map(r => r.label), axisLabel: { fontSize: 12, color: CHART_COLORS.text } },
              { type: 'category', data: shareRows.map(r => r.label), axisLabel: { show: false } }],
      series: [
        { name: '差评率', type: 'bar', yAxisIndex: 0, data: rateRows.map(r => r.rate_pct), itemStyle: { color: CHART_COLORS.danger }, barMaxWidth: 26 },
        { name: '差评贡献度', type: 'bar', yAxisIndex: 1, data: shareRows.map(r => r.share_pct), itemStyle: { color: CHART_COLORS.primary }, barMaxWidth: 26 },
      ],
    }
  }, [bad.data])

  const insightDefinition = <>
    规则引擎根据当前筛选范围实时生成，不使用大模型或固定文案。每条洞察均基于有效分母与足够样本触发，
    差评数量引用原始计数，不从四舍五入比例反推。
  </>

  const exportSummary = () => {
    if (!o) return
    const rows = [
      { 项目: '有效订单量', 数值: o.n_orders, 口径: '有效已送达订单' },
      { 项目: '商品成交金额(BRL)', 数值: o.item_sales_brl, 口径: 'item_price 合计' },
      { 项目: '差评率(%)', 数值: o.negative_rate_pct, 口径: `${o.n_negative} / ${o.n_scored}` },
      { 项目: '延迟率(%)', 数值: o.delayed_rate_pct, 口径: `延迟单 / ${o.n_orders}` },
      { 项目: '平均履约时长(天)', 数值: o.avg_fulfillment_days, 口径: '下单至签收均值' },
      { 项目: '风险商家数', 数值: o.high_risk_sellers, 口径: '正向超额差评 > 0' },
      ...o.auto_insights.map((i, idx) => ({ 项目: `经营洞察${idx + 1}`, 数值: i.title, 口径: `${i.evidence}；${i.baseline}` })),
    ]
    downloadCsv('olist_intelligence_经营摘要.csv', rows)
  }

  const insightLink = (link: string) => {
    if (link.startsWith('/diagnostics')) return '/diagnostics?tab=bad_reviews'
    return null
  }

  return (
    <div>
      <div className="page-head">
        <div className="page-title-row">
          <div>
            <h1 className="page-title">经营工作台</h1>
            <div className="page-desc">Olist 履约与客户体验概览 · 当前经营状况、值得关注的问题与下一步行动</div>
          </div>
          <Space><Button icon={<DownloadOutlined />} onClick={exportSummary} disabled={!o}>导出经营摘要</Button></Space>
        </div>
      </div>

      {ov.loading && <Card loading />}
      {ov.error && <ErrorState message={ov.error} onRetry={ov.retry} />}
      {o && <>
        {o.data_status !== 'ok' && <Alert type="info" showIcon style={{ marginBottom: 16 }}
          message={o.data_status === 'empty' ? '当前筛选范围内没有订单' :
            o.data_status === 'no_scored' ? '当前筛选范围内没有有效评分' :
              '当前筛选范围内没有合格商家（单卖家有评分订单 ≥100）'}
          description="经营指标按实际样本展示；无有效分母的比率显示「暂无有效评价」，不会误报为 0.00%。可点击上方「重置」恢复全量视图。" />}

        <Row gutter={[16, 16]} className="metrics-row">
          <Col xs={12} sm={8} lg={4}>
            <MetricCard title="有效订单" value={num(o.n_orders)} definition="有效已送达订单总数；按全局筛选条件实时统计" hint={`有评分 ${num(o.n_scored)} 笔`} />
          </Col>
          <Col xs={12} sm={8} lg={4}>
            <MetricCard title="商品成交金额" value={o.item_sales_brl === null ? '—' : `R$ ${num(o.item_sales_brl / 1000000, 2)}`} unit={o.item_sales_brl === null ? undefined : 'M'} definition="当前范围内 item_price 合计（不含运费），单位巴西雷亚尔 BRL" hint={o.avg_order_payment_brl !== null ? `均单价 R$ ${num(o.avg_order_payment_brl, 2)}` : undefined} />
          </Col>
          <Col xs={12} sm={8} lg={4}>
            <MetricCard title="差评率" value={pct(o.negative_rate_pct)} definition={<>
              定义：评分为 1～2 分的订单数 / 当前范围内有评分的有效订单数。<br/>
              分子：{num(o.n_negative)}；分母：{num(o.n_scored)}；结果：{pct(o.negative_rate_pct)}
            </>} hint={`差评 ${num(o.n_negative)} 条`} />
          </Col>
          <Col xs={12} sm={8} lg={4}>
            <MetricCard title="延迟率" value={pct(o.delayed_rate_pct)} definition={<>
              定义：实际送达晚于承诺日期的订单数 / 当前范围内有效订单数。<br/>
              结果：{pct(o.delayed_rate_pct)}
            </>} hint={`延迟单差评率 ${pct(o.delayed_negative_rate_pct)}`} />
          </Col>
          <Col xs={12} sm={8} lg={4}>
            <MetricCard title="平均履约时长" value={o.avg_fulfillment_days === null ? '—' : num(o.avg_fulfillment_days, 2)} unit={o.avg_fulfillment_days === null ? undefined : '天'} definition="下单至签收的总天数均值（含异常时间记录，数据质量页可查看异常量）" />
          </Col>
          <Col xs={12} sm={8} lg={4}>
            <MetricCard title="风险商家" value={num(o.high_risk_sellers)} definition={<>
              定义：按 LOSO 逐品类逐州加权基准计算，正向超额差评量 &gt; 0 的合格商家数。<br/>
              合格商家 {num(o.qualified_sellers)} 家；Top20 覆盖 {pct(o.top20_coverage_pct, 1)}
            </>} hint={`合格商家 ${num(o.qualified_sellers)} 家`} />
          </Col>
        </Row>

        <Row gutter={[16, 16]} className="main-grid">
          <Col xs={24} lg={15}>
            <ChartCard title="月度经营趋势" source="历史实测"
              definition="按订单下单月份汇总。橙色柱与「截」标记表示全平台数据起止截断（与当前筛选无关）；浅蓝柱表示当前筛选范围内样本不足 30 笔。业务活跃天数单独显示在悬浮提示中，稀疏地区或小销量品类不会被误判为数据缺失。"
              rows={trends.data?.rows as any} csvName="olist_intelligence_月度趋势.csv"
              loading={trends.loading} error={trends.error} onRetry={trends.retry}
              extra={<Segmented size="small" options={METRIC_OPTIONS as any} value={trendMetric} onChange={v => setTrendMetric(String(v))} />}>
              <ReactECharts option={trendOption} style={{ height: 274 }} notMerge />
              <div className="chart-footnote">覆盖 {trends.data?.rows.length || 0} 个月份 · 数据覆盖、业务活跃天数与小样本提示已分开标注</div>
            </ChartCard>
          </Col>
          <Col xs={24} lg={9}>
            <Card size="small" className="chart-card insight-panel"
              title={<Space size={8}><span className="card-title">重点经营洞察</span><SourceTag type="历史实测" /></Space>}
              extra={<Tooltip title={insightDefinition}><span className="hint-link">规则说明</span></Tooltip>}
              styles={{ header: { borderBottom: '1px solid #E5EAF0', padding: '10px 16px', minHeight: 44 }, body: { padding: 14 } }}>
              {o.auto_insights.length === 0 ? <div className="muted-note">当前筛选范围样本不足，未触发经营洞察。</div> :
                <div className="insight-list">
                  {o.auto_insights.map((ins: Insight, idx: number) => (
                    <div className="insight-item" key={ins.id}>
                      <div className="insight-head"><span className="insight-idx">{String(idx + 1).padStart(2, '0')}</span><span className="insight-title">{ins.title}</span></div>
                      <div className="insight-body">{ins.evidence}</div>
                      <div className="insight-baseline">{ins.baseline}</div>
                      <div className="insight-action">建议：{ins.action}</div>
                      {insightLink(ins.link) ?
                        <Button type="link" size="small" style={{ padding: 0 }} onClick={() => go(insightLink(ins.link)!)}>
                          查看分析 <ArrowRightOutlined />
                        </Button> :
                        <Tooltip title="对应模块属于后续开发阶段，当前版本未开放">
                          <Button type="link" size="small" disabled style={{ padding: 0 }}>对应模块开发中</Button>
                        </Tooltip>}
                    </div>
                  ))}
                </div>}
            </Card>
          </Col>
        </Row>

        <Row gutter={[16, 16]} className="main-grid">
          <Col xs={24} lg={13}>
            <ChartCard title="差评率与差评贡献度对比" source="历史实测"
              definition={`延迟单 ${num(o.n_delayed_scored)} 笔、差评 ${num(o.n_delayed_negative)} 条；未延迟单 ${num(o.n_ontime_scored)} 笔、差评 ${num(o.n_ontime_negative)} 条。贡献度为各组差评占全部差评比例。`}
              rows={bad.data?.rows as any} csvName="olist_intelligence_差评来源对比.csv"
              loading={bad.loading} error={bad.error} onRetry={bad.retry}>
              <ReactECharts option={badOption} style={{ height: 240 }} notMerge />
            </ChartCard>
          </Col>
          <Col xs={24} lg={11}>
            <ChartCard title="优先调查商家 Top 5" source="历史实测"
              definition="按 LOSO 同业基准计算的正向超额差评量排序；超额差评 = 实际差评 − 同业基准预期差评，仅代表历史风险聚焦，不等于治理后必然消除的差评量。"
              rows={sellers.data?.rows as any} csvName="olist_intelligence_优先商家Top5.csv"
              loading={sellers.loading} error={sellers.error} onRetry={sellers.retry}>
              {o.qualified_sellers === 0 ? <EmptyScope status="no_qualified_sellers" onReset={onReset} /> :
                <Table size="small" rowKey="single_seller_id" pagination={false}
                  dataSource={(sellers.data?.rows || []) as SellerRow[]}
                  columns={[
                    { title: '商家', dataIndex: 'single_seller_id', render: (v: string) => <span className="mono">{v.slice(0, 10)}…</span> },
                    { title: '有评分', dataIndex: 'n', align: 'right', render: (v: number) => num(v) },
                    { title: '差评率', dataIndex: 'rate', align: 'right', render: (v: number) => pct(v) },
                    { title: '超额差评', dataIndex: '_excess', align: 'right', render: (v: number) => <strong style={{ color: CHART_COLORS.danger }}>{num(v, 1)}</strong> },
                  ]} />}
              <div className="chart-footnote">全平台合格商家 {num(o.qualified_sellers)} 家 · Top20 覆盖 {pct(o.top20_coverage_pct, 1)} 历史正向超额差评</div>
            </ChartCard>
          </Col>
        </Row>

        <Card size="small" className="action-bar">
          <Space wrap size={12}>
            <span className="action-label">下一步行动</span>
            <span className="action-note">按当前筛选范围进入对应模块：</span>
            <Button type="primary" size="small" onClick={() => go('/orders')}>订单风险与客户干预 <ArrowRightOutlined /></Button>
            <Tooltip title="商家治理属于 P4 阶段，当前版本未开放">
              <Button size="small" disabled>商家调查名单 <ArrowRightOutlined /></Button>
            </Tooltip>
            <Tooltip title="策略实验室属于 P5 阶段，当前版本未开放">
              <Button size="small" disabled>进入策略实验室 <ArrowRightOutlined /></Button>
            </Tooltip>
            <Tag icon={<WarningOutlined />} color="default">后续模块开发中</Tag>
          </Space>
        </Card>
      </>}
    </div>
  )
}

