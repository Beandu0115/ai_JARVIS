import { useState, useEffect } from 'react';

interface Session {
  id: string;
  name: string;
  active: boolean;
  holder: string | null;
}

export function AutomationPanel({ token }: { token: string | null }) {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const fetchData = async () => {
    try {
      const res = await fetch('/api/automation/sessions', { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!res.ok) throw new Error('Failed to fetch automation sessions');
      const data = await res.json();
      setSessions(data.sessions || []);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { fetchData(); }, [token]);
  useEffect(() => { const interval = setInterval(fetchData, 5000); return () => clearInterval(interval); }, [token]);

  if (loading) return <div className="panel"><p style={{ color: 'var(--text-dim)' }}>Loading...</p></div>;
  if (error) return <div className="panel"><p style={{ color: 'var(--danger)' }}>{error}</p></div>;

  return (
    <div className="panel">
      <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
        Automation / Vision
      </h2>
      {sessions.length === 0 && (
        <p className="text-xs" style={{ color: 'var(--text-dim)' }}>No active automation sessions.</p>
      )}
      <div className="space-y-2">
        {sessions.map((s) => (
          <div key={s.id} className="p-2 rounded text-xs" style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)' }}>
            <div className="flex items-center gap-2 mb-1">
              <span className="w-1.5 h-1.5 rounded-full" style={{
                background: s.active ? 'var(--ok)' : 'var(--text-dim)',
                boxShadow: s.active ? '0 0 6px var(--ok)' : 'none',
              }} />
              <span className="font-semibold" style={{ color: 'var(--text)' }}>{s.name}</span>
              <span className="px-1 py-0.5 rounded" style={{
                background: s.active ? 'rgba(80,250,123,0.13)' : 'rgba(124,147,160,0.13)',
                color: s.active ? 'var(--ok)' : 'var(--text-dim)',
              }}>
                {s.active ? 'active' : 'idle'}
              </span>
            </div>
            {s.active && s.holder && (
              <div style={{ color: 'var(--text-dim)' }}>Input control held by: {s.holder}</div>
            )}
          </div>
        ))}
      </div>
      {sessions.some(s => s.active) && (
        <div className="mt-3 p-2 rounded text-xs" style={{ background: 'rgba(240,173,78,0.08)', border: '1px solid var(--warn)', color: 'var(--warn)' }}>
          Kill switch is the emergency stop for all automation actions.
        </div>
      )}
    </div>
  );
}
