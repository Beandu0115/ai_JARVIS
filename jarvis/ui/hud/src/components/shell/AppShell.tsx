import React from 'react';

interface Props {
  children: React.ReactNode;
  username: string | null;
  isAdmin: boolean;
  onLogout: () => void;
  onOpenSettings: () => void;
  connected?: boolean;
}

export function AppShell({ children, username, isAdmin, onLogout, onOpenSettings, connected = true }: Props) {
  return (
    <div className="flex h-screen overflow-hidden" style={{ background: 'var(--bg)' }}>
      {!connected && (
        <div className="fixed top-0 left-0 right-0 z-50 px-4 py-2 text-center text-sm font-semibold"
          style={{ background: 'var(--danger)', color: '#fff' }} role="alert" aria-live="polite">
          JARVIS is reconnecting — safety-critical panels may be stale
        </div>
      )}
      <nav className="flex flex-col" style={{
        width: 'var(--sidebar-w)', flexShrink: 0, background: 'var(--bg-elev)',
        borderRight: '1px solid var(--card-border)', padding: '18px 12px',
        position: 'sticky', top: 0, height: '100vh', overflowY: 'auto',
      }}>
        <div className="flex items-center gap-2 font-bold text-sm tracking-wider uppercase" style={{ padding: '6px 10px 20px' }}>
          <span className="w-2 h-2 rounded-full animate-pulse" style={{ background: 'var(--ok)', boxShadow: '0 0 8px var(--ok)' }} />
          JARVIS
        </div>
        <div className="flex flex-col flex-1 min-h-0 gap-1">
          <a href="#safety" className="nav-link">Safety Rail</a>
          <a href="#chat" className="nav-link">Command Bar</a>
          <a href="#models" className="nav-link">Models</a>
          <a href="#memory" className="nav-link">Memory</a>
          <a href="#audit" className="nav-link">Audit Log</a>
        </div>
        <div className="mt-auto pt-4" style={{ borderTop: '1px solid var(--card-border)' }}>
          {username ? (
            <div className="text-xs" style={{ color: 'var(--text-dim)' }}>
              <span className="font-semibold" style={{ color: 'var(--text)' }}>{username}</span>
              {isAdmin && <span className="ml-1" style={{ color: 'var(--accent)' }}>(admin)</span>}
              <button onClick={onLogout} className="block mt-2 text-xs underline" style={{ color: 'var(--text-dim)' }}>
                Log out
              </button>
            </div>
          ) : (
            <span className="text-xs" style={{ color: 'var(--text-dim)' }}>Single-user mode</span>
          )}
        </div>
      </nav>
      <div className="flex-1 min-w-0 flex flex-col">
        <header className="flex items-center justify-between px-6" style={{
          height: 'var(--topbar-h)', flexShrink: 0, borderBottom: '1px solid var(--card-border)',
          background: 'var(--bg-elev)', position: 'sticky', top: 0, zIndex: 5,
        }}>
          <h1 className="text-lg font-semibold tracking-tight">Control Center</h1>
          <div className="flex items-center gap-3">
            <button onClick={onOpenSettings} className="icon-btn text-lg">&#9881;</button>
          </div>
        </header>
        <main className="flex-1 overflow-y-auto p-6">
          {children}
        </main>
      </div>
    </div>
  );
}
