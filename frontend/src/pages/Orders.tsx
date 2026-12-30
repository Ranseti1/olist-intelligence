import React, { useEffect, useMemo, useState } from 'react'
import ReactECharts from 'echarts-for-react'
import { useSearchParams } from 'react-router-dom'
import {
  Alert, Button, Card, Col, Divider, Input, InputNumber, Modal, Radio, Row,
  Select, Space, Switch, Table, Tag, Tooltip, Upload,
} from 'antd'
import { DownloadOutlined, InfoCircleOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons'
import { api, downloadCsv, num, pct } from '../api'
import type {
  Assessment, CallbackBatch, CallbackDate, Filters, HistoryValidation,
  MetaFilters, OrderInputs, OrderSample, OverdueAlertRow, OverdueStrategyComparison, OverdueStrategyRow, StrategyMetric,
} from '../types'
import { CHART_COLORS, ChartCard, ErrorState, MetricCard, SourceTag, useResource } from '../components'
import { TabOverdue } from './OverdueTab'

const LEVEL: Record<string, { label: string; color: string }> = {
  high: { label: '高风险', color: 'red' },
  medium: { label: '中风险', color: 'orange' },
  low: { label: '低风险', color: 'green' },
  not_applicable: { label: '不适用（已评价）', color: 'default' },
}

const STRATEGY_LABELS: Record<string, string> = {
  random: '随机回访',
  delay_priority: '延迟优先',
  duration_priority: '配送时长优先',
  model_risk: '模型风险优先（严格 V1.2）',
  v1_model_risk: 'V1.0 基线',
}

const MODEL_OPTIONS = [
  { label: 'V1.2 严格时间模型（推荐）', value: 'v1.2' },
  { label: 'V1.1 主动回访模型（历史口径）', value: 'v1.1' },
  { label: 'V1.0 历史解释模型', value: 'v1.0' },
]

const STATUS_OPTIONS = [
  { label: '签收时尚未评价（进入风险预测）', value: 'unreviewed_at_delivery' },
  { label: '签收时已有差评（售后处理）', value: 'negative_at_delivery' },
  { label: '签收时已有其他评价（常规服务）', value: 'other_review_at_delivery' },
]

const INPUT_FIELDS = [
  { key: 'item_price', label: '商品金额 (BRL)', group: '商品信息', type: 'number', min: 0, step: 1 },
  { key: 'freight_value', label: '运费 (BRL)', group: '商品信息', type: 'number', min: 0, step: 1 },
  { key: 'item_n', label: '商品件数', group: '商品信息', type: 'int', min: 1 },
  { key: 'weight_kg', label: '总重量 (kg)', group: '商品信息', type: 'number', min: 0, step: 0.1 },
  { key: 'category', label: '商品品类', group: '商品信息', type: 'category' },
  { key: 'seller_count', label: '卖家数量', group: '交易信息', type: 'int', min: 1 },
  { key: 'payment_installments', label: '分期付款次数', group: '交易信息', type: 'int', min: 0 },
  { key: 'customer_state', label: '买家所在州', group: '地理信息', type: 'state' },
  { key: 'seller_state', label: '卖家所在州', group: '地理信息', type: 'state' },
  { key: 'order_purchase_timestamp', label: '下单时间', group: '履约信息', type: 'text', required: true },
  { key: 'order_approved_at', label: '批准时间', group: '履约信息', type: 'text' },
  { key: 'order_delivered_carrier_date', label: '物流交接时间', group: '履约信息', type: 'text' },
  { key: 'order_estimated_delivery_date', label: '承诺送达日期', group: '履约信息', type: 'text', required: true },
  { key: 'order_delivered_customer_date', label: '实际签收时间', group: '履约信息', type: 'text', required: true },
] as const

const TEMPLATE_HEADERS = INPUT_FIELDS.map(f => f.key)

function levelTag(level: string) {
  const x = LEVEL[level] || LEVEL.low
  return <Tag color={x.color} style={{ marginInlineEnd: 0 }}>{x.label}</Tag>
}

function FieldInput({ field, value, onChange, meta }: {
  field: typeof INPUT_FIELDS[number]
  value: any
  onChange: (v: any) => void
  meta?: MetaFilters
}) {
  if (field.type === 'number' || field.type === 'int') {
    return <InputNumber size="small" style={{ width: '100%' }} value={value === null ? undefined : Number(value)}
      min={field.min} step={'step' in field ? field.step : 1}
      precision={field.type === 'int' ? 0 : 2} onChange={v => onChange(v)} />
  }
  if (field.type === 'category') {
    return <Select size="small" style={{ width: '100%' }} showSearch value={value || 'unknown'}
      onChange={onChange} options={(meta?.categories || []).concat(['unknown']).map(v => ({ label: v, value: v }))} />
  }
  if (field.type === 'state') {
    return <Select size="small" style={{ width: '100%' }} showSearch value={value || 'unknown'}
      onChange={onChange} options={(meta?.customer_states || []).concat(['unknown']).map(v => ({ label: v, value: v }))} />
  }
  return <Input size="small" value={value || ''} onChange={e => onChange(e.target.value || null)} />
}

function TabSingle({ meta }: { meta?: MetaFilters }) {
  const samples = useResource(() => api.orderSamples(), [])
  const [form, setForm] = useState<OrderInputs | null>(null)
  const [sampleLabel, setSampleLabel] = useState('手动构建订单')
  const [modelVersion, setModelVersion] = useState('v1.2')
  const [status, setStatus] = useState('unreviewed_at_delivery')
  const [result, setResult] = useState<Assessment | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (samples.data?.length && !form) {
      setForm(samples.data[0].inputs)
      setSampleLabel(samples.data[0].label)
    }
  }, [samples.data, form])

  const setVal = (key: keyof OrderInputs, v: any) => {
    setForm(prev => prev ? { ...prev, [key]: v } : prev)
    setResult(null)
  }
  const loadSample = (s: OrderSample) => {
    setForm({ ...s.inputs })
    setSampleLabel(s.label)
    setResult(null)
    setError(null)
  }
  const run = async () => {
    if (!form) return
    setLoading(true); setError(null); setResult(null)
    try {
      const r = await api.assessOrder({
        order: form, model_version: modelVersion, scope_tag: sampleLabel === '手动构建订单' ? '手动模拟订单' : '真实历史样本回填',
        review_status_as_of: status,
      })
      setResult(r)
    } catch (e: any) { setError(e?.message || '评估失败') }
    finally { setLoading(false) }
  }

  const factorOption = useMemo(() => {
    const fs = [...(result?.positive_risk_factors || [])].reverse()
    return {
      animation: false,
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
        formatter: (ps: any[]) => {
          const f = fs[ps[0]?.dataIndex]
          return f ? `<b>${f.label}</b><br/>Log-odds 贡献：${f.log_odds_contribution > 0 ? '+' : ''}${f.log_odds_contribution}<br/>标准化取值 z：${f.value}` : ''
        } },
      grid: { left: 150, right: 56, top: 8, bottom: 24 },
      xAxis: { type: 'value', name: 'Log-odds', nameTextStyle: { fontSize: 10, color: CHART_COLORS.muted },
        axisLabel: { fontSize: 10, color: CHART_COLORS.muted }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
      yAxis: { type: 'category', data: fs.map(f => f.label), axisLabel: { fontSize: 11, color: CHART_COLORS.text } },
      series: [{ type: 'bar', data: fs.map(f => f.log_odds_contribution), barMaxWidth: 16,
        itemStyle: { color: CHART_COLORS.danger },
        label: { show: true, position: 'right', formatter: (p: any) => (p.value > 0 ? '+' : '') + p.value, fontSize: 10 } }],
    }
  }, [result])

  const groups = ['商品信息', '交易信息', '地理信息', '履约信息']
  return <div>
    <Space wrap style={{ marginBottom: 14 }}>
      <span className="filter-label">真实历史示例</span>
      {(samples.data || []).map(s => <Button key={s.label} size="small"
        type={sampleLabel === s.label ? 'primary' : 'default'} onClick={() => loadSample(s)}>{s.label}</Button>)}
      <Button size="small" onClick={() => { setForm(null); setResult(null); setSampleLabel('手动构建订单') }}>手动构建</Button>
      <Tooltip title="示例来自真实历史订单，已隐藏评价结果与评论字段，可自由修改后重新计算">
        <InfoCircleOutlined className="info-icon" />
      </Tooltip>
    </Space>

    <Row gutter={[16, 16]}>
      <Col xs={24} lg={11}>
        <Card size="small" className="chart-card" title={<Space><span className="card-title">订单业务输入（14 个变量）</span><SourceTag type="模拟订单" /></Space>}
          extra={<Tag color="blue">{sampleLabel}</Tag>}
          styles={{ header: { borderBottom: '1px solid #E5EAF0', padding: '10px 16px' }, body: { padding: 14 } }}>
          <Space wrap style={{ marginBottom: 12 }}>
            <span className="filter-label">模型版本</span>
            <Select size="small" value={modelVersion} onChange={v => { setModelVersion(v); setResult(null) }} style={{ width: 240 }}
              options={MODEL_OPTIONS} />
            <span className="filter-label">评估时点状态</span>
            <Select size="small" value={status} onChange={v => { setStatus(v); setResult(null) }} style={{ width: 250 }} options={STATUS_OPTIONS} />
          </Space>
          {groups.map((g, gi) => <div key={g}>
            {gi > 0 && <Divider style={{ margin: '10px 0' }} />}
            <div className="input-group-title">{g}</div>
            <div className="input-grid">
              {INPUT_FIELDS.filter(f => f.group === g).map(f => <div className="input-item" key={f.key}>
                <div className="input-label">{f.label}{'required' in f && f.required && <span className="req">*</span>}</div>
                <FieldInput field={f} value={form ? (form as any)[f.key] : ''} onChange={v => setVal(f.key as keyof OrderInputs, v)} meta={meta} />
              </div>)}
            </div>
          </div>)}
          <div style={{ marginTop: 14 }}>
            <Button type="primary" loading={loading} disabled={!form} onClick={run} block>计算差评风险与干预建议</Button>
          </div>
          {error && <Alert type="error" showIcon style={{ marginTop: 10 }} message={error} />}
          <div className="chart-footnote">标准化、对数变换、哑变量与缺失填补全部由模型流程自动完成；评分与评论字段禁止进入预测。</div>
        </Card>
      </Col>
      <Col xs={24} lg={13}>
        {!result ? <Card size="small" className="chart-card" title={<Space><span className="card-title">订单差评风险评估</span><SourceTag type="风险估计" /></Space>}
          styles={{ header: { borderBottom: '1px solid #E5EAF0', padding: '10px 16px' }, body: { padding: 24 } }}>
          <div className="placeholder-result">填写或回填左侧 14 个业务变量后点击「计算差评风险与干预建议」，这里将展示风险评分、参考分位、Log-odds 风险因素与建议动作。</div>
        </Card> : <div>
          <Card size="small" className="chart-card" title={<Space><span className="card-title">订单差评风险评估</span><SourceTag type="风险估计" /></Space>}
            styles={{ header: { borderBottom: '1px solid #E5EAF0', padding: '10px 16px' }, body: { padding: 18 } }}>
            <div className="risk-hero">
              <div>
                <div className="risk-hero-headline">
                  {levelTag(result.risk_level)}
                  <span>{result.risk_level === 'high' ? '建议优先回访' : (result.risk_level === 'medium' ? '建议纳入备选回访' : (result.risk_level === 'not_applicable' ? '按评价状态分流处理' : '常规观察'))}</span>
                </div>
                <div className="risk-hero-value">风险高于历史 {pct(result.risk_percentile * 100, 1)} 的参考订单</div>
                <div className="risk-hero-sub muted-note">模型风险评分 {pct(result.risk_probability * 100)} · {result.risk_score_note}</div>
              </div>
              <div className="risk-hero-meta">
                <div><span>评估时点</span><strong>签收后</strong></div>
                <div><span>当前评价状态</span><strong>{result.review_status_as_of === 'unreviewed_at_delivery' ? '尚未评价' : (result.review_status_as_of === 'negative_at_delivery' ? '已有差评' : '已有其他评价')}</strong></div>
                <div><span>模型版本</span><strong>V{result.model_version}</strong></div>
                <div><span>适用范围</span><strong>{result.scope_tag}</strong></div>
              </div>
            </div>
            <div className="chart-footnote">高风险阈值 {pct(result.thresholds.high * 100)} · {result.thresholds.basis} · {result.hint}</div>
          </Card>
          <ChartCard title="建议下一步" source="风险估计" style={{ marginTop: 14 }}
            definition="由评估时点状态与主要风险因素按业务规则生成，不构成因果证明或干预效果承诺。">
            <ol className="action-list">{result.recommended_actions.map(a => <li key={a.code}>{a.text}</li>)}</ol>
            {result.data_quality_warnings.length > 0 && <Alert type="warning" showIcon style={{ marginTop: 10 }}
              message="数据质量提示" description={result.data_quality_warnings.join('；')} />}
          </ChartCard>
          <ChartCard title="主要风险因素（Log-odds 贡献分解）" source="风险估计" style={{ marginTop: 14 }}
            definition="基于该笔订单相对训练集参考基准的 Log-odds 线性贡献，单位为 Log-odds，不是差评概率增加的百分点。"
            rows={result.positive_risk_factors as any} csvName="olist_intelligence_单笔风险因素.csv">
            {result.positive_risk_factors.length ? <ReactECharts option={factorOption} style={{ height: 220 }} notMerge />
              : <div className="muted-note">该订单无显著正向风险因素。</div>}
            {result.protective_factors.length > 0 && <div className="protective-line">
              <span>保护性因素：</span>
              {result.protective_factors.slice(0, 4).map(f => <Tag key={f.feature} color="green">{f.label} ({f.log_odds_contribution})</Tag>)}
            </div>}
          </ChartCard>
        </div>}
      </Col>
    </Row>
  </div>
}

function BatchBody({ filters, dates, meta }: { filters: Filters; dates: CallbackDate[]; meta?: MetaFilters }) {
  const usable = dates.filter(d => (d.n_eligible_at_batch ?? d.n_eligible) > 0)
  const defaultDate = (usable.filter(d => (d.n_eligible_at_batch ?? d.n_eligible) >= 50).slice(-1)[0]
    || usable.slice().sort((a, b) => (b.n_eligible_at_batch ?? b.n_eligible) - (a.n_eligible_at_batch ?? a.n_eligible))[0])?.delivery_date
    || dates[0]?.delivery_date || ''
  const [asOfDate, setAsOfDate] = useState(defaultDate)
  const [capacity, setCapacity] = useState(100)
  const [modelVersion, setModelVersion] = useState('v1.2')
  const filterKey = JSON.stringify(filters)
  const batch = useResource(() => api.callbackBatch(filters, asOfDate, capacity, modelVersion),
    [filterKey, asOfDate, capacity, modelVersion])
  const [importOpen, setImportOpen] = useState(false)
  const [importResult, setImportResult] = useState<any>(null)
  const [importError, setImportError] = useState<string | null>(null)
  const d = batch.data

  const exportList = () => {
    if (!d) return
    const rows = d.callback_list.map(r => ({
      优先级: r.priority, 订单编号: r.order_id, 风险评分: r.risk_score,
      风险等级: LEVEL[r.risk_level]?.label || r.risk_level, 风险分位: r.risk_percentile,
      延迟天数: r.delay_days, 主要风险因素: r.main_risk_factor, 建议动作: r.suggested_action,
      结果可观测: r.label_observed === 1 ? '是' : '否',
      最终差评: r.actual_negative === null ? '' : r.actual_negative,
    }))
    downloadCsv(`olist_intelligence_回访名单_${d.as_of_date}_容量${d.capacity}.csv`, rows)
  }
  const downloadTemplate = () => {
    const csv = '\uFEFF' + TEMPLATE_HEADERS.join(',') + '\n'
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
    const a = document.createElement('a')
    a.href = url; a.download = 'olist_intelligence_订单风险评估模板.csv'; a.click()
    URL.revokeObjectURL(url)
  }
  const handleCsv = (file: File) => {
    const reader = new FileReader()
    reader.onload = async () => {
      try {
        const text = String(reader.result || '').replace(/^\uFEFF/, '').trim()
        const lines = text.split(/\r?\n/)
        if (lines.length < 2) throw new Error('CSV 至少需要表头与一行数据')
        const split = (line: string) => {
          const out: string[] = []; let cur = ''; let q = false
          for (let i = 0; i < line.length; i++) {
            const c = line[i]
            if (c === '"') { if (q && line[i + 1] === '"') { cur += '"'; i++ } else q = !q }
            else if (c === ',' && !q) { out.push(cur); cur = '' }
            else cur += c
          }
          out.push(cur); return out
        }
        const headers = split(lines[0])
        const rows = lines.slice(1).map(l => {
          const vals = split(l); const obj: Record<string, unknown> = {}
          headers.forEach((h, i) => { if (h) obj[h.trim()] = vals[i] })
          return obj
        })
        setImportError(null)
        setImportResult(await api.callbackImport(rows, modelVersion))
      } catch (e: any) { setImportError(e?.message || 'CSV 解析失败') }
    }
    reader.readAsText(file, 'utf-8')
  }

  return <div>
    <Space wrap style={{ marginBottom: 14 }}>
      <span className="filter-label">回放签收日期</span>
      <Select size="small" showSearch value={asOfDate} onChange={setAsOfDate} style={{ width: 230 }}
        options={dates.map(x => ({ label: `${x.delivery_date}（批次可回访 ${x.n_eligible_at_batch ?? x.n_eligible} / 签收 ${x.n_delivered}）`, value: x.delivery_date }))} />
      <span className="filter-label">每日回访容量</span>
      <InputNumber size="small" min={1} max={5000} value={capacity} onChange={v => setCapacity(Number(v) || 1)} style={{ width: 100 }} />
      <span className="filter-label">模型版本</span>
      <Select size="small" value={modelVersion} onChange={setModelVersion} style={{ width: 215 }} options={MODEL_OPTIONS} />
      <Button size="small" icon={<UploadOutlined />} onClick={() => { setImportOpen(true); setImportResult(null); setImportError(null) }}>标准 CSV 导入</Button>
      <Button size="small" icon={<DownloadOutlined />} onClick={exportList} disabled={!d}>导出回访名单</Button>
      <SourceTag type="历史验证" />
    </Space>

    {batch.loading && <Card loading />}
    {batch.error && <ErrorState message={batch.error} onRetry={batch.retry} />}
    {d && <>
      <Alert type="info" showIcon style={{ marginBottom: 14 }}
        message={`批次生成时点：${d.batch_generated_at} · ${d.date_basis}`}
        description={`${d.label_basis} · ${d.note}`} />
      <Row gutter={[12, 12]} className="metrics-row">
        <Col xs={12} sm={8} lg={4}><MetricCard title="今日模拟签收" value={num(d.kpi.n_delivered)} definition="当前签收日期与全局筛选范围内的有效送达订单数" /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="批次时点已评价" value={num(d.kpi.n_reviewed_at_batch ?? d.kpi.n_already_reviewed)} definition="截至签收日 23:59:59 批次生成时已提交评价的订单数" hint={`差评售后 ${num(d.kpi.n_after_sales)}`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="批次可回访" value={num(d.kpi.n_eligible)} definition="批次生成时仍未评价且有效送达，进入风险排序的候选订单" hint={`结果可观测率 ${pct(d.kpi.observability_rate_pct)}`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="高风险订单" value={num(d.kpi.n_high_risk)} definition={`风险分达到高风险阈值（${pct(d.high_threshold_pct)}）的候选订单`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="建议回访数量" value={num(d.kpi.n_suggested)} definition={`实际生成名单 = min(容量 ${num(d.kpi.capacity)}, 批次可回访数)`} hint={`名单可观测率 ${pct(d.kpi.list_observability_rate_pct)}`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="已有差评售后" value={num(d.kpi.n_after_sales)} definition="批次时点已可见差评，自动转入售后处理，不占用回访名额" /></Col>
      </Row>

      <ChartCard title="建议主动回访名单（按风险从高到低）" source="风险估计"
        definition="仅包含签收日 23:59:59 批次生成时仍未评价的订单；批次评价状态与结果可观测率单独报告，观察窗口内未评价订单的最终差评留空而非默认为 0。导出 CSV 与当前日期、容量、筛选条件一致。"
        rows={d.callback_list as any} csvName={`olist_intelligence_回访名单_${d.as_of_date}.csv`} style={{ marginTop: 4 }}>
        <Table size="small" rowKey="order_id" pagination={{ pageSize: 10 }} dataSource={d.callback_list}
          columns={[
            { title: '优先级', dataIndex: 'priority', width: 64, align: 'right' },
            { title: '订单编号', dataIndex: 'order_id', render: (v: string) => <span className="mono">{v.slice(0, 12)}…</span> },
            { title: '风险评分', dataIndex: 'risk_score', align: 'right', sorter: (a, b) => a.risk_score - b.risk_score,
              render: (v: number) => <strong style={{ color: CHART_COLORS.danger }}>{pct(v * 100)}</strong> },
            { title: '风险等级', dataIndex: 'risk_level', align: 'center', render: levelTag },
            { title: '分位', dataIndex: 'risk_percentile', align: 'right', render: (v: number) => `P${Math.round(v * 100)}` },
            { title: '延迟天数', dataIndex: 'delay_days', align: 'right', render: (v: number | null) => v === null ? '—' : `${v} 天` },
            { title: '主要风险因素', dataIndex: 'main_risk_factor' },
            { title: '建议动作', dataIndex: 'suggested_action', ellipsis: true },
            { title: '最终差评', dataIndex: 'actual_negative', align: 'center',
              render: (v: number | null) => v === null ? <Tag>未观测</Tag> : (v === 1 ? '是' : '否') },
          ]} />
      </ChartCard>

      <ChartCard title="已有差评售后处理名单（批次生成时已可见差评）" source="历史实测" style={{ marginTop: 14 }}
        definition="根据批次生成时点（签收日 23:59:59）已经可见的评价生成，不提前使用之后更新的评价；不占用主动回访名额。"
        rows={d.after_sales_list as any} csvName={`olist_intelligence_售后名单_${d.as_of_date}.csv`}>
        {d.after_sales_list.length === 0 ? <div className="muted-note">当日无批次时点已可见的差评订单。</div> :
          <Table size="small" rowKey="order_id" pagination={{ pageSize: 8 }} dataSource={d.after_sales_list}
            columns={[
              { title: '订单编号', dataIndex: 'order_id', render: (v: string) => <span className="mono">{v.slice(0, 12)}…</span> },
              { title: '批次时点可见评分', dataIndex: 'visible_review_score_at_batch', align: 'right' },
              { title: '延迟天数', dataIndex: 'delay_days', align: 'right', render: (v: number | null) => v === null ? '—' : `${v} 天` },
              { title: '品类', dataIndex: 'category' },
              { title: '处理方式', dataIndex: 'action' },
            ]} />}
      </ChartCard>
    </>}

    <Modal open={importOpen} onCancel={() => setImportOpen(false)} footer={null} title="标准模板 CSV 批量导入与逐行校验" width={820}>
      <Space direction="vertical" size={10} style={{ width: '100%' }}>
        <Alert type="info" showIcon message="模板包含 14 个业务输入字段；逐行检查字段类型、时间合法性与评分/评论字段禁入，非法行不影响其他行计算。"
          description="标准表头：item_price, freight_value, item_n, weight_kg, seller_count, category, customer_state, seller_state, payment_installments, order_purchase_timestamp, order_approved_at, order_delivered_carrier_date, order_estimated_delivery_date, order_delivered_customer_date" />
        <Button size="small" icon={<DownloadOutlined />} onClick={downloadTemplate}>下载标准模板（仅表头）</Button>
        <Upload accept=".csv,text/csv" showUploadList={false} beforeUpload={file => { handleCsv(file); return false }}>
          <Button icon={<UploadOutlined />}>选择 CSV 文件并校验</Button>
        </Upload>
        {importError && <Alert type="error" showIcon message={importError} />}
        {importResult && <>
          <Alert type={importResult.n_invalid ? 'warning' : 'success'} showIcon
            message={`共 ${importResult.n_total} 行：有效 ${importResult.n_valid} 行，无效 ${importResult.n_invalid} 行 · 模型 V${importResult.model_version}`} />
          <Table size="small" rowKey="row" pagination={{ pageSize: 8 }} dataSource={importResult.rows}
            columns={[
              { title: '行号', dataIndex: 'row', width: 60 },
              { title: '状态', dataIndex: 'valid', render: (v: boolean) => <Tag color={v ? 'green' : 'red'}>{v ? '有效' : '无效'}</Tag> },
              { title: '风险评分', dataIndex: 'risk_probability', render: (v?: number) => v === undefined ? '—' : pct(v * 100) },
              { title: '风险等级', dataIndex: 'risk_level', render: (v?: string) => v ? levelTag(v) : '—' },
              { title: '主要风险因素', dataIndex: 'main_risk_factor', render: (v?: string) => v || '—' },
              { title: '错误原因', dataIndex: 'error', render: (v?: string) => <span style={{ color: CHART_COLORS.danger }}>{v || '—'}</span> },
            ]} />
        </>}
      </Space>
    </Modal>
  </div>
}

function TabBatch({ filters, meta }: { filters: Filters; meta?: MetaFilters }) {
  const filterKey = JSON.stringify(filters)
  const dates = useResource(() => api.callbackDates(filters), [filterKey])
  if (dates.loading) return <Card loading />
  if (dates.error) return <ErrorState message={dates.error} onRetry={dates.retry} />
  return <BatchBody filters={filters} dates={dates.data?.dates || []} meta={meta} />
}

function TabHistory({ filters }: { filters: Filters }) {
  const [capacity, setCapacity] = useState(100)
  const [coverMetric, setCoverMetric] = useState('precision_pct')
  const [modelVersion, setModelVersion] = useState('v1.2')
  const filterKey = JSON.stringify(filters)
  const h = useResource(() => api.historyValidation(filters, capacity, 42, modelVersion), [filterKey, capacity, modelVersion])
  const d: HistoryValidation | null = h.data

  const strategyOption = useMemo(() => {
    const rows = d?.strategies || []
    return {
      animation: false,
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { data: ['Precision@K', 'Recall@K', 'Lift@K'], top: 0, textStyle: { fontSize: 11, color: CHART_COLORS.muted } },
      grid: { left: 46, right: 46, top: 34, bottom: 64 },
      xAxis: { type: 'category', data: rows.map(r => STRATEGY_LABELS[r.strategy] || r.strategy),
        axisLabel: { rotate: 20, fontSize: 10, color: CHART_COLORS.muted } },
      yAxis: [
        { type: 'value', name: '%', axisLabel: { fontSize: 10, color: CHART_COLORS.muted }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
        { type: 'value', name: 'Lift', axisLabel: { fontSize: 10, color: CHART_COLORS.muted }, splitLine: { show: false } },
      ],
      series: [
        { name: 'Precision@K', type: 'bar', data: rows.map(r => r.precision_at_k_pct), itemStyle: { color: CHART_COLORS.primary }, barMaxWidth: 22 },
        { name: 'Recall@K', type: 'bar', data: rows.map(r => r.recall_at_k_pct), itemStyle: { color: '#7FA3F5' }, barMaxWidth: 22 },
        { name: 'Lift@K', type: 'line', yAxisIndex: 1, data: rows.map(r => r.lift_at_k), symbol: 'circle', symbolSize: 7,
          lineStyle: { color: CHART_COLORS.danger, width: 2 }, itemStyle: { color: CHART_COLORS.danger } },
      ],
    }
  }, [d])

  const calOption = useMemo(() => {
    const rows = d?.calibration || []
    return {
      animation: false,
      tooltip: { trigger: 'axis' },
      legend: { data: ['预测平均风险', '实际差评率', '理想校准'], top: 0, textStyle: { fontSize: 11, color: CHART_COLORS.muted } },
      grid: { left: 46, right: 20, top: 34, bottom: 28 },
      xAxis: { type: 'value', name: '十分位', min: 0, max: 10, axisLabel: { fontSize: 10, color: CHART_COLORS.muted }, splitLine: { show: false } },
      yAxis: { type: 'value', axisLabel: { formatter: '{value}%', fontSize: 10, color: CHART_COLORS.muted }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
      series: [
        { name: '预测平均风险', type: 'line', data: rows.map((r, i) => [i + 1, r.predicted_mean_pct]), symbol: 'circle', symbolSize: 6, lineStyle: { color: CHART_COLORS.primary, width: 2 } },
        { name: '实际差评率', type: 'line', data: rows.map((r, i) => [i + 1, r.observed_negative_pct]), symbol: 'circle', symbolSize: 6, lineStyle: { color: CHART_COLORS.danger, width: 2 } },
        { name: '理想校准', type: 'line', data: [[1, rows[0]?.predicted_mean_pct || 0], [10, rows[9]?.predicted_mean_pct || 0]],
          lineStyle: { color: CHART_COLORS.muted, type: 'dashed' }, symbol: 'none' },
      ],
    }
  }, [d])

  const coverageOption = useMemo(() => {
    const rows = d?.coverage_curve || []
    const strategies = ['model_risk', 'delay_priority', 'duration_priority', 'random']
    const colors: Record<string, string> = {
      model_risk: CHART_COLORS.primary, delay_priority: CHART_COLORS.warn,
      duration_priority: CHART_COLORS.ok, random: CHART_COLORS.muted,
    }
    return {
      animation: false,
      tooltip: { trigger: 'axis', valueFormatter: (v: any) => v === null || v === undefined ? '—' : v + '%' },
      legend: { data: strategies.map(s => STRATEGY_LABELS[s]), top: 0, textStyle: { fontSize: 10, color: CHART_COLORS.muted } },
      grid: { left: 46, right: 20, top: 34, bottom: 28 },
      xAxis: { type: 'value', name: '每日容量', axisLabel: { fontSize: 10, color: CHART_COLORS.muted }, splitLine: { show: false } },
      yAxis: { type: 'value', axisLabel: { formatter: '{value}%', fontSize: 10, color: CHART_COLORS.muted }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
      series: strategies.map(s => ({
        name: STRATEGY_LABELS[s], type: 'line', smooth: false, symbol: 'circle', symbolSize: 5,
        lineStyle: { color: colors[s], width: s === 'model_risk' ? 2.5 : 1.6 },
        data: rows.map(r => [r.capacity_per_day, r[s]?.[coverMetric] ?? null]),
      })),
    }
  }, [d, coverMetric])

  return <div>
    <Space wrap style={{ marginBottom: 14 }}>
      <span className="filter-label">每日回访容量 K</span>
      <InputNumber size="small" min={1} max={500} value={capacity} onChange={v => setCapacity(Number(v) || 1)} style={{ width: 90 }} />
      <span className="filter-label">验证版本</span>
      <Select size="small" value={modelVersion} onChange={setModelVersion} style={{ width: 210 }}
        options={[{ label: 'V1.2 严格时间回放（推荐）', value: 'v1.2' }, { label: 'V1.1 历史口径', value: 'v1.1' }]} />
      <Tooltip title="按签收日 23:59:59 批次回放；全局筛选条件已继承，比较在同一候选池与同一容量下进行">
        <InfoCircleOutlined className="info-icon" />
      </Tooltip>
      <SourceTag type="历史验证" />
      {d && d.strategies.length > 0 && <Button size="small" icon={<DownloadOutlined />}
        onClick={() => downloadCsv('olist_intelligence_策略对比.csv', d.strategies as any)}>导出策略对比</Button>}
    </Space>
    {h.loading && <Card loading />}
    {h.error && <ErrorState message={h.error} onRetry={h.retry} />}
    {d && <>
      {d.business_conclusion && <Alert type="success" showIcon style={{ marginBottom: 14 }}
        message="经营结论（当前筛选结果动态计算）" description={d.business_conclusion} />}
      <Alert type={d.data_status === 'ok' ? 'info' : 'warning'} showIcon style={{ marginBottom: 14 }}
        message={`候选池 ${num(d.n_candidates)} 笔，其中结果可观测 ${num(d.n_labeled)} 笔（结果可观测率 ${pct(d.observability_rate_pct)}）· ${d.date_basis} · ${d.label_basis}`}
        description={`${d.data_status_note} ${d.scope_note || ''} ${d.note}`} />
      {d.strategies.length === 0 && <Card size="small" className="chart-card">
        <div className="muted-note">当前筛选范围内没有符合条件的主动回访候选订单，无法生成策略名单与模型评估指标。</div>
      </Card>}
      {d.strategies.length > 0 && <ChartCard title="四套策略同容量比较" source="历史验证"
        definition="Precision@K = 回访名单中已观测评价里差评的比例；Recall@K = 名单覆盖的观测差评占全部观测差评的比例；Lift@K = Precision@K / 候选池基础差评率。同时报告候选池与入选名单各自的结果可观测率，未评价订单不默认标为好评。"
        rows={d.strategies as any} csvName="olist_intelligence_策略明细.csv">
        <ReactECharts option={strategyOption} style={{ height: 260 }} notMerge />
        <Table size="small" rowKey="strategy" pagination={false} dataSource={d.strategies as StrategyMetric[]}
          style={{ marginTop: 8 }}
          columns={[
            { title: '策略', dataIndex: 'strategy', render: (v: string) => STRATEGY_LABELS[v] || v },
            { title: '名单数', dataIndex: 'n_selected', align: 'right', render: (v: number) => num(v) },
            { title: '名单可观测率', dataIndex: 'list_observability_rate_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: '未观测数', dataIndex: 'n_list_unobserved', align: 'right', render: (v: number) => num(v) },
            { title: '命中差评', dataIndex: 'observed_negatives_in_list', align: 'right', render: (v: number) => num(v) },
            { title: 'Precision@K', dataIndex: 'precision_at_k_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: 'Recall@K', dataIndex: 'recall_at_k_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: 'Lift@K', dataIndex: 'lift_at_k', align: 'right', render: (v: number | null) => v === null ? '—' : `${v}×` },
          ]} />
      </ChartCard>}

      <Row gutter={[16, 16]} style={{ marginTop: 16 }}>
        <Col xs={24} lg={12}>
          <ChartCard title="模型区分与校准表现" source="历史验证"
            definition="AUC / PR-AUC / Brier Score 在计算层由真实标签实时计算；概率校准尚未通过时间外验证，优先使用排序与分位。"
            rows={d.model_metrics as any} csvName="olist_intelligence_模型评估.csv">
            <Table size="small" rowKey="model" pagination={false} dataSource={d.model_metrics}
              columns={[
                { title: '模型', dataIndex: 'model' },
                { title: '样本', dataIndex: 'n', align: 'right', render: (v: number) => num(v) },
                { title: 'AUC', dataIndex: 'auc', align: 'right', render: (v: number | null) => v === null ? '—' : v.toFixed(4) },
                { title: 'PR-AUC', dataIndex: 'pr_auc', align: 'right', render: (v: number | null) => v === null ? '—' : v.toFixed(4) },
                { title: 'Brier', dataIndex: 'brier', align: 'right', render: (v: number | null) => v === null ? '—' : v.toFixed(4) },
              ]} />
          </ChartCard>
        </Col>
        <Col xs={24} lg={12}>
          <ChartCard title={`校准曲线（${modelVersion === 'v1.2' ? 'V1.2' : 'V1.1'} 十分位）`} source="历史验证"
            definition="横轴为风险十分位序号，纵轴为预测平均风险与实际差评率；两线偏离说明绝对概率仍需谨慎使用；单一类别或无标签时不绘制。"
            rows={d.calibration as any} csvName="olist_intelligence_校准曲线.csv">
            {d.calibration.length ? <ReactECharts option={calOption} style={{ height: 230 }} notMerge />
              : <div className="muted-note">当前评价标签不足，无法绘制校准曲线。</div>}
          </ChartCard>
        </Col>
      </Row>

      {d.strategies.length > 0 && <ChartCard title="Top K 资源覆盖曲线" source="历史验证" style={{ marginTop: 16 }}
        definition="不同每日回访容量下各策略的 Precision 或 Recall 变化；全部按每日签收批次计算。"
        rows={d.coverage_curve as any} csvName="olist_intelligence_TopK覆盖曲线.csv"
        extra={<Radio.Group size="small" value={coverMetric} onChange={e => setCoverMetric(e.target.value)}
          options={[{ label: 'Precision', value: 'precision_pct' }, { label: 'Recall', value: 'recall_pct' }]} optionType="button" />}>
        <ReactECharts option={coverageOption} style={{ height: 250 }} notMerge />
      </ChartCard>}
    </>}
  </div>
}

const TIER_LABELS: Record<string, { label: string; color: string }> = {
  watch: { label: '关注', color: 'blue' },
  medium: { label: '中风险', color: 'orange' },
  high: { label: '高风险', color: 'red' },
  urgent: { label: '紧急', color: 'magenta' },
}

export function Orders({ filters, meta }: { filters: Filters; meta?: MetaFilters }) {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') || 'single'
  const setTab = (t: string) => {
    const next = new URLSearchParams(params)
    next.set('tab', t)
    setParams(next)
  }
  const items = [
    { key: 'single', label: '单笔风险评估' },
    { key: 'batch', label: '批量风险识别' },
    { key: 'history', label: '历史效果验证' },
    { key: 'overdue', label: '逾期订单预警' },
  ]
  return <div>
    <div className="page-head">
      <div className="page-title-row">
        <div>
          <h1 className="page-title">订单风险与客户干预</h1>
          <div className="page-desc">根据订单履约状态、消费者评价状态与可用资源，判断优先处理对象与行动 · 全部随全局筛选实时更新</div>
        </div>
      </div>
      <div className="tabs-line">
        {items.map(it => <button key={it.key} className={`tab-btn ${tab === it.key ? 'active' : ''}`} onClick={() => setTab(it.key)}>{it.label}</button>)}
      </div>
    </div>
    {tab === 'single' && <TabSingle meta={meta} />}
    {tab === 'batch' && <TabBatch filters={filters} meta={meta} />}
    {tab === 'history' && <TabHistory filters={filters} />}
    {tab === 'overdue' && <TabOverdue filters={filters} />}
  </div>
}

