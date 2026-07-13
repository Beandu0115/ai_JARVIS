import { useState, useEffect } from 'react';

interface MemoryRecord {
  id: string;
  text: string;
  kind: string;
  source: string;
  created_at: number;
  score?: number;
}

interface Skill {
  id: string;
  family_id: string;
  name: string;
  description: string;
  version: number;
  status: string;
  steps: string[];
  success_count: number;
  failure_count: number;
  created_at: number;
}

export function MemorySkillsPanel({ token }: { token: string | null }) {
  const [records, setRecords] = useState<MemoryRecord[]>([]);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<'memory' | 'skills'>('memory');

  const fetchData = async () => {
    try {
      const [memRes, skillsRes] = await Promise.all([
        fetch('/api/memory/records', { headers: token ? { Authorization: `Bearer ${token}` } : {} }),
        fetch('/api/skills', { headers: token ? { Authorization: `Bearer ${token}` } : {} }),
      ]);
      if (!memRes.ok) throw new Error('Failed to fetch memory');
      if (!skillsRes.ok) throw new Error('Failed to fetch skills');
      const memData = await memRes.json();
      const skillsData = await skillsRes.json();
      setRecords(memData.records || []);
      setSkills(skillsData.skills || []);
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
        Memory & Skills
      </h2>
      <div className="flex gap-2 mb-3">
        <button
          onClick={() => setTab('memory')}
          className="text-xs px-2 py-1 rounded"
          style={{
            background: tab === 'memory' ? 'var(--accent-soft)' : 'transparent',
            color: tab === 'memory' ? 'var(--accent)' : 'var(--text-dim)',
            border: `1px solid ${tab === 'memory' ? 'var(--accent)' : 'var(--card-border)'}`,
          }}
        >
          Memory ({records.length})
        </button>
        <button
          onClick={() => setTab('skills')}
          className="text-xs px-2 py-1 rounded"
          style={{
            background: tab === 'skills' ? 'var(--accent-soft)' : 'transparent',
            color: tab === 'skills' ? 'var(--accent)' : 'var(--text-dim)',
            border: `1px solid ${tab === 'skills' ? 'var(--accent)' : 'var(--card-border)'}`,
          }}
        >
          Skills ({skills.length})
        </button>
      </div>
      {tab === 'memory' && (
        <div className="space-y-2 max-h-80 overflow-y-auto">
          {records.length === 0 && (
            <p className="text-xs" style={{ color: 'var(--text-dim)' }}>No memory records yet.</p>
          )}
          {records.map((r) => (
            <div key={r.id} className="p-2 rounded text-xs" style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)' }}>
              <div style={{ color: 'var(--text)' }}>{r.text}</div>
              <div className="mt-1 flex gap-2" style={{ color: 'var(--text-dim)' }}>
                <span className="font-mono">{r.kind}</span>
                <span>from {r.source}</span>
                <span>{new Date(r.created_at * 1000).toLocaleString()}</span>
                {r.score !== undefined && <span style={{ color: 'var(--accent)' }}>score: {r.score.toFixed(3)}</span>}
              </div>
            </div>
          ))}
        </div>
      )}
      {tab === 'skills' && (
        <div className="space-y-2 max-h-80 overflow-y-auto">
          {skills.length === 0 && (
            <p className="text-xs" style={{ color: 'var(--text-dim)' }}>No skills registered yet.</p>
          )}
          {skills.map((s) => (
            <div key={s.id} className="p-2 rounded text-xs" style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)' }}>
              <div className="flex items-center gap-2 mb-1">
                <span className="font-semibold" style={{ color: 'var(--text)' }}>{s.name}</span>
                <span className="px-1 py-0.5 rounded" style={{
                  background: s.status === 'active' ? 'rgba(80,250,123,0.13)' : 'rgba(255,68,68,0.13)',
                  color: s.status === 'active' ? 'var(--ok)' : 'var(--danger)',
                }}>
                  v{s.version} {s.status}
                </span>
              </div>
              <div style={{ color: 'var(--text-dim)' }}>{s.description}</div>
              <div className="mt-1" style={{ color: 'var(--text-dim)' }}>
                {s.success_count} successes, {s.failure_count} failures
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
