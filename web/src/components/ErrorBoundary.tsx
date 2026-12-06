import React from 'react';
import { AlertTriangle, RotateCcw } from 'lucide-react';
import { parseApiError } from '../lib/errorMessages';
import { getStoredLocale, translate } from '../i18n/I18nContext';

interface ErrorBoundaryProps {
  children: React.ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    console.error('[ErrorBoundary] Uncaught UI render error:', error.message, info.componentStack);
  }

  private handleReload = (): void => {
    window.location.reload();
  };

  private handleRecover = (): void => {
    this.setState({ hasError: false, error: null });
  };

  render(): React.ReactNode {
    if (!this.state.hasError) {
      return this.props.children;
    }

    const locale = getStoredLocale();
    const friendly = parseApiError(this.state.error, locale);
    const safeSummary = (this.state.error?.message || 'Unknown render exception')
      .replace(/[A-Za-z]:\\[^\s'"]+/g, '[path]')
      .slice(0, 240);

    return (
      <div className="error-fallback" role="alert">
        <div className="error-fallback__card">
          <div className="flex items-start gap-3">
            <div
              className="grid h-9 w-9 shrink-0 place-items-center rounded-lg border"
              style={{
                borderColor: 'color-mix(in srgb, var(--danger-tint) 35%, var(--line))',
                background: 'color-mix(in srgb, var(--danger-tint) 12%, var(--surface))',
                color: 'var(--danger-ink)',
              }}
            >
              <AlertTriangle size={18} />
            </div>
            <div className="flex min-w-0 flex-col gap-1">
              <span className="eyebrow">{translate(locale, 'eb.eyebrow')}</span>
              <h1 className="display text-[1.05rem] text-warm-900">{translate(locale, 'eb.title')}</h1>
              <p className="text-[0.76rem] leading-relaxed text-warm-600">{friendly.message}</p>
            </div>
          </div>

          <details className="error-fallback__details">
            <summary className="cursor-pointer select-none font-medium text-warm-700">
              {translate(locale, 'eb.details')}
            </summary>
            <pre>
              {friendly.code}: {safeSummary}
            </pre>
          </details>

          <div className="flex items-center justify-end gap-2">
            <button type="button" className="btn btn--ghost" onClick={this.handleRecover}>
              {translate(locale, 'eb.recoverBtn')}
            </button>
            <button type="button" className="btn btn--primary" onClick={this.handleReload}>
              <RotateCcw size={12} />
              <span>{translate(locale, 'eb.reloadBtn')}</span>
            </button>
          </div>
        </div>
      </div>
    );
  }
}
