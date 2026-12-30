import React, { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Modal, Space, Table, Tag, Tooltip, Empty, Spin } from 'antd'
import { DownloadOutlined, InfoCircleOutlined, ReloadOutlined, TableOutlined } from '@ant-design/icons'
import { downloadCsv } from './api'

export type SourceType = '历史实测' | '历史验证' | '模拟订单' | '风险估计' | '情景模拟' | '规则预警' | '数据审计'

const sourceColors: Record<SourceType, string> = {
  历史实测: 'blue', 历史验证: 'geekblue', 模拟订单: 'purple', 风险估计: 'orange', 情景模拟: 'cyan',
  规则预警: 'volcano', 数据审计: 'default',
}

export function SourceTag({ type = '历史实测' }: { type?: SourceType }) {
  return <Tag color={sourceColors[type]} style={{ marginInlineEnd: 0, fontSize: 11 }}>{type}</Tag>
}

export function useResource<T>(loader: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)
  const retry = useCallback(() => setTick(t => t + 1), [])
  useEffect(() => {
    let alive = true
    setLoading(true)
    setError(null)
    // 筛选条件或请求变化后立即清除上一组结果，避免旧数据残留或被误导出
    setData(null)
    loader().then(d => { if (alive) setData(d) })
      .catch(e => { if (alive) { setData(null); setError(e?.message || '加载失败') } })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick])
  return { data, loading, error, retry }
}

export function ErrorState({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <Alert
      type="error"
      showIcon
      message="数据加载失败"
      description={<Space direction="vertical" size={8}>
        <span>{message}</span>
        <Button size="small" icon={<ReloadOutlined />} onClick={onRetry}>重新加载</Button>
      </Space>}
    />
  )
}

export function LowSampleNote({ n, threshold = 30 }: { n: number; threshold?: number }) {
  if (n >= threshold) return null
  return <Alert type="warning" showIcon style={{ marginBottom: 12 }}
    message={`当前分组只有 ${n} 笔有效订单，差评率波动较大，请谨慎比较，不要据此直接认定为高风险治理对象。`} />
}

export function MetricCard({ title, value, unit, definition, hint }: {
  title: string
  value: string
  unit?: string
  definition?: React.ReactNode
  hint?: string
}) {
  return (
    <Card size="small" className="metric-card" styles={{ body: { padding: '16px 18px' } }}>
      <div className="metric-title">
        <span>{title}</span>
        {definition && <Tooltip title={definition} styles={{ root: { maxWidth: 340 } }}>
          <InfoCircleOutlined className="info-icon" />
        </Tooltip>}
      </div>
      <div className="metric-value">{value}{unit && <span className="metric-unit">{unit}</span>}</div>
      {hint && <div className="metric-hint">{hint}</div>}
    </Card>
  )
}

export function ChartCard({ title, subtitle, source = '历史实测', definition, rows,
  csvName, onReset, extra, children, loading, error, onRetry, style }: {
  title: string
  subtitle?: string
  source?: SourceType
  definition?: React.ReactNode
  rows?: Record<string, unknown>[]
  csvName?: string
  onReset?: () => void
  extra?: React.ReactNode
  children: React.ReactNode
  loading?: boolean
  error?: string | null
  onRetry?: () => void
  style?: React.CSSProperties
}) {
  const [showData, setShowData] = useState(false)
  return (
    <Card size="small" className="chart-card" style={style} title={<Space size={8}><span className="card-title">{title}</span><SourceTag type={source} /></Space>}
      extra={<Space size={4}>
        {definition && <Tooltip title={definition} styles={{ root: { maxWidth: 340 } }}>
          <Button type="text" size="small" icon={<InfoCircleOutlined />} title="指标口径" />
        </Tooltip>}
        {rows && rows.length > 0 && !loading && !error && <Button type="text" size="small" icon={<TableOutlined />}
          onClick={() => setShowData(true)} title="查看原始汇总数据" />}
        {rows && rows.length > 0 && csvName && !loading && !error && <Button type="text" size="small" icon={<DownloadOutlined />}
          onClick={() => downloadCsv(csvName, rows)} title="下载 CSV" />}
        {onReset && <Button type="text" size="small" onClick={onReset}>重置选择</Button>}
        {extra}
      </Space>}
      styles={{ header: { borderBottom: '1px solid #E5EAF0', padding: '10px 16px', minHeight: 44 },
                  body: { padding: '14px 16px' } }}>
      {subtitle && <div className="card-subtitle">{subtitle}</div>}
      {loading ? <div className="loading-box"><Spin /></div>
        : error && onRetry ? <ErrorState message={error} onRetry={onRetry} />
        : children}
      <Modal open={showData} onCancel={() => setShowData(false)} footer={null} width={860}
        title={`${title} · 原始汇总数据`}>
        <Table size="small" rowKey={(_, i) => String(i)} dataSource={rows || []}
          pagination={{ pageSize: 12 }} scroll={{ x: 'max-content' }} />
      </Modal>
    </Card>
  )
}

export function EmptyScope({ status, onReset }: { status: string; onReset: () => void }) {
  const text = status === 'empty' ? '当前筛选范围内没有订单' :
    status === 'no_scored' ? '当前筛选范围内没有有效评价' :
    '当前筛选范围内没有达到 100 笔有效评分门槛的合格商家，经营指标仍可正常查看'
  return <Card size="small" className="empty-card">
    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={text}>
      <Button type="primary" onClick={onReset}>重置筛选</Button>
    </Empty>
  </Card>
}

export const CHART_COLORS = {
  primary: '#2454D7', danger: '#DC4545', warn: '#D97706', ok: '#138A63',
  muted: '#64748B', light: '#E5EAF0', text: '#172B4D',
}

