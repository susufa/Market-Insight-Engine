import type { BackendErrorPayload } from '../types';

export type ErrorActionKind =
  | 'open_update'
  | 'open_provider_settings'
  | 'retry'
  | 'wait_retry'
  | 'none';

export interface FriendlyError {
  code: string;
  title: string;
  message: string;
  hint?: string;
  actionKind: ErrorActionKind;
  actionLabel?: string;
  retryAfterSeconds?: number;
  requestId?: string;
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;
  readonly meta: Record<string, unknown>;
  readonly requestId?: string;

  constructor(options: {
    status: number;
    code: string;
    detail: string;
    meta?: Record<string, unknown>;
    requestId?: string;
    message?: string;
  }) {
    super(options.message || options.detail || `HTTP ${options.status}`);
    this.name = 'ApiClientError';
    this.status = options.status;
    this.code = options.code;
    this.detail = options.detail;
    this.meta = options.meta ?? {};
    this.requestId = options.requestId;
  }
}

interface CatalogEntry {
  title: string;
  message: string;
  hint?: string;
  actionKind: ErrorActionKind;
  actionLabel?: string;
}

const ERROR_CATALOG: Record<string, CatalogEntry> = {
  AUTH_REQUIRED: {
    title: '本地服务请求被拒绝',
    message: '本地服务当前启用了来源校验或未允许当前请求。',
    hint: '请通过本地桌面应用或同源浏览器页面访问（无需配置 Bearer Token）。',
    actionKind: 'retry',
    actionLabel: '重试请求',
  },
  AUTH_INVALID_TOKEN: {
    title: '外部数据源或接口鉴权失败',
    message: '请求携带的外部数据源凭证未通过校验。',
    hint: '若配置了 Tushare 或自定义扩展源密钥，请在数据源设置中核对。',
    actionKind: 'open_provider_settings',
    actionLabel: '检查数据源设置',
  },
  FORBIDDEN: {
    title: '本地来源或权限校验未通过',
    message: '当前写操作请求被本地同源安全策略拒绝。',
    hint: '请通过桌面应用窗口或本地同源页面重新发起请求。',
    actionKind: 'retry',
    actionLabel: '重试请求',
  },
  AUTH_LOCKED: {
    title: '认证失败次数过多，已触发保护锁定',
    message: '短时间内连续提交了过多无效凭据，本地网关已临时锁定认证尝试。',
    hint: '请等待冷却时间结束后再重新尝试。',
    actionKind: 'wait_retry',
    actionLabel: '等待解锁',
  },
  RATE_LIMIT_EXCEEDED: {
    title: '本地接口请求过于频繁',
    message: '当前请求触发了本地滑动窗口限流保护，请稍候再试。',
    hint: '降低连续点击或并发刷新的频率即可自动恢复。',
    actionKind: 'wait_retry',
    actionLabel: '稍后重试',
  },
  DATA_SOURCE_RATE_LIMITED: {
    title: '上游数据源触发限流（HTTP 429）',
    message: '外部行情数据源限制了当前访问频率，请暂停片刻后再拉取。',
    hint: '可在「数据源设置」中配置备用通道或等待冷却期结束。',
    actionKind: 'wait_retry',
    actionLabel: '等待冷却后重试',
  },
  DATA_SOURCE_SSL_ERROR: {
    title: '数据源 SSL / TLS 证书校验失败',
    message: '无法建立受信任的 HTTPS 加密连接（可能处于代理、公司网关或自签名证书环境）。',
    hint: '请在数据源网络设置中核对 HTTPS 代理与自定义 CA 证书路径（.pem / .crt）。',
    actionKind: 'open_provider_settings',
    actionLabel: '检查网络与证书设置',
  },
  DATA_SOURCE_UNAVAILABLE: {
    title: '外部数据源暂不可达',
    message: '网络连接超时、代理不可达或上游服务暂时不可用。',
    hint: '请检查本机网络连接、代理配置或执行一次数据源连通性测试。',
    actionKind: 'open_provider_settings',
    actionLabel: '检查数据源配置',
  },
  DATA_SOURCE_SCHEMA_CHANGED: {
    title: '上游接口返回结构变更',
    message: '外部数据源返回字段与预期解析契约不一致，当前数据未入库。',
    hint: '建议切换备用数据源或稍后检查数据源适配状态。',
    actionKind: 'open_provider_settings',
    actionLabel: '查看数据源配置',
  },
  NO_LOCAL_DATA: {
    title: '本地尚无该标的真实行情',
    message: '本地 Parquet/SQLite 仓库尚未收录所请求标的的历史日线数据。',
    hint: '请点击「更新行情」从上游真实数据源采集入库；系统严禁显示伪造走势。',
    actionKind: 'open_update',
    actionLabel: '拉取该股票数据',
  },
  DATA_QUALITY_REJECTED: {
    title: '行情数据未通过质量校验',
    message: '采集到的行情数据存在异常缺口、负值或完整性校验未通过，已被隔离。',
    hint: '请尝试重新全量拉取或切换其它稳定数据源进行修复。',
    actionKind: 'open_update',
    actionLabel: '重新采集校验',
  },
  DATA_LEAKAGE_DETECTED: {
    title: '检测到时间序列前视泄漏保护触发',
    message: '样本特征窗口存在未来信息穿越风险，安全守卫已拦截此次计算。',
    hint: '请调整评估区间或确认本地样本时间排序完整后重试。',
    actionKind: 'none',
  },
  STORAGE_ATOMIC_WRITE_FAILED: {
    title: '本地数据原子写入失败',
    message: '写入 Parquet 或 SQLite 仓库时发生 I/O 异常，未覆盖现有数据。',
    hint: '请确认磁盘空间充足且数据目录未被其他进程独占锁定。',
    actionKind: 'retry',
    actionLabel: '重试写入',
  },
  STORAGE_CORRUPTION: {
    title: '本地数据校验异常',
    message: '读取到的本地存储文件校验失败或存在损坏。',
    hint: '建议重新拉取对应标的行情以重建本地 Parquet 分片。',
    actionKind: 'open_update',
    actionLabel: '重新采集修复',
  },
  STORAGE_DISK_SPACE_LOW: {
    title: '本地可用磁盘空间不足',
    message: '当前存储分区的剩余空间低于安全写入阈值。',
    hint: '请清理磁盘空间后再执行数据采集或模型保存。',
    actionKind: 'none',
  },
  MODEL_INTEGRITY_ERROR: {
    title: '模型制品完整性校验未通过',
    message: '缓存的模型权重 SHA-256 或契约校验未通过，系统已拒绝加载。',
    hint: '请重新触发评估/预测任务生成新模型制品。',
    actionKind: 'retry',
    actionLabel: '重新计算',
  },
  PREDICTION_POOL_EXHAUSTED: {
    title: '预测计算并发队列已满',
    message: '当前后台计算进程池负载已达上限，暂无法接收新预测请求。',
    hint: '请稍等片刻待正在执行的预测完成后重试。',
    actionKind: 'retry',
    actionLabel: '稍后重试',
  },
  PREDICTION_TIMEOUT: {
    title: '预测或样本外评估超时',
    message: '单次计算耗时超出安全阈值并已被系统安全中止。',
    hint: '可缩短预测周期或选择更轻量的基线模型再试。',
    actionKind: 'retry',
    actionLabel: '重试计算',
  },
  SMALL_SAMPLE_WARNING: {
    title: '历史样本数量不足',
    message: '当前标的本地可用交易日样本过少，无法满足稳健预测与前向评估要求。',
    hint: '请先补充拉取更长时间跨度的历史行情数据。',
    actionKind: 'open_update',
    actionLabel: '补充历史行情',
  },
  GPU_UNAVAILABLE: {
    title: 'GPU 加速设备不可用',
    message: '本地未检测到可用的 GPU 计算环境，将尝试使用 CPU 执行。',
    actionKind: 'retry',
    actionLabel: '重新提交',
  },
  GPU_OOM: {
    title: 'GPU 显存不足',
    message: '计算任务所需显存超出可用容量，系统建议回退至 CPU 执行。',
    actionKind: 'retry',
    actionLabel: '重试',
  },
  VALIDATION_ERROR: {
    title: '请求参数格式不合法',
    message: '提交的股票代码、日期范围、网址或表单参数未通过后端校验。',
    hint: '请检查输入格式（例如股票代码 600519.SH 或 HTTPS 链接）。',
    actionKind: 'none',
  },
  INVALID_REQUEST: {
    title: '请求条件不合法',
    message: '当前操作参数不符合安全或业务约束（如受限地址、超长文本或无效区间）。',
    hint: '请根据字段要求修正输入后再提交。',
    actionKind: 'none',
  },
  NOT_FOUND: {
    title: '未找到请求的数据资源',
    message: '目标标的、任务或自选股记录不存在或已被移除。',
    hint: '可刷新列表或先通过「更新行情」拉取对应标的。',
    actionKind: 'open_update',
    actionLabel: '去更新或核对标的',
  },
  INTERNAL_ERROR: {
    title: '本地服务内部异常',
    message: '本地后端引擎处理该请求时遇到未预期错误。',
    hint: '请稍后重试；如持续发生可结合请求编号（Request ID）排查运行日志。',
    actionKind: 'retry',
    actionLabel: '重试请求',
  },
  MIE_ERROR: {
    title: '系统业务异常',
    message: '操作未能完成，请检查请求参数或本地服务状态后重试。',
    actionKind: 'retry',
    actionLabel: '重试',
  },
  NETWORK_ERROR: {
    title: '无法连接本地 API 引擎',
    message: '请求未能抵达本地 FastAPI 服务（请确认 127.0.0.1:8000 服务是否已启动）。',
    hint: '确认后端已就绪且网络代理未拦截 localhost 后再试。',
    actionKind: 'retry',
    actionLabel: '重新连接',
  },
};

function sanitizeClientText(raw: string): string {
  return raw
    .replace(/[A-Za-z]:\\[^\s'"]+/g, '[path]')
    .replace(/\/(?:Users|home|var|etc|app|opt|srv|tmp)\/[^\s'"]+/g, '[path]')
    .slice(0, 220)
    .trim();
}

function parseRetryAfter(meta?: Record<string, unknown>): number | undefined {
  if (!meta) return undefined;
  const raw = meta.retry_after;
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
    return Math.ceil(raw);
  }
  if (typeof raw === 'string' && raw.trim()) {
    const parsed = Number(raw.trim());
    if (Number.isFinite(parsed) && parsed > 0) {
      return Math.ceil(parsed);
    }
  }
  return undefined;
}

function normalizeHttpCode(status: number): string {
  if (status === 401) return 'AUTH_REQUIRED';
  if (status === 403) return 'FORBIDDEN';
  if (status === 404) return 'NOT_FOUND';
  if (status === 422) return 'VALIDATION_ERROR';
  if (status === 429) return 'RATE_LIMIT_EXCEEDED';
  if (status >= 500) return 'INTERNAL_ERROR';
  return `HTTP_${status}`;
}

export function buildApiClientError(status: number, bodyText: string): ApiClientError {
  let code = normalizeHttpCode(status);
  let detail = '';
  let meta: Record<string, unknown> = {};
  let requestId: string | undefined;

  if (bodyText.trim()) {
    try {
      const parsed = JSON.parse(bodyText) as Partial<BackendErrorPayload> & {
        message?: unknown;
      };
      if (parsed && typeof parsed === 'object') {
        if (typeof parsed.code === 'string' && parsed.code.trim()) {
          code = parsed.code.trim().toUpperCase();
        }
        if (typeof parsed.detail === 'string') {
          detail = sanitizeClientText(parsed.detail);
        } else if (typeof parsed.message === 'string') {
          detail = sanitizeClientText(parsed.message);
        }
        if (parsed.meta && typeof parsed.meta === 'object' && !Array.isArray(parsed.meta)) {
          meta = parsed.meta;
        }
        if (typeof parsed.request_id === 'string' && parsed.request_id.trim()) {
          requestId = parsed.request_id.trim();
        }
      }
    } catch {
      detail = sanitizeClientText(bodyText);
    }
  }

  const friendly = parseApiError({
    code,
    detail,
    meta,
    request_id: requestId,
  });

  return new ApiClientError({
    status,
    code,
    detail,
    meta,
    requestId,
    message: friendly.message,
  });
}

function isBackendPayload(val: unknown): val is Partial<BackendErrorPayload> {
  return (
    Boolean(val) &&
    typeof val === 'object' &&
    !Array.isArray(val) &&
    typeof (val as Partial<BackendErrorPayload>).code === 'string'
  );
}

export function parseApiError(err: unknown): FriendlyError {
  if (err instanceof ApiClientError) {
    return parseApiError({
      code: err.code,
      detail: err.detail,
      meta: err.meta,
      request_id: err.requestId,
    });
  }

  if (isBackendPayload(err)) {
    const rawCode = String(err.code || 'INTERNAL_ERROR').trim().toUpperCase();
    const mappedCode = rawCode.startsWith('HTTP_')
      ? normalizeHttpCode(Number(rawCode.slice(5)) || 500)
      : rawCode;
    const entry = ERROR_CATALOG[mappedCode] ?? ERROR_CATALOG.INTERNAL_ERROR;
    const meta = err.meta && typeof err.meta === 'object' ? err.meta : undefined;
    const retryAfterSeconds = parseRetryAfter(meta);
    const symbol = typeof meta?.symbol === 'string' ? meta.symbol.trim() : '';
    const sourceId = typeof meta?.source_id === 'string' ? meta.source_id.trim() : '';

    let message = entry.message;
    if (symbol && (mappedCode === 'NO_LOCAL_DATA' || mappedCode === 'DATA_QUALITY_REJECTED')) {
      message =
        mappedCode === 'NO_LOCAL_DATA'
          ? `本地尚无标的 ${symbol} 的有效历史行情数据。`
          : `标的 ${symbol} 的行情数据未通过质量校验，已被隔离。`;
    } else if (sourceId && mappedCode === 'DATA_SOURCE_RATE_LIMITED') {
      message = `数据源「${sourceId}」触发限流保护，请暂停拉取。`;
    }

    if (retryAfterSeconds !== undefined) {
      message = `${message} 请在 ${retryAfterSeconds} 秒后再试。`;
    }

    let hint = entry.hint;
    if (
      (mappedCode === 'INVALID_REQUEST' || mappedCode === 'VALIDATION_ERROR') &&
      typeof err.detail === 'string' &&
      err.detail.trim() &&
      /[\u4e00-\u9fff]/.test(err.detail)
    ) {
      hint = sanitizeClientText(err.detail);
    }

    return {
      code: rawCode,
      title: entry.title,
      message,
      hint,
      actionKind: entry.actionKind,
      actionLabel: entry.actionLabel,
      retryAfterSeconds,
      requestId: typeof err.request_id === 'string' ? err.request_id : undefined,
    };
  }

  if (err instanceof Error) {
    const rawMsg = err.message || '';
    if (
      err.name === 'TypeError' ||
      /failed to fetch|networkerror|load failed|err_connection/i.test(rawMsg)
    ) {
      const net = ERROR_CATALOG.NETWORK_ERROR;
      return { code: 'NETWORK_ERROR', ...net };
    }
    const httpMatch = /\bHTTP\s+(\d{3})\b/i.exec(rawMsg);
    if (httpMatch) {
      const code = normalizeHttpCode(Number(httpMatch[1]));
      const entry = ERROR_CATALOG[code] ?? ERROR_CATALOG.INTERNAL_ERROR;
      return { code, ...entry };
    }
    if (/insufficient sample|not enough.*(?:bars|samples)|require\s*>=\s*\d+/i.test(rawMsg)) {
      const entry = ERROR_CATALOG.SMALL_SAMPLE_WARNING;
      return {
        code: 'SMALL_SAMPLE_WARNING',
        ...entry,
        hint: `${entry.hint}（${sanitizeClientText(rawMsg)}）`,
      };
    }
    if (/PREDICTION_TIMEOUT/i.test(rawMsg)) {
      return { code: 'PREDICTION_TIMEOUT', ...ERROR_CATALOG.PREDICTION_TIMEOUT };
    }
  }

  const fallback = ERROR_CATALOG.INTERNAL_ERROR;
  return {
    code: 'INTERNAL_ERROR',
    ...fallback,
  };
}
