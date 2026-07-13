import React, { useState, useEffect } from 'react';

interface AuditEntry {
  timestamp: number;
  type: 'permission_check' | 'mcp_tool_call';
  agent_id: string;
  detail: string;
  allowed: boolean;
  error?: string;
}

export function AuditLog({ token }: { token: string | null }) {
  const [entries, setEntries] = useState<AuditEntry[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const fetchLog = async () => {
      try {
        const res = await fetch('/api/audit-log', {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
        });
        if (!res.ok) throw new Error();
        const data = await res.json();
        setEntries(data.entries || []);
      } catch { /* silent */ } finally {
        setLoading(false);
      }
    };
    fetchLog();
    const interval = setInterval(fetchLog, 5000);
    return () => clearInterval(interval);
  }, [token]);

  return (
    <div className="panel">
      <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
        Audit Log ({entries.length})
      </h2>
      {loading ? (
        <p style={{ color: 'var(--text-dim)' }}>Loading...</p>
      ) : entries.length === 0 ? (
        <p className="text-sm" style={{ color: 'var(--text-dim)' }}>No events logged yet.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs" style={{ borderCollapse: 'collapse' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--card-border)' }}>
                <th className="text-left py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>Time</th>
                <th className="text-left py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>Type</th>
                <th className="text-left py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>Agent</th>
                <th className="text-left py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>Detail</th>
                <th className="text-left py-1 px-2 font-semibold" style={{ color: 'var(--text-dim)' }}>Result</th>
              </tr>
            </thead>
            <tbody>
              {entries.slice(0, 50).map((entry, i) => (
                <tr key={i} style={{ borderBottom: '1px solid var(--card-border)' }}>
                  <td className="py-1 px-2 font-mono" style={{ color: 'var(--text-dim)' }}>
                    {new Date(entry.timestamp * 1000).toLocaleTimeString()}
                  </td>
                  <td className="py-1 px-2" style={{ color: 'var(--text-dim)' }}>{entry.type}</td>
                  <td className="py-1 px-2 font-mono">{entry.agent_id}</td>
                  <td className="py-1 px-2 font-mono text-xs">{entry.detail}</td>
                  <td className={`py-1 px-2 font-semibold ${entry.allowed ? 'text-green-400' : 'text-red-400'}`}>
                    {entry.allowed ? 'allowed' : 'denied'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
