export const phases = ['冰点', '启动', '发酵', '主升', '高潮', '分歧切换', '退潮', '混沌'] as const;
export const roles = ['总龙头', '板块中军', '补涨龙', '穿越龙', '核心小弟', '节点票', '后排跟风'] as const;
export type Phase = typeof phases[number];
export type Role = typeof roles[number];
type NumberOrNull = number | null;
type Source = 'human' | 'algorithm';
type StockKind = 'previous' | 'active' | 'down' | 'broken' | 'up';

export interface Environment {
  date: string;
  phase: Phase;
  phase_source: Source;
  traffic_light: string;
  light_label: Phase;
  discipline_rule: string;
  market_volume_trillion: NumberOrNull;
  market_volume_delta: NumberOrNull;
  index_resonance: { label: string; indices: Record<string, number> };
  max_board: NumberOrNull;
  limit_up_count: NumberOrNull;
  broken_count: NumberOrNull;
  broken_rate: NumberOrNull;
  limit_down_count: NumberOrNull;
  nuke_count: NumberOrNull;
  tier_promotion_rates: Record<'1_to_2' | '2_to_3' | '3_to_4_plus', {
    numerator: NumberOrNull; denominator: NumberOrNull; rate_pct: NumberOrNull;
  }>;
  prev_limit_up_premium: NumberOrNull;
  top_themes_counts: Record<string, number>;
}

export interface StockIdentity {
  symbol: string;
  name: string;
}

export interface Stock extends StockIdentity {
  code: string;
  theme: string;
  kind: StockKind;
  boards: NumberOrNull;
  change_pct: NumberOrNull;
  first_seal: string | null;
  amount: NumberOrNull;
  turnover_pct: NumberOrNull;
  price?: number;
  state?: 'sealed' | 'broken' | 'previous' | 'down' | 'active' | 'ambiguous';
  yesterday_boards?: NumberOrNull;
  seal_amount?: NumberOrNull;
  open_count?: NumberOrNull;
  break_time?: string | null;
  last_seal?: string | null;
  industry?: string | null;
  limit_up_price?: NumberOrNull;
  recent_stat?: Record<string, unknown> | null;
  concepts?: string[];
  attribution_status?: string;
  price_source?: string;
  source_event_time?: string;
  mark: {
    trade_date?: string;
    symbol?: string;
    theme_override?: string | null;
    role?: Role | null;
    cycle_parent_id?: string | null;
    is_promoted?: 0 | 1;
    note?: string | null;
    updated_at?: string;
  };
}

export interface SkeletonStock extends Stock {
  role: Role;
  role_source: Source;
  chip_quality: string;
  reg_badge: string | null;
  pct_chg: NumberOrNull;
  turnover_rate: NumberOrNull;
  first_limit_time: string | null;
  note: string | null;
  lifecycle: {
    date: string; board_tag: string; pct_chg: NumberOrNull; seal_time: string | null;
    turnover_rate: NumberOrNull; amount: NumberOrNull; note: string | null;
  }[];
}

export interface SectorDetail {
  skeleton: SkeletonStock[];
  crowd_sessions: Record<'early' | 'midday' | 'late' | 'unknown', Stock[]>;
  ladder: { board: number; count: number; broken_count: number; is_gap: boolean }[];
}

export interface SectorSummary {
  theme: string;
  limit_up_count: number;
  broken_count: NumberOrNull;
  known_broken_count: number;
  total_amount: number;
  state_label: string;
  flow_summary: string;
}

export interface Panorama {
  days: Environment[];
  cycles: Cycle[];
}

export interface Cycle extends CycleWrite {
  updated_at?: string;
  leader_symbol?: string;
  leader_name: string | null;
  parent_crack_date: string | null;
  parent_ceiling_board: NumberOrNull;
  crack_date?: string;
  is_breakout_upgrade: boolean;
  points: (StockIdentity & { date: string; board: number; label: string; event_type: string })[];
  node_stocks: { date: string; symbol: string | null; name?: string; label: string }[];
  attached_stocks?: (StockIdentity & { date: string })[];
}

export interface IntradayTracks {
  available: boolean;
  reason: string | null;
  basis: string;
  tracks: { theme: string; points: { time: string; value: number; inflection: boolean }[] }[];
}

export interface MicroEvents {
  minute_evidence: boolean;
  shatter_sync_events: (StockIdentity & {
    response_symbol: string; response_name: string; delta_seconds: number; anchor_seconds: number;
    relation_type: 'negative_follow' | 'same_catchup' | 'cross_surge';
    timing_basis: 'source_timestamp' | 'observed_transition';
    mini_series: Record<string, { time: string; pct: number }[]>;
  })[];
  drive_rankings: (StockIdentity & {
    responses: (StockIdentity & { delta_seconds: number })[];
    agg_more_count: number;
  })[];
}

export interface RiskProbeData {
  recent_broken_feedback: (StockIdentity & {
    theme: string; prev_board: number; broken_date: string; today_pct: NumberOrNull; feedback_tag: string;
  })[];
  conclusion: string;
  regulatory_watch: (StockIdentity & {
    board: NumberOrNull; dev_10d_pct: NumberOrNull; dev_30d_pct: NumberOrNull;
    remaining_10d_pct: NumberOrNull; alert_level: string; basis_note: string;
  })[];
}

export interface Decision {
  resonance_checklist: { title: string; status: 'pass' | 'fail' | 'wait'; evidence: string }[];
  tomorrow_anchors: Anchors;
  daily_memo: string;
}

export interface CockpitSnapshot {
  schema: 'cn-cockpit-v1';
  status: 'historical' | 'stale' | 'partial' | 'current' | 'closed';
  date: string;
  available_dates: string[];
  sources: Record<string, { status: string; source?: string; [key: string]: unknown }>;
  observed_at: string;
  collection_error: string | null;
  environment: Environment;
  month_panorama: Panorama;
  risk_probe: RiskProbeData;
  sectors_overview: SectorSummary[];
  sector_details: Record<string, SectorDetail>;
  intraday_sector_tracks: IntradayTracks;
  micro_events: MicroEvents;
  decision_cockpit: Decision;
}

export type CockpitResponse = CockpitSnapshot | {
  status: 'unavailable'; date: string | null; error: string; available_dates: string[];
};

export interface AuthStatus { enabled: boolean; authorized: boolean }

export interface CycleWrite {
  cycle_id: string;
  name?: string | null;
  theme?: string | null;
  parent_cycle_id?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  anchor_symbol?: string | null;
  node_date?: string | null;
  node_type?: string | null;
  note?: string | null;
  delete?: boolean;
}

export interface RoleWrite {
  trade_date: string;
  symbol: string;
  theme_override?: string;
  role?: Role | null;
  cycle_parent_id?: string;
  note?: string;
  is_promoted?: boolean;
  delete?: boolean;
}

export type Anchors = Record<'emotion' | 'entry' | 'exclusion', string>;

export interface JournalWrite {
  trade_date: string;
  phase_override: Phase | null;
  memo_text: string;
  tomorrow_anchors: Anchors;
}
