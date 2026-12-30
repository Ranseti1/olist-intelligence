import React, { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Alert, Button, Card, Col, Descriptions, Divider, Input, Modal, Popconfirm, Progress,
  Row, Select, Space, Spin, Statistic, Steps, Table, Tabs, Tag, Tooltip, Upload, message,
} from 'antd'
import {
  CheckCircleOutlined, CloudUploadOutlined, DatabaseOutlined, DownloadOutlined,
  HistoryOutlined, PlusOutlined, ReloadOutlined, SafetyCertificateOutlined,
  WarningOutlined, InfoCircleOutlined, ArrowRightOutlined,
} from '@ant-design/icons'
import { api, getSimulatedBusinessDate, num, pct, setActiveDataset, setSimulatedBusinessDate } from '../api'
import { useResource } from '../components'

type Dataset = {
  dataset_id: string; dataset_name: string; dataset_type: string; dataset_version: number
  schema_version: string; created_at: string; updated_at: string; data_cutoff: string | null
  source_type: string; quality_status: string; readonly: boolean; active_version: number
  versions: { version: number; created_at: string; note: string; combined_digest: string | null }[]
  imports: { import_id: string; imported_at: string; import_type: string; filename: string
    status: string; n_new: number; n_updated: number; n_duplicate: number; n_quarantine: number }[]
  logs: { at: string; action: string; detail: string }[]
}

type Preview = {
  import_id: string; import_type: string; filename: string; tables: string[]
  counts: { new: number; update: number; skip_duplicate: number; quarantine: number }
  issues: { level: string; table_name: string; row_no: number; record_key: string; rule: string; detail: string }[]
  issues_by_level: { blocking: number; warning: number; info: number }
  decisions: { table: string; decision: string; reason: string }[]
  decisions_total: number; quarantine_count: number
  preview: { before: Record<string, any>; after: Record<string, any>; delta: Record<string, any> }
}

const TYPE_LABEL: Record<string, string> = {
  full_init: '完整经营数据', new_orders: '新增订单', order_status_update: '订单状态更新',
  order_items: '商品明细增量', payments: '支付记录补充', reviews: '新增评价',
  sellers_products: '商品与商家数据', multi_table: '多表增量数据包',
}

const METRIC_ROWS: { key: string; label: string; fmt?: (v: any) => string }[] = [
  { key: 'n_orders', label: '有效送达订单', fmt: v => num(v) },
  { key: 'n_scored', label: '有评分订单', fmt: v => num(v) },
  { key: 'n_negative', label: '差评订单', fmt: v => num(v) },
  { key: 'negative_rate_pct', label: '差评率', fmt: v => pct(v) },
  { key: 'delayed_rate_pct', label: '延迟率', fmt: v => pct(v) },
  { key: 'pending_callback_orders', label: '待回访订单', fmt: v => num(v) },
]

export function DataManagement() {
  const navigate = useNavigate()
  const [messageApi, ctxHolder] = message.useMessage()
  const dsApi = useResource(() => api.dataDatasets(), [])
  const contractApi = useResource(() => api.dataContract(), [])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [tab, setTab] = useState('assets')
  const [createOpen, setCreateOpen] = useState(false)
  const [createType, setCreateType] = useState<'sandbox' | 'custom'>('sandbox')
  const [createName, setCreateName] = useState('')
  const [creating, setCreating] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [importStep, setImportStep] = useState(0)
  const [importType, setImportType] = useState('multi_table')
  const [cutoff, setCutoff] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [busy, setBusy] = useState(false)
  const [lastSuccess, setLastSuccess] = useState<{ version: number; importId: string } | null>(null)
  const [asOfDate, setAsOfDate] = useState<string>(getSimulatedBusinessDate() || '')

  const datasets: Dataset[] = dsApi.data?.datasets || []
  const activeId: string = dsApi.data?.active_dataset_id || 'demo'
  const current: Dataset | undefined = datasets.find(d => d.dataset_id === (selectedId || activeId)) || datasets[0]
  const metricsApi = useResource(() => current ? api.dataDatasetMetrics(current.dataset_id) : Promise.resolve({ metrics: null }), [current?.dataset_id])
  const qualityApi = useResource(() => current ? api.dataDatasetQuality(current.dataset_id) : Promise.resolve({ issues: [], total: 0, by_level: {} }), [current?.dataset_id])
  const lifecycleApi = useResource(() => current
    ? api.dataLifecycle(current.dataset_id, asOfDate || undefined)
    : Promise.resolve(null), [current?.dataset_id, asOfDate])

  const pickBusinessDate = (date: string) => {
    setAsOfDate(date)
    setSimulatedBusinessDate(date || null)
  }

  const reload = useCallback(async () => {
    await dsApi.retry()
  }, [dsApi.retry])

  useEffect(() => {
    if (datasets.length && !selectedId) setSelectedId(activeId)
  }, [datasets.length, activeId, selectedId])

  const switchDataset = async (id: string) => {
    if (id === activeId) return
    try {
      await api.dataActivateDataset(id)
      setActiveDataset(id)
      // 整页刷新，确保所有模块重新读取新数据集，禁止残留前序结果
      window.location.href = '/olist/data'
    } catch (e: any) {
      messageApi.error(e?.message || '切换数据集失败')
    }
  }

  const doCreate = async () => {
    setCreating(true)
    try {
      const res = await api.dataCreateDataset({
        dataset_name: createName.trim() || (createType === 'sandbox' ? '我的演示副本' : '我的经营数据'),
        dataset_type: createType,
      })
      setActiveDataset(res.dataset.dataset_id)
      setCreateOpen(false)
      setCreateName('')
      messageApi.success('已创建并切换到新数据集')
      window.location.href = '/olist/data'
    } catch (e: any) {
      messageApi.error(e?.message || '创建数据集失败')
    } finally {
      setCreating(false)
    }
  }

  const doRollback = async (version: number) => {
    if (!current) return
    try {
      await api.dataRollbackDataset(current.dataset_id, version)
      messageApi.success(`已回滚至 v${version}，经营指标已恢复`)
      await reload()
      metricsApi.retry()
      qualityApi.retry()
    } catch (e: any) {
      messageApi.error(e?.message || '回滚失败')
    }
  }

  const openImport = (type = 'multi_table') => {
    setImportType(type); setImportStep(0); setFile(null); setPreview(null); setCutoff(''); setImportOpen(true)
  }

  const doPreview = async () => {
    if (!current || !file) return
    setBusy(true)
    try {
      const form = new FormData()
      form.append('file', file)
      form.append('dataset_id', current.dataset_id)
      form.append('import_type', importType)
      if (cutoff) form.append('data_cutoff', cutoff)
      const res = await api.dataImportPreview(form)
      setPreview(res)
      setImportStep(1)
    } catch (e: any) {
      messageApi.error(e?.message || '导入预览失败')
    } finally {
      setBusy(false)
    }
  }

  const doConfirm = async () => {
    if (!current || !preview) return
    setBusy(true)
    try {
      const res = await api.dataImportConfirm(current.dataset_id, preview.import_id)
      setLastSuccess({ version: res.active_version, importId: preview.import_id })
      setImportOpen(false)
      setPreview(null); setFile(null)
      messageApi.success(`数据更新成功，已生成 v${res.active_version}`)
      await reload()
      metricsApi.retry()
      qualityApi.retry()
    } catch (e: any) {
      if (e?.status === 409) {
        messageApi.error(e?.message || '数据集已在预览期间发生更新，请重新生成导入预览')
        setImportOpen(false)
        setPreview(null); setFile(null)
        await reload()
      } else {
        messageApi.error(e?.message || '确认导入失败')
      }
    } finally {
      setBusy(false)
    }
  }

  const doCancel = async () => {
    if (!current || !preview) { setImportOpen(false); return }
    setBusy(true)
    try {
      await api.dataImportCancel(current.dataset_id, preview.import_id)
      messageApi.info('已取消本次导入，原数据未受影响')
    } catch { /* ignore */ }
    finally {
      setBusy(false); setPreview(null); setFile(null); setImportOpen(false)
    }
  }

  const contract = contractApi.data
  const assetRows = contract?.tables
    ? Object.entries(contract.tables).map(([key, spec]: [string, any]) => ({
        key, table: key, label: spec.label, fields: spec.fields.length,
        pk: spec.primary_key?.length ? spec.primary_key.join(' + ') : '内容哈希',
        update_rule: spec.update_rule, duplicate_rule: spec.duplicate_rule,
      }))
    : []
  const importRows = (current?.imports || []).slice().reverse().map((r: Dataset['imports'][number]) => ({ ...r, key: r.import_id }))
  const versionRows = (current?.versions || []).slice().reverse().map((v: Dataset['versions'][number]) => ({ ...v, key: v.version }))
  const qualityRows: any[] = (qualityApi.data?.issues || []).map((r: any, i: number) => ({ ...r, key: `${r.import_id}-${i}` }))
  const m = metricsApi.data?.metrics

  return <div className="page-head">
    {ctxHolder}
    <div className="page-title-row">
      <div>
        <h1 className="page-title">数据管理</h1>
        <div className="page-desc">管理经营数据、检查数据质量、预览更新影响并查看历史版本</div>
      </div>
      <Space>
        {current?.readonly && <Button icon={<PlusOutlined />} onClick={() => { setCreateType('sandbox'); setCreateOpen(true) }}>
          创建演示副本，体验数据更新
        </Button>}
        <Button type="primary" icon={<CloudUploadOutlined />} disabled={!current || current.readonly}
          onClick={() => openImport('multi_table')}>导入数据</Button>
      </Space>
    </div>

    {current?.readonly && <Alert type="info" showIcon style={{ marginBottom: 16 }}
      message="当前为只读历史演示数据"
      description="原始演示数据永不接受业务写入。点击「创建演示副本，体验数据更新」即可获得隔离副本，完整体验导入、质量检查、指标刷新与版本回滚。" />}

    <Card size="small" style={{ marginBottom: 16 }}>
      <Row gutter={16} align="middle">
        <Col flex="auto">
          <Space size={10} wrap>
            <span className="dm-label">当前数据集</span>
            <Select value={current?.dataset_id} onChange={switchDataset} style={{ minWidth: 240 }}
              options={datasets.map(d => ({ label: `${d.dataset_name}（${d.dataset_type === 'demo' ? '只读演示' : d.dataset_type === 'sandbox' ? '演示副本' : '自有数据'} · v${d.dataset_version}）`, value: d.dataset_id }))} />
            <Tag color={current?.readonly ? 'default' : 'blue'}>{current?.readonly ? '只读演示' : '可修改'}</Tag>
            <Tag>版本 v{current?.dataset_version}</Tag>
            {current?.data_cutoff && <Tag color="processing">业务截止 {current.data_cutoff}</Tag>}
            <Tag color={current?.quality_status === 'ok' ? 'success' : 'default'}>{current?.quality_status === 'ok' ? '数据正常' : current?.quality_status}</Tag>
          </Space>
        </Col>
        <Col>
          <Space>
            <Button icon={<PlusOutlined />} onClick={() => { setCreateType('custom'); setCreateOpen(true) }}>创建空白自有数据集</Button>
            <Button icon={<ReloadOutlined />} onClick={() => { reload(); metricsApi.retry(); qualityApi.retry() }}>刷新</Button>
          </Space>
        </Col>
      </Row>
      <Divider style={{ margin: '12px 0' }} />
      <Row gutter={16}>
        <Col xs={6}><Statistic title="标准数据表" value={9} suffix="张" /></Col>
        <Col xs={6}><Statistic title="有效送达订单" value={m?.n_orders ?? 0} formatter={v => num(Number(v))} /></Col>
        <Col xs={6}><Statistic title="最近成功更新" value={current?.imports?.length ? current.imports[current.imports.length - 1].imported_at.slice(0, 16) : '—'} /></Col>
        <Col xs={6}><Statistic title="数据状态" value={current?.readonly ? '只读演示' : `v${current?.dataset_version} 可更新`} /></Col>
      </Row>
    </Card>

    {lastSuccess && <Alert type="success" showIcon closable onClose={() => setLastSuccess(null)}
      style={{ marginBottom: 16 }}
      message={`数据更新成功（v${lastSuccess.version}，批次 ${lastSuccess.importId}）`}
      description="订单级事实表、经营指标与风险名单已按当前活动数据集重新计算。"
      action={<Space>
        <Button size="small" type="primary" icon={<ArrowRightOutlined />} onClick={() => navigate('/olist/workbench')}>查看最新经营工作台</Button>
        <Button size="small" onClick={() => setTab('imports')}>查看本次数据变化</Button>
      </Space>} />}

    <Card size="small" title="模拟经营时点 · 全生命周期订单监控" style={{ marginBottom: 16 }}
      extra={<Space size={6}>
        <span className="dm-label">业务评估日期</span>
        <Input type="date" size="small" value={asOfDate} onChange={e => pickBusinessDate(e.target.value)} style={{ width: 170 }} />
        <Button size="small" onClick={() => pickBusinessDate('')}>按数据最新事件时点</Button>
      </Space>}>
      <div className="dm-section-tip">由当前活动数据集的生命周期订单层按所选业务日期计算；不以本机当前日期覆盖历史回放时点。所选日期会同步为逾期预警页的默认快照日期。</div>
      <Row gutter={16} style={{ marginTop: 10 }}>
        <Col xs={4}><Statistic title="开放未签收订单" value={lifecycleApi.data?.n_open_orders ?? 0} formatter={v => num(Number(v))} /></Col>
        <Col xs={4}><Statistic title="逾期未签收" value={lifecycleApi.data?.n_overdue_unsigned ?? 0} formatter={v => num(Number(v))} /></Col>
        <Col xs={4}><Statistic title="未评价预警候选" value={lifecycleApi.data?.n_unreviewed_candidates ?? 0} formatter={v => num(Number(v))} /></Col>
        <Col xs={4}><Statistic title="当日预警名单" value={lifecycleApi.data?.n_alerted ?? 0} formatter={v => num(Number(v))} /></Col>
        <Col xs={4}><Statistic title="签收前差评售后" value={lifecycleApi.data?.n_after_sales ?? 0} formatter={v => num(Number(v))} /></Col>
        <Col xs={4}><Statistic title="评估时点" value={lifecycleApi.data?.as_of_date || '—'} valueStyle={{ fontSize: 16 }} /></Col>
      </Row>
      {lifecycleApi.data?.status === 'historical_replay_only' && <Alert type="info" showIcon style={{ marginTop: 10 }}
        message="只读历史演示基线：仅提供历史回放口径"
        description={lifecycleApi.data?.replay_scope_note} />}
      {(lifecycleApi.data?.demo_order_states?.length) ? <div style={{ marginTop: 10 }}>
        <Space wrap size={6}>
          <span className="dm-label">模拟订单状态</span>
          {(lifecycleApi.data?.demo_order_states || []).map((r: any) =>
            <Tag key={r.order_id} color={r.alert_status === 'overdue_negative' ? 'red'
              : r.alert_status === 'delivered' ? 'green'
                : r.alert_status === 'overdue_unreviewed' ? 'orange' : 'blue'}>
              {r.order_id} · {r.alert_status} · 逾期 {r.overdue_days} 天
              {r.visible_review_score ? ` · 评分 ${r.visible_review_score}` : ''}
            </Tag>)}
        </Space>
      </div> : null}
      {(lifecycleApi.data?.alert_sample?.length || lifecycleApi.data?.after_sales_sample?.length) ? <div style={{ marginTop: 8 }}>
        <Space wrap size={6}>
          <span className="dm-label">当日预警示例</span>
          {(lifecycleApi.data?.alert_sample || []).slice(0, 5).map((r: any) =>
            <Tag key={r.order_id} color="orange">{r.order_id} · {r.risk_tier} · 逾期 {r.overdue_days} 天</Tag>)}
          {(lifecycleApi.data?.after_sales_sample || []).slice(0, 3).map((oid: string) =>
            <Tag key={oid} color="red">{oid} · 签收前差评 → 售后</Tag>)}
        </Space>
      </div> : null}
    </Card>

    <Tabs activeKey={tab} onChange={setTab} items={[
      { key: 'assets', label: '数据资产', children: <Card size="small">
        <div className="dm-section-tip">九表标准字段契约；所有导入均经字段检查、三级质量规则与关联完整性验证。</div>
        <Table size="small" pagination={false} dataSource={assetRows} columns={[
          { title: '数据表', dataIndex: 'label', render: (v, r) => <Space><b>{v}</b><code>{r.table}</code></Space> },
          { title: '主键 / 识别方式', dataIndex: 'pk' },
          { title: '字段数', dataIndex: 'fields', width: 80 },
          { title: '更新与去重规则', dataIndex: 'update_rule', ellipsis: true },
          { title: '操作', width: 210, render: (_, r) => <Space size={4}>
            <a href={api.dataTemplateUrl(r.table)} download><DownloadOutlined /> 模板</a>
            <Tooltip title="查看中文字段说明"><a onClick={() => messageApi.info(`${r.label}：${r.pk}；${r.duplicate_rule}`)}>说明</a></Tooltip>
            <Button type="link" size="small" disabled={current?.readonly} onClick={() => openImport(
              r.table === 'orders' ? 'new_orders' : r.table === 'order_reviews' ? 'reviews'
                : r.table === 'order_payments' ? 'payments' : 'multi_table')}>更新</Button>
          </Space> },
        ]} />
      </Card> },
      { key: 'imports', label: `导入记录 (${importRows.length})`, children: <Card size="small">
        <Table size="small" pagination={false} dataSource={importRows} locale={{ emptyText: '暂无导入记录' }} columns={[
          { title: '批次', dataIndex: 'import_id' },
          { title: '时间', dataIndex: 'imported_at' },
          { title: '类型', dataIndex: 'import_type', render: v => TYPE_LABEL[v] || v },
          { title: '文件', dataIndex: 'filename', ellipsis: true },
          { title: '新增', dataIndex: 'n_new' },
          { title: '更新', dataIndex: 'n_updated' },
          { title: '重复跳过', dataIndex: 'n_duplicate' },
          { title: '异常隔离', dataIndex: 'n_quarantine' },
          { title: '状态', dataIndex: 'status', render: v => <Tag color={v === 'committed' ? 'success' : 'default'}>{v === 'committed' ? '已提交' : v}</Tag> },
        ]} />
      </Card> },
      { key: 'quality', label: `数据质量 (${qualityApi.data?.total ?? 0})`, children: <Card size="small">
        <Space style={{ marginBottom: 12 }}>
          <Tag color="error">阻断 {qualityApi.data?.by_level?.blocking ?? 0}</Tag>
          <Tag color="warning">警告 {qualityApi.data?.by_level?.warning ?? 0}</Tag>
          <Tag color="blue">信息 {qualityApi.data?.by_level?.info ?? 0}</Tag>
        </Space>
        <Table size="small" dataSource={qualityRows} pagination={{ pageSize: 10 }} locale={{ emptyText: '暂无质量问题记录' }} columns={[
          { title: '级别', dataIndex: 'level', width: 90, render: v => <Tag color={v === 'blocking' ? 'error' : v === 'warning' ? 'warning' : 'blue'}>{v === 'blocking' ? '阻断' : v === 'warning' ? '警告' : '信息'}</Tag> },
          { title: '表', dataIndex: 'table_name' },
          { title: '行号', dataIndex: 'row_no' },
          { title: '规则', dataIndex: 'rule' },
          { title: '说明', dataIndex: 'detail', ellipsis: true },
        ]} />
      </Card> },
      { key: 'versions', label: `数据版本 (${versionRows.length})`, children: <Card size="small">
        <div className="dm-section-tip">每个版本对应独立数据文件与核心事实表内容校验值；回滚后经营分析立即切换到所选版本。</div>
        <Table size="small" pagination={false} dataSource={versionRows} columns={[
          { title: '版本', dataIndex: 'version', render: v => <Tag color={v === current?.active_version ? 'success' : 'default'}>v{v}{v === current?.active_version ? ' · 当前' : ''}</Tag> },
          { title: '创建时间', dataIndex: 'created_at' },
          { title: '说明', dataIndex: 'note' },
          { title: '内容校验值', dataIndex: 'combined_digest', render: v => v ? <code>{String(v).slice(0, 16)}…</code> : '演示基线' },
          { title: '操作', width: 110, render: (_, r) => current?.readonly ? null : <Popconfirm title={`确认回滚到 v${r.version}？`}
            onConfirm={() => doRollback(r.version)}><Button size="small" disabled={r.version === current?.active_version}>回滚</Button></Popconfirm> },
        ]} />
      </Card> },
      { key: 'models', label: '模型状态', children: <Card size="small">
        <Descriptions size="small" column={2} bordered items={[
          { key: '1', label: '风险预测模型', children: 'V1.0 / V1.1 / V1.2（默认 v1.2）· 冻结，不随增量导入自动重训' },
          { key: '2', label: '增量评分边界', children: '新增签收订单按模型适用条件计算风险；未签收订单仅进入逾期预警候选池' },
          { key: '4', label: '数据隔离', children: '原始演示库只读；sandbox / custom 数据集与演示库完全隔离' },
        ]} />
      </Card> },
    ]} />

    <Modal open={createOpen} title={createType === 'sandbox' ? '创建演示副本' : '创建空白自有数据集'}
      onCancel={() => setCreateOpen(false)} onOk={doCreate} confirmLoading={creating} okText="创建并切换">
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Alert type="info" showIcon message={createType === 'sandbox'
          ? '自动创建一份隔离的演示数据库副本与原表数据，可直接体验增量导入、指标变化与回滚；原始演示库保持不变。'
          : '创建不含历史订单的空白数据集，按标准模板导入自己的经营数据。'} />
        <div><div className="dm-label">数据集名称</div>
          <Input placeholder={createType === 'sandbox' ? '例如：面试演示副本' : '例如：我的店铺 2026 数据'}
            value={createName} onChange={e => setCreateName(e.target.value)} /></div>
      </Space>
    </Modal>

    <Modal open={importOpen} title="导入经营数据" width={860} footer={null} onCancel={doCancel}
      maskClosable={false}>
      <Steps current={importStep} size="small" style={{ marginBottom: 20 }} items={[
        { title: '选择导入内容' }, { title: '字段检查' }, { title: '质量报告' }, { title: '影响预览' },
      ]} />
      {importStep === 0 && <Space direction="vertical" size={14} style={{ width: '100%' }}>
        <Alert type="info" showIcon message={`目标数据集：${current?.dataset_name}（v${current?.dataset_version}）`}
          description="正式确认前原经营数据不会被修改；支持 UTF-8 / UTF-8 BOM CSV 与标准 ZIP 多表数据包。" />
        <Row gutter={12}>
          <Col span={12}><div className="dm-label">导入类型</div>
            <Select value={importType} onChange={setImportType} style={{ width: '100%' }}
              options={(contract?.import_types || []).map((t: any) => ({ label: t.label, value: t.id }))} /></Col>
          <Col span={12}><div className="dm-label">业务截止时间（可选，用于历史回放）</div>
            <Input placeholder="YYYY-MM-DD，例如 2018-08-31" value={cutoff} onChange={e => setCutoff(e.target.value)} /></Col>
        </Row>
        <div><div className="dm-label">标准模板下载</div>
          <Space wrap size={6}>
            {(contract?.import_types?.find((t: any) => t.id === importType)?.tables || []).map((t: string) =>
              <Button key={t} size="small" href={api.dataTemplateUrl(t)}><DownloadOutlined /> {contract?.tables?.[t]?.label || t}</Button>)}
          </Space>
        </div>
        <Upload.Dragger accept=".csv,.zip" maxCount={1} fileList={file ? [{ uid: '1', name: file.name, status: 'done' }] : []}
          beforeUpload={f => { setFile(f as unknown as File); return false }}
          onRemove={() => setFile(null)}>
          <p className="ant-upload-drag-icon"><CloudUploadOutlined /></p>
          <p className="ant-upload-text">点击或拖入 CSV / ZIP 数据包</p>
          <p className="ant-upload-hint">字段别名自动识别，未知字段会提示并记录，不做任意企业表猜测</p>
        </Upload.Dragger>
        <Space style={{ justifyContent: 'flex-end', width: '100%' }}>
          <Button onClick={doCancel}>取消</Button>
          <Button type="primary" disabled={!file || busy} loading={busy} onClick={doPreview}>开始字段检查与影响预览</Button>
        </Space>
      </Space>}

      {preview && importStep >= 1 && <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Alert type={preview.issues_by_level.blocking > 0 ? 'warning' : 'success'} showIcon
          message={`${preview.filename} · 识别 ${preview.tables.length} 张标准表`}
          description={`新增 ${preview.counts.new} 条、更新 ${preview.counts.update} 条、重复跳过 ${preview.counts.skip_duplicate} 条、异常隔离 ${preview.counts.quarantine} 条`} />
        <Card size="small" title="字段检查结果">
          <Table size="small" pagination={false} dataSource={preview.tables.map(t => ({ key: t, table: t, label: contract?.tables?.[t]?.label || t, pk: contract?.tables?.[t]?.primary_key?.join(' + ') || '内容哈希' }))}
            columns={[{ title: '数据表', dataIndex: 'label' }, { title: '标准表名', dataIndex: 'table' }, { title: '识别键', dataIndex: 'pk' }]} />
        </Card>
        <Card size="small" title={<Space><WarningOutlined /> 数据质量结果
          <Tag color="error">阻断 {preview.issues_by_level.blocking}</Tag>
          <Tag color="warning">警告 {preview.issues_by_level.warning}</Tag>
          <Tag color="blue">信息 {preview.issues_by_level.info}</Tag></Space>}
          extra={preview.quarantine_count > 0 && <a href={api.dataQuarantineUrl(current!.dataset_id, preview.import_id)} download>
            <DownloadOutlined /> 下载异常明细（{preview.quarantine_count}）</a>}>
          <Table size="small" pagination={{ pageSize: 5 }} dataSource={preview.issues.slice(0, 50).map((r, i) => ({ ...r, key: i }))}
            locale={{ emptyText: '未发现数据质量问题' }}
            columns={[{ title: '级别', dataIndex: 'level', width: 80, render: v => <Tag color={v === 'blocking' ? 'error' : v === 'warning' ? 'warning' : 'blue'}>{v}</Tag> },
              { title: '表', dataIndex: 'table_name' }, { title: '行号', dataIndex: 'row_no' },
              { title: '规则', dataIndex: 'rule' }, { title: '说明', dataIndex: 'detail', ellipsis: true }]} />
        </Card>
        <Card size="small" title={<Space><CheckCircleOutlined /> 更新前后经营指标预览</Space>}>
          <Table size="small" pagination={false} dataSource={METRIC_ROWS.map(r => ({
            key: r.key, label: r.label,
            before: r.fmt ? r.fmt(preview.preview.before[r.key]) : String(preview.preview.before[r.key]),
            after: r.fmt ? r.fmt(preview.preview.after[r.key]) : String(preview.preview.after[r.key]),
            delta: preview.preview.delta[r.key],
          }))} columns={[
            { title: '指标', dataIndex: 'label' }, { title: '更新前', dataIndex: 'before' },
            { title: '更新后', dataIndex: 'after' },
            { title: '变化', dataIndex: 'delta', render: (v, r) => v === undefined || v === null ? '—' :
              <span style={{ color: r.key.includes('rate') ? '#2454D7' : '#334155' }}>
                {typeof v === 'number' ? (v > 0 ? `+${v}` : String(v)) : String(v)}</span> },
          ]} />
        </Card>
        <Space style={{ justifyContent: 'flex-end', width: '100%' }}>
          <Button onClick={doCancel} disabled={busy}>取消本次更新</Button>
          <Button type="primary" icon={<CheckCircleOutlined />} loading={busy}
            disabled={preview.issues_by_level.blocking > 0 && preview.counts.new + preview.counts.update === 0}
            onClick={doConfirm}>确认导入并刷新指标</Button>
        </Space>
      </Space>}
    </Modal>
  </div>
}
