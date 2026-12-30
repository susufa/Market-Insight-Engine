import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import { ErrorBoundary } from './components/ErrorBoundary';
import { ToastHost } from './components/ToastHost';
import { ToastProvider } from './hooks/useToast';
import { I18nProvider } from './i18n/I18nContext';
import './index.css';

const container = document.getElementById('root');
if (container) {
  ReactDOM.createRoot(container as HTMLElement).render(
    <React.StrictMode>
      <I18nProvider>
        <ToastProvider>
          <ErrorBoundary>
            <App />
          </ErrorBoundary>
          <ToastHost />
        </ToastProvider>
      </I18nProvider>
    </React.StrictMode>,
  );
}
