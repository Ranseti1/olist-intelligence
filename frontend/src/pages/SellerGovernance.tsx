import React, { useEffect, useMemo, useState } from 'react'
import ReactECharts from 'echarts-for-react'
import { useNavigate } from 'react-router-dom'
import {
  Alert, Button, Card, Col, Descriptions, Divider, Input, InputNumber, Radio, Row,
  Select, Space, Table, Tabs, Tag, Tooltip,
} from 'antd'
import { DownloadOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { api, getSimulatedBusinessDate, num, pct } from '../api'
import type { Filters } from '../types'
import { CHART_COLORS, ErrorState, MetricCard, SourceTag, useResource } from '../components'

const STRATEGIES = [
  { value: 'excess', label: '正向超额差评量' },
  { value: 'excess_smooth', label: '平滑后超额差评量' },
  { value: 'rate', label: '实际差评率' },
  { value: 'bad', label: '实际差评数量' },
  { value: 'random', label: '随机调查' },
]

const fmt = (v: number | null | undefined, d = 1) => v === null || v === undefined ? '—' : Number(v).toFixed(d)
const fnum = (v: number | null | undefined) => v === null || v === undefined ? '—' : num(v)

export function SellerGovernance({ filters }: { filters: Filters }) {
  const navigate = useNavigate()
  const [minN, setMinN] = useState<number>(100)
  const [asOfDate, setAsOfDate] = useState<string>(getSimulatedBusinessDate() || '')
  const [capacity, setCapacity] = useState<number>(20)
  const [sortBy, setSortBy] = useState<string>('excess')
  const [sellerQuery, setSellerQuery] = useState<string>('')
  const [sellerId, setSellerId] = useState<string>('')
  const [targetCoverage, setTargetCoverage] = useState<number>(0.8)
  const [activeTab, setActiveTab] = useState<string>('overview')
  const [winIdx, setWinIdx] = useState<number>(0)

  useEffect(() => { setAsOfDate(getSimulatedBusinessDate() || '') }, [])
  const base = useMemo(() => ({
    min_n: minN,
    ...(asOfDate ? { as_of_date: asOfDate } : {}),
    ...(filters.category ? { category: filters.category } : {}),
    ...(filters.seller_state ? { seller_state: filters.seller_state } : {}),
  }), [minN, asOfDate, filters.category, filters.seller_state])

  const ctx = useResource(() => api.sellerGovContext({ min_n: minN, ...(asOfDate ? { as_of_date: asOfDate } : {}) }), [minN, asOfDate])
  const overview = useResource(() => api.sellerGovOverview(base), [JSON.stringify(base)])
  const priority = useResource(() => api.sellerGovPriority({ ...base, capacity, sort_by: sortBy, seller_id_query: sellerQuery || undefined }),
    [JSON.stringify(base), capacity, sortBy, sellerQuery])
  const diag = useResource(() => sellerId ? api.sellerGovDiagnosis(sellerId, { min_n: minN, ...(asOfDate ? { as_of_date: asOfDate } : {}) }) : Promise.resolve(null),
    [sellerId, minN, asOfDate])
  const cap = useResource(() => api.sellerGovCapacity({ min_n: minN, capacity, target_coverage: targetCoverage, ...(asOfDate ? { as_of_date: asOfDate } : {}) }),
    [minN, capacity, targetCoverage, asOfDate])
  const temporal = useResource(() => api.sellerGovTemporal({ min_n: minN, capacity }), [minN, capacity])

  const kpis = overview.data?.kpis
  const scopeAlert = (text: string) => <Alert type="info" showIcon style={{ marginBottom: 12 }} message={text} />
  const refreshAll = () => { ctx.retry(); overview.retry(); priority.retry(); diag.retry(); cap.retry(); temporal.retry() }

  const bubbleOption = useMemo(() => {
    const rows: any[] = overview.data?.bubble || []
    return {
      tooltip: {
        formatter: (p: any) => {
          const r = rows[p.dataIndex]
          if (!r) return ''
          return `<b>${r.single_seller_id}</b><br/>实际差评率 ${fmt(r.rate, 2)}% · 同行基准 ${fmt(r.benchmark, 2)}%<br/>
            订单量 ${fnum(r.n)} · 正向超额差评 ${fmt(r.excess, 1)}<br/>主营品类 ${r.main_category} · ${r.seller_state}<br/>
            <span style="color:#64748B">点击气泡查看诊断</span>`
        },
      },
      grid: { left: 55, right: 24, top: 24, bottom: 48 },
      xAxis: { type: 'log', name: '订单量（对数）', nameLocation: 'middle', nameGap: 30, min: 80 },
      yAxis: { type: 'value', name: '实际差评率 %', nameGap: 14 },
      dataZoom: [{ type: 'inside' }, { type: 'slider', bottom: 4, height: 14 }],
      series: [{
        type: 'scatter',
        data: rows.map(r => ({
          value: [r.n, r.rate, r.excess],
          symbolSize: Math.min(42, Math.max(8, Math.sqrt(Math.max(0, r.excess)) * 3.2)),
          itemStyle: { color: r.above_benchmark ? CHART_COLORS.danger : CHART_COLORS.primary, opacity: 0.72 },
        })),
      }],
    }
  }, [overview.data])

  const coverageOption = useMemo(() => {
    const curve: any[] = overview.data?.coverage_curve || []
    return {
      tooltip: { trigger: 'axis', formatter: (ps: any[]) => {
        const r = curve[ps[0]?.dataIndex || 0]
        return r ? `Top ${r.top_n} 商家<br/>累计覆盖 ${fmt(r.coverage_pct, 2)}%<br/>正向超额差评 ${fmt(r.cumulative_excess, 1)}<br/>边际贡献 ${fmt(r.marginal_excess, 2)}` : ''
      } },
      grid: { left: 52, right: 24, top: 24, bottom: 44 },
      xAxis: { type: 'category', name: '调查商家数量', nameLocation: 'middle', nameGap: 28,
        data: curve.map(r => r.top_n) },
      yAxis: { type: 'value', name: '覆盖率 %', max: 100 },
      dataZoom: [{ type: 'inside' }],
      series: [{ type: 'line', smooth: true, showSymbol: false,
        data: curve.map(r => r.coverage_pct),
        lineStyle: { color: CHART_COLORS.primary, width: 2.5 },
        areaStyle: { color: 'rgba(36,84,215,0.08)' },
        markPoint: { data: [5, 10, 20, 50].filter(k => curve.length >= k).map(k => ({
          coord: [k - 1, curve[k - 1].coverage_pct], value: `${fmt(curve[k - 1].coverage_pct, 1)}%`,
          label: { fontSize: 10 }, symbolSize: 30,
        })) },
      }],
    }
  }, [overview.data])

  const openDiag = (sid: string) => { setSellerId(sid); setActiveTab('diagnosis') }
  const onBubbleClick = (p: any) => {
    const r = (overview.data?.bubble || [])[p.dataIndex]
    if (r) openDiag(r.single_seller_id)
  }

  const priorityColumns: any[] = [
    { title: '排名', dataIndex: 'rank', width: 64, sorter: (a: any, b: any) => a.rank - b.rank },
    { title: '商家 ID', dataIndex: 'single_seller_id', width: 210,
      render: (v: string) => <Button type="link" size="small" style={{ padding: 0 }} onClick={() => openDiag(v)}>{v}</Button> },
    { title: '订单量', dataIndex: 'n', width: 90, align: 'right' as const, sorter: (a: any, b: any) => a.n - b.n, render: fnum },
    { title: '实际差评率', dataIndex: 'rate', width: 110, align: 'right' as const, sorter: (a: any, b: any) => a.rate - b.rate, render: (v: number) => `${fmt(v, 2)}%` },
    { title: '同行基准', dataIndex: 'benchmark', width: 100, align: 'right' as const, render: (v: number) => `${fmt(v, 2)}%` },
    { title: '正向超额差评', dataIndex: 'excess', width: 130, align: 'right' as const,
      sorter: (a: any, b: any) => a.excess - b.excess, render: (v: number) => <b>{fmt(v, 1)}</b> },
    { title: '平滑超额', dataIndex: 'excess_smooth', width: 100, align: 'right' as const, render: (v: number) => fmt(v, 1) },
    { title: '排序解释', dataIndex: 'reason', width: 360, render: (v: string) => <span style={{ fontSize: 12, color: '#475569' }}>{v}</span> },
    { title: '操作', key: 'op', width: 92, render: (_: any, r: any) =>
      <Button size="small" onClick={() => openDiag(r.single_seller_id)}>查看诊断</Button> },
  ]

  const capColumns = [
    { title: '策略', dataIndex: 'label', render: (v: string, r: any) =>
      <Space>{v}{r.strategy === 'random' && <Tooltip title={`${r.n_seeds} 个固定随机种子均值与波动区间`}><Tag color="default">均值±区间</Tag></Tooltip>}</Space> },
    { title: '历史正向超额覆盖', dataIndex: 'coverage_pct', align: 'right' as const,
      render: (v: number, r: any) => <Space direction="vertical" size={0}>
        <b>{fmt(v, 2)}%</b>
        {r.random_p5_pct !== undefined && <span style={{ fontSize: 11, color: '#64748B' }}>
          P5~P95 {fmt(r.random_p5_pct, 1)}%~{fmt(r.random_p95_pct, 1)}%
        </span>}
      </Space> },
    { title: '覆盖超额差评量', dataIndex: 'excess', align: 'right' as const, render: (v: number) => fmt(v, 1) },
    { title: '入选订单', dataIndex: 'orders', align: 'right' as const, render: fnum },
    { title: '入选差评', dataIndex: 'bad', align: 'right' as const, render: fnum },
  ]

  const win = (temporal.data?.windows || [])[winIdx]
  const tempPct = (v: number | null | undefined) => v === null || v === undefined ? '暂无有效样本' : `${fmt(v, 2)}%`
  const tempColumns = [
    { title: '策略', dataIndex: 'label' },
    { title: '历史覆盖率', dataIndex: 'historical_coverage_pct', align: 'right' as const, render: tempPct },
    { title: '候选池内未来覆盖', dataIndex: 'future_coverage_cohort_pct', align: 'right' as const,
      render: (v: number, r: any) => <Space direction="vertical" size={0}>
        <b>{tempPct(v)}</b>
        {r.random_p5_cohort_pct !== undefined && <span style={{ fontSize: 11, color: '#64748B' }}>
          P5~P95 {fmt(r.random_p5_cohort_pct, 1)}%~{fmt(r.random_p95_cohort_pct, 1)}%
        </span>}
      </Space> },
    { title: '全体未来覆盖', dataIndex: 'future_coverage_all_pct', align: 'right' as const, render: tempPct },
    { title: '未来仍高于基准', dataIndex: 'still_above_benchmark_ratio_pct', align: 'right' as const, render: tempPct },
    { title: '与超额策略名单重合', dataIndex: 'overlap_with_excess_pct', align: 'right' as const, render: tempPct },
  ]

  return (
    <div className="page-head">
      <div className="page-title-row">
        <div>
          <h1 className="page-title">商家治理</h1>
          <div className="page-desc">识别异常商家，评估同行差异，优化有限调查资源配置</div>
        </div>
        <Space>
          <SourceTag type="历史实测" />
          <Button icon={<ReloadOutlined />} onClick={refreshAll}>刷新</Button>
        </Space>
      </div>

      {ctx.error && <ErrorState message={ctx.error} onRetry={refreshAll} />}
      <Card size="small" style={{ marginBottom: 14 }}>
        <Space wrap size={14}>
          <span>最低有效订单量</span>
          <InputNumber min={20} max={2000} step={20} value={minN} onChange={v => setMinN(v || 100)} />
          <span>调查名额</span>
          <InputNumber min={1} max={500} value={capacity} onChange={v => setCapacity(v || 20)} />
          <span>业务截止时点</span>
          <Input placeholder="如 2018-03-31（留空为全部）" style={{ width: 190 }} value={asOfDate}
            onChange={e => setAsOfDate(e.target.value)} allowClear />
          <Tag color="blue">{ctx.data ? `${ctx.data.dataset_name} · v${ctx.data.dataset_version}` : '加载数据集…'}</Tag>
          {ctx.data && <span style={{ fontSize: 12, color: '#64748B' }}>
            合格率样本：{ctx.data.audit?.n_qualified_sellers} 家 / 单卖家有评价订单 {fnum(ctx.data.audit?.n_single_seller_reviewed_orders)}
          </span>}
        </Space>
      </Card>

      <Tabs activeKey={activeTab} onChange={setActiveTab} items={[
        {
          key: 'overview', label: '商家概览', children: overview.error
            ? <ErrorState message={overview.error} onRetry={overview.retry} />
            : !overview.data ? <div>正在加载商家概览…</div> : <div>
              {scopeAlert(`基准范围：${overview.data.benchmark_scope}。${overview.data.candidate_scope}`)}
              <Row gutter={12} style={{ marginBottom: 14 }}>
                <Col span={6}><MetricCard title="合格商家" value={fnum(kpis?.n_qualified_sellers)} definition="最低有效订单量以上的单卖家有评价商家" /></Col>
                <Col span={6}><MetricCard title="正向超额商家" value={fnum(kpis?.n_positive_sellers)} definition="实际差评数高于 LOSO 同行预期的商家数" /></Col>
                <Col span={6}><MetricCard title="正向超额差评量" value={fmt(kpis?.positive_excess, 1)} definition="Σ max(实际差评 − 同行预期, 0)；平滑后为 1028.6（研究基线）" /></Col>
                <Col span={6}><MetricCard title="Top20 历史覆盖率" value={pct(kpis?.top20_coverage_pct, 1)} definition="按超额差评量排序前 20 家覆盖的正向超额比例" /></Col>
              </Row>
              <Row gutter={12} style={{ marginBottom: 14 }}>
                <Col span={12}><Card size="small" title="商家风险气泡图" extra={<span style={{ fontSize: 12, color: '#64748B' }}>红=高于同行基准，蓝=不高于</span>}>
                  <ReactECharts option={bubbleOption} style={{ height: 320 }} onEvents={{ click: onBubbleClick }} notMerge />
                </Card></Col>
                <Col span={12}><Card size="small" title="商家治理累计覆盖曲线" extra={<span style={{ fontSize: 12, color: '#64748B' }}>拖动查看边际收益</span>}>
                  <ReactECharts option={coverageOption} style={{ height: 320 }} notMerge />
                </Card></Col>
              </Row>
              <Card size="small" title="动态经营洞察" style={{ marginBottom: 14 }}>
                <ul style={{ margin: 0, paddingInlineStart: 20 }}>
                  {(overview.data.insights || []).map((s: string, i: number) => <li key={i} style={{ marginBottom: 4 }}>{s}</li>)}
                </ul>
                <Alert type="warning" showIcon style={{ marginTop: 10 }} message={overview.data.caveat} />
              </Card>
              <Card size="small" title="优先调查商家 Top 10">
                <Table size="small" pagination={false} rowKey="single_seller_id" dataSource={overview.data.top10}
                  columns={priorityColumns.slice(0, 7).concat([{
                    title: '操作', key: 'op', render: (_: any, r: any) =>
                      <Button size="small" onClick={() => openDiag(r.single_seller_id)}>查看诊断</Button>,
                  }])} />
              </Card>
            </div>,
        },
        {
          key: 'priority', label: '调查优先级', children: priority.error
            ? <ErrorState message={priority.error} onRetry={priority.retry} />
            : !priority.data ? <div>正在加载调查名单…</div> : <div>
              {scopeAlert(`基准范围：${priority.data.benchmark_scope}。${priority.data.candidate_scope}`)}
              <Card size="small" style={{ marginBottom: 12 }}>
                <Space wrap size={12}>
                  <span>排序方式</span>
                  <Radio.Group value={sortBy} onChange={e => setSortBy(e.target.value)} optionType="button"
                    options={STRATEGIES} />
                  <Input prefix={<SearchOutlined />} allowClear placeholder="商家 ID 查询" style={{ width: 180 }}
                    value={sellerQuery} onChange={e => setSellerQuery(e.target.value)} />
                  <Button type="primary" onClick={priority.retry}>生成调查名单</Button>
                  <a href={api.sellerGovExportUrl({ ...base, capacity, sort_by: sortBy, seller_id_query: sellerQuery || undefined })} download>
                    <Button icon={<DownloadOutlined />}>导出 CSV</Button>
                  </a>
                  <Tag color="green">当前名额 {capacity} 家覆盖历史正向超额 {fmt(priority.data.selected_coverage_pct, 2)}%</Tag>
                </Space>
              </Card>
              <Alert type="warning" showIcon style={{ marginBottom: 12 }} message={priority.data.caveat} />
              <Table size="small" rowKey="single_seller_id" dataSource={priority.data.rows}
                pagination={{ pageSize: 20, showSizeChanger: true }}
                columns={priorityColumns}
                rowClassName={(r: any) => r.selected ? 'hs-selected-row' : ''} />
            </div>,
        },
        {
          key: 'diagnosis', label: '商家诊断', children: <div>
            <Card size="small" style={{ marginBottom: 12 }}>
              <Space wrap>
                <span>商家 ID</span>
                <Select showSearch allowClear style={{ width: 320 }} placeholder="选择或输入商家 ID"
                  value={sellerId || undefined}
                  onChange={v => setSellerId(v || '')}
                  options={(priority.data?.rows || overview.data?.top10 || []).map((r: any) => ({
                    value: r.single_seller_id, label: `${r.single_seller_id} · 超额 ${fmt(r.excess, 1)}`,
                  }))} />
                <Input.Search style={{ width: 260 }} placeholder="直接输入 seller_id" allowClear
                  onSearch={v => setSellerId(v.trim())} />
              </Space>
            </Card>
            {diag.error && <ErrorState message={diag.error} onRetry={diag.retry} />}
            {!sellerId && <Alert type="info" showIcon message="请从排名列表点击「查看诊断」，或输入商家 ID" />}
            {diag.data?.sample_insufficient && <Alert type="warning" showIcon
              message={`${diag.data.seller_id} 样本不足`} description={diag.data.message} />}
            {diag.data && !diag.data.sample_insufficient && <div>
              <Alert type="info" showIcon style={{ marginBottom: 12 }}
                message={`基准范围：${diag.data.benchmark_scope}`} />
              <Row gutter={12} style={{ marginBottom: 12 }}>
                <Col span={6}><MetricCard title="实际差评率" value={pct(diag.data.experience.rate, 2)}
                  hint={`Wilson 95% CI ${fmt(diag.data.experience.ci_lo, 2)}%~${fmt(diag.data.experience.ci_hi, 2)}%`} /></Col>
                <Col span={6}><MetricCard title="同行预期差评率" value={pct(diag.data.experience.benchmark, 2)}
                  hint={`差异 +${fmt(diag.data.experience.diff_pp, 2)} pp`} /></Col>
                <Col span={6}><MetricCard title="实际 / 预期差评" value={`${diag.data.basic.bad} / ${fmt(diag.data.experience.expected, 1)}`} /></Col>
                <Col span={6}><MetricCard title="正向超额差评" value={fmt(diag.data.experience.excess, 1)}
                  hint={`平滑后 ${fmt(diag.data.experience.excess_smooth, 1)}`} /></Col>
              </Row>
              <Row gutter={12} style={{ marginBottom: 12 }}>
                <Col span={12}><Card size="small" title="主要调查线索">
                  {(diag.data.clues || []).map((c: any, i: number) => <div key={i} style={{ marginBottom: 8 }}>
                    <Tag color="orange">{c.dimension}</Tag> <b>{c.title}</b>
                    <div style={{ fontSize: 12, color: '#475569' }}>{c.evidence}</div>
                  </div>)}
                  <Divider style={{ margin: '8px 0' }} />
                  <div><b>建议核查事项</b><ul style={{ margin: '6px 0 0', paddingInlineStart: 20 }}>
                    {(diag.data.suggested_checks || []).map((s: string, i: number) => <li key={i}>{s}</li>)}
                  </ul></div>
                  <Alert type="warning" showIcon style={{ marginTop: 10 }} message={diag.data.disclaimer} />
                </Card></Col>
                <Col span={12}><Card size="small" title="商家基本面与履约表现">
                  <Descriptions size="small" bordered column={2} items={[
                    { key: 'cat', label: '主营品类', children: diag.data.basic.main_category },
                    { key: 'st', label: '卖家州', children: diag.data.basic.seller_state },
                    { key: 'n', label: '订单量', children: fnum(diag.data.basic.n) },
                    { key: 'lv', label: '基准层级', children: diag.data.basic.benchmark_level },
                    { key: 'ship', label: '发货交接 P50 / P90', children: `${fmt(diag.data.fulfillment.approve_ship_hours_p50, 1)}h / ${fmt(diag.data.fulfillment.approve_ship_hours_p90, 1)}h（平台 P90 ${fmt(diag.data.fulfillment.platform_approve_ship_hours_p90, 1)}h）` },
                    { key: 'delay', label: '延迟率', children: `${fmt(diag.data.fulfillment.delay_rate_pct, 2)}%（平台 ${fmt(diag.data.fulfillment.platform_delay_rate_pct, 2)}%）` },
                  ]} />
                  <div style={{ marginTop: 12 }}><b>用户反馈主题命中率</b>
                    <Table size="small" pagination={false} rowKey="topic" style={{ marginTop: 6 }}
                      dataSource={diag.data.topics} columns={[
                        { title: '主题', dataIndex: 'label' },
                        { title: '本商家', dataIndex: 'own_rate_pct', align: 'right' as const, render: (v: number) => `${fmt(v, 2)}%` },
                        { title: '平台', dataIndex: 'platform_rate_pct', align: 'right' as const, render: (v: number) => `${fmt(v, 2)}%` },
                        { title: '差异', dataIndex: 'diff_pp', align: 'right' as const, render: (v: number) => `${v > 0 ? '+' : ''}${fmt(v, 2)} pp` },
                      ]} />
                  </div>
                </Card></Col>
              </Row>
              <Row gutter={12}>
                <Col span={12}><Card size="small" title="逐格 LOSO 基准与回退">
                  <Table size="small" pagination={false} rowKey={r => `${r.category}-${r.seller_state}`}
                    dataSource={diag.data.loso_cells} columns={[
                      { title: '品类', dataIndex: 'category' },
                      { title: '州', dataIndex: 'seller_state' },
                      { title: '订单', dataIndex: 'n_orders', align: 'right' as const },
                      { title: '基准差评率', dataIndex: 'benchmark_pct', align: 'right' as const, render: (v: number) => `${fmt(v, 2)}%` },
                      { title: '回退', dataIndex: 'level', render: (v: string, r: any) => r.fallback ? <Tag color="gold">{v}</Tag> : <Tag>{v}</Tag> },
                    ]} />
                </Card></Col>
                <Col span={12}><Card size="small" title="月度表现与品类构成">
                  <ReactECharts option={{
                    tooltip: { trigger: 'axis' },
                    grid: { left: 42, right: 20, top: 20, bottom: 30 },
                    xAxis: { type: 'category', data: (diag.data.monthly || []).map((m: any) => m.month) },
                    yAxis: { type: 'value', name: '差评率 %' },
                    series: [{ type: 'bar', name: '差评率', data: (diag.data.monthly || []).map((m: any) => m.rate),
                      itemStyle: { color: CHART_COLORS.primary } }],
                  }} style={{ height: 210 }} notMerge />
                  <Table size="small" pagination={false} rowKey="category" dataSource={diag.data.categories.slice(0, 5)}
                    columns={[
                      { title: '品类', dataIndex: 'category' },
                      { title: '商品件数', dataIndex: 'n_items', align: 'right' as const },
                      { title: '销售额 BRL', dataIndex: 'revenue', align: 'right' as const, render: (v: number) => fnum(v) },
                    ]} />
                </Card></Col>
              </Row>
            </div>}
          </div>,
        },
        {
          key: 'capacity', label: '治理策略与时间外验证', children: <div>
            {cap.error && <ErrorState message={cap.error} onRetry={cap.retry} />}
            {cap.data && <div>
              {scopeAlert(`基准范围：${cap.data.benchmark_scope}。随机策略采用 ${cap.data.strategies[0]?.n_seeds} 个固定随机种子，输出均值与波动区间。`)}
              <Card size="small" style={{ marginBottom: 12 }}>
                <Space wrap>
                  <span>目标历史覆盖率</span>
                  <Radio.Group value={targetCoverage} onChange={e => setTargetCoverage(e.target.value)}
                    optionType="button" options={[0.7, 0.8, 0.9].map(v => ({ value: v, label: `${(v * 100).toFixed(0)}%` }))} />
                  <Tag color="blue">至少调查 {cap.data.minimal_sellers_for_target?.min_sellers ?? '—'} 家可达 {fmt(cap.data.minimal_sellers_for_target?.achieved_coverage_pct, 2)}%</Tag>
                  {cap.data.marginal_plus_10 && <Tag color="purple">
                    名额 +10（{cap.data.marginal_plus_10.from_capacity}→{cap.data.marginal_plus_10.to_capacity}）边际覆盖 +{fmt(cap.data.marginal_plus_10.marginal_coverage_pp, 2)} pp
                  </Tag>}
                </Space>
              </Card>
              <Row gutter={12} style={{ marginBottom: 12 }}>
                <Col span={14}><Card size="small" title={`相同调查名额（${capacity} 家）策略比较`}>
                  <Table size="small" pagination={false} rowKey="strategy" dataSource={cap.data.strategies} columns={capColumns} />
                </Card></Col>
                <Col span={10}><Card size="small" title="典型容量场景（5 / 10 / 20 / 50）">
                  <Table size="small" pagination={false} rowKey="capacity" dataSource={cap.data.scenarios}
                    columns={[{ title: '名额', dataIndex: 'capacity' },
                      ...STRATEGIES.map(s => ({ title: s.label.slice(0, 4), dataIndex: 'strategy_coverage',
                        render: (_: any, r: any) => `${fmt(r.strategy_coverage.find((x: any) => x.strategy === s.value)?.coverage_pct, 1)}%` }))]} />
                </Card></Col>
              </Row>
              <Alert type="warning" showIcon style={{ marginBottom: 14 }} message={cap.data.caveat} />
            </div>}

            <Divider orientation="left">时间外验证（严格历史快照）</Divider>
            {temporal.error && <ErrorState message={temporal.error} onRetry={temporal.retry} />}
            {temporal.data && win && <div>
              <Card size="small" style={{ marginBottom: 12 }}>
                <Space wrap size={14}>
                  <span>观察窗口</span>
                  <Select className="temporal-window-select" value={winIdx} onChange={setWinIdx} style={{ width: 340 }}
                    options={(temporal.data.windows || []).map((w: any, i: number) => ({
                      value: i, label: `${w.window.id} · ${w.window.label}`,
                    }))} />
                  <span>调查容量</span>
                  <InputNumber min={1} max={100} value={capacity} onChange={v => setCapacity(v || 20)} />
                  <span>最低样本量</span>
                  <InputNumber min={20} max={2000} step={20} value={minN} onChange={v => setMinN(v || 100)} />
                </Space>
              </Card>

              <Row gutter={12} style={{ marginBottom: 12 }}>
                <Col span={6}><MetricCard title="历史候选商家" value={`${win.historical_audit.n_qualified_sellers} 家`}
                  hint={`未来合格 ${win.future_audit.n_qualified_sellers} 家 · 新增合格 ${win.cohort.n_future_newly_qualified} 家`} /></Col>
                <Col span={6}><MetricCard title="候选池覆盖上限" value={tempPct(win.candidate_pool_ceiling_pct)}
                  hint={`候选池外未来超额差评 ${fmt(win.future_excess_outside_pool, 1)}`} /></Col>
                <Col span={6}><MetricCard title="实际全体覆盖率" value={tempPct(win.strategies.find((s: any) => s.strategy === 'excess')?.future_coverage_all_pct)}
                  hint="正向超额差评量优先策略 · 容量内名单" /></Col>
                <Col span={6}><MetricCard title="历史 Top20 集中度" value={tempPct(win.historical_top20_coverage_pct)}
                  hint="仅反映历史问题集中度，与未来识别分开展示" /></Col>
              </Row>

              <Alert type="info" showIcon style={{ marginBottom: 12 }}
                message={`严格排名截止 ${win.ranking_cutoff}（< 验证起点）；历史订单须在截止前有效签收，原始评价先按截止筛选再去重 → 验证期 ${win.window.val_start} ~ ${win.window.val_end}（独立重算同行基准）`}
                description={`快照审计：验证首日评价排除 ${win.snapshot_audit?.n_first_day_review_orders ?? '—'} 笔、截止后签收订单排除 ${win.snapshot_audit?.n_undelivered_with_visible_review ?? '—'} 笔、后续评价覆盖历史评价 ${win.snapshot_audit?.n_superseded_historical_reviews ?? '—'} 笔、评价提交时间缺失 ${win.snapshot_audit?.n_missing_creation_date ?? '—'} 笔。`} />

              <Divider orientation="left" style={{ margin: '8px 0' }}>五种调查策略比较</Divider>
              <Table size="small" pagination={false} rowKey="strategy" dataSource={win.strategies} columns={tempColumns} />

              <Divider orientation="left" style={{ margin: '12px 0 8px' }}>经营诊断</Divider>
              <Space direction="vertical" size={8} style={{ width: '100%' }}>
                <Alert type="info" showIcon message="① 当前策略的调查效率"
                  description={`全体覆盖率 = 候选池覆盖上限 × 候选池内覆盖率。${(win.business_suggestions || []).find((x: string) => x.includes('候选池内')) || ''}`} />
                <Alert type={win.candidate_pool_ceiling_pct !== null && win.candidate_pool_ceiling_pct < 60 ? 'warning' : 'info'} showIcon
                  message="② 历史候选池的覆盖限制"
                  description={(win.business_suggestions || []).find((x: string) => x.includes('候选池仅覆盖')) || `候选池覆盖上限 ${tempPct(win.candidate_pool_ceiling_pct)}，候选池外未来超额差评 ${fmt(win.future_excess_outside_pool, 1)}。`} />
                <Alert type="info" showIcon message="③ 样本限制与经营建议"
                  description={[(win.business_suggestions || []).find((x: string) => x.includes('未观察到有效订单')),
                    temporal.data.windows_overlap_note, temporal.data.strict_rule].filter(Boolean).join(' ')} />
              </Space>
              <Alert type="warning" showIcon style={{ marginTop: 12 }} message={temporal.data.note} />
            </div>}
          </div>,
        },
      ]} />
    </div>
  )
}

