export interface Filters {
  start_month?: string
  end_month?: string
  category?: string
  customer_state?: string
  seller_state?: string
}

export interface Health {
  status: string
  n_orders: number
  data_range: { start_month: string; end_month: string }
  model_version: string
  models?: { historical_risk: string; callback_risk: string; strict_callback_risk: string }
  default_version?: string
}

export interface MetaFilters {
  months: string[]
  categories: string[]
  customer_states: string[]
  seller_states: string[]
  data_range: { start_month: string; end_month: string }
  total_orders: number
  model_version: string
  is_historical_replay: boolean
}

export interface Insight {
  id: string
  title: string
  evidence: string
  baseline: string
  scope: string
  action: string
  link: string
}

export interface Overview {
  scope: Filters
  data_status: 'ok' | 'no_qualified_sellers' | 'no_scored' | 'empty'
  data_range: { start_month: string | null; end_month: string | null; is_historical_replay: boolean }
  n_orders: number
  n_scored: number
  n_negative: number
  n_delayed_negative: number
  n_ontime_negative: number
  n_delayed_scored: number
  n_ontime_scored: number
  negative_rate_pct: number | null
  delayed_rate_pct: number | null
  delayed_negative_rate_pct: number | null
  ontime_negative_rate_pct: number | null
  delayed_negative_share_pct: number | null
  ontime_negative_share_pct: number | null
  avg_fulfillment_days: number | null
  avg_item_price_brl: number | null
  item_sales_brl: number | null
  avg_order_payment_brl: number | null
  qualified_sellers: number
  high_risk_sellers: number
  positive_excess_total: number | null
  top20_coverage_pct: number | null
  dq_time_anomaly_orders: number
  data_quality_scope: string
  auto_insights: Insight[]
}

export interface TrendRow {
  month: string
  n_orders: number
  n_scored: number
  n_negative: number
  negative_rate_pct: number | null
  delayed_rate_pct: number | null
  item_sales_brl: number | null
  avg_fulfillment_days: number | null
  avg_order_payment_brl: number | null
  covered_days: number
  days_in_month: number
  date_span_days: number
  is_complete_month: boolean
  coverage_status: string
  active_days: number
  sample_status: string
  is_low_sample: boolean
  completeness_note: string | null
}

export interface BadReviewRow {
  label: string
  n: number
  bad: number
  rate_pct: number | null
  share_pct: number | null
  ci_lo_pct: number | null
  ci_hi_pct: number | null
}

export interface FulfillmentStage {
  stage: string
  unit: string
  n: number
  p50: number | null
  p90: number | null
  p95: number | null
  anomaly_count: number
  missing_count: number
}

export interface Fulfillment {
  order_type: string
  n_orders: number
  stages: FulfillmentStage[]
  note: string
}

export interface HeatCell {
  actual_span: string
  deviation_bin: string
  n: number
  bad: number
  rate_pct: number | null
  ci_lo_pct: number | null
  ci_hi_pct: number | null
}

export interface CrossCell {
  actual_span: string
  promise_status: string
  n: number
  bad: number
  rate_pct: number | null
  ci_lo_pct: number | null
  ci_hi_pct: number | null
}

export interface PromiseDiag {
  cross: CrossCell[]
  heatmap: HeatCell[]
  n_scored: number
  n_negative: number
  deviation_bins: { bins: string[]; labels: string[]; right: boolean }
  business_insight: {
    text: string
    diff_pp: number | null
    n: number
    n_late: number
    n_ontime: number
    strength: string
    scope: string
  }
  note: string
}

export interface DailyPoint {
  actual_days: number
  n: number
  bad: number
  rate_pct: number | null
  ci_lo_pct: number | null
  ci_hi_pct: number | null
}

export interface DailyCurve {
  scope: Filters
  ref_threshold_days: number
  n_scored: number
  series: DailyPoint[]
  note: string
}

export interface ThresholdResult {
  scope: Filters
  threshold_days: number
  groups: { group: string; n: number; bad: number; rate_pct: number | null; share_pct: number | null; ci_lo_pct: number | null; ci_hi_pct: number | null }[]
  diff_pp: number | null
  note: string
}

export interface TopicRow {
  topic: string
  label: string
  n: number
  hit_rate_pct: number | null
  delayed_hit_rate_pct: number | null
  ontime_hit_rate_pct: number | null
  diff_pp: number | null
}

export interface Topics {
  n_negative_texts: number
  n_delayed_negative_texts: number
  n_ontime_negative_texts: number
  topics: TopicRow[]
  note: string
}

export interface DataQualityItem {
  code: string
  label: string
  n: number
  scope: string
}

export interface DataQuality {
  scope: Filters
  n_orders: number
  n_scored: number
  items: DataQualityItem[]
  note: string
}

export interface SellerRow {
  rank: number
  single_seller_id: string
  seller_state: string
  main_category: string
  n: number
  bad: number
  rate: number
  ci_lo: number
  ci_hi: number
  benchmark: number
  expected: number
  _excess: number
  rate_smooth: number
  excess_smooth: number
}

export interface SellerRanking {
  scope: Filters
  sort_by: string
  reference_basis: string
  total_qualified: number
  rows: SellerRow[]
}

// ---------------------------------------------------------------------------
// P3「03 订单风险与客户干预」
// ---------------------------------------------------------------------------

export interface OrderInputs {
  item_price: number
  freight_value: number
  item_n: number
  weight_kg: number
  seller_count: number
  category: string
  customer_state: string
  seller_state: string
  payment_installments: number
  order_purchase_timestamp: string
  order_approved_at: string | null
  order_delivered_carrier_date: string | null
  order_estimated_delivery_date: string
  order_delivered_customer_date: string
}

export interface OrderSample {
  label: string
  order_id: string
  inputs: OrderInputs
}

export interface RiskFactor {
  feature: string
  label: string
  value: number
  log_odds_contribution: number
}

export interface Assessment {
  model_version: string
  model_family: string
  scope_tag: string
  prediction_point: string
  review_status_as_of: string
  risk_probability: number
  risk_score_note: string
  risk_level: string
  risk_percentile: number
  thresholds: { high: number; medium: number; basis: string }
  positive_risk_factors: RiskFactor[]
  protective_factors: RiskFactor[]
  recommended_actions: { code: string; text: string }[]
  data_quality_warnings: string[]
  hint: string
}

export interface CallbackDate {
  delivery_date: string
  n_delivered: number
  n_already_reviewed: number
  n_eligible: number
  n_eligible_at_batch: number
  n_negative_at_batch: number
}

export interface CallbackRow {
  priority: number
  order_id: string
  risk_score: number
  risk_level: string
  risk_percentile: number
  delay_days: number | null
  total_days: number | null
  category: string
  main_risk_factor: string
  suggested_action: string
  label_observed: number
  actual_negative: number | null
  batch_generated_at: string
  review_status_at_batch: string
  eligible_at_batch: number
  callback_execution_status: string
}

export interface AfterSalesRow {
  order_id: string
  visible_review_score_at_batch: number
  delay_days: number | null
  total_days: number | null
  category: string
  action: string
}

export interface CallbackBatch {
  as_of_date: string
  scope: Filters
  capacity: number
  model_version: string
  model_family: string
  batch_generated_at: string
  date_basis: string
  label_basis: string
  high_threshold_pct: number
  kpi: {
    n_delivered: number
    n_already_reviewed: number
    n_reviewed_at_batch: number
    n_eligible: number
    n_high_risk: number
    capacity: number
    n_suggested: number
    n_after_sales: number
    n_observed: number
    observability_rate_pct: number | null
    n_list_observed: number
    list_observability_rate_pct: number | null
  }
  callback_list: CallbackRow[]
  after_sales_list: AfterSalesRow[]
  note: string
}

export interface StrategyMetric {
  strategy: string
  capacity_per_day: number
  n_candidates: number
  n_selected: number
  n_list_observed: number
  n_list_unobserved: number
  list_observability_rate_pct: number | null
  n_pool_observed: number
  pool_observability_rate_pct: number | null
  observed_base_rate_pct: number | null
  observed_negatives_in_pool: number
  observed_negatives_in_list: number
  precision_at_k_pct: number | null
  recall_at_k_pct: number | null
  lift_at_k: number | null
}

export interface HistoryValidation {
  scope: Filters
  scope_note: string
  capacity_per_day: number
  seed: number
  model_family: string
  date_basis: string
  label_basis: string
  data_status: 'ok' | 'no_candidates' | 'no_observed_labels' | 'single_class' | 'low_sample'
  data_status_note: string
  business_conclusion: string | null
  n_candidates: number
  n_labeled: number
  observability_rate_pct: number | null
  strategies: StrategyMetric[]
  model_metrics: { model: string; n: number; auc: number | null; pr_auc: number | null; brier: number | null; base_rate_pct: number | null }[]
  calibration: { bin: string; n: number; predicted_mean_pct: number; observed_negative_pct: number }[]
  coverage_curve: Record<string, any>[]
  random_replay_range: { seeds: number; mean_pct?: number | null; std_pct?: number | null; min_pct: number | null; max_pct: number | null; p2_5_pct?: number | null; p97_5_pct?: number | null } | null
  high_threshold: number | null
  note: string
}

// P3.5「逾期订单预警」
export interface OverdueAlertRow {
  priority: number
  order_id: string
  risk_tier: string
  tier_label: string
  overdue_days: number
  waited_days: number
  carrier_handed_off: number
  seller_count: number
  item_n: number
  category: string
  customer_state: string
  seller_state: string
  suggested_action: string
  is_first_contact: number
  last_simulated_contact_date: string | null
  simulated_contact_count: number
  trigger_reasons: string[]
  visible_timeline: { 事件: string; 时间: string; 状态: string }[]
}

export interface OverdueAfterSalesRow {
  order_id: string
  overdue_days: number
  visible_review_score: number
  category: string
  action: string
  visible_timeline: { 事件: string; 时间: string; 状态: string }[]
}

export interface OverdueAlert {
  as_of_date: string
  snapshot_time: string
  scope: Filters
  capacity: number
  cooldown_days: number
  lookback_days: number
  strategy: string
  strategy_label: string
  escalation_override: boolean
  date_basis: string
  allowed_variables: string
  forbidden_variables: string
  kpi: {
    n_unsigned: number
    n_overdue: number
    n_overdue_negative: number
    n_overdue_other_review: number
    n_overdue_unreviewed: number
    n_alerted: number
    n_suppressed_repeat: number
    n_first_contact: number
    n_repeat_contact: number
    n_urgent_pending: number
    first_contact_share_pct: number | null
    tier_counts: Record<string, number>
  }
  alert_list: OverdueAlertRow[]
  after_sales_list: OverdueAfterSalesRow[]
  contact_log: Record<string, unknown>[]
  replay_scope_note: string
  note: string
}

export interface OverdueRiskByDay {
  rows: { overdue_day: number; n_risk_set_start_of_day: number; n_at_risk_unsigned: number;
          n_first_negative_on_day: number; first_negative_rate_pct: number | null;
          n_negative_cumulative: number; cumulative_negative_rate_pct: number | null }[]
  summary: Record<string, string | number | null>
}

export interface OverdueStrategyRow {
  strategy: string
  strategy_label: string
  n_tasks: number
  n_unique_orders: number
  n_suppressed_repeat: number
  task_observed: number
  task_negative_hits: number
  n_unobserved_tasks: number
  task_observability_rate_pct: number | null
  task_precision_pct: number | null
  task_hit_rate_pct: number | null
  task_lift: number | null
  n_first_contact_tasks: number
  n_repeat_tasks: number
  first_contact_task_share_pct: number | null
  avg_contacts_per_order: number | null
  n_target_negative_orders: number
  order_coverage_n: number
  order_coverage_denominator: number
  order_coverage_pct: number | null
  n_urgent_pending: number
  urgent_pending_mean: number | null
  urgent_first_contact_wait_days: number | null
  capacity_utilization_pct: number | null
}

export interface OverdueStrategyComparison {
  start_date: string
  end_date: string
  capacity_per_day: number
  cooldown_days: number
  escalation_override: boolean
  seed: number
  data_status: string
  n_candidates: number
  n_target_negative_orders: number
  random_replay_count: number
  random_single_run: OverdueStrategyRow | null
  rows: OverdueStrategyRow[]
  task_definition: string
  order_definition: string
  note: string
}

export interface OverdueAudit {
  raw_order_audit: {
    raw_orders: number
    replayable_delivered: number
    excluded_orders: number
    status_counts: Record<string, number>
    data_start: string
    data_end: string
    rows: Record<string, unknown>[]
    disclosure: string
  }
  modeling_feasibility: { 维度: string; 现状: string; 结论: string }[]
}

export interface CsvImportResult {
  n_total: number
  n_valid: number
  n_invalid: number
  model_version: string
  rows: { row: number; valid: boolean; risk_probability?: number; risk_level?: string;
          risk_percentile?: number; main_risk_factor?: string; warnings?: string[]; error?: string }[]
}

export interface WorkspaceFeature {
  id: string
  label: string
  status: 'available' | 'planned'
}

export interface Workspace {
  questions?: string[]
  workspace_id: string
  workspace_name: string
  short_name: string
  tagline: string
  description: string
  status: 'available' | 'in_development'
  status_label: string
  theme_color: string
  route_prefix: string
  entry_route: string
  api_prefix: string
  legacy_api_prefix: string | null
  supported_features: WorkspaceFeature[]
  data_source: string
  model_versions: Record<string, string>
}

export interface PlatformWorkspaces {
  platform: string
  product_name: string
  api_version: string
  registration_fields: string[]
  workspaces: Workspace[]
  note: string
}

export interface WorkspaceRuntimeHealth {
  status: 'available' | 'unavailable'
  backend_url?: string
  release_version?: string
  model_version?: string
  model_sha256?: string
  n_rows?: number
  reason?: string
}

export interface PlatformHealth {
  status: string
  platform: string
  api_version: string
  backend_port: number
  cors_origins: string[]
  workspaces: Record<string, string>
  workspaces_health?: Record<string, WorkspaceRuntimeHealth>
  namespaces: Record<string, string>
}

