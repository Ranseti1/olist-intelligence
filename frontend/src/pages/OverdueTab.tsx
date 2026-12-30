import React, { useEffect, useMemo, useState } from 'react'
import ReactECharts from 'echarts-for-react'
import {
  Alert, Button, Card, Col, Divider, InputNumber, Radio, Row, Select, Space, Switch, Table, Tag, Tooltip,
} from 'antd'
import { DownloadOutlined, InfoCircleOutlined } from '@ant-design/icons'
import { api, downloadCsv, getSimulatedBusinessDate, num, pct } from '../api'
import type {
  Filters, OverdueAlertRow, OverdueStrategyComparison, OverdueStrategyRow,
} from '../types'
import { CHART_COLORS, ChartCard, ErrorState, MetricCard, SourceTag, useResource } from '../components'

const TIER_LABELS: Record<string, { label: string; color: string }> = {
  watch: { label: '关注', color: 'blue' },
  medium: { label: '中风险', color: 'orange' },
  high: { label: '高风险', color: 'volcano' },
  urgent: { label: '紧急', color: 'red' },
}

const ALLOCATION_OPTIONS = [
  { label: '首次联系优先', value: 'first_contact_priority' },
  { label: '规则等级优先', value: 'rule_tier_stage' },
  { label: '仅按逾期天数', value: 'overdue_days_only' },
  { label: '仅按已等待天数', value: 'waited_days_only' },
  { label: '随机处理（实验基准）', value: 'random' },
]

export function TabOverdue({ filters }: { filters: Filters }) {
  const filterKey = JSON.stringify(filters)
  const dates = useResource(() => api.overdueDates(filters), [filterKey])
  const [asOfDate, setAsOfDate] = useState(() => getSimulatedBusinessDate() || '2018-03-15')
  const [capacity, setCapacity] = useState(50)
  const [cooldownDays, setCooldownDays] = useState(7)
  const [strategy, setStrategy] = useState('first_contact_priority')
  const [escalationOverride, setEscalationOverride] = useState(true)
  const alert = useResource(
    () => api.overdueAlerts(filters, asOfDate, capacity, cooldownDays, strategy, escalationOverride),
    [filterKey, asOfDate, capacity, cooldownDays, strategy, escalationOverride])
  const risk = useResource(() => api.overdueRiskByDay(30), [])
  const audit = useResource(() => api.overdueAudit(), [])
  const [compare, setCompare] = useState<OverdueStrategyComparison | null>(null)
  const [compareLoading, setCompareLoading] = useState(false)
  const [metricScope, setMetricScope] = useState('order')
  const [sensitivity, setSensitivity] = useState<any[] | null>(null)
  const [sensitivityLoading, setSensitivityLoading] = useState(false)
  const [periods, setPeriods] = useState<any[] | null>(null)
  const [periodLoading, setPeriodLoading] = useState(false)
  useEffect(() => { setCompare(null); setSensitivity(null); setPeriods(null) }, [filterKey])
  const runCompare = async () => {
    setCompareLoading(true)
    try { setCompare(await api.overdueStrategyComparison(filters, capacity, cooldownDays, escalationOverride)) }
    finally { setCompareLoading(false) }
  }
  const runSensitivity = async () => {
    setSensitivityLoading(true)
    try { setSensitivity((await api.overdueSensitivity()).rows) }
    finally { setSensitivityLoading(false) }
  }
  const runPeriods = async () => {
    setPeriodLoading(true)
    try { setPeriods((await api.overduePeriodValidation()).rows) }
    finally { setPeriodLoading(false) }
  }
  const d = alert.data

  const riskOption = useMemo(() => {
    const rows = risk.data?.rows || []
    return {
      animation: false,
      tooltip: { trigger: 'axis' },
      legend: { data: ['每日结束时未签收存量', '当日开始风险集', '当日首次差评率', '累计差评率'], top: 0, textStyle: { fontSize: 10, color: CHART_COLORS.muted } },
      grid: { left: 52, right: 48, top: 34, bottom: 28 },
      xAxis: { type: 'category', data: rows.map(r => `第${r.overdue_day}天`), axisLabel: { fontSize: 10, color: CHART_COLORS.muted } },
      yAxis: [
        { type: 'value', name: '订单数', axisLabel: { fontSize: 10, color: CHART_COLORS.muted }, splitLine: { lineStyle: { color: '#EDF1F6' } } },
        { type: 'value', name: '%', axisLabel: { fontSize: 10, color: CHART_COLORS.muted }, splitLine: { show: false } },
      ],
      series: [
        { name: '每日结束时未签收存量', type: 'bar', data: rows.map(r => r.n_at_risk_unsigned),
          itemStyle: { color: '#C6D6F5' }, barMaxWidth: 18 },
        { name: '当日开始风险集', type: 'bar', data: rows.map(r => r.n_risk_set_start_of_day),
          itemStyle: { color: '#90B4F0' }, barMaxWidth: 18 },
        { name: '当日首次差评率', type: 'line', yAxisIndex: 1, data: rows.map(r => r.first_negative_rate_pct),
          symbol: 'circle', symbolSize: 5, lineStyle: { color: CHART_COLORS.danger, width: 2 }, itemStyle: { color: CHART_COLORS.danger } },
        { name: '累计差评率', type: 'line', yAxisIndex: 1, data: rows.map(r => r.cumulative_negative_rate_pct),
          symbol: 'none', lineStyle: { color: CHART_COLORS.primary, width: 2, type: 'dashed' } },
      ],
    }
  }, [risk.data])

  const exportAlerts = () => {
    if (!d) return
    downloadCsv(`olist_intelligence_逾期预警名单_${d.as_of_date}_${d.strategy}.csv`, d.alert_list.map(r => ({
      优先级: r.priority, 订单编号: r.order_id, 风险等级: r.tier_label, 逾期天数: r.overdue_days,
      联系类型: r.is_first_contact === 1 ? '首次联系' : '重复联系',
      上次模拟联系日期: r.last_simulated_contact_date || '', 模拟联系次数: r.simulated_contact_count,
      已等待天数: r.waited_days, 是否已交接物流: r.carrier_handed_off === 1 ? '是' : '否',
      品类: r.category, 买家州: r.customer_state, 卖家州: r.seller_state,
      触发原因: r.trigger_reasons.join('；'), 建议动作: r.suggested_action,
      可见时间线: r.visible_timeline.map(x => `${x.事件}:${x.时间}`).join(' | '),
    })))
  }

  const cmpRows = compare?.rows || []
  const firstRow = cmpRows.find(r => r.strategy === 'first_contact_priority')
  const ruleRow = cmpRows.find(r => r.strategy === 'rule_tier_stage')
  const randomRow = cmpRows.find(r => r.strategy === 'random')
  const conclusion = compare && firstRow && ruleRow && randomRow
    ? `在每日容量 ${compare.capacity_per_day}、冷却 ${compare.cooldown_days} 天、升级例外${compare.escalation_override ? '开启' : '关闭'}下，首次联系优先覆盖 ${num(firstRow.order_coverage_n)}/${num(firstRow.order_coverage_denominator)} 笔目标差评订单（${pct(firstRow.order_coverage_pct)}），比规则等级优先多覆盖 ${num(firstRow.order_coverage_n - ruleRow.order_coverage_n)} 笔、提升 ${(firstRow.order_coverage_pct! - ruleRow.order_coverage_pct!).toFixed(2)} 个百分点；随机基准 100 种子均值 ${pct(randomRow.order_coverage_pct)}。首次联系优先单日紧急订单未处理峰值为 ${num(firstRow.n_urgent_pending)} 笔（日均 ${firstRow.urgent_pending_mean ?? '—'} 笔，规则等级优先峰值 ${num(ruleRow.n_urgent_pending)} 笔），需通过紧急升级例外控制高风险积压。以上为历史探索性验证，不等于真实干预增量。`
    : ''

  return <div>
    <Card size="small" title="客服资源分配配置" style={{ marginBottom: 14 }}>
      <Space wrap>
        <span className="filter-label">快照日期</span>
        <Select size="small" showSearch value={asOfDate} onChange={setAsOfDate} style={{ width: 165 }}
          options={(dates.data?.dates || ['2018-03-15']).map(x => ({ label: x, value: x }))} />
        <span className="filter-label">每日可处理订单</span>
        <InputNumber size="small" min={1} max={500} value={capacity} onChange={v => setCapacity(Number(v) || 1)} style={{ width: 90 }} />
        <span className="filter-label">重复联系冷却期</span>
        <InputNumber size="small" min={0} max={30} value={cooldownDays} onChange={v => setCooldownDays(Number(v) || 0)} style={{ width: 80 }} />
        <span className="filter-label">天</span>
        <span className="filter-label">分配策略</span>
        <Select size="small" value={strategy} onChange={setStrategy} style={{ width: 190 }} options={ALLOCATION_OPTIONS} />
        <Tooltip title="风险等级升级（关注→中→高→紧急）是否允许突破冷却期">
          <Space size={4}><span className="filter-label">升级例外</span>
            <Switch size="small" checked={escalationOverride} onChange={setEscalationOverride} /></Space>
        </Tooltip>
        <Button size="small" icon={<DownloadOutlined />} onClick={exportAlerts} disabled={!d || !d.alert_list.length}>导出预警名单</Button>
        <Button size="small" loading={compareLoading} onClick={runCompare}>查看历史策略表现</Button>
        <SourceTag type="规则预警" />
      </Space>
      <div className="chart-footnote" style={{ marginTop: 8 }}>
        风险等级回答「这笔订单有多严重」，资源分配策略回答「今天有限名额优先分给谁」，冷却与升级机制控制重复联系。风险等级与触发原因保持不变。
      </div>
    </Card>

    {alert.loading && <Card loading />}
    {alert.error && <ErrorState message={alert.error} onRetry={alert.retry} />}
    {d && <>
      <Alert type="warning" showIcon style={{ marginBottom: 14 }} message={`回放范围披露：${d.replay_scope_note}`}
        description={`允许变量：${d.allowed_variables}；禁止变量：${d.forbidden_variables}。${d.note}`} />
      <Row gutter={[12, 12]} className="metrics-row">
        <Col xs={12} sm={8} lg={4}><MetricCard title="首次联系订单数" value={num(d.kpi.n_first_contact)} definition="本批次新增服务覆盖的独立订单数" hint={`首次联系占比 ${pct(d.kpi.first_contact_share_pct)}`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="重复联系任务数" value={num(d.kpi.n_repeat_contact)} definition="历史上已模拟联系过、本批次再次入选的任务数" hint={`冷却抑制 ${num(d.kpi.n_suppressed_repeat)}`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="当日候选覆盖率" value={pct(d.kpi.n_overdue_unreviewed ? d.kpi.n_alerted / d.kpi.n_overdue_unreviewed * 100 : null)} definition={`建议预警名单 / 当日逾期未评价候选池（${num(d.kpi.n_alerted)}/${num(d.kpi.n_overdue_unreviewed)}）`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="待处理紧急订单量" value={num(d.kpi.n_urgent_pending)} definition={`逾期 >10 天且未进入当日名单的订单数，用于监控紧急服务积压；紧急候选中 ${d.kpi.tier_counts.urgent} 笔`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="建议预警名单" value={num(d.kpi.n_alerted)} definition={`受当日容量 ${num(d.capacity)} 限制、按「${d.strategy_label}」生成的名单数`} /></Col>
        <Col xs={12} sm={8} lg={4}><MetricCard title="逾期已差评" value={num(d.kpi.n_overdue_negative)} definition="未签收但截至快照已提交差评，自动进入售后升级、不占主动名额" /></Col>
      </Row>

      <ChartCard title={`每日逾期预警名单（${d.strategy_label}，可展开查看触发原因与履约时间线）`} source="规则预警" style={{ marginTop: 14 }}
        definition={`快照时点 ${d.as_of_date} ${d.snapshot_time}；仅使用当时可见的履约事件，不含实际最终签收时间与未来评价。模拟处理记录与冷却期仅用于历史回放。`}
        rows={d.alert_list.map(r => ({ 订单编号: r.order_id, 风险等级: r.tier_label, 联系类型: r.is_first_contact === 1 ? '首次联系' : '重复联系',
          上次模拟联系日期: r.last_simulated_contact_date || '', 逾期天数: r.overdue_days,
          触发原因: r.trigger_reasons.join('；'), 建议动作: r.suggested_action }))}
        csvName={`olist_intelligence_逾期预警名单_${d.as_of_date}_${d.strategy}.csv`}>
        {d.alert_list.length === 0 ? <div className="muted-note">当日无符合条件的逾期未评价订单。</div> :
          <Table size="small" rowKey="order_id" pagination={{ pageSize: 10 }} dataSource={d.alert_list}
            expandable={{ expandedRowRender: (r: OverdueAlertRow) => <div style={{ padding: '4px 12px' }}>
              <div className="input-group-title">风险触发原因</div>
              <ul className="action-list">{r.trigger_reasons.map((x, i) => <li key={i}>{x}</li>)}</ul>
              <div className="input-group-title" style={{ marginTop: 8 }}>当前可见履约时间线（未来事件已隐藏）</div>
              <div className="visible-timeline">{r.visible_timeline.map((x, i) => <span key={i}>
                <Tag color={x.状态 === '尚未签收' ? 'orange' : 'blue'}>{x.事件} · {x.时间}</Tag>
              </span>)}</div>
            </div> }}
            columns={[
              { title: '优先级', dataIndex: 'priority', width: 64, align: 'right' },
              { title: '订单编号', dataIndex: 'order_id', render: (v: string) => <span className="mono">{v.slice(0, 12)}…</span> },
              { title: '风险等级', dataIndex: 'risk_tier', align: 'center', render: (v: string) => <Tag color={TIER_LABELS[v]?.color || 'default'}>{TIER_LABELS[v]?.label || v}</Tag> },
              { title: '联系类型', dataIndex: 'is_first_contact', align: 'center', render: (v: number) => v === 1 ? <Tag color="green">首次联系</Tag> : <Tag color="orange">重复联系</Tag> },
              { title: '上次模拟联系', dataIndex: 'last_simulated_contact_date', align: 'center', render: (v: string | null) => v || '—' },
              { title: '逾期天数', dataIndex: 'overdue_days', align: 'right', render: (v: number) => `${v} 天` },
              { title: '建议动作', dataIndex: 'suggested_action', ellipsis: true },
            ]} />}
      </ChartCard>

      <ChartCard title="逾期已差评 · 售后升级名单" source="历史实测" style={{ marginTop: 14 }}
        definition="尚未签收但截至快照时点已提交差评的订单；直接进入售后升级，不占用主动预警名额。"
        rows={d.after_sales_list as any} csvName={`olist_intelligence_逾期售后升级_${d.as_of_date}.csv`}>
        {d.after_sales_list.length === 0 ? <div className="muted-note">当日无逾期已差评订单。</div> :
          <Table size="small" rowKey="order_id" pagination={{ pageSize: 8 }} dataSource={d.after_sales_list}
            columns={[
              { title: '订单编号', dataIndex: 'order_id', render: (v: string) => <span className="mono">{v.slice(0, 12)}…</span> },
              { title: '逾期天数', dataIndex: 'overdue_days', align: 'right', render: (v: number) => `${v} 天` },
              { title: '快照可见评分', dataIndex: 'visible_review_score', align: 'right' },
              { title: '品类', dataIndex: 'category' },
              { title: '处理方式', dataIndex: 'action' },
            ]} />}
      </ChartCard>
    </>}

    <Row gutter={[16, 16]} style={{ marginTop: 16 }}>
      <Col xs={24} lg={12}>
        <ChartCard title="逾期逐日风险：当日开始风险集发生率与日终未签收存量" source="历史实测"
          definition="当日首次差评率的分母为当日开始时仍未签收、未发生首次差评的风险集；柱状图另保留每日结束时的未签收存量。未评价订单不默认标为好评。"
          rows={(risk.data?.rows || []) as any} csvName="olist_intelligence_逾期逐日风险.csv">
          {risk.loading ? <Card loading /> : risk.data?.rows?.length ?
            <ReactECharts option={riskOption} style={{ height: 250 }} notMerge /> : <div className="muted-note">暂无数据</div>}
          {risk.data?.summary && <div className="chart-footnote">
            首次差评 {num(risk.data.summary.n_first_negative_orders as number)} 笔，其中签收前已提交 {num(risk.data.summary.n_negative_before_delivery as number)} 笔（{pct(risk.data.summary.share_negative_before_delivery_pct as number)}）；
            {risk.data.summary.denominator_definition}。
          </div>}
        </ChartCard>
      </Col>
      <Col xs={24} lg={12}>
        <ChartCard title="五套资源分配策略同容量历史比较" source="历史验证"
          definition={`同候选池、每日容量 ${capacity}、冷却 ${cooldownDays} 天、升级例外${escalationOverride ? '开启' : '关闭'}，回放 2018-01-01 至 2018-08-31；随机策略 100 个固定种子均值。订单级与任务级严格区分。`}
          rows={cmpRows as any} csvName={`olist_intelligence_逾期策略对比_容量${capacity}_冷却${cooldownDays}.csv`}
          extra={<Radio.Group size="small" value={metricScope} onChange={e => setMetricScope(e.target.value)}
            options={[{ label: '订单级', value: 'order' }, { label: '任务级', value: 'task' }]} optionType="button" />}>
          {compareLoading ? <Card loading /> : cmpRows.length ?
            <Table size="small" rowKey="strategy" pagination={false} dataSource={cmpRows}
              columns={metricScope === 'order' ? [
                { title: '策略', dataIndex: 'strategy_label' },
                { title: '任务数', dataIndex: 'n_tasks', align: 'right', render: (v: number) => num(v) },
                { title: '独立订单', dataIndex: 'n_unique_orders', align: 'right', render: (v: number) => num(v) },
                { title: '目标差评覆盖', dataIndex: 'order_coverage_n', align: 'right', render: (v: number) => num(v) },
                { title: '目标差评覆盖率', dataIndex: 'order_coverage_pct', align: 'right', render: (v: number | null) => pct(v) },
                { title: '紧急未处理峰值', dataIndex: 'n_urgent_pending', align: 'right', render: (v: number) => num(v) },
              ] : [
                { title: '策略', dataIndex: 'strategy_label' },
                { title: '可观测任务', dataIndex: 'task_observed', align: 'right', render: (v: number) => num(v) },
                { title: '可观测命中率', dataIndex: 'task_precision_pct', align: 'right', render: (v: number | null) => pct(v) },
                { title: '全量任务命中率', dataIndex: 'task_hit_rate_pct', align: 'right', render: (v: number | null) => pct(v) },
                { title: '首次联系占比', dataIndex: 'first_contact_task_share_pct', align: 'right', render: (v: number | null) => pct(v) },
                { title: '平均每单联系', dataIndex: 'avg_contacts_per_order', align: 'right', render: (v: number | null) => v === null ? '—' : v.toFixed(2) },
              ]} /> : <div className="muted-note">策略回放涉及多日快照，点击「查看历史策略表现」按需计算；API 计算不会覆盖正式报告 CSV。</div>}
          {compare && <div className="chart-footnote">{compare.task_definition} {compare.order_definition}</div>}
        </ChartCard>
      </Col>
    </Row>

    {conclusion && <Alert type="success" showIcon style={{ marginTop: 14 }}
      message="经营结论（当前筛选结果动态计算）" description={conclusion} />}

    <Card size="small" title="参数敏感性与时间分段验证（历史探索性，按需计算）" style={{ marginTop: 14 }}>
      <Space wrap style={{ marginBottom: 10 }}>
        <Button size="small" loading={sensitivityLoading} onClick={runSensitivity}>运行参数敏感性（容量×冷却×升级例外）</Button>
        <Button size="small" loading={periodLoading} onClick={runPeriods}>运行 1–4 月 / 5–8 月分段验证</Button>
        <span className="muted-note">参数敏感性：容量 10/20/50/100 × 冷却 3/7/14 天 × 升级例外开/关；随机每格 20 种子。</span>
      </Space>
      {sensitivity && <ChartCard title="敏感性分析：首次联系优先相对规则等级优先的订单级覆盖率差值" source="历史验证"
        rows={sensitivity as any} csvName="olist_intelligence_逾期策略敏感性.csv">
        <Table size="small" rowKey={r => `${r.capacity_per_day}_${r.cooldown_days}_${r.escalation_override}_${r.strategy}`}
          pagination={{ pageSize: 8 }} dataSource={sensitivity.filter(r =>
            r.strategy === 'first_contact_priority' || r.strategy === 'rule_tier_stage')}
          columns={[
            { title: '容量/天', dataIndex: 'capacity_per_day', align: 'right' },
            { title: '冷却期', dataIndex: 'cooldown_days', align: 'right', render: (v: number) => `${v} 天` },
            { title: '升级例外', dataIndex: 'escalation_override', align: 'center', render: (v: boolean) => v ? '开启' : '关闭' },
            { title: '策略', dataIndex: 'strategy_label' },
            { title: '目标差评覆盖率', dataIndex: 'order_coverage_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: '紧急未处理峰值', dataIndex: 'n_urgent_pending', align: 'right', render: (v: number) => num(v) },
            { title: '首次联系占比', dataIndex: 'first_contact_task_share_pct', align: 'right', render: (v: number | null) => pct(v) },
          ]} />
      </ChartCard>}
      {periods && <ChartCard title="时间分段验证（各分段独立回放）" source="历史验证" style={{ marginTop: 12 }}
        rows={periods as any} csvName="olist_intelligence_逾期策略分段验证.csv">
        <Table size="small" rowKey={r => `${r.period}_${r.strategy}`} pagination={false} dataSource={periods}
          columns={[
            { title: '分段', dataIndex: 'period' },
            { title: '策略', dataIndex: 'strategy_label' },
            { title: '目标差评覆盖', dataIndex: 'order_coverage_n', align: 'right', render: (v: number) => num(v) },
            { title: '目标差评覆盖率', dataIndex: 'order_coverage_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: '可观测命中率', dataIndex: 'task_precision_pct', align: 'right', render: (v: number | null) => pct(v) },
            { title: '紧急未处理峰值', dataIndex: 'n_urgent_pending', align: 'right', render: (v: number) => num(v) },
          ]} />
      </ChartCard>}
    </Card>

    {audit.data && <ChartCard title="原始订单状态可恢复性审计与统计建模可行性" source="数据审计" style={{ marginTop: 14 }}
      definition="按 Codex 要求回到原始订单表核对未送达、取消与不可用订单的处理方式，明确可回放范围与幸存者偏差。"
      rows={audit.data.raw_order_audit.rows as any} csvName="olist_intelligence_原始订单状态审计.csv">
      <Alert type="warning" showIcon message={audit.data.raw_order_audit.disclosure} style={{ marginBottom: 10 }} />
      <Table size="small" rowKey="审计项" pagination={false} dataSource={audit.data.raw_order_audit.rows as any}
        columns={[
          { title: '审计项', dataIndex: '审计项' },
          { title: '数量', dataIndex: '数量', align: 'right', render: (v: unknown) => num(Number(v)) },
          { title: '是否可回放', dataIndex: '是否可回放', align: 'center' },
          { title: '说明', dataIndex: '说明', ellipsis: true },
        ]} />
      <Divider style={{ margin: '12px 0' }} />
      <div className="input-group-title">统计建模可行性审计</div>
      <Table size="small" rowKey="维度" pagination={false} dataSource={audit.data.modeling_feasibility}
        columns={[
          { title: '维度', dataIndex: '维度', width: 140 },
          { title: '现状', dataIndex: '现状' },
          { title: '结论', dataIndex: '结论' },
        ]} />
    </ChartCard>}
  </div>
}

