import { useState, useEffect, useCallback } from 'react';
import { apiPost } from '../lib/api';

export interface KillSwitchState {
  tripped: boolean;
  history: Array<{ tripped: boolean; timestamp: number; reason: string }>;
}

export function useKillSwitch(token: string | null) {
  const [state, setState] = useState<KillSwitchState>({ tripped: false, history: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const fetchStatus = useCallback(async () => {
    try {
      const res = await fetch('/api/kill-switch/status', {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) throw new Error('Failed to fetch kill switch status');
      const data = await res.json();
      setState({ tripped: data.tripped, history: data.history || [] });
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unknown error');
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => { fetchStatus(); }, [fetchStatus]);

  const trip = useCallback(async () => {
    setError(null);
    await apiPost('/api/kill-switch/trip', {}, token);
    setState(s => ({ ...s, tripped: true }));
  }, [token]);

  const reset = useCallback(async () => {
    setError(null);
    await apiPost('/api/kill-switch/reset', {}, token);
    setState(s => ({ ...s, tripped: false }));
  }, [token]);

  return { ...state, loading, error, trip, reset, refresh: fetchStatus };
}
