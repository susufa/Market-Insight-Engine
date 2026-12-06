import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  cancelMlTask,
  deleteMlModel,
  fetchMlModels,
  fetchMlStatus,
  fetchMlTask,
  setDefaultMlModel,
  trainMlModels,
} from '../../api';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import { enUS } from '../../i18n/enUS';

describe('0.6.5 ML training & model registry client helpers', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('calls /api/v1/ml/* lifecycle endpoints with expected payloads', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ status: 'active', registered_models: 1 }),
    });
    vi.stubGlobal('fetch', fetchMock);

    const status = await fetchMlStatus();
    expect(status?.status).toBe('active');

    await trainMlModels({
      symbol: '600519.SH',
      horizons: [1, 5, 20],
      model_family: 'lgbm',
      set_as_default: true,
    });
    await fetchMlTask('trn_123');
    await cancelMlTask('trn_123');
    await fetchMlModels({ symbol: '600519.SH' });
    await setDefaultMlModel('mdl_1');
    await deleteMlModel('mdl_1');

    const calledUrls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(calledUrls).toEqual([
      '/api/v1/ml/status',
      '/api/v1/ml/train',
      '/api/v1/ml/tasks/trn_123',
      '/api/v1/ml/tasks/trn_123/cancel',
      '/api/v1/ml/models?symbol=600519.SH',
      '/api/v1/ml/models/mdl_1',
      '/api/v1/ml/models/mdl_1',
    ]);
  });

  it('keeps all 0.6.5 training UI translation keys synchronized across locales', () => {
    const requiredKeys = [
      'pred.trainingBtn',
      'train.title',
      'train.startBtn',
      'train.retrainBtn',
      'train.cancelBtn',
      'train.setDefaultBtn',
      'train.deleteBtn',
      'train.confirmDeleteBtn',
    ] as const;

    for (const k of requiredKeys) {
      expect(zhCN[k]).toBeTruthy();
      expect(zhTW[k]).toBeTruthy();
      expect(enUS[k]).toBeTruthy();
    }
  });
});
