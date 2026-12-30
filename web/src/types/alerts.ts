// Domain types split from web/src/types.ts (v0.11.5)

export type AlertRuleType =
  | 'price_breakout'
  | 'daily_pct_change'
  | 'high_impact_news'
  | 'ai_direction_flip'
  | 'indicator_signal';

export interface AlertRuleItem {
  rule_id: string;
  symbol: string;
  rule_type: AlertRuleType;
  enabled: boolean;
  params: Record<string, unknown>;
  cooldown_minutes: number;
  desktop_notify: boolean;
  last_triggered_at?: string | null;
  last_observed_value?: string | null;
  note: string;
  created_at: string;
  updated_at: string;
}

export interface AlertRulesResponse {
  rules: AlertRuleItem[];
}

export interface AlertEventItem {
  event_id: string;
  rule_id?: string | null;
  symbol: string;
  rule_type: AlertRuleType | string;
  severity: 'info' | 'warning' | 'critical' | string;
  title: string;
  message: string;
  observed_value?: string | null;
  payload: Record<string, unknown>;
  is_read: boolean;
  triggered_at: string;
  read_at?: string | null;
}

export interface AlertEventsResponse {
  events: AlertEventItem[];
  unread_count: number;
  total: number;
}

export interface MarketStreamQuoteDeltaItem {
  symbol: string;
  last_price: number;
  prev_close?: number | null;
  pct_change?: number | null;
  volume: number;
  last_trade_date: string;
}

export interface MarketStreamQuoteDeltaPayload {
  items: MarketStreamQuoteDeltaItem[];
  ts: string;
}

export interface MarketStreamAlertPayload {
  event: AlertEventItem;
  unread_count: number;
}

