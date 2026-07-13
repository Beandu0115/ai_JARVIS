import React from 'react';
import { useConfirmations } from '../../hooks/useConfirmations';

export function ConfirmationQueue({ token }: { token: string | null }) {
  const { items, loading, approve, reject } = useConfirmations(token);

  if (loading) return <div className="panel"><p style={{ color: 'var(--text-dim)' }}>Loading...</p></div>;
  if (items.length === 0) {
    return (
      <div className="panel">
        <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
          Confirmations
        </h2>
        <p className="text-sm" style={{ color: 'var(--text-dim)' }}>No actions awaiting confirmation.</p>
      </div>
    );
  }

  return (
    <div className="panel">
      <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
        Confirmations ({items.length})
      </h2>
      <div className="space-y-2">
        {items.map(item => (
          <div key={item.id} className="p-3 rounded-md" style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)' }}>
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="text-sm font-semibold" style={{ color: 'var(--text)' }}>{item.channel}</div>
                <div className="text-xs mt-1" style={{ color: 'var(--text-dim)' }}>{item.summary}</div>
                <div className="text-xs mt-1 font-mono" style={{ color: 'var(--text-dim)', opacity: 0.7 }}>
                  {item.id} · agent: {item.agent_id}
                </div>
              </div>
              <div className="flex gap-1 flex-shrink-0">
                <button className="btn btn-approve text-xs" onClick={() => approve(item.id)}>Approve</button>
                <button className="btn btn-reject text-xs" onClick={() => reject(item.id)}>Reject</button>
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
