import React from 'react';
import { useKillSwitch } from '../../hooks/useKillSwitch';

interface Props {
  token: string | null;
}

export function KillSwitchPanel({ token }: Props) {
  const { tripped, history, loading, error, trip, reset } = useKillSwitch(token);

  return (
    <div className="panel">
      <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
        Kill Switch
      </h2>
      {loading && <p style={{ color: 'var(--text-dim)' }}>Loading...</p>}
      {error && <p style={{ color: 'var(--danger)' }}>{error}</p>}
      {!loading && !error && (
        <div className={`p-3 rounded-md mb-3 font-semibold text-sm ${tripped ? 'animate-pulse' : ''}`}
          style={{
            background: tripped ? 'linear-gradient(135deg, #7d1f1f, #c0392b)' : 'var(--accent-soft)',
            color: tripped ? '#fff' : 'var(--ok)',
          }}>
          {tripped ? 'KILL SWITCH TRIPPED — all input-control actions are blocked' : 'Kill switch armed (not tripped)'}
        </div>
      )}
      <div className="flex gap-2">
        <button className="btn btn-trip" onClick={trip} disabled={tripped || loading} aria-label="Trip kill switch">
          Trip now
        </button>
        <button className="btn btn-reset" onClick={reset} disabled={!tripped || loading} aria-label="Reset kill switch">
          Reset
        </button>
      </div>
      {history.length > 0 && (
        <div className="mt-3 text-xs space-y-1" style={{ color: 'var(--text-dim)' }}>
          {history.slice(-5).reverse().map((h, i) => (
            <div key={i}>
              {new Date(h.timestamp * 1000).toLocaleString()} — {h.tripped ? 'TRIPPED' : 'reset'} ({h.reason})
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
