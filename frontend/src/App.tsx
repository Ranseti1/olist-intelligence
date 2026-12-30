import React, { useEffect, useMemo, useRef, useState } from 'react'
import { BrowserRouter, useLocation, useNavigate, useSearchParams, Routes, Route, Navigate } from 'react-router-dom'

import { Layout, Menu, Select, Button, Tag, Space, Alert, Tooltip, ConfigProvider, Dropdown } from 'antd'
import {
  DashboardOutlined, BarChartOutlined, WarningOutlined, SafetyCertificateOutlined,
  ExperimentOutlined, FileTextOutlined, DatabaseOutlined, MenuFoldOutlined,
  MenuUnfoldOutlined, HistoryOutlined, ReloadOutlined, HomeOutlined, SwapOutlined,
  TeamOutlined, ThunderboltOutlined, AimOutlined,
} from '@ant-design/icons'
import { api } from './api'
import type { Filters } from './types'
import { useResource, SourceTag } from './components'
import { Workbench } from './pages/Workbench'
import { Diagnostics } from './pages/Diagnostics'
import { Orders } from './pages/Orders'
import { DataManagement } from './pages/DataManagement'
import { SellerGovernance } from './pages/SellerGovernance'
import { StrategyLab } from './pages/StrategyLab'
import { ReportCenter } from './pages/ReportCenter'
const { Sider, Header, Content } = Layout

const OLIST_PREFIX = '/olist'
const OLIST_COLOR = '#2454D7'
const NAV = [
  { key: '/olist/workbench', label: '01 工作台', icon: <DashboardOutlined />, ready: true },
  { key: '/olist/diagnostics', label: '02 经营诊断', icon: <BarChartOutlined />, ready: true },
  { key: '/olist/orders', label: '03 订单风险', icon: <WarningOutlined />, ready: true },
  { key: '/olist/sellers', label: '04 商家治理', icon: <SafetyCertificateOutlined />, ready: true },
  { key: '/olist/lab', label: '05 策略实验室', icon: <ExperimentOutlined />, ready: true },
  { key: '/olist/reports', label: '06 报告中心', icon: <FileTextOutlined />, ready: true },
  { key: '/olist/data', label: '07 数据管理', icon: <DatabaseOutlined />, ready: true },
]
const LEGACY_PATHS = ['/workbench', '/diagnostics', '/orders', '/sellers', '/lab', '/reports', '/data']

function useDocumentTitle(title: string) {
  useEffect(() => { document.title = title }, [title])
}

/** 统一工作空间切换器：切换时清空另一业务空间的筛选条件 */
function InDevelopment({ name }: { name: string }) {
  return (
    <div className="page-head">
      <div className="page-title-row">
        <div><h1 className="page-title">{name}</h1><div className="page-desc">该模块属于后续开发阶段，当前版本尚未开放</div></div>
        <SourceTag type="历史实测" />
      </div>
      <Alert type="info" showIcon message={`${name} · 开发中`}
        description="当前版本完整开放「01 工作台」「02 经营诊断」「03 订单风险与客户干预」。为避免出现可点击但无实际功能的按钮，本页暂不提供模拟操作。" />
    </div>
  )
}

function LegacyRedirect() {
  const location = useLocation()
  const navigate = useNavigate()
  useEffect(() => {
    navigate(`${OLIST_PREFIX}${location.pathname}${location.search}`, { replace: true })
  }, [location.pathname, location.search, navigate])
  return null
}

function OlistShell() {
  const navigate = useNavigate()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const [collapsed, setCollapsed] = useState(false)
  useDocumentTitle('DecisionFlow · Olist 电商经营工作空间')

  const filters: Filters = useMemo(() => ({
    start_month: params.get('start_month') || undefined,
    end_month: params.get('end_month') || undefined,
    category: params.get('category') || undefined,
    customer_state: params.get('customer_state') || undefined,
    seller_state: params.get('seller_state') || undefined,
  }), [params])

  const health = useResource(() => api.health(), [])
  const meta = useResource(() => api.meta(), [])
  const dataSets = useResource(() => api.dataDatasets(), [])
  const currentDataset = dataSets.data?.datasets.find(d => d.dataset_id === dataSets.data?.active_dataset_id)

  const setFilter = (key: keyof Filters, val?: string) => {
    const next = new URLSearchParams(params)
    if (val) next.set(key, val)
    else next.delete(key)
    setParams(next)
  }
  const resetFilters = () => {
    const next = new URLSearchParams()
    const tab = params.get('tab')
    if (tab) next.set('tab', tab)
    setParams(next)
  }
  const activeFilterCount = Object.values(filters).filter(Boolean).length
  const months = meta.data?.months || []
  const metaFilters = meta.data

  const onMenuClick = ({ key }: { key: string }) => {
    const qs = params.toString()
    navigate(key + (qs ? `?${qs}` : ''))
  }
  const goHome = () => navigate('/')

  return (
    <Layout className="app-shell">
      <Sider collapsible collapsed={collapsed} trigger={null} width={224} className="app-sider" theme="light">
        <div className="brand" onClick={goHome} title="返回 DecisionFlow 经营工作台">
          <div className="brand-mark" style={{ background: OLIST_COLOR }}>DF</div>
          {!collapsed && <div className="brand-text">
            <div className="brand-name">DecisionFlow</div>
            <div className="brand-sub">企业经营分析与策略决策平台</div>
          </div>}
        </div>
        <Menu mode="inline" selectedKeys={[location.pathname]} items={NAV.map(n => ({
          key: n.key, icon: n.icon, label: <Space size={6}>{n.label}{!n.ready && <Tag className="dev-tag">开发中</Tag>}</Space>,
        }))} onClick={onMenuClick} className="nav-menu" />
        <div className="sider-footer">
          <div className="sider-foot-line">模型 v{meta.data?.model_version || '1.0.0'}</div>
          <div className="sider-foot-line">历史数据回放模式</div>
        </div>
      </Sider>
      <Layout>
        <Header className="app-header">
          <Space size={12}>
            <Button type="text" icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              onClick={() => setCollapsed(!collapsed)} />
            <Tag color="blue" className="ws-badge">Olist 工作空间</Tag>
            <Tag icon={<HistoryOutlined />} color="processing">{currentDataset ? `${currentDataset.dataset_name} · v${currentDataset.dataset_version}` : '历史数据回放'}</Tag>
            {health.data && <span className="header-range">数据范围 {health.data.data_range.start_month} ~ {health.data.data_range.end_month}</span>}
          </Space>
          <Space size={10}>
            <Button type="link" size="small" icon={<HomeOutlined />} onClick={goHome}>经营工作台</Button>
            {health.loading ? <span className="status-line">检测服务中…</span>
              : health.error ? <Tag color="error" icon={<ReloadOutlined />} onClick={health.retry} style={{ cursor: 'pointer' }}>后端未连接 · 点击重试</Tag>
              : <Tag color="success" className="status-tag">数据状态正常</Tag>}
          </Space>
        </Header>
        <Content className="app-content">
          <div className="filter-bar">
            <span className="filter-label">全局筛选</span>
            <Select allowClear placeholder="开始月份" value={filters.start_month} onChange={v => setFilter('start_month', v)}
              options={months.map(m => ({ label: m, value: m }))} style={{ width: 128 }} />
            <span className="filter-sep">至</span>
            <Select allowClear placeholder="结束月份" value={filters.end_month} onChange={v => setFilter('end_month', v)}
              options={months.map(m => ({ label: m, value: m }))} style={{ width: 128 }} />
            <Select allowClear placeholder="全部品类" value={filters.category} onChange={v => setFilter('category', v)}
              options={(metaFilters?.categories || []).map(v => ({ label: v, value: v }))} style={{ width: 180 }} showSearch optionFilterProp="label" />
            <Select allowClear placeholder="买家州" value={filters.customer_state} onChange={v => setFilter('customer_state', v)}
              options={(metaFilters?.customer_states || []).map(v => ({ label: v, value: v }))} style={{ width: 120 }} showSearch optionFilterProp="label" />
            <Select allowClear placeholder="卖家州" value={filters.seller_state} onChange={v => setFilter('seller_state', v)}
              options={(metaFilters?.seller_states || []).map(v => ({ label: v, value: v }))} style={{ width: 120 }} showSearch optionFilterProp="label" />
            <Button onClick={resetFilters} disabled={activeFilterCount === 0}>重置</Button>
            {activeFilterCount > 0 && <Tooltip title="筛选条件已同步至全部模块，并在页面跳转时继承">
              <Tag color="blue" style={{ marginInlineEnd: 0 }}>已应用 {activeFilterCount} 项条件</Tag>
            </Tooltip>}
          </div>
          {health.error && <Alert type="error" showIcon style={{ marginBottom: 16 }}
            message="无法连接数据服务" description={`${health.error}。请确认分析服务已启动，然后点击重试。`} />}
          <Routes>
            <Route path="/workbench" element={<Workbench filters={filters} onReset={resetFilters} />} />
            <Route path="/diagnostics" element={<Diagnostics filters={filters} onReset={resetFilters} />} />
            <Route path="/orders" element={<Orders filters={filters} meta={metaFilters || undefined} />} />
            <Route path="/data" element={<DataManagement />} />
            <Route path="/sellers" element={<SellerGovernance filters={filters} />} />
            <Route path="/lab" element={<StrategyLab />} />
            <Route path="/reports" element={<ReportCenter filters={filters} />} />
            {NAV.filter(n => !n.ready).map(n =>
              <Route key={n.key} path={n.key.replace(OLIST_PREFIX, '')} element={<InDevelopment name={n.label.replace(/^\d+\s*/, '')} />} />)}
            <Route path="*" element={<Navigate to="/olist/workbench" replace />} />
          </Routes>
        </Content>
      </Layout>
    </Layout>
  )
}

function AppRoutes() {
  const location = useLocation()
  const primary = OLIST_COLOR
  return <ConfigProvider theme={{
    token: { colorPrimary: primary, colorText: '#172B4D', colorTextSecondary: '#64748B',
      colorBgLayout: '#F5F7FA', borderRadius: 8, fontFamily: 'Inter, "Source Han Sans SC", "Microsoft YaHei", sans-serif' },
    components: { Menu: { itemSelectedBg: '#EBF1FF', itemSelectedColor: primary } },
  }}>
    <Routes>
      <Route path="/" element={<Navigate to="/olist/workbench" replace />} />
      <Route path="/olist/*" element={<OlistShell />} />
      {LEGACY_PATHS.map(p => <Route key={p} path={p} element={<LegacyRedirect />} />)}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  </ConfigProvider>
}

export default function App() {
  return <BrowserRouter><AppRoutes /></BrowserRouter>
}
