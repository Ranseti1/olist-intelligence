import type {
  Assessment, BadReviewRow, CallbackBatch, CallbackDate, CsvImportResult,
  DataQuality, DailyCurve, Filters, Fulfillment, Health, HistoryValidation,
  MetaFilters, OrderInputs, OrderSample, Overview, OverdueAlert, OverdueAudit,
  OverdueRiskByDay, OverdueStrategyComparison, OverdueStrategyRow, PlatformHealth, PlatformWorkspaces,
  PromiseDiag, SellerRanking, ThresholdResult, Topics, TrendRow,
} from './types'

// 统一同源 API 根路径，由 Vite 开发代理 / 生产网关按工作空间前缀转发；
// 仅在部署到独立后端域名时通过 VITE_API_BASE 显式覆盖。
export const API_BASE = ((import.meta.env.VITE_API_BASE as string) || '').replace(/\/$/, '')

export const apiPath = (path: string): string => `${API_BASE}/api/v1${path}`

// 当前 Olist 活动数据集；切换数据集后整页刷新，避免残留前序数据集结果
const DATASET_STORAGE_KEY = 'decisionflow_olist_dataset_id'
let activeDatasetId: string | null = sessionStorage.getItem(DATASET_STORAGE_KEY)
export const setActiveDataset = (id: string | null) => {
  activeDatasetId = id
  if (id) sessionStorage.setItem(DATASET_STORAGE_KEY, id)
  else sessionStorage.removeItem(DATASET_STORAGE_KEY)
}

const SIM_DATE_KEY = 'decisionflow_olist_as_of_date'
export const getSimulatedBusinessDate = (): string | null => sessionStorage.getItem(SIM_DATE_KEY)
export const setSimulatedBusinessDate = (date: string | null) => {
  if (date) sessionStorage.setItem(SIM_DATE_KEY, date)
  else sessionStorage.removeItem(SIM_DATE_KEY)
}
export const getActiveDataset = () => activeDatasetId

const isOlistPath = (path: string) => !path.startsWith('/platform') && !path.startsWith('/data')
const withDataset = (path: string, params: object) =>
  (activeDatasetId && isOlistPath(path)) ? { ...params, dataset_id: activeDatasetId } : params

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export function qs(params: object): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(params as Record<string, unknown>)) {
    if (v !== undefined && v !== null && v !== '') sp.set(k, String(v))
  }
  const s = sp.toString()
  return s ? `?${s}` : ''
}

async function get<T>(path: string, params: object = {}): Promise<T> {
  const res = await fetch(`${apiPath(path)}${qs(withDataset(path, params))}`)
  return handle<T>(res)
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(apiPath(path), {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  return handle<T>(res)
}

async function put<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(apiPath(path), {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  return handle<T>(res)
}

async function del<T>(path: string): Promise<T> {
  const res = await fetch(apiPath(path), { method: 'DELETE' })
  return handle<T>(res)
}

export async function downloadPostCsv(path: string, body: unknown, filename: string): Promise<void> {
  const res = await fetch(apiPath(path), {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!res.ok) {
    let detail = `导出失败（HTTP ${res.status}）`
    try { const j = await res.json(); if (j?.detail) detail = j.detail } catch { /* ignore */ }
    throw new ApiError(res.status, detail)
  }
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

async function upload<T>(path: string, form: FormData): Promise<T> {
  const res = await fetch(apiPath(path), { method: 'POST', body: form })
  return handle<T>(res)
}

async function handle<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `请求失败（HTTP ${res.status}）`
    try {
      const body = await res.json()
      if (body?.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch { /* ignore */ }
    throw new ApiError(res.status, detail)
  }
  return res.json() as Promise<T>
}

export const api = {
  health: () => get<Health>('/health'),
  meta: () => get<MetaFilters>('/metadata/filters'),
  overview: (f: Filters) => get<Overview>('/metrics/overview', f),
  trends: (f: Filters) => get<{ scope: Filters; rows: TrendRow[]; note: string }>('/metrics/trends', f),
  badReviews: (f: Filters, dimension: string) =>
    get<{ dimension: string; scope: Filters; rows: BadReviewRow[] }>('/diagnostics/bad-reviews', { ...f, dimension }),
  fulfillment: (f: Filters, orderType: string) =>
    get<Fulfillment>('/diagnostics/fulfillment', { ...f, order_type: orderType }),
  promise: (f: Filters) => get<PromiseDiag>('/diagnostics/promise', f),
  dailyCurve: (f: Filters, thresholdDays: number) =>
    get<DailyCurve>('/diagnostics/daily-curve', { ...f, threshold_days: thresholdDays }),
  threshold: (f: Filters, thresholdDays: number) =>
    get<ThresholdResult>('/diagnostics/threshold', { ...f, threshold_days: thresholdDays }),
  topics: (f: Filters) => get<Topics>('/diagnostics/topics', f),
  dataQuality: (f: Filters) => get<DataQuality>('/diagnostics/data-quality', f),
  sellerRanking: (f: Filters, topN = 5, sortBy = 'excess') =>
    get<SellerRanking>('/sellers/ranking', { ...f, top_n: topN, sort_by: sortBy }),
  // P4 商家治理
  sellerGovContext: (params: Record<string, unknown> = {}) => get<any>('/sellers/governance/context', params),
  sellerGovOverview: (params: Record<string, unknown> = {}) => get<any>('/sellers/governance/overview', params),
  sellerGovPriority: (params: Record<string, unknown> = {}) => get<any>('/sellers/governance/priority', params),
  sellerGovDiagnosis: (sellerId: string, params: Record<string, unknown> = {}) =>
    get<any>('/sellers/governance/diagnosis', { seller_id: sellerId, ...params }),
  sellerGovCapacity: (params: Record<string, unknown> = {}) => get<any>('/sellers/governance/capacity', params),
  sellerGovTemporal: (params: Record<string, unknown> = {}) => get<any>('/sellers/governance/temporal', params),
  sellerGovExportUrl: (params: Record<string, unknown> = {}) =>
    apiPath('/sellers/governance/priority/export.csv') + qs(withDataset('/sellers/governance/priority/export.csv', params)),
  // P5 策略实验室与方案保存
  labCatalog: () => get<any>('/lab/catalog'),
  labRun: (body: { strategy_type: string; parameters: Record<string, unknown> }) => post<any>('/lab/run', body),
  scenarios: (workspaceId = 'olist', strategyType?: string) =>
    get<any>('/scenarios', { workspace_id: workspaceId, ...(strategyType ? { strategy_type: strategyType } : {}) }),
  scenarioCreate: (body: Record<string, unknown>) => post<any>('/scenarios', body),
  scenarioCompare: (body: { scenario_ids: string[]; current_context?: Record<string, unknown> }) =>
    post<any>('/scenarios/compare', body),
  scenarioRename: (id: string, name: string) => put<any>(`/scenarios/${id}/rename`, { scenario_name: name }),
  scenarioCopy: (id: string, name?: string) => post<any>(`/scenarios/${id}/copy`, { scenario_name: name }),
  scenarioDelete: (id: string) => del<any>(`/scenarios/${id}`),
  scenariosExportUrl: (workspaceId = 'olist', ids?: string[]) =>
    apiPath('/scenarios/export.csv') + qs({ workspace_id: workspaceId, ...(ids?.length ? { scenario_ids: ids.join(',') } : {}) }),
  // P6 报告中心与生成时快照
  reportCatalog: (workspaceId = 'olist') => get<any>('/reports/catalog', { workspace_id: workspaceId }),
  reportsList: (workspaceId = 'olist') => get<any>('/reports', { workspace_id: workspaceId }),
  reportGenerate: (body: Record<string, unknown>) => post<any>('/reports/generate', body),
  reportDetail: (id: string) => get<any>(`/reports/${id}`),
  reportCopy: (id: string, reportName?: string) => post<any>(`/reports/${id}/copy`, { report_name: reportName }),
  reportDelete: (id: string) => del<any>(`/reports/${id}`),
  reportRegenerate: (id: string) => post<any>(`/reports/${id}/regenerate`, {}),
  reportDownloadUrl: (id: string, format: string) => apiPath(`/reports/${id}/download`) + `?format=${format}`,
  // P3
  orderSamples: () => get<OrderSample[]>('/orders/samples'),
  assessOrder: (body: { order: OrderInputs; model_version: string; scope_tag: string; review_status_as_of?: string }) =>
    post<Assessment>('/orders/assess', body),
  callbackDates: (f: Filters) => get<{ dates: CallbackDate[]; n_dates: number; note: string }>('/orders/callback/dates', f),
  callbackBatch: (f: Filters, asOfDate: string, capacity: number, modelVersion: string) =>
    get<CallbackBatch>('/orders/callback/batch', { ...f, as_of_date: asOfDate, capacity, model_version: modelVersion }),
  callbackImport: (rows: Record<string, unknown>[], modelVersion: string) =>
    post<CsvImportResult>('/orders/callback/import', { rows, model_version: modelVersion }),
  historyValidation: (f: Filters, capacity: number, seed = 42, modelVersion = 'v1.2') =>
    get<HistoryValidation>('/orders/history/validation', { ...f, capacity, seed, model_version: modelVersion }),
  // P3.5 逾期订单预警
  overdueAudit: () => get<OverdueAudit>('/orders/overdue/audit'),
  overdueDates: (f: Filters) => get<{ dates: string[]; n_dates: number; snapshot_time: string; date_basis: string }>('/orders/overdue/dates', f),
  overdueAlerts: (f: Filters, asOfDate: string, capacity: number, cooldownDays: number,
                  strategy = 'first_contact_priority', escalationOverride = true) =>
    get<OverdueAlert>('/orders/overdue/alerts', { ...f, as_of_date: asOfDate, capacity,
      cooldown_days: cooldownDays, strategy, escalation_override: escalationOverride }),
  overdueRiskByDay: (maxDays = 30) => get<OverdueRiskByDay>('/orders/overdue/risk-by-day', { max_days: maxDays }),
  overdueStrategyComparison: (f: Filters, capacity = 50, cooldownDays = 7,
                              escalationOverride = true, randomSeeds = 100) =>
    get<OverdueStrategyComparison>('/orders/overdue/strategy-comparison', { ...f, capacity,
      cooldown_days: cooldownDays, escalation_override: escalationOverride, random_seeds: randomSeeds }),
  overdueSensitivity: () => get<{ rows: OverdueStrategyRow[]; n_configs: number }>('/orders/overdue/sensitivity'),
  overduePeriodValidation: () => get<{ rows: OverdueStrategyRow[]; periods: string[] }>('/orders/overdue/period-validation'),
  // P3.8A 数据管理中心
  dataWorkspaces: () => get<{ workspaces: any[] }>('/data/workspaces'),
  dataContract: () => get<any>('/data/contract'),
  dataDatasets: () => get<{ active_dataset_id: string; datasets: any[] }>('/data/datasets'),
  dataCreateDataset: (body: { dataset_name: string; dataset_type: 'sandbox' | 'custom'; from_dataset_id?: string }) =>
    post<{ dataset: any }>('/data/datasets', body),
  dataActivateDataset: (datasetId: string) => post<{ active_dataset_id: string; dataset: any }>(`/data/datasets/${datasetId}/activate`, {}),
  dataRollbackDataset: (datasetId: string, version: number) =>
    post<{ dataset: any; active_version: number }>(`/data/datasets/${datasetId}/rollback`, { version }),
  dataDatasetMetrics: (datasetId: string) => get<{ metrics: any }>(`/data/datasets/${datasetId}/metrics`),
  dataDatasetQuality: (datasetId: string) => get<{ total: number; by_level: any; issues: any[] }>(`/data/datasets/${datasetId}/quality`),
  dataLifecycle: (datasetId: string, asOfDate?: string) => get<any>(`/data/datasets/${datasetId}/lifecycle`,
    asOfDate ? { as_of_date: asOfDate } : {}),
  dataTemplateUrl: (table: string) => apiPath(`/data/templates/${table}`),
  dataImportPreview: (form: FormData) => upload<any>('/data/imports/preview', form),
  dataImportConfirm: (datasetId: string, importId: string) =>
    post<any>('/data/imports/confirm', { dataset_id: datasetId, import_id: importId }),
  dataImportCancel: (datasetId: string, importId: string) =>
    post<any>('/data/imports/cancel', { dataset_id: datasetId, import_id: importId }),
  dataQuarantineUrl: (datasetId: string, importId: string) =>
    apiPath(`/data/imports/${importId}/quarantine.csv`) + `?dataset_id=${encodeURIComponent(datasetId)}`,
  sampleReports: () => get<{ items: Array<{ filename: string; label: string; workspace: string; pages: number; url: string }> }>('/sample-reports'),
}

export function downloadCsv(filename: string, rows: Record<string, unknown>[]): void {
  if (!rows.length) return
  const headers = Object.keys(rows[0])
  const escape = (v: unknown) => {
    const s = v === null || v === undefined ? '' : String(v)
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
  }
  const csv = '\uFEFF' + [headers.join(','), ...rows.map(r => headers.map(h => escape(r[h])).join(','))].join('\n')
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

export function pct(v: number | null | undefined, digits = 2): string {
  return v === null || v === undefined ? '暂无有效评价' : `${v.toFixed(digits)}%`
}

export function num(v: number | null | undefined, digits = 0): string {
  return v === null || v === undefined ? '—' : v.toLocaleString('zh-CN', { maximumFractionDigits: digits, minimumFractionDigits: digits })
}