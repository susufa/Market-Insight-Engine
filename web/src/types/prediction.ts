// Domain types split from web/src/types.ts (v0.11.5)
import type { Timeframe } from './market';
import type { PredictionResult } from './analytics';

export type PredictionExecutionMode = 'recommended' | 'compare_all';
export type PredictionDevicePreference = 'auto' | 'cpu' | 'gpu';

export interface PredictionRunRequest {
  symbol: string;
  timeframe?: Timeframe;
  horizon?: number;
  mode?: PredictionExecutionMode;
  model_name?: string;
  model_id?: string | null;
  model_family?: string | null;
  force_retrain?: boolean;
  device_preference?: PredictionDevicePreference;
  allow_synthetic?: boolean;
}

export interface PredictionConsensus {
  total_models: number;
  bullish_count: number;
  bearish_count: number;
  neutral_count: number;
  agreement_level: 'strong' | 'moderate' | 'divergent';
  consensus_direction: 'bullish' | 'bearish' | 'neutral' | 'mixed';
  consensus_return_low: number;
  consensus_return_high: number;
  summary_text: string;
}

export interface BaselineCheckSummary {
  beats_naive_baseline?: boolean | null;
  direction_accuracy?: number | null;
  mae?: number | null;
  reliability_status: string;
}

export interface PredictionRunResultPayload {
  execution_path: 'fast_inference' | 'async_training';
  symbol: string;
  timeframe: string;
  horizon: number;
  mode: PredictionExecutionMode;
  device_used: string;
  device_notice?: string | null;
  weights_trained_as_of?: string | null;
  primary_prediction: PredictionResult;
  model_predictions: PredictionResult[];
  consensus: PredictionConsensus;
  baseline_check: BaselineCheckSummary;
}

export interface PredictionTaskInfo {
  task_id: string;
  operation: string;
  symbol: string;
  model_name: string;
  horizon: number;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'timeout' | 'cancel_requested' | 'interrupted';
  stage?: string | null;
  device_used?: string | null;
  cancel_requested: boolean;
  worker_active: boolean;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
  result?: PredictionRunResultPayload | null;
}

export interface PredictionRunResponse {
  execution_path: 'fast_inference' | 'async_training';
  symbol: string;
  timeframe: string;
  horizon: number;
  mode: PredictionExecutionMode;
  device_used: string;
  device_notice?: string | null;
  weights_trained_as_of?: string | null;
  primary_prediction?: PredictionResult;
  model_predictions?: PredictionResult[];
  consensus?: PredictionConsensus;
  baseline_check?: BaselineCheckSummary;
  task?: PredictionTaskInfo;
}

