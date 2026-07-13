import { useState, useEffect } from 'react';

interface Integration {
  domain: string;
  scopes: Array<{ agent_id: string; action: string; resource: string }>;
}

export function IntegrationsPanel({ token }: { token: string | null }) {
  const [integrations, setIntegrations] = useState<Integration[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const fetchData = async () => {
    try {
      const res = await fetch('/api/integrations', { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!res.ok) throw new Error('Failed to fetch integrations');
      const data = await res.json();
      setIntegrations(data.integrations || []);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { fetchData(); }, [token]);

  if (loading) return <div className="panel"><p style={{ color: 'var(--text-dim)' }}>Loading...</p></div>;
  if (error) return <div className="panel"><p style={{ color: 'var(--danger)' }}>{error}</p></div>;

  return (
    <div className="panel">
      <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
        Integrations ({integrations.length})
      </h2>
      {integrations.length === 0 && (
        <p className="text-xs" style={{ color: 'var(--text-dim)' }}>No MCP servers registered.</p>
      )}
      <div className="space-y-2 max-h-80 overflow-y-auto">
        {integrations.map((intg) => (
          <div key={intg.domain} className="p-2 rounded text-xs" style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)' }}>
            <div className="flex items-center gap-2 mb-1">
              <span className="font-semibold" style={{ color: 'var(--text)' }}>{intg.domain}</span>
              <span className="px-1 py-0.5 rounded" style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}>
                {intg.scopes.length} scope{intg.scopes.length !== 1 ? 's' : ''}
              </span>
            </div>
            {intg.scopes.length > 0 && (
              <div className="mt-1 space-y-1 pl-3" style={{ borderLeft: '2px solid var(--card-border)' }}>
                {intg.scopes.slice(0, 5).map((scope, i) => (
                  <div key={i} className="font-mono" style={{ color: 'var(--text-dim)' }}>
                    {scope.agent_id}: {scope.action}:{scope.resource}
                  </div>
                ))}
                {intg.scopes.length > 5 && (
                  <div style={{ color: 'var(--text-dim)' }}>+{intg.scopes.length - 5} more...</div>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
