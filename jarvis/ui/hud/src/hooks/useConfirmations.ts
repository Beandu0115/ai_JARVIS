import { useState, useEffect, useCallback } from 'react';
import { ConfirmationRecord } from '../lib/api';
import { apiPost } from '../lib/api';

export function useConfirmations(token: string | null) {
  const [items, setItems] = useState<ConfirmationRecord[]>([]);
  const [loading, setLoading] = useState(true);

  const fetchConfirmations = useCallback(async () => {
    try {
      const res = await fetch('/api/confirmations', {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) throw new Error('Failed');
      const data = await res.json();
      setItems(data.pending || []);
    } catch { /* silent */ } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => { fetchConfirmations(); }, [fetchConfirmations]);

  const approve = useCallback(async (id: string) => {
    await apiPost(`/api/confirmations/${id}/approve`, {}, token);
    setItems(prev => prev.filter(p => p.id !== id));
  }, [token]);

  const reject = useCallback(async (id: string) => {
    await apiPost(`/api/confirmations/${id}/reject`, {}, token);
    setItems(prev => prev.filter(p => p.id !== id));
  }, [token]);

  return { items, loading, approve, reject, refresh: fetchConfirmations };
}
