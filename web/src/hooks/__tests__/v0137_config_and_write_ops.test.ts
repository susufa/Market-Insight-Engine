import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createDeferred, createTwoAccountFixture } from '../../test-utils/asyncFixture';
import {
  findByTestId,
  findElements,
  flushMicrotasks as flushMicrotasksBase,
  type HookRuntimeInstance,
  type ReactElementLike as AnyElement,
} from '../../test-utils/hookRuntime';
import type {
  LLMGatewayConfigSummary,
  MlTrainingTaskRecord,
  NewsConfigResponse,
  PredictionTaskInfo,
} from '../../types';

const rt = vi.hoisted(() => ({ current: undefined as unknown as HookRuntimeInstance }));
const resetRuntime = () => rt.current.reset();
const flushEffects = () => rt.current.flushEffects();
const beginRender = () => rt.current.beginRender();
const flushMicrotasks = (ticks = 6) => flushMicrotasksBase(ticks);

const apiMocks = vi.hoisted(() => ({
  updateNewsConfig: vi.fn(),
  updateLlmConfig: vi.fn(),
  clearLlmConfig: vi.fn(),
  testLlmConnection: vi.fn(),
  testNewsSource: vi.fn(),
  fetchTopbarIndicesConfig: vi.fn(),
  updateTopbarIndicesConfig: vi.fn(),
  fetchIndicesSummary: vi.fn(),
  fetchQuote: vi.fn(),
  cancelMlBatch: vi.fn(),
  cancelMlTask: vi.fn(),
  cancelPredictionTask: vi.fn(),
  fetchPortfolioAccounts: vi.fn(),
  fetchPortfolioSummary: vi.fn(),
  fetchPortfolioTrades: vi.fn(),
  fetchNewsConfig: vi.fn(async () => ({ has_cloud_llm_ready: false, providers: [] })),
  fetchLlmConfig: vi.fn(async () => ({ enabled: false, has_api_key: false })),
  upsertPortfolioPriceAlert: vi.fn(),
  deletePortfolioPriceAlert: vi.fn(),
  updatePortfolioRiskConfig: vi.fn(),
  updatePortfolioCostMethod: vi.fn(),
  deletePortfolioTrade: vi.fn(),
  createPortfolioAccount: vi.fn(),
  exportPortfolioLedgerText: vi.fn(),
  fetchSecurities: vi.fn(async () => ({ total: 0, items: [] })),
}));

const toastSpy = vi.hoisted(() => vi.fn());

vi.mock('../../api', () => apiMocks);

vi.mock('../../hooks/useToast', () => ({
  emitToast: toastSpy,
  useToast: () => ({ showToast: toastSpy }),
}));

vi.mock('../../hooks/useDisplay', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../hooks/useDisplay')>();
  return {
    ...actual,
    useElementSize: () => ({ ref: { current: null }, size: { width: 800, height: 400 } }),
    useModalBehavior: () => ({ current: null }),
  };
});

vi.mock('../../i18n/I18nContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../i18n/I18nContext')>();
  const stableI18n = {
    locale: 'zh-CN' as const,
    setLocale: vi.fn(),
    t: (
      key: keyof typeof import('../../i18n/zhCN').zhCN,
      vars?: Record<string, string | number>,
    ) => actual.translate('zh-CN', key, vars),
  };
  return {
    ...actual,
    useI18n: () => stableI18n,
  };
});

vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  const { createHookRuntime } = await vi.importActual<typeof import('../../test-utils/hookRuntime')>(
    '../../test-utils/hookRuntime',
  );
  rt.current = createHookRuntime({ effectTiming: 'eager' });
  return { ...actual, ...rt.current.hooks, useReducer: rt.current.useReducer };
});

import { NewsLlmConfigForm } from '../../components/NewsLlmConfigForm';
import { useTopbarIndices } from '../useTopbarIndices';
import { PredictionJobsTab, TrainingJobsTab } from '../../components/TaskDrawerJobsTabs';
import { PortfolioPage } from '../../components/PortfolioPage';

function makeLlmConfig(overrides: Partial<LLMGatewayConfigSummary> = {}): LLMGatewayConfigSummary {
  return {
    provider_type: 'cloud',
    local_mode_supported: false,
    local_mode_notice: '',
    provider_preset: 'deepseek',
    base_url: 'https://api.deepseek.com/v1',
    model_name: 'deepseek-chat',
    timeout_seconds: 30,
    max_concurrency: 2,
    min_interval_seconds: 0.5,
    enabled: false,
    has_api_key: true,
    masked_key: 'sk-***1234',
    key_source: 'local_store',
    fallback_enabled: false,
    fallback_provider_preset: 'openai',
    fallback_base_url: 'https://api.openai.com/v1',
    fallback_model_name: 'gpt-4o-mini',
    fallback_has_api_key: true,
    fallback_masked_key: 'sk-***5678',
    primary_failover_timeout_seconds: 15,
    presets: [],
    ...overrides,
  };
}

function makeNewsConfig(llm: LLMGatewayConfigSummary = makeLlmConfig()): NewsConfigResponse {
  return {
    providers: [
      {
        provider_id: 'aihot',
        display_name: 'AIHot',
        description: 'Keyless wire',
        requires_api_key: false,
        enabled: false,
        has_api_key: false,
        key_source: 'none',
        supported_categories: ['finance'],
        source_tiers: ['tier1_wire'],
        enabled_subfeeds: [],
      },
      {
        provider_id: 'finnhub',
        display_name: 'Finnhub',
        description: 'Keyed API',
        requires_api_key: true,
        enabled: true,
        has_api_key: true,
        masked_key: 'fh-***9999',
        key_source: 'local_store',
        supported_categories: ['finance'],
        source_tiers: ['tier2_financial'],
        enabled_subfeeds: [],
      },
    ],
    retention_days: 90,
    has_authoritative_news_ready: true,
    has_keyed_news_ready: true,
    has_cloud_llm_ready: true,
    onboarding_required: false,
    llm_gateway: llm,
  };
}

function renderNewsForm(props: Parameters<typeof NewsLlmConfigForm>[0]): AnyElement {
  beginRender();
  const tree = (NewsLlmConfigForm as unknown as (p: typeof props) => AnyElement)(props);
  flushEffects();
  return tree;
}

describe('v0.13.7 C10: NewsLlmConfigForm payload & boundary contracts', () => {
  beforeEach(() => {
    resetRuntime();
    vi.clearAllMocks();
  });

  afterEach(() => {
    resetRuntime();
  });

  it('preserves call order, absent vs clear_api_key fields, primary/fallback independence, and clamps', async () => {
    const callOrder: string[] = [];
    const llm = makeLlmConfig();
    const news = makeNewsConfig(llm);
    const onConfigUpdated = vi.fn();
    const onSaveAndSyncComplete = vi.fn();

    apiMocks.updateNewsConfig.mockImplementation(async (payload) => {
      callOrder.push('news');
      expect(payload).toEqual({
        providers: [
          { provider_id: 'aihot', enabled: false },
          { provider_id: 'finnhub', enabled: true },
        ],
        retention_days: 3650,
      });
      return { ...news, retention_days: 3650 };
    });
    apiMocks.updateLlmConfig.mockImplementation(async (payload) => {
      callOrder.push('llm');
      // Absent api_key / clear_api_key when untouched; fallback_api_key absent; timeout clamped to 120.
      expect(payload).toEqual({
        provider_type: 'cloud',
        provider_preset: 'deepseek',
        base_url: 'https://api.deepseek.com/v1',
        model_name: 'custom-primary',
        enabled: true,
        fallback_enabled: false,
        fallback_provider_preset: 'openai',
        fallback_base_url: 'https://api.openai.com/v1',
        fallback_model_name: 'gpt-4o-mini',
        primary_failover_timeout_seconds: 120,
        api_key: 'sk-synth-primary',
      });
      expect('clear_api_key' in payload).toBe(false);
      expect('fallback_api_key' in payload).toBe(false);
      expect('clear_fallback_api_key' in payload).toBe(false);
      return { ...llm, model_name: 'custom-primary', enabled: true, primary_failover_timeout_seconds: 120 };
    });

    const props = {
      mode: 'page' as const,
      newsConfig: news,
      llmConfig: llm,
      onConfigUpdated,
      onSaveAndSyncComplete,
    };
    let tree = renderNewsForm(props);
    // Edit retention (>3650), primary model, primary key (leaves fallback untouched), failover timeout (>120)
    const retentionInput = findElements(tree, (el) => el.type === 'input' && el.props.type === 'number')[0];
    (retentionInput.props.onChange as (e: unknown) => void)({ target: { value: '9999' } });
    const timeoutInput = findElements(tree, (el) => el.props['data-testid'] === 'llm-failover-timeout-input')[0];
    if (timeoutInput) {
      (timeoutInput.props.onChange as (e: unknown) => void)({ target: { value: '500' } });
    }
    (findByTestId(tree, 'llm-model-name-input').props.onChange as (e: unknown) => void)({
      target: { value: 'custom-primary' },
    });
    (findByTestId(tree, 'llm-api-key-input').props.onChange as (e: unknown) => void)({
      target: { value: '  sk-synth-primary  ' },
    });
    tree = renderNewsForm(props);
    // Set timeout directly via LlmFallbackExtension prop if not rendered inline
    if (!timeoutInput) {
      const fbExt = findElements(tree, (el) => typeof el.props.onFailoverTimeoutChange === 'function')[0];
      (fbExt.props.onFailoverTimeoutChange as (v: number) => void)(500);
      tree = renderNewsForm(props);
    }

    await (findByTestId(tree, 'news-cfg-save-btn').props.onClick as () => Promise<void>)();
    await flushMicrotasks();

    expect(callOrder).toEqual(['news', 'llm']);
    expect(onConfigUpdated).toHaveBeenCalledTimes(1);
    expect(onSaveAndSyncComplete).not.toHaveBeenCalled();
  });

  it('isolates persistNewsOnly from LLM writes and persistLlmOnly from news writes, including clear_api_key', async () => {
    const llm = makeLlmConfig({ enabled: true });
    const news = makeNewsConfig(llm);
    const onConfigUpdated = vi.fn();

    apiMocks.updateNewsConfig.mockResolvedValueOnce(news);
    apiMocks.updateLlmConfig.mockResolvedValueOnce({ ...llm, enabled: false, has_api_key: false });

    const props = { mode: 'page' as const, newsConfig: news, llmConfig: llm, onConfigUpdated };
    let tree = renderNewsForm(props);

    await (findByTestId(tree, 'news-only-save-btn').props.onClick as () => Promise<void>)();
    await flushMicrotasks();
    expect(apiMocks.updateNewsConfig).toHaveBeenCalledTimes(1);
    expect(apiMocks.updateLlmConfig).not.toHaveBeenCalled();

    // Toggle clear primary key and save LLM only
    const clearBtns = findElements(
      tree,
      (el) => el.type === 'button' && el.props.className === 'btn btn--quiet h-8 px-2 text-[length:var(--text-xs)]',
    );
    // Last quiet clear button in primary LLM block clears primary key
    (clearBtns[clearBtns.length - 1].props.onClick as () => void)();
    tree = renderNewsForm(props);
    await (findByTestId(tree, 'llm-only-save-btn').props.onClick as () => Promise<void>)();
    await flushMicrotasks();

    expect(apiMocks.updateNewsConfig).toHaveBeenCalledTimes(1);
    expect(apiMocks.updateLlmConfig).toHaveBeenCalledTimes(1);
    const llmPayload = apiMocks.updateLlmConfig.mock.calls[0][0];
    expect(llmPayload.enabled).toBe(false);
    expect(llmPayload.clear_api_key).toBe(true);
    expect('api_key' in llmPayload).toBe(false);
    expect(llmPayload.fallback_enabled).toBe(false);
  });

  it('aborts LLM write if news write fails and preserves dirty edits across late server refreshes', async () => {
    const llm = makeLlmConfig();
    const news = makeNewsConfig(llm);
    apiMocks.updateNewsConfig.mockRejectedValueOnce(new Error('news down'));

    const props = { mode: 'page' as const, newsConfig: news, llmConfig: llm, onConfigUpdated: vi.fn() };
    let tree = renderNewsForm(props);
    (findByTestId(tree, 'llm-model-name-input').props.onChange as (e: unknown) => void)({
      target: { value: 'unsaved-model' },
    });
    tree = renderNewsForm(props);

    // Late server refresh must not overwrite dirty model draft
    tree = renderNewsForm({
      ...props,
      llmConfig: makeLlmConfig({ model_name: 'server-late-model' }),
    });
    expect(findByTestId(tree, 'llm-model-name-input').props.value).toBe('unsaved-model');

    await (findByTestId(tree, 'news-cfg-save-btn').props.onClick as () => Promise<void>)();
    await flushMicrotasks();
    tree = renderNewsForm(props);

    expect(apiMocks.updateNewsConfig).toHaveBeenCalledTimes(1);
    expect(apiMocks.updateLlmConfig).not.toHaveBeenCalled();
    expect(findByTestId(tree, 'llm-model-name-input').props.value).toBe('unsaved-model');
    expect(findByTestId(tree, 'news-cfg-save-btn').props.disabled).toBe(false);
  });

  it('onboarding quick start sets forceEnableAllKeyless and triggers onSaveAndSyncComplete', async () => {
    const llm = makeLlmConfig();
    const news = makeNewsConfig(llm);
    const onSaveAndSyncComplete = vi.fn();
    apiMocks.updateNewsConfig.mockResolvedValueOnce(news);
    apiMocks.updateLlmConfig.mockResolvedValueOnce(llm);

    const tree = renderNewsForm({
      mode: 'onboarding',
      newsConfig: news,
      llmConfig: llm,
      onConfigUpdated: vi.fn(),
      onSaveAndSyncComplete,
    });
    await (findByTestId(tree, 'news-onb-quick-start-btn').props.onClick as () => Promise<void>)();
    await flushMicrotasks();

    expect(apiMocks.updateNewsConfig.mock.calls[0][0].providers).toEqual([
      { provider_id: 'aihot', enabled: true },
      { provider_id: 'finnhub', enabled: true },
    ]);
    expect(onSaveAndSyncComplete).toHaveBeenCalledTimes(1);
  });
});

describe('v0.13.7 C11: useTopbarIndices mutation lifecycle contracts', () => {
  beforeEach(() => {
    resetRuntime();
    vi.clearAllMocks();
    apiMocks.fetchTopbarIndicesConfig.mockResolvedValue({
      symbols: ['000001.SH', 'SPX.US'],
      default_symbols: ['000001.SH', 'SPX.US'],
      candidates: [],
    });
    apiMocks.fetchIndicesSummary.mockResolvedValue({
      total: 2,
      items: [
        { symbol: '000001.SH', has_data: true, last_price: 3300, pct_change: 0.5 },
        { symbol: 'SPX.US', has_data: true, last_price: 5900, pct_change: -0.2 },
      ],
    });
  });

  afterEach(() => {
    resetRuntime();
  });

  const renderHook = (onError = vi.fn()) => {
    beginRender();
    const res = useTopbarIndices({ securities: [], onError });
    flushEffects();
    return res;
  };

  it('toggles isMutatingIndices, refreshes candidates, handles failure rollback, and skips post-unmount updates', async () => {
    const onError = vi.fn();
    renderHook(onError);
    await flushMicrotasks();
    let hook = renderHook(onError);

    const addDef = createDeferred<{
      symbols: string[];
      candidates: Array<{ symbol: string; name_zh_cn: string; name_zh_tw: string; name_en: string; region: string }>;
    }>();
    apiMocks.updateTopbarIndicesConfig.mockImplementationOnce(() => addDef.promise);
    const addPromise = hook.addIndex('HSI.HK');
    hook = renderHook(onError);
    expect(hook.isMutatingIndices).toBe(true);
    expect(hook.indices.map((i) => i.symbol)).toEqual(['000001.SH', 'SPX.US', 'HSI.HK']);

    addDef.resolve({
      symbols: ['000001.SH', 'SPX.US', 'HSI.HK'],
      candidates: [{ symbol: 'HSI.HK', name_zh_cn: '恒生', name_zh_tw: '恆生', name_en: 'HSI', region: 'HK' }],
    });
    await addPromise;
    await flushMicrotasks();
    hook = renderHook(onError);
    expect(hook.isMutatingIndices).toBe(false);
    expect(hook.candidates).toHaveLength(1);

    // Unmount while reset is in flight -> error must not invoke onError
    const resetDef = createDeferred<{ symbols: string[] }>();
    apiMocks.updateTopbarIndicesConfig.mockImplementationOnce(() => resetDef.promise);
    const resetPromise = hook.resetDefaultIndices();
    const callsBeforeUnmount = onError.mock.calls.length;
    resetRuntime();
    resetDef.reject(new Error('late reset fail'));
    await resetPromise;
    expect(onError.mock.calls.length).toBe(callsBeforeUnmount);
  });

  it('handles out-of-order add/remove responses consistently with baseline behavior', async () => {
    const onError = vi.fn();
    renderHook(onError);
    await flushMicrotasks();
    const hook = renderHook(onError);

    const firstDef = createDeferred<{ symbols: string[] }>();
    const secondDef = createDeferred<{ symbols: string[] }>();
    apiMocks.updateTopbarIndicesConfig
      .mockImplementationOnce(() => firstDef.promise)
      .mockImplementationOnce(() => secondDef.promise);
    apiMocks.fetchIndicesSummary
      .mockResolvedValueOnce({
        total: 1,
        items: [{ symbol: '000001.SH', has_data: true, last_price: 3300, pct_change: 0.5 }],
      })
      .mockResolvedValueOnce({
        total: 3,
        items: [
          { symbol: '000001.SH', has_data: true, last_price: 3300, pct_change: 0.5 },
          { symbol: 'SPX.US', has_data: true, last_price: 5900, pct_change: -0.2 },
          { symbol: 'NDX.US', has_data: true, last_price: 20500, pct_change: 1.0 },
        ],
      });

    const p1 = hook.addIndex('NDX.US');
    const p2 = hook.removeIndex('SPX.US');
    secondDef.resolve({ symbols: ['000001.SH'] });
    await p2;
    firstDef.resolve({ symbols: ['000001.SH', 'SPX.US', 'NDX.US'] });
    await p1;
    await flushMicrotasks();
    const settled = renderHook(onError);
    expect(settled.isMutatingIndices).toBe(false);
    expect(settled.indices.map((i) => i.symbol)).toEqual(['000001.SH', 'SPX.US', 'NDX.US']);
  });
});

describe('v0.13.7 C11: TaskDrawerJobsTabs cancel contracts', () => {
  beforeEach(() => {
    resetRuntime();
    vi.clearAllMocks();
  });

  afterEach(() => {
    resetRuntime();
  });

  const makeMlTask = (overrides: Partial<MlTrainingTaskRecord> = {}): MlTrainingTaskRecord => ({
    task_id: 'ml-1',
    task_type: 'train',
    symbol: '600519.SH',
    horizons: [5],
    model_family: 'lgbm',
    status: 'running',
    stage: 'train',
    progress_pct: 40,
    current_fold: 2,
    total_folds: 5,
    stage_timings: {},
    set_as_default: false,
    batch_id: 'batch-9',
    batch_index: 1,
    batch_total: 2,
    created_at: '2026-12-30T09:30:00Z',
    updated_at: '2026-12-30T09:31:00Z',
    ...overrides,
  });

  const makePredTask = (overrides: Partial<PredictionTaskInfo> = {}): PredictionTaskInfo => ({
    task_id: 'pred-1',
    symbol: 'AAPL.US',
    model_name: 'ensemble',
    horizon: 5,
    operation: 'predict',
    status: 'running',
    stage: 'infer',
    worker_active: true,
    cancel_requested: false,
    created_at: '2026-12-30T09:32:00Z',
    ...overrides,
  });

  it('disables buttons while cancelling, supports batch & single cancel, error notice, and retry', async () => {
    const onRefresh = vi.fn();
    const tasks = [makeMlTask()];
    const batchDef = createDeferred<unknown>();
    apiMocks.cancelMlBatch.mockImplementationOnce(() => batchDef.promise);
    apiMocks.cancelMlTask.mockRejectedValueOnce(new Error('cancel boom')).mockResolvedValueOnce({ ok: true });

    const renderTab = () => {
      beginRender();
      const tree = (TrainingJobsTab as unknown as (p: { tasks: MlTrainingTaskRecord[]; onRefresh: () => void }) => AnyElement)({
        tasks,
        onRefresh,
      });
      flushEffects();
      return tree;
    };

    let tree = renderTab();
    const buttons = findElements(tree, (el) => el.type === 'button');
    const batchPromise = (buttons[0].props.onClick as () => Promise<void>)();
    tree = renderTab();
    const busyButtons = findElements(tree, (el) => el.type === 'button');
    expect(busyButtons.every((b) => b.props.disabled === true)).toBe(true);

    batchDef.resolve({ ok: true });
    await batchPromise;
    await flushMicrotasks();
    tree = renderTab();
    expect(apiMocks.cancelMlBatch).toHaveBeenCalledWith('batch-9');
    expect(onRefresh).toHaveBeenCalledTimes(1);
    expect(findElements(tree, (el) => el.props.role === 'status')).toHaveLength(1);

    // Single cancel fails -> no extra refresh, busy cleared for retry
    const singleBtns = findElements(tree, (el) => el.type === 'button');
    await (singleBtns[1].props.onClick as () => Promise<void>)();
    tree = renderTab();
    expect(apiMocks.cancelMlTask).toHaveBeenCalledWith('ml-1');
    expect(onRefresh).toHaveBeenCalledTimes(1);
    expect(findElements(tree, (el) => el.type === 'button').every((b) => b.props.disabled === false)).toBe(true);

    // Retry succeeds
    await (findElements(tree, (el) => el.type === 'button')[1].props.onClick as () => Promise<void>)();
    expect(onRefresh).toHaveBeenCalledTimes(2);
  });

  it('PredictionJobsTab handles cancel success/error and hides button once cancel_requested', async () => {
    const onRefresh = vi.fn();
    apiMocks.cancelPredictionTask.mockResolvedValueOnce({ ok: true });

    const renderPred = (tasks: PredictionTaskInfo[]) => {
      beginRender();
      const tree = (PredictionJobsTab as unknown as (p: { tasks: PredictionTaskInfo[]; onRefresh: () => void }) => AnyElement)({
        tasks,
        onRefresh,
      });
      flushEffects();
      return tree;
    };

    let tree = renderPred([makePredTask()]);
    await (findElements(tree, (el) => el.type === 'button')[0].props.onClick as () => Promise<void>)();
    expect(apiMocks.cancelPredictionTask).toHaveBeenCalledWith('pred-1');
    expect(onRefresh).toHaveBeenCalledTimes(1);

    tree = renderPred([makePredTask({ cancel_requested: true })]);
    expect(findElements(tree, (el) => el.type === 'button')).toHaveLength(0);
  });
});

describe('v0.13.7 C11: PortfolioPage price alert scope guard contracts', () => {
  beforeEach(() => {
    resetRuntime();
    vi.clearAllMocks();
    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
  });

  afterEach(() => {
    resetRuntime();
    vi.unstubAllGlobals();
  });

  it('saves and clears alerts with scope isolation on late account switch responses', async () => {
    const fx = createTwoAccountFixture();
    const summaryBWithAlert = {
      ...fx.summaryB,
      positions: fx.summaryB.positions.map((pos, idx) =>
        idx === 0 ? { ...pos, take_profit_price: '250.00' } : pos,
      ),
    };
    apiMocks.fetchPortfolioAccounts.mockResolvedValue([fx.accountA, fx.accountB]);
    apiMocks.fetchPortfolioSummary
      .mockResolvedValueOnce(fx.summaryA) // initial aggregate load
      .mockResolvedValueOnce(fx.summaryA) // switch to acc-a
      .mockResolvedValueOnce(summaryBWithAlert); // switch to acc-b
    apiMocks.fetchPortfolioTrades
      .mockResolvedValueOnce(fx.tradesA)
      .mockResolvedValueOnce(fx.tradesA)
      .mockResolvedValueOnce(fx.tradesB);

    const pageProps = { colorScheme: 'CN' as const, securities: [], onSelectMarketSymbol: vi.fn() };
    const renderPage = () => {
      beginRender();
      const tree = (PortfolioPage as unknown as (p: typeof pageProps) => AnyElement)(pageProps);
      flushEffects();
      return tree;
    };

    // Start in aggregate -> switch to A
    let tree = renderPage();
    await flushMicrotasks();
    tree = renderPage();
    (findByTestId(tree, 'portfolio-account-select').props.onChange as (e: unknown) => void)({
      target: { value: 'acc-a' },
    });
    tree = renderPage();
    await flushMicrotasks();
    tree = renderPage();

    // Open inline alert editor on first position and edit TP
    const alertEditBtn = findByTestId(tree, 'holding-alert-btn-600519.SH');
    (alertEditBtn.props.onClick as () => void)();
    tree = renderPage();
    (findByTestId(tree, 'alert-tp-input-600519.SH').props.onChange as (e: unknown) => void)({
      target: { value: ' 1850.5 ' },
    });
    tree = renderPage();

    // Slow save on A, switch to B before it resolves
    const saveDef = createDeferred<unknown>();
    apiMocks.upsertPortfolioPriceAlert.mockImplementationOnce(() => saveDef.promise);
    const savePromise = (findByTestId(tree, 'alert-save-btn-600519.SH').props.onClick as () => Promise<void>)();

    (findByTestId(tree, 'portfolio-account-select').props.onChange as (e: unknown) => void)({
      target: { value: 'acc-b' },
    });
    tree = renderPage();
    await flushMicrotasks();
    tree = renderPage();

    const summaryCallsAfterSwitch = apiMocks.fetchPortfolioSummary.mock.calls.length;
    saveDef.resolve({ ok: true });
    await savePromise;
    await flushMicrotasks();
    tree = renderPage();

    expect(apiMocks.upsertPortfolioPriceAlert).toHaveBeenCalledWith('600519.SH', {
      account_id: 'acc-a',
      take_profit_price: '1850.5',
      stop_loss_price: null,
    });
    // Late A success must NOT reload B!
    expect(apiMocks.fetchPortfolioSummary.mock.calls.length).toBe(summaryCallsAfterSwitch);

    // On B, test clear failure sets page error and keeps retry available
    apiMocks.deletePortfolioPriceAlert.mockRejectedValueOnce(new Error('delete failed'));
    (findByTestId(tree, 'holding-alert-btn-AAPL.US').props.onClick as () => void)();
    tree = renderPage();
    const clearBtn = findElements(
      tree,
      (el) => el.type === 'button' && el.props.className === 'btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]',
    )[0];
    await (clearBtn.props.onClick as () => Promise<void>)();
    tree = renderPage();
    expect(apiMocks.deletePortfolioPriceAlert).toHaveBeenCalledWith('AAPL.US', 'acc-b');
    expect(findElements(tree, (el) => el.props['data-testid'] === 'portfolio-page-error')).toHaveLength(1);
    const clearBtnAfter = findElements(
      tree,
      (el) => el.type === 'button' && el.props.className === 'btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]',
    )[0];
    expect(clearBtnAfter.props.disabled).toBe(false);
  });
});
