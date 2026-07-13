import React, { Component, ErrorInfo, ReactNode } from 'react';

interface Props {
  children: ReactNode;
  name: string;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  public state: State = { hasError: false, error: null };

  public static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  public componentDidCatch(error: Error, errorInfo: ErrorInfo) {
    console.error(`[${this.props.name}]`, error, errorInfo);
  }

  public render() {
    if (this.state.hasError) {
      return (
        <div className="panel" style={{ borderColor: 'var(--danger)' }}>
          <h2 className="text-xs font-bold uppercase tracking-widest mb-2" style={{ color: 'var(--danger)' }}>
            {this.props.name} — Error
          </h2>
          <p className="text-xs" style={{ color: 'var(--text-dim)' }}>
            {this.state.error?.message || 'An unexpected error occurred'}
          </p>
          <button
            className="btn btn-reset text-xs mt-2"
            onClick={() => this.setState({ hasError: false, error: null })}
          >
            Retry
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
