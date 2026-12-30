import React, { useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Card, Checkbox, Col, Descriptions, Divider, Input, InputNumber,
  Modal, Row, Select, Space, Table, Tag, Tooltip,
} from 'antd'
import {
  CheckOutlined, CopyOutlined, DeleteOutlined, DownloadOutlined, ExperimentOutlined,
  PlayCircleOutlined, ReloadOutlined, SaveOutlined, SwapOutlined,
} from '@ant-design/icons'
import { api, downloadPostCsv, getSimulatedBusinessDate } from '../api'
import { ErrorState, MetricCard, SourceTag, useResource } from '../components'

const fmt = (v: any, d = 2) => v === null || v === undefined ? '—' : Number(v).toFixed(d)
const pctText = (v: any, d = 2) => v === null || v === undefined ? '暂无有效样本' : `${Number(v).toFixed(d)}%`

const SCENARIOS = [
  { type: 'callback_allocation', title: '客服回访资源分配', desc: '今天只能回访 50 单，应该优先联系谁？',
    tag: '复用 P3.4 / P3.6', icon: <ExperimentOutlined /> },
  { type: 'overdue_disposition', title: '逾期订单处置', desc: '如何减少重复联系并覆盖更多风险单？',
    tag: '复用 P3.6', icon: <SwapOutlined /> },
  { type: 'seller_investigation', title: '商家调查资源分配', desc: '本月只能调查 20 家，应该优先调查谁？',
    tag: '复用 P4.1', icon: <CheckOutlined /> },
  { type: 'delivery_promise_recompute', title: '配送承诺情景分析', desc: '调整承诺天数后，历史超承诺率如何变？',
    tag: '历史情景重算 · 无因果主张', icon: <PlayCircleOutlined /> },
]

const DEFAULTS: Record<string, Record<string, any>> = {
  callback_allocation: { capacity: 100, strategy: 'model_risk', business_date: '' },
  overdue_disposition: { capacity: 50, cooldown_days: 7, first_contact_priority: true,
    escalation_override: true, start_date: '2018-01-01', end_date: '2018-08-31' },
  seller_investigation: { capacity: 20, min_n: 100, sort_by: 'excess', target_coverage: 0.8, temporal_window: 'W1' },
  delivery_promise_recompute: { current_promised_days: 15, new_promised_days: 18 },
}

export function StrategyLab() {
  const [active, setActive] = useState<string | null>(null)
  const [params, setParams] = useState<Record<string, any>>({})
  const [result, setResult] = useState<any>(null)
  const [running, setRunning] = useState(false)
  const [runErr, setRunErr] = useState<string | null>(null)
  const [saveOpen, setSaveOpen] = useState(false)
  const [saveName, setSaveName] = useState('')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [compare, setCompare] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const [actionErr, setActionErr] = useState<string | null>(null)
  const catalog = useResource(() => api.labCatalog(), [])
  const saved = useResource(() => api.scenarios('olist'), [])

  const reloadSaved = () => saved.retry()
  const setParam = (key: string, v: any) => setParams(p => ({ ...p, [key]: v }))
  const choose = (type: string) => {
    setActive(type)
    setParams({ ...DEFAULTS[type] })
    setResult(null)
    setRunErr(null)
    setCompare(null)
    setSelectedIds([])
  }

  const run = async () => {
    if (!active) return
    setRunning(true); setRunErr(null); setCompare(null)
    try {
      const r = await api.labRun({ strategy_type: active, parameters: params })
      setResult(r)
      setSaveName(`${SCENARIOS.find(s => s.type === active)?.title || active} · 容量 ${params.capacity ?? '—'}`)
    } catch (e: any) {
      setRunErr(e.message)
      setResult(null)
    } finally { setRunning(false) }
  }

  const save = async () => {
    if (!result || !saveName.trim()) return
    setBusy(true); setActionErr(null)
    try {
      await api.scenarioCreate({
        scenario_name: saveName.trim(), workspace_id: 'olist',
        dataset_id: result.dataset_id, dataset_version: result.dataset_version,
        experiment_id: null, model_version: result.model_version,
        business_as_of: result.business_as_of || getSimulatedBusinessDate() || '',
        strategy_type: result.strategy_type, parameters: result.parameters,
        evaluation_window: result.evaluation_window, result_snapshot: result.result_snapshot,
      })
      setSaveOpen(false)
      reloadSaved()
    } catch (e: any) { setActionErr(e.message) } finally { setBusy(false) }
  }

  const doRename = (s: any) => {
    Modal.confirm({
      title: '重命名方案', content: <Input defaultValue={s.scenario_name} id="rename-input" />,
      onOk: async () => {
        const name = (document.getElementById('rename-input') as HTMLInputElement)?.value?.trim()
        if (!name) return
        try { await api.scenarioRename(s.scenario_id, name); reloadSaved() }
        catch (e: any) { setActionErr(e.message) }
      },
    })
  }

  const doCompare = async () => {
    if (selectedIds.length < 2) return
    setBusy(true); setActionErr(null)
    try {
      const r = await api.scenarioCompare({
        scenario_ids: selectedIds,
        current_context: { dataset_id: result?.dataset_id, dataset_version: result?.dataset_version },
      })
      setCompare(r)
    } catch (e: any) { setActionErr(e.message) } finally { setBusy(false) }
  }

  const kpiCards = useMemo(() => {
    if (!result) return []
    const k = result.kpi || {}
    if (result.strategy_type === 'callback_allocation') return [
      { title: '计划容量', value: `${k.planned_capacity ?? '—'} 单`, hint: `业务日期 ${k.batch_date || '—'}` },
      { title: '实际入选订单数', value: `${k.n_selected ?? '—'} 单`, hint: `剩余容量 ${k.remaining_capacity ?? '—'} 单` },
      { title: '可观测订单数 / 可观测率', value: `${k.n_list_observed ?? '—'} 单`,
        hint: `可观测率 ${pctText(k.list_observability_rate_pct)}（14 天观察窗内产生评价）` },
      { title: '差评命中率 / 命中差评数', value: pctText(k.precision_at_k_pct),
        hint: `命中 ${k.observed_negatives_in_list ?? '—'} 单 · 与随机策略差异 ${k.precision_vs_random_pp == null ? '—' : `${k.precision_vs_random_pp > 0 ? '+' : ''}${fmt(k.precision_vs_random_pp)} pp`}` },
    ]
    if (result.strategy_type === 'overdue_disposition') return [
      { title: '总任务量', value: `${k.n_tasks ?? '—'} 条`, hint: `独立覆盖 ${k.n_unique_orders ?? '—'} 单` },
      { title: '重复联系率', value: pctText(k.repeat_contact_rate_pct), hint: '冷却期控制效果' },
      { title: '目标差评订单覆盖率', value: pctText(k.order_coverage_pct), hint: '首次评价前联系' },
      { title: '任务命中率', value: pctText(k.task_precision_pct), hint: `可观测率 ${pctText(k.task_observability_rate_pct, 1)}` },
    ]
    if (result.strategy_type === 'seller_investigation') return [
      { title: '历史覆盖率', value: pctText(k.historical_coverage_pct), hint: `所选策略 · ${k.selected_window || 'W1'}` },
      { title: '候选池内覆盖', value: pctText(k.future_coverage_cohort_pct), hint: `${k.selected_window || 'W1'} 严格历史快照` },
      { title: '全体未来覆盖', value: pctText(k.future_coverage_all_pct), hint: `候选池上限 ${pctText(k.candidate_pool_ceiling_pct)}` },
      { title: '再增加 10 家时的历史覆盖增量', value: k.marginal_plus_10_pp == null ? '—' : `+${fmt(k.marginal_plus_10_pp)} pp`, hint: '当前容量 +10 家相对当前容量的历史覆盖差' },
    ]
    return [
      { title: '基准情景超承诺', value: pctText(k.old_over_promised_pct), hint: `真实历史延迟率 ${pctText(k.historical_late_rate_pct)}（按原预计送达日）` },
      { title: '情景超承诺占比', value: pctText(k.new_over_promised_pct), hint: `${k.new_over_promised ?? '—'} 单` },
      { title: '分类变化订单', value: `${k.affected_orders ?? '—'} 单`, hint: `CSV 完整导出 ${k.n_export_rows ?? '—'} 条 · 页面预览 ${k.n_preview_rows ?? '—'} 条` },
      { title: '变化订单实际差评率', value: pctText(k.changed_negative_rate_pct), hint: `${k.changed_negative_orders ?? '—'} / ${k.changed_with_review ?? '—'} 有评价 · 未评价 ${k.changed_unreviewed ?? '—'} 笔` },
    ]
  }, [result])

  const strategyColumns = useMemo(() => {
    if (!result) return []
    const st = result.strategy_type
    if (st === 'callback_allocation') return [
      { title: '策略', dataIndex: 'strategy' },
      { title: 'Precision@K', dataIndex: 'precision_at_k_pct', render: pctText },
      { title: 'Recall@K', dataIndex: 'recall_at_k_pct', render: pctText },
      { title: 'Lift@K', dataIndex: 'lift_at_k', render: (v: any) => fmt(v) },
      { title: '结果可观测率', dataIndex: 'list_observability_rate_pct', render: pctText },
      { title: '未观测名单', dataIndex: 'n_list_unobserved' },
    ]
    if (st === 'overdue_disposition') return [
      { title: '策略', dataIndex: 'strategy' },
      { title: '总任务量', dataIndex: 'n_tasks' },
      { title: '独立覆盖订单', dataIndex: 'n_unique_orders' },
      { title: '重复联系率', render: (_: any, r: any) => pctText(r.n_tasks ? r.n_repeat_tasks / r.n_tasks * 100 : null) },
      { title: '目标差评订单覆盖率', dataIndex: 'order_coverage_pct', render: pctText },
      { title: '任务命中率', dataIndex: 'task_precision_pct', render: pctText },
    ]
    return [
      { title: '策略', dataIndex: 'label' },
      { title: '历史覆盖率', dataIndex: 'coverage_pct', render: pctText },
      { title: '入选订单', dataIndex: 'orders' },
      { title: '入选差评', dataIndex: 'bad' },
      { title: '超额差评', dataIndex: 'excess' },
    ]
  }, [result])

  return (
    <div className="page-head">
      <div className="page-title-row">
        <div>
          <h1 className="page-title">策略实验室</h1>
          <div className="page-desc">在有限资源下，比较不同经营方案，获得可执行的决策建议</div>
        </div>
        <Space>
          <SourceTag type="历史实测" />
          <Button icon={<ReloadOutlined />} onClick={() => { catalog.retry(); saved.retry(); if (active) run() }}>刷新</Button>
        </Space>
      </div>

      {catalog.error && <ErrorState message={catalog.error} onRetry={catalog.retry} />}

      {!active ? <Row gutter={14}>
        {SCENARIOS.map(s => <Col span={12} key={s.type} style={{ marginBottom: 14 }}>
          <Card hoverable className="lab-entry" onClick={() => choose(s.type)}
            title={<Space>{s.icon}<b>{s.title}</b></Space>} extra={<Tag color="blue">{s.tag}</Tag>}>
            <div style={{ fontSize: 14, color: '#334155', marginBottom: 14 }}>{s.desc}</div>
            <Button type="primary" size="small">开始模拟 →</Button>
          </Card>
        </Col>)}
      </Row> : <div>
        <Space style={{ marginBottom: 12 }}>
          <Button onClick={() => setActive(null)}>← 返回任务入口</Button>
          <Tag color="blue">{SCENARIOS.find(s => s.type === active)?.title}</Tag>
          <Tag color="green">复用已冻结研究引擎 · 绑定当前活动数据集</Tag>
        </Space>

        <Card size="small" title="输入经营资源与约束" style={{ marginBottom: 12 }}>
          {active === 'callback_allocation' && <Space wrap size={14}>
            <span>业务日期</span><Input placeholder="留空取最新有效批次" style={{ width: 180 }} value={params.business_date || ''}
              onChange={e => setParam('business_date', e.target.value)} />
            <span>每日回访单量</span><InputNumber min={1} max={5000} value={params.capacity} onChange={v => setParam('capacity', v || 100)} />
            <span>调查策略</span>
            <Select style={{ width: 180 }} value={params.strategy} onChange={v => setParam('strategy', v)}
              options={[{ value: 'model_risk', label: 'V1.2 模型风险优先' }, { value: 'delay_priority', label: '延迟优先' },
                { value: 'duration_priority', label: '配送时间优先' }, { value: 'random', label: '随机回访' }]} />
          </Space>}
          {active === 'overdue_disposition' && <Space wrap size={14}>
            <span>日期范围</span>
            <Input style={{ width: 130 }} value={params.start_date} onChange={e => setParam('start_date', e.target.value)} />
            <span>至</span>
            <Input style={{ width: 130 }} value={params.end_date} onChange={e => setParam('end_date', e.target.value)} />
            <span>每日联系容量</span><InputNumber min={1} max={200} value={params.capacity} onChange={v => setParam('capacity', v || 50)} />
            <span>冷却期（天）</span><InputNumber min={0} max={30} value={params.cooldown_days} onChange={v => setParam('cooldown_days', v ?? 7)} />
            <Checkbox checked={!!params.first_contact_priority} onChange={e => setParam('first_contact_priority', e.target.checked)}>首次联系优先</Checkbox>
            <Checkbox checked={!!params.escalation_override} onChange={e => setParam('escalation_override', e.target.checked)}>风险升级突破冷却期</Checkbox>
          </Space>}
          {active === 'seller_investigation' && <Space wrap size={14}>
            <span>调查容量</span><InputNumber min={1} max={201} value={params.capacity} onChange={v => setParam('capacity', v || 20)} />
            <span>最低订单量</span><InputNumber min={20} max={2000} step={20} value={params.min_n} onChange={v => setParam('min_n', v || 100)} />
            <span>调查目标</span>
            <Select style={{ width: 180 }} value={params.sort_by} onChange={v => setParam('sort_by', v)}
              options={[{ value: 'excess', label: '正向超额差评量' }, { value: 'excess_smooth', label: '平滑超额差评量' },
                { value: 'bad', label: '差评数量' }, { value: 'rate', label: '差评率' }, { value: 'random', label: '随机调查' }]} />
            <span>目标覆盖率</span>
            <Select style={{ width: 100 }} value={params.target_coverage} onChange={v => setParam('target_coverage', v)}
              options={[0.7, 0.8, 0.9].map(v => ({ value: v, label: `${v * 100}%` }))} />
            <span>验证窗口</span>
            <Select style={{ width: 100 }} value={params.temporal_window} onChange={v => setParam('temporal_window', v)}
              options={['W1', 'W2', 'W3'].map(v => ({ value: v, label: v }))} />
          </Space>}
          {active === 'delivery_promise_recompute' && <Space wrap size={14}>
            <span>基准情景承诺天数</span><InputNumber min={1} max={90} value={params.current_promised_days} onChange={v => setParam('current_promised_days', v || 15)} />
            <span>情景承诺天数</span><InputNumber min={1} max={90} value={params.new_promised_days} onChange={v => setParam('new_promised_days', v || 18)} />
            <Tooltip title="仅按新承诺天数重新分类历史订单，不估计因果效应">
              <Tag color="warning">历史情景重算 · 禁止因果解读</Tag>
            </Tooltip>
          </Space>}
          <div style={{ marginTop: 12 }}><Button type="primary" icon={<PlayCircleOutlined />} loading={running} onClick={run}>运行方案</Button></div>
        </Card>

        {runErr && <Alert type="error" showIcon message={runErr} style={{ marginBottom: 12 }} />}
        {result && <div>
          <Row gutter={12} style={{ marginBottom: 12 }}>
            {kpiCards.map((c: any) => <Col span={6} key={c.title}>
              <MetricCard title={c.title} value={c.value} hint={c.hint} />
            </Col>)}
          </Row>
          <Card size="small" style={{ marginBottom: 12 }} extra={<Space>
            <Button icon={<SaveOutlined />} onClick={() => setSaveOpen(true)}>保存方案</Button>
            {result.export_rows?.length > 0 && <Button icon={<DownloadOutlined />}
              onClick={() => downloadPostCsv('/lab/export.csv', { strategy_type: result.strategy_type, parameters: result.parameters },
                `decisionflow_${result.strategy_type}.csv`)}>导出名单</Button>}
          </Space>} title={`策略比较（${result.dataset_name || result.dataset_id} · v${result.dataset_version}）`}>
            {result.strategy_type === 'callback_allocation' && <div>
              <Divider orientation="left" style={{ margin: '10px 0' }}>当日执行名单</Divider>
              <Descriptions size="small" bordered column={3}>
                <Descriptions.Item label="业务日期">{result.execution_list?.business_date || '—'}</Descriptions.Item>
                <Descriptions.Item label="执行策略">{result.execution_list?.strategy_name || '—'}</Descriptions.Item>
                <Descriptions.Item label="排序依据">{result.execution_list?.sort_basis || '—'}</Descriptions.Item>
                <Descriptions.Item label="计划容量">{result.execution_list?.planned_capacity ?? '—'} 人</Descriptions.Item>
                <Descriptions.Item label="候选订单">{result.execution_list?.n_candidates ?? '—'} 单</Descriptions.Item>
                <Descriptions.Item label="实际入选 / 剩余容量">{result.execution_list?.n_selected ?? '—'} 人 / {result.execution_list?.remaining_capacity ?? '—'} 人</Descriptions.Item>
              </Descriptions>
              <Divider orientation="left" style={{ margin: '12px 0 10px' }}>历史策略表现（与当日名单分开）</Divider>
              <Descriptions size="small" bordered column={3}>
                <Descriptions.Item label="验证周期">{result.historical_performance?.basis || '—'}</Descriptions.Item>
                <Descriptions.Item label="Precision@K">{pctText(result.historical_performance?.precision_at_k_pct)}</Descriptions.Item>
                <Descriptions.Item label="Recall@K">{pctText(result.historical_performance?.recall_at_k_pct)}</Descriptions.Item>
                <Descriptions.Item label="Lift@K">{fmt(result.historical_performance?.lift_at_k)}</Descriptions.Item>
                <Descriptions.Item label="结果可观测率">{pctText(result.historical_performance?.list_observability_rate_pct)}</Descriptions.Item>
                <Descriptions.Item label="随机策略口径">{result.historical_performance?.random_replay_count
                  ? `历史 ${result.historical_performance.random_replay_count} 次回放均值；当日名单为单次种子 ${result.execution_list?.single_run_seed ?? '—'} 抽样` : '按所选策略批次回放'}</Descriptions.Item>
              </Descriptions>
              <Alert type="info" showIcon style={{ marginTop: 10 }}
                message="历史识别效率为验证周期汇总表现，不代表当日入选名单中已确认的差评人数。" />
              <Divider orientation="left" style={{ margin: '12px 0 10px' }}>历史四策略比较</Divider>
            </div>}
            {result.strategy_type === 'seller_investigation' && <div>
              <Divider orientation="left" style={{ margin: '10px 0' }}>三个验证窗口比较（所选策略 · 窗口重叠，非独立样本）</Divider>
              <Table size="small" pagination={false} rowKey="window" dataSource={result.window_comparison || []}
                columns={[{ title: '窗口', dataIndex: 'window' }, { title: '历史/未来合格商家',
                  render: (_: any, r: any) => `${r.n_hist_qualified ?? '—'} / ${r.n_future_qualified ?? '—'}` },
                  { title: '候选池内覆盖', dataIndex: 'future_coverage_cohort_pct', render: pctText },
                  { title: '全体未来覆盖', dataIndex: 'future_coverage_all_pct', render: pctText },
                  { title: '候选池覆盖上限', dataIndex: 'candidate_pool_ceiling_pct', render: pctText }]} />
              <Alert type="info" showIcon style={{ marginTop: 10 }}
                message="当前覆盖率、调查名单、边际收益与目标反推均使用同一策略；W1/W2/W3 存在时间重叠，不能解释为全时期稳定优势。" />
              <Divider orientation="left" style={{ margin: '12px 0 10px' }}>同容量五策略比较</Divider>
            </div>}
            {result.strategy_type === 'delivery_promise_recompute' ? <div>
              <Descriptions size="small" bordered column={3}>
                <Descriptions.Item label="原超承诺订单">{result.kpi.old_over_promised}（{pctText(result.kpi.old_over_promised_pct)}）</Descriptions.Item>
                <Descriptions.Item label="情景超承诺订单">{result.kpi.new_over_promised}（{pctText(result.kpi.new_over_promised_pct)}）</Descriptions.Item>
                <Descriptions.Item label="新增超承诺">{result.kpi.added_over_promised}</Descriptions.Item>
                <Descriptions.Item label="解除超承诺">{result.kpi.removed_over_promised}</Descriptions.Item>
                <Descriptions.Item label="变化订单实际差评率">{pctText(result.kpi.changed_negative_rate_pct)}（{result.kpi.changed_negative_orders} / {result.kpi.changed_with_review} 有评价）</Descriptions.Item>
                <Descriptions.Item label="变化订单未评价">{result.kpi.changed_unreviewed ?? '—'} 笔</Descriptions.Item>
                <Descriptions.Item label="真实历史延迟率">{pctText(result.kpi.historical_late_rate_pct)}（按原预计送达日）</Descriptions.Item>
                <Descriptions.Item label="整体实际差评率">{pctText(result.kpi.overall_negative_rate_pct)}</Descriptions.Item>
              </Descriptions>
              <Alert type="info" showIcon style={{ marginTop: 10 }}
                message={`页面预览最多 ${result.kpi.n_preview_rows ?? 500} 条，CSV 完整导出 ${result.kpi.n_export_rows ?? 0} 条受影响订单；真实历史延迟率与统一基准情景超承诺率口径不同。`} />
              <Divider orientation="left" style={{ margin: '10px 0' }}>受影响订单分布（品类 Top）</Divider>
              <Table size="small" pagination={false} rowKey="value" dataSource={result.breakdown?.category || []}
                columns={[{ title: '品类', dataIndex: 'value' }, { title: '订单数', dataIndex: 'n' },
                  { title: '分类变化', dataIndex: 'affected' }, { title: '变化占比', dataIndex: 'affected_pct', render: (v: any) => `${fmt(v, 1)}%` },
                  { title: '原超承诺', dataIndex: 'old_over' }, { title: '情景超承诺', dataIndex: 'new_over' }]} />
              <Divider orientation="left" style={{ margin: '10px 0' }}>受影响订单预览（前 {result.preview_rows?.length ?? 0} 条）</Divider>
              <Table size="small" pagination={{ pageSize: 8 }} rowKey="order_id" dataSource={result.preview_rows || []}
                columns={[{ title: 'order_id', dataIndex: 'order_id' }, { title: '品类', dataIndex: 'category' },
                  { title: '实际耗时(天)', dataIndex: 'actual_days', render: (v: any) => fmt(v, 2) },
                  { title: '基准超承诺', dataIndex: 'old_over' }, { title: '情景超承诺', dataIndex: 'new_over' },
                  { title: '是否差评', dataIndex: 'is_negative', render: (v: any) => v === null || v === undefined ? '未评价' : String(v) }]} />
            </div> : <Table size="small" pagination={false} rowKey={(r: any) => r.strategy || r.label}
              dataSource={result.strategies || []} columns={strategyColumns} />}
            <Alert type={result.causal_claim_allowed === false ? 'warning' : 'info'} showIcon style={{ marginTop: 12 }}
              message={result.note} description={result.conclusion || result.validation_note || result.data_status} />
          </Card>
        </div>}

        <Divider orientation="left">方案保存与比较（同一决策目标与可比口径）</Divider>
        {saved.error && <ErrorState message={saved.error} onRetry={reloadSaved} />}
        <Card size="small" extra={<Space>
          <Button disabled={selectedIds.length < 2} loading={busy} onClick={doCompare}>比较所选方案</Button>
          <a href={api.scenariosExportUrl('olist')} download><Button icon={<DownloadOutlined />}>导出方案</Button></a>
        </Space>}>
          <Table size="small" rowKey="scenario_id" pagination={false}
            dataSource={(saved.data?.scenarios || []).filter((s: any) => !active || s.strategy_type === active)}
            rowSelection={{ selectedRowKeys: selectedIds, onChange: (keys: any[]) => setSelectedIds(keys.map(String)) }}
            columns={[
              { title: '方案名称', dataIndex: 'scenario_name' },
              { title: '决策目标', dataIndex: 'strategy_type' },
              { title: '容量', render: (_: any, r: any) => r.parameters?.capacity ?? '—' },
              { title: '数据版本', render: (_: any, r: any) => `${r.dataset_id} · v${r.dataset_version}` },
              { title: '模型', dataIndex: 'model_version' },
              { title: '关键结果', render: (_: any, r: any) => {
                const s = r.result_snapshot || {}
                return Object.entries(s).slice(0, 3).map(([k, v]) => `${k}=${v}`).join(' · ') || '—'
              }},
              { title: '操作', render: (_: any, r: any) => <Space size={4}>
                <Button size="small" icon={<CopyOutlined />} onClick={async () => {
                  try { await api.scenarioCopy(r.scenario_id); reloadSaved() } catch (e: any) { setActionErr(e.message) }
                }} />
                <Button size="small" onClick={() => doRename(r)}>重命名</Button>
                <Button size="small" danger icon={<DeleteOutlined />} onClick={async () => {
                  try { await api.scenarioDelete(r.scenario_id); setSelectedIds(x => x.filter(i => i !== r.scenario_id)); reloadSaved() }
                  catch (e: any) { setActionErr(e.message) }
                }} />
              </Space> },
            ]} />
        </Card>
        {actionErr && <Alert type="error" showIcon message={actionErr} style={{ marginTop: 10 }} />}
        {compare && <Card size="small" title="方案比较结果" style={{ marginTop: 12 }}>
          {compare.comparable ? <>
            <Space style={{ marginBottom: 8 }}>
              <Tag color="success">同口径可比</Tag>
              <Tag color="blue">{compare.comparison_mode_label || '同口径比较'}</Tag>
            </Space>
            <Alert type="info" showIcon style={{ marginBottom: 10 }} message={compare.mode_note} />
            <Table size="small" pagination={false} rowKey="scenario_id" dataSource={compare.scenarios}
              columns={[{ title: '方案', dataIndex: 'scenario_name' }, { title: '容量', dataIndex: 'capacity' },
                { title: '策略', dataIndex: 'sort_by' }, { title: '数据版本', dataIndex: 'dataset_version' },
                { title: '结果快照', render: (_: any, r: any) => JSON.stringify(r.snapshot) }]} />
            {compare.marginal?.some((m: any) => m.historical_coverage_delta_pp != null || m.future_coverage_delta_pp != null)
              && <div style={{ marginTop: 10 }}>
                <b>边际收益（同口径覆盖增量）</b>
                <Table size="small" pagination={false} rowKey="from_scenario" dataSource={compare.marginal}
                  columns={[{ title: '从', dataIndex: 'from_scenario' }, { title: '到', dataIndex: 'to_scenario' },
                    { title: '容量增量', dataIndex: 'capacity_delta' },
                    { title: '历史覆盖增量(pp)', dataIndex: 'historical_coverage_delta_pp' },
                    { title: '未来覆盖增量(pp)', dataIndex: 'future_coverage_delta_pp' }]} />
              </div>}
            {compare.marginal?.length > 0
              && !compare.marginal.some((m: any) => m.historical_coverage_delta_pp != null || m.future_coverage_delta_pp != null)
              && <Alert type="info" showIcon style={{ marginTop: 10 }}
                message="该决策目标仅支持同口径结果与容量并列查看；覆盖率边际收益适用于商家调查资源分配。" />}
          </> : <Alert type="warning" showIcon message="所选方案不可直接数值排名"
            description={compare.mismatch_reasons.join('；') + '。' + compare.policy} />}
          {compare.stale_version_warnings?.length > 0 && <Alert type="info" showIcon style={{ marginTop: 10 }}
            message="部分方案基于历史数据版本"
            description={compare.stale_version_warnings.map((w: any) => `${w.scenario_name}：${w.reason}`).join('；') +
              '。原方案保留当时快照，可用最新数据重新运行后再比较。'} />}
        </Card>}
      </div>}

      <Modal open={saveOpen} title="保存当前方案" onCancel={() => setSaveOpen(false)} onOk={save}
        okText="保存" confirmLoading={busy} okButtonProps={{ disabled: !saveName.trim() }}>
        <div style={{ marginBottom: 10 }}>方案将保存当时的数据集版本、模型版本、业务截止、参数与结果快照；数据更新后仍保留当时计算值。</div>
        <Input value={saveName} onChange={e => setSaveName(e.target.value)} placeholder="输入方案名称" />
      </Modal>
    </div>
  )
}

