import { useState, useEffect } from 'react';

interface Agent {
  id: string;
  name: string;
  role: string;
  state: string;
  turns: number;
  latency_avg_s: number | null;
  latency_p95_s: number | null;
}

interface Model {
  name: string;
  tier: string;
  healthy: boolean;
  is_default: boolean;
}

export function AgentModelPanel({ token }: { token: string | null }) {
  const [agents, setAgents] = useState<Agent[]>([]);
  const [models, setModels] = useState<Model[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const fetchData = async () => {
    try {
      const [agentsRes, modelsRes] = await Promise.all([
        fetch('/api/agents', { headers: token ? { Authorization: `Bearer ${token}` } : {} }),
        fetch('/api/models', { headers: token ? { Authorization: `Bearer ${token}` } : {} }),
      ]);
      if (!agentsRes.ok) throw new Error('Failed to fetch agents');
      if (!modelsRes.ok) throw new Error('Failed to fetch models');
      const agentsData = await agentsRes.json();
      const modelsData = await modelsRes.json();
      setAgents(agentsData.agents || []);
      setModels(modelsData.models || []);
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
        Agents & Models
      </h2>
      <div className="mb-4">
        <h3 className="text-xs font-semibold mb-2" style={{ color: 'var(--text-dim)' }}>Agents</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-xs" style={{ borderCollapse: 'collapse' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--card-border)' }}>
                <th className="text-left py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>ID</th>
                <th className="text-left py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>Role</th>
                <th className="text-left py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>State</th>
                <th className="text-right py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>Turns</th>
                <th className="text-right py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>Avg Latency</th>
              </tr>
            </thead>
            <tbody>
              {agents.map((a) => (
                <tr key={a.id} style={{ borderBottom: '1px solid var(--card-border)' }}>
                  <td className="py-1 px-2 font-mono">{a.id}</td>
                  <td className="py-1 px-2" style={{ color: 'var(--text-dim)' }}>{a.role}</td>
                  <td className="py-1 px-2">
                    <span className="inline-flex items-center gap-1">
                      <span className="w-1.5 h-1.5 rounded-full" style={{
                        background: a.state === 'running' ? 'var(--ok)' : 'var(--text-dim)',
                        boxShadow: a.state === 'running' ? '0 0 6px var(--ok)' : 'none',
                      }} />
                      {a.state}
                    </span>
                  </td>
                  <td className="py-1 px-2 text-right font-mono">{a.turns}</td>
                  <td className="py-1 px-2 text-right font-mono" style={{ color: 'var(--text-dim)' }}>
                    {a.latency_avg_s !== null ? `${a.latency_avg_s.toFixed(2)}s` : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div>
        <h3 className="text-xs font-semibold mb-2" style={{ color: 'var(--text-dim)' }}>Models</h3>
        <div className="flex flex-wrap gap-2">
          {models.map((m) => (
            <div key={m.name} className="px-2 py-1 rounded text-xs font-mono" style={{
              background: m.healthy ? 'var(--accent-soft)' : 'rgba(255,68,68,0.13)',
              color: m.healthy ? 'var(--text)' : 'var(--danger)',
              border: `1px solid ${m.healthy ? 'var(--card-border)' : 'var(--danger)'}`,
            }}>
              {m.name} ({m.tier})
              {m.is_default && <span className="ml-1" style={{ color: 'var(--ok)' }}>★</span>}
              {!m.healthy && <span className="ml-1">unhealthy</span>}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
