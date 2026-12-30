import React, { useMemo, useState } from 'react'
import {
  Alert, Button, Card, Col, Descriptions, Divider, Drawer, Empty, Modal, Row, Select,
  Space, Table, Tag, Tooltip, message,
} from 'antd'
import {
  BarChartOutlined, CopyOutlined, DeleteOutlined, DownloadOutlined, EyeOutlined,
  FilePdfOutlined, FileTextOutlined, ReloadOutlined, SafetyCertificateOutlined,
  SwapOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import { api, getActiveDataset } from '../api'
import type { Filters } from '../types'
import { ErrorState, SourceTag, useResource } from '../components'

const TEMPLATE_ICONS: Record<string, React.ReactNode> = {
  executive_summary: <FileTextOutlined />,
  business_diagnostics: <BarChartOutlined />,
  seller_governance: <SafetyCertificateOutlined />,
  strategy_comparison: <SwapOutlined />,
}

function SnapshotChart({ chart }: { chart: any }) {
  const rows = chart?.rows || []
  const series = chart?.series || []
  if (!rows.length) return <Empty description="当前周期无足够数据绘制图表" image={Empty.PRESENTED_IMAGE_SIMPLE} />
  const W = 560, H = 150, P = 26
  const vals = rows.flatMap((r: any) => series.map((s: any) => Number(r[s.key])).filter((v: number) => Number.isFinite(v)))
  const max = Math.max(1, ...vals)
  const xAt = (i: number) => P + (i + 0.5) * (W - 2 * P) / rows.length
  const yAt = (v: number) => H - P - (Number(v) / max) * (H - 2 * P)
  return <div style={{ textAlign: 'center' }}>
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: '100%', maxWidth: 620, height: 165 }}>
      <line x1={P} y1={H - P} x2={W - P} y2={H - P} stroke="#CBD5E1" />
      <line x1={P} y1={P} x2={P} y2={H - P} stroke="#CBD5E1" />
      {series.map((s: any, si: number) => chart.type === 'line'
        ? <polyline key={s.key} fill="none" stroke={['#2454D7', '#DC2626', '#0D9488'][si % 3]} strokeWidth={2}
            points={rows.map((r: any, i: number) => `${xAt(i)},${yAt(r[s.key] ?? 0)}`).join(' ')} />
        : rows.map((r: any, i: number) => {
            const bw = (W - 2 * P) / rows.length / (series.length + 1)
            const x = xAt(i) - bw * series.length / 2 + si * bw
            const y = yAt(r[s.key] ?? 0)
            return <rect key={`${s.key}-${i}`} x={x} y={y} width={bw * 0.8} height={Math.max(0, H - P - y)}
              fill={['#2454D7', '#DC2626', '#0D9488'][si % 3]} />
          }))}
      {rows.map((r: any, i: number) => <text key={i} x={xAt(i)} y={H - 8} fontSize={9} fill="#64748B"
        textAnchor="middle">{String(r.label).slice(-7)}</text>)}
      {series.map((s: any, i: number) => <text key={s.key} x={P + i * 120} y={14} fontSize={10}
        fill={['#2454D7', '#DC2626', '#0D9488'][i % 3]}>{s.label}</text>)}
    </svg>
    <div style={{ fontSize: 11, color: '#64748B' }}>{chart.title}</div>
  </div>
}

function ReportPreview({ report }: { report: any }) {
  const charts = report?.chart_data_snapshot?.charts || []
  return <div>
    <Descriptions size="small" bordered column={3} style={{ marginBottom: 12 }}>
      <Descriptions.Item label="报告编号">{report?.report_id}</Descriptions.Item>
      <Descriptions.Item label="数据集与版本">{report?.dataset_id} · v{report?.dataset_version}</Descriptions.Item>
      <Descriptions.Item label="统计周期">{report?.reporting_period?.label}</Descriptions.Item>
      <Descriptions.Item label="业务截止时间">{report?.business_as_of || '—'}</Descriptions.Item>
      <Descriptions.Item label="生成时间">{report?.created_at}</Descriptions.Item>
      <Descriptions.Item label="模型版本">{report?.model_version}</Descriptions.Item>
    </Descriptions>
    <Alert type="info" showIcon style={{ marginBottom: 12 }}
      message="生成时快照"
      description={report?.source_of_truth + '；默认不含客户级敏感明细，因果声明=' + (report?.causal_claim_allowed ? '允许' : '不允许')} />
    {(report?.pages || []).map((page: any, pi: number) => <Card key={pi} size="small"
      title={page.title} extra={<span style={{ fontSize: 12, color: '#64748B' }}>{page.subtitle}</span>}
      style={{ marginBottom: 12, background: '#fff' }}>
      {(page.sections || []).map((sec: any, si: number) => <div key={si} style={{ marginBottom: 10 }}>
        {sec.heading && <Divider orientation="left" style={{ margin: '6px 0' }}>{sec.heading}</Divider>}
        {sec.type === 'kpi' && <Row gutter={[8, 8]}>
          {(sec.items || []).map((it: any, ii: number) => <Col span={4} key={ii}>
            <div style={{ border: '1px solid #E2E8F0', background: '#F8FAFC', borderRadius: 6, padding: '8px 10px' }}>
              <div style={{ fontSize: 11, color: '#64748B' }}>{it.label}</div>
              <div style={{ fontSize: 16, fontWeight: 600, color: '#0F172A' }}>{it.value}</div>
            </div>
          </Col>)}
        </Row>}
        {sec.type === 'text' && <div style={{ fontSize: 13, lineHeight: 1.7, color: '#1E293B' }}>{sec.body}</div>}
        {sec.type === 'table' && <Table size="small" pagination={false} rowKey={(_, i) => String(i)}
          dataSource={(sec.rows || []).map((r: any[]) => Object.fromEntries((sec.headers || []).map((h: string, j: number) => [h, r[j]])))}
          columns={(sec.headers || []).map((h: string) => ({ title: h, dataIndex: h, render: (v: any) => v ?? '—' }))} />}
        {sec.type === 'chart' && <SnapshotChart chart={charts[sec.index || 0]} />}
        {sec.type === 'boundary' && <Alert type="warning" showIcon message="数据与结论边界"
          description={<ul style={{ margin: 0, paddingInlineStart: 18 }}>{(sec.items || []).map((x: string, j: number) => <li key={j}>{x}</li>)}</ul>} />}
      </div>)}
    </Card>)}
  </div>
}

export function ReportCenter({ filters }: { filters: Filters }) {
  const catalog = useResource(() => api.reportCatalog('olist'), [])
  const scenarios = useResource(() => api.scenarios('olist'), [])
  const [type, setType] = useState('executive_summary')
  const [periodMode, setPeriodMode] = useState<'all' | 'month' | 'quarter' | 'custom'>('all')
  const [month, setMonth] = useState<string | undefined>()
  const [quarter, setQuarter] = useState<string | undefined>()
  const [customStart, setCustomStart] = useState<string | undefined>()
  const [customEnd, setCustomEnd] = useState<string | undefined>()
  const [scenarioIds, setScenarioIds] = useState<string[]>([])
  const [reportName, setReportName] = useState('')
  const [busy, setBusy] = useState(false)
  const [preview, setPreview] = useState<any>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [actionErr, setActionErr] = useState('')

  const templates = catalog.data?.templates || {}
  const months: string[] = useMemo(() => {
    const list: string[] = []
    for (let y = 2016; y <= 2018; y++) for (let m = 1; m <= 12; m++) list.push(`${y}-${String(m).padStart(2, '0')}`)
    return list
  }, [])
  const quarters = ['2016-Q4', '2017-Q1', '2017-Q2', '2017-Q3', '2017-Q4', '2018-Q1', '2018-Q2', '2018-Q3']
  const reload = () => { catalog.retry(); scenarios.retry() }

  const generate = async () => {
    setBusy(true); setActionErr('')
    try {
      await api.reportGenerate({
        report_type: type, report_name: reportName || undefined,
        period_mode: periodMode, month, quarter, start_month: customStart, end_month: customEnd,
        category: filters.category, customer_state: filters.customer_state, seller_state: filters.seller_state,
        scenario_ids: type === 'strategy_comparison' ? scenarioIds : [],
        dataset_id: getActiveDataset() || undefined,
      })
      message.success('报告已生成并固化快照')
      setReportName('')
      reload()
    } catch (e: any) { setActionErr(e.message || String(e)) } finally { setBusy(false) }
  }

  const act = async (fn: () => Promise<any>, okMsg: string) => {
    setActionErr('')
    try { await fn(); message.success(okMsg); reload() }
    catch (e: any) { setActionErr(e.message || String(e)) }
  }

  const openPreview = async (id: string) => {
    setActionErr('')
    try { const d = await api.reportDetail(id); setPreview(d); setDrawerOpen(true) }
    catch (e: any) { setActionErr(e.message || String(e)) }
  }

  return <div>
    <div className="page-head">
      <div className="page-title-row">
        <div><h1 className="page-title">报告中心</h1>
          <div className="page-desc">选择数据周期与已有方案，生成可直接用于经营会议的报告；全部数值由规则引擎动态计算并固化生成时快照</div></div>
        <Space><SourceTag type="历史实测" /><Button icon={<ReloadOutlined />} onClick={reload}>刷新</Button></Space>
      </div>
    </div>
    {catalog.error && <ErrorState message={catalog.error} onRetry={reload} />}
    {actionErr && <Alert type="error" showIcon message={actionErr} style={{ marginBottom: 12 }} />}

    <Card size="small" title="快速生成" style={{ marginBottom: 12 }}>
      <Row gutter={[12, 12]}>
        {Object.entries(templates).map(([key, t]: [string, any]) => <Col xs={24} sm={12} md={6} key={key}>
          <Card hoverable size="small" onClick={() => setType(key)}
            style={{ borderColor: type === key ? '#2454D7' : undefined, background: type === key ? '#EBF1FF' : undefined }}>
            <Space direction="vertical" size={4}>
              <Space>{TEMPLATE_ICONS[key]}<b>{t.title}</b></Space>
              <div style={{ fontSize: 12, color: '#64748B' }}>{t.pages} · {t.desc}</div>
            </Space>
          </Card>
        </Col>)}
      </Row>
      <Divider orientation="left" style={{ margin: '12px 0' }}>报告参数</Divider>
      <Space wrap size={10}>
        <span>统计周期</span>
        <Select value={periodMode} onChange={setPeriodMode} style={{ width: 130 }}
          options={[{ value: 'all', label: '全量历史数据' }, { value: 'month', label: '按月' },
            { value: 'quarter', label: '按季度' }, { value: 'custom', label: '自定义月份' }]} />
        {periodMode === 'month' && <Select allowClear showSearch placeholder="选择月份" value={month} onChange={setMonth}
          style={{ width: 130 }} options={months.map(m => ({ label: m, value: m }))} />}
        {periodMode === 'quarter' && <Select allowClear showSearch placeholder="选择季度" value={quarter} onChange={setQuarter}
          style={{ width: 130 }} options={quarters.map(q => ({ label: q, value: q }))} />}
        {periodMode === 'custom' && <Space size={6}>
          <Select allowClear showSearch placeholder="起始月" value={customStart} onChange={setCustomStart}
            style={{ width: 120 }} options={months.map(m => ({ label: m, value: m }))} />
          <span>至</span>
          <Select allowClear showSearch placeholder="结束月" value={customEnd} onChange={setCustomEnd}
            style={{ width: 120 }} options={months.map(m => ({ label: m, value: m }))} />
        </Space>}
        <span>报告名称</span>
        <input className="ant-input" style={{ width: 200 }} placeholder="留空使用模板名称" value={reportName}
          onChange={e => setReportName(e.target.value)} />
        {type === 'strategy_comparison' && <Select mode="multiple" placeholder="选择 2–4 套已保存方案"
          value={scenarioIds} onChange={setScenarioIds} style={{ width: 320 }}
          options={(scenarios.data?.scenarios || []).map((s: any) => ({ label: s.scenario_name, value: s.scenario_id }))} />}
        <Button type="primary" icon={<ThunderboltOutlined />} loading={busy} onClick={generate}>生成报告</Button>
      </Space>
      {(filters.category || filters.customer_state || filters.seller_state) && <div style={{ marginTop: 8 }}>
        <Tag color="blue">继承全局筛选：{[
          filters.category && `品类=${filters.category}`, filters.customer_state && `买家州=${filters.customer_state}`,
          filters.seller_state && `卖家州=${filters.seller_state}`].filter(Boolean).join(' · ')}</Tag>
      </div>}
    </Card>

    <Card size="small" title="最近生成的报告" extra={<span style={{ fontSize: 12, color: '#64748B' }}>报告快照不随活动数据集变化重算</span>}>
      <Table size="small" pagination={false} rowKey="report_id"
        dataSource={catalog.data?.recent_reports || []}
        columns={[
          { title: '报告名称', dataIndex: 'report_name' },
          { title: '模板', dataIndex: 'report_type', render: (v: string) => templates[v]?.title || v },
          { title: '数据版本', render: (_: any, r: any) => `${r.dataset_id} · v${r.dataset_version}` },
          { title: '统计周期', render: (_: any, r: any) => r.reporting_period?.label || '—' },
          { title: '生成时间', dataIndex: 'created_at' },
          { title: '状态', render: () => <Tag color="success">快照就绪</Tag> },
          { title: '操作', render: (_: any, r: any) => <Space size={4}>
            <Tooltip title="网页预览"><Button size="small" icon={<EyeOutlined />} onClick={() => openPreview(r.report_id)}>预览</Button></Tooltip>
            <Tooltip title="下载 PDF"><a href={api.reportDownloadUrl(r.report_id, 'pdf')} download><Button size="small" icon={<FilePdfOutlined />}>PDF</Button></a></Tooltip>
            <Tooltip title="下载 Excel"><a href={api.reportDownloadUrl(r.report_id, 'xlsx')} download><Button size="small" icon={<DownloadOutlined />}>Excel</Button></a></Tooltip>
            <Tooltip title="下载 CSV"><a href={api.reportDownloadUrl(r.report_id, 'csv')} download><Button size="small">CSV</Button></a></Tooltip>
            <Tooltip title="复制快照"><Button size="small" icon={<CopyOutlined />}
              onClick={() => act(() => api.reportCopy(r.report_id), '已复制报告快照')} /></Tooltip>
            <Tooltip title="用当前活动数据集重新生成（保留旧版）"><Button size="small" icon={<ReloadOutlined />}
              onClick={() => act(() => api.reportRegenerate(r.report_id), '已生成新版本，旧报告保留')} /></Tooltip>
            <Tooltip title="删除"><Button size="small" danger icon={<DeleteOutlined />}
              onClick={() => Modal.confirm({ title: '删除报告快照？', onOk: () => act(() => api.reportDelete(r.report_id), '已删除') })} /></Tooltip>
          </Space> },
        ]} />
    </Card>

    <Drawer title={preview?.report_name || '报告预览'} width={880} open={drawerOpen} onClose={() => setDrawerOpen(false)}>
      {preview && <div>
        <Space style={{ marginBottom: 10 }}>
          {['pdf', 'xlsx', 'csv', 'json'].map(fmt =>
            <a key={fmt} href={api.reportDownloadUrl(preview.report_id, fmt)} download>
              <Button size="small" icon={<DownloadOutlined />}>{fmt.toUpperCase()}</Button></a>)}
        </Space>
        <ReportPreview report={preview} />
      </div>}
    </Drawer>
  </div>
}

