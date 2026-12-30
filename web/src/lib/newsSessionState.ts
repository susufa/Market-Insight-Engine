import type {
  EventStudyMatrixMode,
  EventStudyWindowKey,
  NewsTopicTab,
} from '../types';

export interface EventStudySessionState {
  benchmark: string;
  matrixWindow: EventStudyWindowKey;
  matrixMode: EventStudyMatrixMode;
  sentimentFilter: string;
  symbolInput: string;
  appliedSymbol: string;
}

export interface NewsSessionState {
  activeTab: NewsTopicTab;
  newsSubView: 'stream' | 'event_study' | 'calendar';
  symbolFilter: string;
  searchInput: string;
  searchMode: 'exact' | 'hybrid';
  selectedId: string | null;
  listScrollTop: number;
  enteredFromChart: boolean;
  eventStudy: EventStudySessionState;
}

function createDefaultNewsSessionState(): NewsSessionState {
  return {
    activeTab: 'all',
    newsSubView: 'stream',
    symbolFilter: '',
    searchInput: '',
    searchMode: 'hybrid',
    selectedId: null,
    listScrollTop: 0,
    enteredFromChart: false,
    eventStudy: {
      benchmark: '000300.SH',
      matrixWindow: 't_plus_1',
      matrixMode: 'sector_mcap',
      sentimentFilter: '',
      symbolInput: '',
      appliedSymbol: '',
    },
  };
}

let sessionState: NewsSessionState = createDefaultNewsSessionState();

export function getNewsSessionState(): NewsSessionState {
  return {
    ...sessionState,
    eventStudy: { ...sessionState.eventStudy },
  };
}

export function patchNewsSessionState(patch: Partial<NewsSessionState>): NewsSessionState {
  sessionState = {
    ...sessionState,
    ...patch,
    eventStudy: patch.eventStudy
      ? { ...sessionState.eventStudy, ...patch.eventStudy }
      : sessionState.eventStudy,
  };
  return getNewsSessionState();
}

export function patchEventStudySessionState(
  patch: Partial<EventStudySessionState>,
): EventStudySessionState {
  sessionState = {
    ...sessionState,
    eventStudy: {
      ...sessionState.eventStudy,
      ...patch,
    },
  };
  return { ...sessionState.eventStudy };
}

export function resetNewsSessionState(): void {
  sessionState = createDefaultNewsSessionState();
}
