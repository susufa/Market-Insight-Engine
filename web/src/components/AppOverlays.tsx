import React, { Suspense } from 'react';
import { AuthTokenModal } from './AuthTokenModal';
import { CloseConfirmModal } from './CloseConfirmModal';
import type { UnifiedJobsSnapshot } from '../api/jobs';
import type { CloseReadinessState } from '../hooks/useUnifiedJobs';
import type { AcquisitionTaskEventSnapshot, Security, WatchlistItem } from '../types';

const DataUpdateDialog = React.lazy(() =>
  import('./DataUpdateDialog').then((m) => ({ default: m.DataUpdateDialog })),
);
const TaskDrawer = React.lazy(() =>
  import('./TaskDrawer').then((m) => ({ default: m.TaskDrawer })),
);
const ModelTrainingModal = React.lazy(() =>
  import('./ModelTrainingModal').then((m) => ({ default: m.ModelTrainingModal })),
);

export interface AppOverlaysProps {
  updateOpen: boolean;
  onCloseUpdate: () => void;
  selectedSymbol: string;
  updatePrefill: string[] | null;
  securities: Security[];
  watchlist: WatchlistItem[];
  onTaskCreated: (taskId: string) => void;
  onOpenProviders: () => void;
  onOpenMonitor: () => void;
  activeTaskCount: number;
  drawerOpen: boolean;
  onCloseDrawer: () => void;
  activeTaskId: string | null;
  activeTaskSnap: AcquisitionTaskEventSnapshot | null;
  unifiedJobsSnap?: UnifiedJobsSnapshot | null;
  jobsStreamState?: 'connecting' | 'live' | 'paused' | 'reconnecting' | 'error';
  lastJobsConfirmedAt?: string | null;
  onSelectTaskId: (id: string | null) => void;
  onTaskCompleted: () => void;
  trainingModalOpen: boolean;
  onCloseTraining: () => void;
  totalBars: number;
  onModelsUpdated: () => void;
  onArenaCompleted: () => void;
  authModalOpen: boolean;
  onCloseAuth: () => void;
  onAuthenticated: () => void;
  closeConfirmOpen?: boolean;
  closeStatus?: CloseReadinessState;
  isCheckingClose?: boolean;
  hasUnsavedChanges?: boolean;
  trayAvailable?: boolean;
  onCancelClose?: () => void;
  onRetryCloseCheck?: () => void;
  onMinimizeToTray?: () => void;
  onForceExit?: () => void;
}

export const AppOverlays: React.FC<AppOverlaysProps> = ({
  updateOpen,
  onCloseUpdate,
  selectedSymbol,
  updatePrefill,
  securities,
  watchlist,
  onTaskCreated,
  onOpenProviders,
  onOpenMonitor,
  activeTaskCount,
  drawerOpen,
  onCloseDrawer,
  activeTaskId,
  activeTaskSnap,
  unifiedJobsSnap = null,
  jobsStreamState,
  lastJobsConfirmedAt,
  onSelectTaskId,
  onTaskCompleted,
  trainingModalOpen,
  onCloseTraining,
  totalBars,
  onModelsUpdated,
  onArenaCompleted,
  authModalOpen,
  onCloseAuth,
  onAuthenticated,
  closeConfirmOpen = false,
  closeStatus,
  isCheckingClose = false,
  hasUnsavedChanges = false,
  trayAvailable = false,
  onCancelClose,
  onRetryCloseCheck,
  onMinimizeToTray,
  onForceExit,
}) => (
  <>
    <Suspense fallback={null}>
      {updateOpen && (
        <DataUpdateDialog
          isOpen={updateOpen}
          onClose={onCloseUpdate}
          currentSymbol={selectedSymbol}
          initialSymbols={updatePrefill}
          securities={securities}
          watchlist={watchlist}
          onTaskCreated={onTaskCreated}
          onOpenProviders={onOpenProviders}
          onOpenMonitor={onOpenMonitor}
          activeTaskCount={activeTaskCount}
        />
      )}
      {drawerOpen && (
        <TaskDrawer
          isOpen={drawerOpen}
          onClose={onCloseDrawer}
          activeTaskId={activeTaskId}
          liveTaskSnap={activeTaskSnap}
          externalUnifiedJobs={unifiedJobsSnap}
          jobsStreamState={jobsStreamState}
          lastJobsConfirmedAt={lastJobsConfirmedAt}
          onSelectTaskId={onSelectTaskId}
          onTaskCompleted={onTaskCompleted}
        />
      )}
      {trainingModalOpen && (
        <ModelTrainingModal
          isOpen={trainingModalOpen}
          onClose={onCloseTraining}
          symbol={selectedSymbol}
          totalBars={totalBars}
          onModelsUpdated={onModelsUpdated}
          onArenaCompleted={onArenaCompleted}
        />
      )}
    </Suspense>
    <AuthTokenModal
      isOpen={authModalOpen}
      onClose={onCloseAuth}
      onAuthenticated={onAuthenticated}
    />
    <CloseConfirmModal
      isOpen={closeConfirmOpen}
      hasUnsavedChanges={hasUnsavedChanges}
      activeTaskCount={activeTaskCount}
      closeStatus={closeStatus}
      isCheckingClose={isCheckingClose}
      lastJobsConfirmedAt={lastJobsConfirmedAt}
      trayAvailable={trayAvailable}
      onCancel={() => onCancelClose?.()}
      onRetryCheck={onRetryCloseCheck}
      onMinimizeToTray={() => onMinimizeToTray?.()}
      onForceExit={() => onForceExit?.()}
    />
  </>
);
