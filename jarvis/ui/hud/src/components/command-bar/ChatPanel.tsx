import React, { useState, useRef, useEffect } from 'react';
import { useChat } from '../../hooks/useChat';

function ToolCallBlock({ calls }: { calls: Array<{ domain: string; action: string; resource: string; agent_id: string; allowed: boolean; error?: string }> }) {
  const [open, setOpen] = useState(false);
  if (!calls.length) return null;
  return (
    <div className="mt-2 text-xs" style={{ color: 'var(--text-dim)' }}>
      <button
        onClick={() => setOpen(!open)}
        className="underline"
        style={{ color: 'var(--text-dim)' }}
        aria-expanded={open}
      >
        {open ? '▼' : '▶'} {calls.length} tool call{calls.length > 1 ? 's' : ''}
      </button>
      {open && (
        <div className="mt-1 space-y-1 pl-3" style={{ borderLeft: '2px solid var(--card-border)' }}>
          {calls.map((c, i) => (
            <div key={i} className="font-mono">
              <span style={{ color: c.allowed ? 'var(--ok)' : 'var(--danger)' }}>
                {c.allowed ? 'allowed' : 'denied'}
              </span>
              {' '}{c.agent_id}: {c.domain}.{c.action}:{c.resource}
              {c.error && <div style={{ color: 'var(--danger)' }}>error: {c.error}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function ChatPanel({ token }: { token: string | null }) {
  const { messages, loading, error, currentAssistant, currentAgent, currentToolCalls, send, stop } = useChat(token);
  const [input, setInput] = useState('');
  const logRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [messages, currentAssistant]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const text = input.trim();
    if (!text || loading) return;
    setInput('');
    send(text);
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      handleSubmit(e);
    }
  };

  return (
    <div className="panel flex flex-col" style={{ minHeight: '400px' }}>
      <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
        Command Bar
      </h2>
      <div ref={logRef} className="flex-1 overflow-y-auto mb-3 space-y-3" style={{ maxHeight: '320px' }}>
        {messages.length === 0 && !currentAssistant && (
          <p className="text-sm" style={{ color: 'var(--text-dim)' }}>Start a conversation...</p>
        )}
        {messages.map((msg, i) => (
          <div key={i} className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}>
            <div className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${msg.error ? 'border' : ''}`}
              style={{
                background: msg.role === 'user' ? 'var(--accent-soft)' : 'var(--bg-elev)',
                color: 'var(--text)',
                border: msg.error ? '1px solid var(--danger)' : '1px solid var(--card-border)',
              }}>
              <div className="text-xs mb-1 font-semibold" style={{ color: 'var(--text-dim)' }}>
                {msg.role === 'user' ? 'you' : 'jarvis'} · {new Date(msg.timestamp).toLocaleTimeString()}
                {msg.agent && (
                  <span className="ml-2 px-1.5 py-0.5 rounded text-[10px] uppercase tracking-wider"
                    style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}>
                    {msg.agent}
                  </span>
                )}
              </div>
              <div style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{msg.text}</div>
              {msg.tool_calls && msg.tool_calls.length > 0 && (
                <ToolCallBlock calls={msg.tool_calls} />
              )}
            </div>
          </div>
        ))}
        {currentAssistant && (
          <div className="flex justify-start">
            <div className="max-w-[85%] rounded-lg px-3 py-2 text-sm"
              style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)', color: 'var(--text)' }}>
              <div className="text-xs mb-1 font-semibold" style={{ color: 'var(--text-dim)' }}>
                jarvis · streaming
                {currentAgent && (
                  <span className="ml-2 px-1.5 py-0.5 rounded text-[10px] uppercase tracking-wider"
                    style={{ background: 'var(--accent-soft)', color: 'var(--accent)', animation: 'pulse 1.5s infinite' }}>
                    {currentAgent}
                  </span>
                )}
              </div>
              <div style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{currentAssistant}<span className="inline-block w-2 h-4 ml-0.5 align-middle" style={{ background: 'var(--accent)', animation: 'pulse 1s infinite' }} /></div>
              <ToolCallBlock calls={currentToolCalls} />
            </div>
          </div>
        )}
        {loading && !currentAssistant && (
          <div className="flex justify-start">
            <div className="rounded-lg px-3 py-2 text-sm" style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)', color: 'var(--text-dim)' }}>
              <span className="inline-flex gap-1">
                <span className="w-1.5 h-1.5 rounded-full animate-bounce" style={{ background: 'var(--text-dim)', animationDelay: '0ms' }} />
                <span className="w-1.5 h-1.5 rounded-full animate-bounce" style={{ background: 'var(--text-dim)', animationDelay: '150ms' }} />
                <span className="w-1.5 h-1.5 rounded-full animate-bounce" style={{ background: 'var(--text-dim)', animationDelay: '300ms' }} />
              </span>
              <span className="ml-2">JARVIS is thinking...</span>
            </div>
          </div>
        )}
      </div>
      {error && <div className="text-xs mb-2" style={{ color: 'var(--danger)' }}>{error}</div>}
      <form onSubmit={handleSubmit} className="flex gap-2">
        <input
          value={input}
          onChange={e => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Talk to JARVIS... (Ctrl+Enter to send)"
          className="flex-1"
          disabled={loading}
          autoFocus
          aria-label="Chat message input"
        />
        <button type="submit" className="btn btn-approve" disabled={loading || !input.trim()}>
          {loading ? '...' : 'Send'}
        </button>
        {loading && (
          <button type="button" className="btn btn-trip" onClick={stop}>
            Stop
          </button>
        )}
      </form>
    </div>
  );
}
