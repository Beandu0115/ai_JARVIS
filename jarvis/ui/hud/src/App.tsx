import React, { useState, useEffect } from 'react';
import { AppShell } from './components/shell/AppShell';
import { ErrorBoundary } from './components/shell/ErrorBoundary';
import { KillSwitchPanel } from './components/safety-rail/KillSwitchPanel';
import { ConfirmationQueue } from './components/safety-rail/ConfirmationQueue';
import { AuditLog } from './components/safety-rail/AuditLog';
import { ChatPanel } from './components/command-bar/ChatPanel';
import { AgentModelPanel } from './components/agent-model/AgentModelPanel';
import { MemorySkillsPanel } from './components/memory-skills/MemorySkillsPanel';
import { KnowledgePanel } from './components/knowledge/KnowledgePanel';
import { IntegrationsPanel } from './components/integrations/IntegrationsPanel';
import { AutomationPanel } from './components/automation/AutomationPanel';
import { SettingsPanel } from './components/settings/SettingsPanel';
import { useAuth } from './hooks/useAuth';

function LoginForm({ onLogin }: { onLogin: (u: string, p: string, t?: string) => void }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [totp, setTotp] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      await onLogin(username, password, totp || undefined);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Login failed');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex items-center justify-center h-screen" style={{ background: 'var(--bg)' }}>
      <form onSubmit={handleSubmit} className="p-6 rounded-lg space-y-4" style={{ background: 'var(--card)', border: '1px solid var(--card-border)', minWidth: '320px' }}>
        <h1 className="text-lg font-bold" style={{ color: 'var(--text)' }}>JARVIS Login</h1>
        {error && <p className="text-sm" style={{ color: 'var(--danger)' }}>{error}</p>}
        <div>
          <label className="block text-xs mb-1" style={{ color: 'var(--text-dim)' }}>Username</label>
          <input value={username} onChange={e => setUsername(e.target.value)} className="w-full" autoFocus />
        </div>
        <div>
          <label className="block text-xs mb-1" style={{ color: 'var(--text-dim)' }}>Password</label>
          <input type="password" value={password} onChange={e => setPassword(e.target.value)} className="w-full" />
        </div>
        <div>
          <label className="block text-xs mb-1" style={{ color: 'var(--text-dim)' }}>2FA (optional)</label>
          <input value={totp} onChange={e => setTotp(e.target.value)} className="w-full" placeholder="TOTP code" />
        </div>
        <button type="submit" className="btn btn-approve w-full" disabled={loading}>
          {loading ? 'Logging in...' : 'Log in'}
        </button>
      </form>
    </div>
  );
}

function AppContent() {
  const { token, username, isAdmin, loading, login, logout } = useAuth();
  const [connected, setConnected] = useState(true);

  if (loading) {
    return (
      <div className="flex items-center justify-center h-screen" style={{ background: 'var(--bg)' }}>
        <p style={{ color: 'var(--text-dim)' }}>Loading...</p>
      </div>
    );
  }

  if (!token) {
    return <LoginForm onLogin={login} />;
  }

  return (
    <AppShell
      username={username}
      isAdmin={isAdmin}
      onLogout={logout}
      onOpenSettings={() => {}}
      connected={connected}
    >
      <div className="grid gap-6" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))' }}>
        <ErrorBoundary name="Safety Rail"><KillSwitchPanel token={token} /></ErrorBoundary>
        <ErrorBoundary name="Confirmations"><ConfirmationQueue token={token} /></ErrorBoundary>
        <ErrorBoundary name="Command Bar"><ChatPanel token={token} /></ErrorBoundary>
        <ErrorBoundary name="Audit Log"><AuditLog token={token} /></ErrorBoundary>
        <ErrorBoundary name="Agents"><AgentModelPanel token={token} /></ErrorBoundary>
        <ErrorBoundary name="Memory"><MemorySkillsPanel token={token} /></ErrorBoundary>
        <ErrorBoundary name="Knowledge"><KnowledgePanel token={token} /></ErrorBoundary>
        <ErrorBoundary name="Integrations"><IntegrationsPanel token={token} /></ErrorBoundary>
        <ErrorBoundary name="Automation"><AutomationPanel token={token} /></ErrorBoundary>
        <ErrorBoundary name="Settings"><SettingsPanel token={token} /></ErrorBoundary>
      </div>
    </AppShell>
  );
}

export default function App() {
  return <AppContent />;
}
