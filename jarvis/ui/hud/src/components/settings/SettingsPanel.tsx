import { useState, useEffect } from 'react';

interface Provider {
  name: string;
  tier: string;
  healthy: boolean;
  is_default: boolean;
  configured: boolean;
}

interface Preset {
  name: string;
  prompt: string;
  model: string | null;
  created_at: number;
}

export function SettingsPanel({ token }: { token: string | null }) {
  const [theme, setTheme] = useState<string | null>(null);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchSettings = async () => {
    try {
      const [themeRes, providersRes, presetsRes] = await Promise.all([
        fetch('/api/settings/theme', { headers: token ? { Authorization: `Bearer ${token}` } : {} }),
        fetch('/api/settings/providers', { headers: token ? { Authorization: `Bearer ${token}` } : {} }),
        fetch('/api/settings/presets', { headers: token ? { Authorization: `Bearer ${token}` } : {} }),
      ]);
      if (!themeRes.ok) throw new Error('Failed to fetch theme');
      if (!providersRes.ok) throw new Error('Failed to fetch providers');
      if (!presetsRes.ok) throw new Error('Failed to fetch presets');
      const themeData = await themeRes.json();
      const providersData = await providersRes.json();
      const presetsData = await presetsRes.json();
      setTheme(themeData.theme);
      setProviders(providersData.providers || []);
      setPresets(presetsData.presets || []);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { fetchSettings(); }, [token]);

  const handleThemeChange = async (newTheme: string) => {
    setSaving(true);
    try {
      const res = await fetch('/api/settings/theme', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ theme: newTheme }),
      });
      if (!res.ok) throw new Error('Failed to update theme');
      const data = await res.json();
      setTheme(data.theme);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to update theme');
    } finally {
      setSaving(false);
    }
  };

  if (loading) return <div className="panel"><p style={{ color: 'var(--text-dim)' }}>Loading...</p></div>;
  if (error) return <div className="panel"><p style={{ color: 'var(--danger)' }}>{error}</p></div>;

  return (
    <div className="panel">
      <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
        Settings
      </h2>
      <div className="mb-4">
        <h3 className="text-xs font-semibold mb-2" style={{ color: 'var(--text-dim)' }}>Theme</h3>
        <div className="flex gap-2">
          {['light', 'dark', 'system'].map((t) => (
            <button
              key={t}
              onClick={() => handleThemeChange(t)}
              disabled={saving || theme === t}
              className="text-xs px-3 py-1.5 rounded capitalize"
              style={{
                background: theme === t ? 'var(--accent-soft)' : 'var(--bg-elev)',
                color: theme === t ? 'var(--accent)' : 'var(--text-dim)',
                border: `1px solid ${theme === t ? 'var(--accent)' : 'var(--card-border)'}`,
                opacity: saving ? 0.6 : 1,
              }}
            >
              {t}
            </button>
          ))}
        </div>
      </div>
      <div className="mb-4">
        <h3 className="text-xs font-semibold mb-2" style={{ color: 'var(--text-dim)' }}>Providers</h3>
        <div className="space-y-1">
          {providers.map((p) => (
            <div key={p.name} className="flex items-center justify-between text-xs">
              <span className="font-mono">{p.name}</span>
              <div className="flex items-center gap-2">
                <span style={{ color: p.healthy ? 'var(--ok)' : 'var(--danger)' }}>
                  {p.healthy ? 'healthy' : 'unhealthy'}
                </span>
                <span style={{ color: 'var(--text-dim)' }}>({p.tier})</span>
                {p.is_default && <span style={{ color: 'var(--accent)' }}>default</span>}
              </div>
            </div>
          ))}
        </div>
      </div>
      <div>
        <h3 className="text-xs font-semibold mb-2" style={{ color: 'var(--text-dim)' }}>Presets</h3>
        {presets.length === 0 && (
          <p className="text-xs" style={{ color: 'var(--text-dim)' }}>No presets saved.</p>
        )}
        <div className="space-y-1">
          {presets.map((p) => (
            <div key={p.name} className="text-xs p-1.5 rounded" style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)' }}>
              <span className="font-semibold" style={{ color: 'var(--text)' }}>{p.name}</span>
              {p.model && <span style={{ color: 'var(--text-dim)' }}> · {p.model}</span>}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
