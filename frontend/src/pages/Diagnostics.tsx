import React, { useEffect, useMemo, useState } from 'react'
import ReactECharts from 'echarts-for-react'
import { useSearchParams } from 'react-router-dom'
import { Alert, Button, Card, Col, Modal, Radio, Row, Select, Slider, Space, Table, Tag, Tooltip } from 'antd'
import { InfoCircleOutlined } from '@ant-design/icons'
import { api, num, pct } from '../api'
import type { BadReviewRow, CrossCell, Filters, HeatCell, TopicRow } from '../types'
import { CHART_COLORS, ChartCard, EmptyScope, ErrorState, LowSampleNote, SourceTag, useResource } from '../components'

const DIMENSIONS = [
  { label: '履约状态', value: 'is_delayed' },
  { label: '商品品类', value: 'category' },
  { label: '收货地区', value: 'customer_state' },
  { label: '商品件数', value: 'item_n' },
  { label: '卖家数量', value: 'seller_count' },
  { label: '发货处理时长', value: 'approve_ship_h_bin' },
]

const ORDER_TYPES = [
  { label: '全部订单', value: 'all' },
  { label: '正常订单', value: 'normal' },
  { label: '延迟订单', value: 'delayed' },
  { label: '差评订单', value: 'negative' },
]

const TOPIC_DEFS: Record<string, string> = {
  logistics: '物流相关：配送、延误、运输、快递、送达等关键词命中',
  missing_items: '未收到或缺件：未收到、缺件、少发、丢失等关键词命中',
  quality: '商品质量：质量差、破损、假货、劣质等关键词命中',
  mismatch: '描述不符：与描述不符、颜色/尺寸不一致、错发等关键词命中',
  service: '客服服务：客服、回复慢、售后、态度等关键词命中',
  price: '价格或费用：价格、贵、运费、退款金额等关键词命中',
}

function TabBadReviews({ filters, onDrillCategory }: { filters: Filters; onDrillCategory: (c: string) => void }) {
  const [dimension, setDimension] = useState('is_delayed')
  const res = useResource(() => api.badReviews(filters, dimension), [JSON.stringify(filters), dimension])
  const rows = res.data?.rows || []
  const negTotal = rows.reduce((a, r) => a + r.bad, 0)
  const top = rows[0]

  const rateOption = useMemo(() => ({
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: (ps: any[]) => {
        const r = rows[rows.length - 1 - ps[0].dataIndex]
        return r ? `<b>${r.label}</b><br/>差评率：${pct(r.rate_pct)}<br/>95%CI：[${pct(r.ci_lo_pct)}, ${pct(r.ci_hi_pct)}]<br/>样本：${num(r.n)} 笔` : ''
      } },
    grid: { left: 96, right: 48, top: 12, bottom: 24 },
    xAxis: { type: 'value', axisLabel: { formatter: '{value}%', fontSize: 11 }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
    yAxis: { type: 'category', data: [...rows].reverse().map(r => r.label), axisLabel: { fontSize: 11, color: CHART_COLORS.text } },
    series: [{ type: 'bar', data: [...rows].reverse().map(r => r.rate_pct), itemStyle: { color: CHART_COLORS.danger }, barMaxWidth: 20,
      label: { show: true, position: 'right', formatter: (p: any) => p.value === null ? '暂无' : p.value + '%', fontSize: 11 } }],
  }), [rows])

  const shareOption = useMemo(() => ({
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
      formatter: (ps: any[]) => {
        const r = rows[rows.length - 1 - ps[0].dataIndex]
        return r ? `<b>${r.label}</b><br/>差评贡献度：${pct(r.share_pct)}<br/>差评数：${num(r.bad)} / ${num(negTotal)}` : ''
      } },
    grid: { left: 96, right: 48, top: 12, bottom: 24 },
    xAxis: { type: 'value', axisLabel: { formatter: '{value}%', fontSize: 11 }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
    yAxis: { type: 'category', data: [...rows].reverse().map(r => r.label), axisLabel: { fontSize: 11, color: CHART_COLORS.text } },
    series: [{ type: 'bar', data: [...rows].reverse().map(r => r.share_pct), itemStyle: { color: CHART_COLORS.primary }, barMaxWidth: 20,
      label: { show: true, position: 'right', formatter: (p: any) => p.value === null ? '暂无' : p.value + '%', fontSize: 11 } }],
  }), [rows, negTotal])

  return <div>
    <Space style={{ marginBottom: 14 }} wrap>
      <span className="filter-label">分析维度</span>
      <Select value={dimension} onChange={setDimension} options={DIMENSIONS} style={{ width: 180 }} />
      <SourceTag type="历史实测" />
      <Tooltip title="比率基于当前筛选范围的有评分有效订单实时计算；低样本组附波动提醒，95%CI 使用 Wilson 区间">
        <InfoCircleOutlined className="info-icon" />
      </Tooltip>
    </Space>

    {res.loading && <Card loading />}
    {res.error && <ErrorState message={res.error} onRetry={res.retry} />}
    {res.data && <>
      <Alert type="info" showIcon style={{ marginBottom: 14 }}
        message={top ? `差评贡献最高的分组为「${top.label}」：${num(top.bad)} 条差评，占 ${pct(top.share_pct)}，差评率 ${pct(top.rate_pct)}` : '当前筛选范围内无有评分订单'} />
      <LowSampleNote n={rows.reduce((a, r) => a + r.n, 0)} />
      <Row gutter={[16, 16]}>
        <Col xs={24} lg={12}>
          <ChartCard title="差评率对比" source="历史实测" rows={rows as any} csvName={`差评来源_${dimension}_差评率.csv`}
            definition="各组差评数 / 该组有评分订单量；Wilson 95% 置信区间见下方表格">
            <ReactECharts option={rateOption} style={{ height: Math.max(240, rows.length * 34) }} notMerge />
          </ChartCard>
        </Col>
        <Col xs={24} lg={12}>
          <ChartCard title="差评贡献度" source="历史实测" rows={rows as any} csvName={`差评来源_${dimension}_贡献度.csv`}
            definition="各组差评数 / 当前范围内全部差评数；用于识别差评主要来自哪个群体">
            <ReactECharts option={shareOption} style={{ height: Math.max(240, rows.length * 34) }} notMerge />
          </ChartCard>
        </Col>
      </Row>
      <ChartCard title="完整统计表" source="历史实测" rows={rows as any} csvName={`差评来源_${dimension}_明细.csv`} style={{ marginTop: 16 }}>
        <Table size="small" rowKey="label" dataSource={rows} pagination={{ pageSize: 15 }}
          onChange={(_, __, sorter: any) => { /* antd 内建排序 */ }}
          columns={[
            { title: '分组', dataIndex: 'label', sorter: (a, b) => a.label.localeCompare(b.label),
              render: (v: string, r) => dimension === 'category' ?
                <Button type="link" size="small" style={{ padding: 0 }} onClick={() => onDrillCategory(v)}>{v}</Button> : v },
            { title: '有评分订单量', dataIndex: 'n', align: 'right', sorter: (a, b) => a.n - b.n, render: (v: number) => num(v) },
            { title: '差评数', dataIndex: 'bad', align: 'right', sorter: (a, b) => a.bad - b.bad, render: (v: number) => num(v) },
            { title: '差评率', dataIndex: 'rate_pct', align: 'right', sorter: (a, b) => (a.rate_pct ?? -1) - (b.rate_pct ?? -1), render: (v: number | null) => pct(v) },
            { title: '95% 置信区间', key: 'ci', render: (_, r: BadReviewRow) => r.ci_lo_pct === null ? '—' : `[${pct(r.ci_lo_pct)}, ${pct(r.ci_hi_pct)}]` },
            { title: '差评贡献度', dataIndex: 'share_pct', align: 'right', sorter: (a, b) => (a.share_pct ?? -1) - (b.share_pct ?? -1), render: (v: number | null) => pct(v) },
          ]} />
      </ChartCard>
    </>}
  </div>
}

function TabFulfillment({ filters }: { filters: Filters }) {
  const [orderType, setOrderType] = useState('all')
  const res = useResource(() => api.fulfillment(filters, orderType), [JSON.stringify(filters), orderType])
  const d = res.data
  const nodes = d?.stages.slice(0, 3) || []
  return <div>
    <Space style={{ marginBottom: 14 }} wrap>
      <span className="filter-label">订单类型</span>
      <Radio.Group size="small" value={orderType} onChange={e => setOrderType(e.target.value)} options={ORDER_TYPES} optionType="button" />
      <SourceTag type="历史实测" />
    </Space>
    {res.loading && <Card loading />}
    {res.error && <ErrorState message={res.error} onRetry={res.retry} />}
    {d && <>
      <Alert type="info" showIcon style={{ marginBottom: 14 }}
        message={`当前范围 ${num(d.n_orders)} 笔订单；负时长单独标识并从分位数计算中排除，各阶段中位数不可直接相加得到总体中位数。`} />
      <Card size="small" className="chart-card" title={<Space><span className="card-title">履约链条流转</span><SourceTag type="历史实测" /></Space>} styles={{ body: { padding: 22 } }}>
        <div className="flow-line">
          <div className="flow-node"><div className="flow-name">下单</div><div className="flow-sub">起点</div></div>
          {nodes.map((st, i) => (
            <React.Fragment key={st.stage}>
              <div className="flow-arrow"><span>{st.stage.replace('→', ' → ')}</span><div className="flow-line-bar" /></div>
              <div className="flow-node"><div className="flow-name">{['审批', '物流交接', '签收'][i]}</div>
                <div className="flow-sub">P50 {st.p50 === null ? '—' : num(st.p50, 2)} {st.unit}</div></div>
            </React.Fragment>
          ))}
        </div>
      </Card>
      <ChartCard title="各阶段分位数与异常量" source="历史实测" rows={d.stages as any} csvName="olist_intelligence_履约链条.csv"
        definition="P50/P90/P95 为扣除缺失与负值后的有效样本分位数；anomaly_count 为负时长记录数，missing_count 为时长缺失数。"
        style={{ marginTop: 16 }}>
        <Table size="small" rowKey="stage" pagination={false} dataSource={d.stages}
          columns={[
            { title: '阶段', dataIndex: 'stage' },
            { title: '单位', dataIndex: 'unit', width: 70 },
            { title: '有效样本', dataIndex: 'n', align: 'right', render: (v: number) => num(v) },
            { title: 'P50', dataIndex: 'p50', align: 'right', render: (v: number | null) => v === null ? '—' : num(v, 2) },
            { title: 'P90', dataIndex: 'p90', align: 'right', render: (v: number | null) => v === null ? '—' : num(v, 2) },
            { title: 'P95', dataIndex: 'p95', align: 'right', render: (v: number | null) => v === null ? '—' : num(v, 2) },
            { title: '负值异常', dataIndex: 'anomaly_count', align: 'right', render: (v: number) => <span style={{ color: v ? CHART_COLORS.danger : undefined }}>{num(v)}</span> },
            { title: '时长缺失', dataIndex: 'missing_count', align: 'right', render: (v: number) => num(v) },
          ]} />
        <div className="chart-footnote">{d.note}</div>
      </ChartCard>
    </>}
  </div>
}

function TabPromise({ filters }: { filters: Filters }) {
  const [selected, setSelected] = useState<CrossCell | null>(null)
  const [threshold, setThreshold] = useState(15)
  const [showLongTail, setShowLongTail] = useState(false)
  const [showBinRule, setShowBinRule] = useState(false)
  const filterKey = JSON.stringify(filters)
  const promise = useResource(() => api.promise(filters), [filterKey])
  const curve = useResource(() => api.dailyCurve(filters, threshold), [filterKey, threshold])
  const th = useResource(() => api.threshold(filters, threshold), [filterKey, threshold])
  useEffect(() => { setSelected(null); setShowLongTail(false) }, [filterKey])
  const p = promise.data

  const heatOption = useMemo(() => {
    const cells = p?.heatmap || []
    const actualSpans = ['0-3天', '4-7天', '8-15天', '16-20天', '21-30天', '30天以上']
    const devSpans = p?.deviation_bins.labels || []
    const lookup = new Map(cells.map(c => [`${c.actual_span}|${c.deviation_bin}`, c]))
    const data = actualSpans.flatMap((a, ai) => devSpans.map((dv, di) => {
      const c = lookup.get(`${a}|${dv}`)
      return [di, ai, c?.rate_pct ?? null, c?.n ?? 0, c?.bad ?? 0, c?.ci_lo_pct ?? null, c?.ci_hi_pct ?? null]
    }))
    return {
      tooltip: {
        formatter: (param: any) => {
          const [di, ai, rate, n, bad, lo, hi] = param.data
          return `<b>实际配送时长：${actualSpans[ai]}</b><br/>配送承诺偏差：${devSpans[di]}<br/>
            有评分订单：${num(n)}<br/>差评订单：${num(bad)}<br/>差评率：${rate === null ? '暂无有效评价' : pct(rate)}<br/>
            95%置信区间：${lo === null ? '—' : `[${pct(lo)}, ${pct(hi)}]`}`
        },
      },
      grid: { left: 76, right: 20, top: 18, bottom: 86 },
      xAxis: { type: 'category', data: devSpans, axisLabel: { rotate: 30, fontSize: 11, color: CHART_COLORS.muted }, splitArea: { show: true } },
      yAxis: { type: 'category', data: actualSpans, axisLabel: { fontSize: 11, color: CHART_COLORS.muted }, splitArea: { show: true } },
      visualMap: { dimension: 2, min: 0, max: 100, calculable: false, orient: 'horizontal', left: 'center', bottom: 0,
        inRange: { color: ['#EAF2FF', '#BDD2FF', '#7FA3F5', '#F6C27A', '#E86A6A'] },
        textStyle: { fontSize: 10, color: CHART_COLORS.muted }, text: ['100%', '0%'] },
      series: [{ type: 'heatmap', data, label: { show: true, fontSize: 10, formatter: (x: any) => x.data[2] === null ? '' : x.data[2] + '%' },
        itemStyle: { borderColor: '#FFFFFF', borderWidth: 2 } }],
    }
  }, [p])

  const curveOption = useMemo(() => {
    const full = curve.data?.series || []
    const s = showLongTail ? full : full.filter(r => r.actual_days <= 60)
    const maxDay = Math.max(60, ...full.map(r => r.actual_days))
    return {
      animation: false,
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      tooltip: { trigger: 'axis', formatter: (ps: any[]) => {
        const day = Number(ps[0]?.axisValue)
        const r = s.find(x => x.actual_days === day)
        return r ? `<b>实际送达 ${r.actual_days} 天</b>${r.n < 30 ? ' <span style="color:#94A3B8">（小样本）</span>' : ''}<br/>有评分订单：${num(r.n)}<br/>差评：${num(r.bad)}<br/>差评率：${pct(r.rate_pct)}<br/>95%CI：[${pct(r.ci_lo_pct)}, ${pct(r.ci_hi_pct)}]` : ''
      } },
      grid: [
        { left: 52, right: 20, top: 20, height: 150 },
        { left: 52, right: 20, top: 194, height: 58 },
      ],
      xAxis: [
        { type: 'value', min: 0, max: maxDay, gridIndex: 0, axisLabel: { show: false }, axisLine: { show: false }, splitLine: { show: false } },
        { type: 'value', min: 0, max: maxDay, gridIndex: 1, name: '实际送达天数', nameLocation: 'middle', nameGap: 26,
          nameTextStyle: { fontSize: 10, color: CHART_COLORS.muted }, axisLabel: { fontSize: 10, color: CHART_COLORS.muted }, splitLine: { show: false } },
      ],
      yAxis: [
        { type: 'value', gridIndex: 0, axisLabel: { formatter: '{value}%', fontSize: 10, color: CHART_COLORS.muted }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
        { type: 'value', gridIndex: 1, splitNumber: 2, axisLabel: { fontSize: 9, color: CHART_COLORS.muted }, splitLine: { lineStyle: { color: '#F2F5F9' } } },
      ],
      series: [
        { name: 'CI 下界', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: s.map(r => r.ci_lo_pct), lineStyle: { opacity: 0 }, symbol: 'none', stack: 'ci', areaStyle: { color: 'transparent' } },
        { name: 'Wilson 95% CI', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: s.map(r => r.ci_lo_pct === null || r.ci_hi_pct === null ? null : r.ci_hi_pct - r.ci_lo_pct), lineStyle: { opacity: 0 }, symbol: 'none', stack: 'ci', areaStyle: { color: 'rgba(36,84,215,0.14)' } },
        { name: '差评率', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: s.map(r => r.rate_pct), smooth: false, symbol: 'none',
          lineStyle: { color: CHART_COLORS.primary, width: 2 },
          markLine: { silent: true, symbol: 'none', label: { formatter: `参考线 ${threshold} 天`, fontSize: 11, color: CHART_COLORS.warn },
            lineStyle: { color: CHART_COLORS.warn, type: 'dashed' }, data: [{ xAxis: threshold }] } },
        { name: '小样本点(n<30)', type: 'scatter', xAxisIndex: 0, yAxisIndex: 0,
          data: s.filter(r => r.n < 30 && r.rate_pct !== null).map(r => [r.actual_days, r.rate_pct]),
          symbol: 'circle', symbolSize: 7, itemStyle: { color: '#FFFFFF', borderColor: CHART_COLORS.primary, borderWidth: 1.5 } },
        { name: '样本量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 10,
          data: s.map(r => ({ value: r.n, itemStyle: { color: r.n < 30 ? '#CBD5E1' : '#BDD2FF' } })) },
      ],
    }
  }, [curve.data, threshold, showLongTail])

  return <div>
    {promise.loading && <Card loading />}
    {promise.error && <ErrorState message={promise.error} onRetry={promise.retry} />}
    {p && <>
      <Alert type={p.business_insight.strength === '样本不足' ? 'warning' : 'info'} showIcon style={{ marginBottom: 14 }}
        message={p.business_insight.text}
        description={`样本：${num(p.business_insight.n)} 笔有评分订单（≤15 天内未超承诺 ${num(p.business_insight.n_ontime)} 笔、超承诺 ${num(p.business_insight.n_late)} 笔）· 结论强度：${p.business_insight.strength}`} />
      <ChartCard title="四象限分析（≤15 天 / >15 天 × 未超承诺 / 超承诺）" source="历史实测"
        definition="2×2 交叉使用独立判断条件：actual_days = ceil(total_days)，delay_days = 实际日期 − 承诺日期。点击任一格子可查看下方明细。"
        rows={p.cross as any} csvName="olist_intelligence_承诺四象限.csv">
        <div className="cross-grid">
          {['≤15天', '>15天'].map(span => <div className="cross-row" key={span}>
            <div className="cross-span">{span}</div>
            {['未超过承诺', '超过承诺'].map(status => {
              const c = p.cross.find(x => x.actual_span === span && x.promise_status === status)
              const color = span === '≤15天' && status === '未超过承诺' ? CHART_COLORS.ok
                : span === '>15天' && status === '超过承诺' ? CHART_COLORS.danger : CHART_COLORS.warn
              return <div key={status} className={`cross-cell ${selected === c ? 'selected' : ''}`}
                style={{ borderTop: `3px solid ${color}` }} onClick={() => c && setSelected(c)}>
                <div className="cross-status">{status}</div>
                <div className="cross-rate" style={{ color }}>{pct(c?.rate_pct)}</div>
                <div className="cross-meta">样本 {num(c?.n)} · 差评 {num(c?.bad)}</div>
              </div>
            })}
          </div>)}
        </div>
        {selected && <div className="cross-detail">已选：「{selected.actual_span} × {selected.promise_status}」 · 有评分订单 {num(selected.n)} 笔 · 差评 {num(selected.bad)} 条 · 差评率 {pct(selected.rate_pct)} · 95%CI [{pct(selected.ci_lo_pct)}, {pct(selected.ci_hi_pct)}]</div>}
      </ChartCard>

      <ChartCard title="配送速度与承诺偏差热力图（6×6，颜色映射：差评率 0–100%）" source="历史实测" style={{ marginTop: 16 }}
        definition={<>
          横轴为承诺偏差分箱（[-inf,-8,-1,0,3,7,inf]，right=True），纵轴为实际送达天数。
          承诺当日送达对应 delay_days = 0，延迟 1 天对应 delay_days = 1，严格区分；
          颜色仅映射差评率（0–100%）。悬浮查看样本量、差评量与 Wilson 95% 置信区间。
        </>}
        rows={p.heatmap as any} csvName="olist_intelligence_承诺热力图.csv"
        extra={<Button size="small" icon={<InfoCircleOutlined />} onClick={() => setShowBinRule(true)}>分箱规则</Button>}>
        <ReactECharts option={heatOption} style={{ height: 330 }} notMerge />
      </ChartCard>

      <ChartCard title="逐日送达天数与差评率曲线（可调节时间阈值）" source="历史实测" style={{ marginTop: 16 }}
        definition="上方为逐日差评率与 Wilson 95% 置信区间，下方为对应样本量柱状图；空心点表示样本量 <30 的日期。横轴为真实数值间距，默认展示 1–60 天，可切换完整长尾。拖动阈值可实时重算两组差评率与贡献度；该阈值为探索性业务分析，不构成统计检验验证的真实拐点。"
        rows={curve.data?.series as any} csvName="olist_intelligence_逐日差评率.csv"
        loading={curve.loading} error={curve.error} onRetry={curve.retry}
        onReset={() => { setThreshold(15); setShowLongTail(false) }}
        extra={<Space size={10}>
          <Radio.Group size="small" value={showLongTail ? 'all' : '60'} onChange={e => setShowLongTail(e.target.value === 'all')}
            options={[{ label: '1–60 天', value: '60' }, { label: '完整长尾', value: 'all' }]} optionType="button" />
          <div className="slider-wrap"><span>阈值 {threshold} 天</span><Slider min={3} max={30} value={threshold} onChange={setThreshold} style={{ width: 140 }} /></div>
        </Space>}>
        <ReactECharts option={curveOption} style={{ height: 272 }} notMerge />
        {th.data && <div className="threshold-compare">
          {th.data.groups.map(g => <div className="threshold-group" key={g.group}>
            <span className="tg-label">{g.group}</span>
            <strong>{pct(g.rate_pct)}</strong>
            <span className="tg-meta">{num(g.n)} 笔 · 差评 {num(g.bad)} · 贡献 {pct(g.share_pct)}</span>
          </div>)}
          <div className="threshold-diff">两组差评率差异：{th.data.diff_pp === null ? '—' : (th.data.diff_pp > 0 ? '+' : '') + th.data.diff_pp.toFixed(2)} pp</div>
        </div>}
        <div className="chart-footnote">{th.data?.note || curve.data?.note} 空心点与浅色柱表示样本量 &lt;30，置信区间较宽，请谨慎解读尾段波动。</div>
      </ChartCard>
      <Modal open={showBinRule} onCancel={() => setShowBinRule(false)} footer={null} title="配送承诺分箱规则" width={600}>
        <Space direction="vertical" size={8}>
          <div><strong>承诺偏差分箱（right=True）</strong>：{p.deviation_bins.labels.join(' / ')}，边界为 {p.deviation_bins.bins.join(', ')}。</div>
          <div><strong>承诺当日送达</strong>对应 delay_days = 0；<strong>延迟 1 天</strong>对应 delay_days = 1，两者严格区分，不会混入。</div>
          <div><strong>实际配送时长分箱</strong>：0-3天 / 4-7天 / 8-15天 / 16-20天 / 21-30天 / 30天以上。</div>
          <Alert type="info" showIcon message="上述分箱用于历史探索性分析，不构成统计检验验证的真实拐点。" />
        </Space>
      </Modal>
    </>}
  </div>
}

function TabTopics({ filters }: { filters: Filters }) {
  const [showDefs, setShowDefs] = useState(false)
  const res = useResource(() => api.topics(filters), [JSON.stringify(filters)])
  const d = res.data
  const option = useMemo(() => {
    const rows = [...(d?.topics || [])].reverse()
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { data: ['延迟单', '未延迟单'], top: 0, textStyle: { color: CHART_COLORS.muted, fontSize: 11 } },
      grid: { left: 100, right: 36, top: 34, bottom: 24 },
      xAxis: { type: 'value', axisLabel: { formatter: '{value}%', fontSize: 11 }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
      yAxis: { type: 'category', data: rows.map(r => r.label), axisLabel: { fontSize: 12, color: CHART_COLORS.text } },
      series: [
        { name: '延迟单', type: 'bar', data: rows.map(r => r.delayed_hit_rate_pct), itemStyle: { color: CHART_COLORS.danger }, barMaxWidth: 16 },
        { name: '未延迟单', type: 'bar', data: rows.map(r => r.ontime_hit_rate_pct), itemStyle: { color: CHART_COLORS.primary }, barMaxWidth: 16 },
      ],
    }
  }, [d])
  return <div>
    <Space style={{ marginBottom: 14 }}>
      <SourceTag type="历史实测" />
      <Button size="small" icon={<InfoCircleOutlined />} onClick={() => setShowDefs(true)}>主题定义说明</Button>
    </Space>
    {res.loading && <Card loading />}
    {res.error && <ErrorState message={res.error} onRetry={res.retry} />}
    {d && <>
      <Alert type="warning" showIcon style={{ marginBottom: 14 }}
        message={`共 ${num(d.n_negative_texts)} 条有效差评文本（延迟单 ${num(d.n_delayed_negative_texts)} / 未延迟单 ${num(d.n_ontime_negative_texts)}）；主题为多标签关键词命中，百分比之和可超过 100%，不等同于经人工校验的 AI 情感分析或用户投诉原因。`} />
      <ChartCard title="六大差评主题命中率（延迟单 vs 未延迟单）" source="历史实测" rows={d.topics as any} csvName="olist_intelligence_差评主题.csv"
        definition="命中率 = 该主题关键词命中的差评文本数 / 对应组的有效差评文本数；差异 pp = 延迟单命中率 − 未延迟单命中率">
        <ReactECharts option={option} style={{ height: 270 }} notMerge />
      </ChartCard>
      <ChartCard title="主题差异明细" source="历史实测" rows={d.topics as any} csvName="olist_intelligence_主题差异明细.csv" style={{ marginTop: 16 }}>
        <Table size="small" rowKey="topic" pagination={false} dataSource={d.topics}
          columns={[
            { title: '差评主题', dataIndex: 'label' },
            { title: '命中文本数', dataIndex: 'n', align: 'right', render: (v: number) => num(v) },
            { title: '总体命中率', dataIndex: 'hit_rate_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: '延迟单', dataIndex: 'delayed_hit_rate_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: '未延迟单', dataIndex: 'ontime_hit_rate_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: '差异', dataIndex: 'diff_pp', align: 'right', render: (v: number | null) => v === null ? '—' : <span style={{ color: v > 0 ? CHART_COLORS.danger : CHART_COLORS.ok }}>{v > 0 ? '+' : ''}{v.toFixed(1)} pp</span> },
          ]} />
      </ChartCard>
      <Modal open={showDefs} onCancel={() => setShowDefs(false)} footer={null} title="主题定义说明（关键词命中规则）" width={620}>
        <Space direction="vertical" size={8}>
          {Object.entries(TOPIC_DEFS).map(([k, v]) => <div key={k}><Tag>{k}</Tag>{v}</div>)}
          <Alert type="info" showIcon message="与分析边界" description="多标签命中，同一条差评可同时命中多个主题；词典规则未经人工标注验证，不提供情感极性评分，仅作文本线索归纳。" />
        </Space>
      </Modal>
    </>}
  </div>
}

export function Diagnostics({ filters, onReset }: { filters: Filters; onReset: () => void }) {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') || 'bad_reviews'
  const setTab = (t: string) => {
    const next = new URLSearchParams(params)
    next.set('tab', t)
    setParams(next)
  }
  const drillCategory = (category: string) => {
    const next = new URLSearchParams(params)
    next.set('category', category)
    next.set('tab', 'fulfillment')
    setParams(next)
  }
  const items = [
    { key: 'bad_reviews', label: '差评来源' },
    { key: 'fulfillment', label: '履约链条' },
    { key: 'promise', label: '配送承诺' },
    { key: 'topics', label: '用户反馈' },
  ]
  return <div>
    <div className="page-head">
      <div className="page-title-row">
        <div><h1 className="page-title">经营诊断</h1><div className="page-desc">差评来源、履约链条、配送承诺与用户反馈 · 全部随全局筛选实时更新</div></div>
      </div>
      <div className="tabs-line">
        {items.map(it => <button key={it.key} className={`tab-btn ${tab === it.key ? 'active' : ''}`} onClick={() => setTab(it.key)}>{it.label}</button>)}
      </div>
    </div>
    {tab === 'bad_reviews' && <TabBadReviews filters={filters} onDrillCategory={drillCategory} />}
    {tab === 'fulfillment' && <TabFulfillment filters={filters} />}
    {tab === 'promise' && <TabPromise filters={filters} />}
    {tab === 'topics' && <TabTopics filters={filters} />}
    {tab === 'bad_reviews' && filters.category && <div className="muted-note" style={{ marginTop: 8 }}>
      当前已下钻品类：<Tag closable onClose={onReset}>{filters.category}</Tag>
    </div>}
  </div>
}

