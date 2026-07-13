export type EventType =
  | 'agent.status'
  | 'chat.token'
  | 'chat.turn_complete'
  | 'tool.call'
  | 'killswitch.tripped'
  | 'killswitch.reset'
  | 'confirmation.pending'
  | 'confirmation.resolved'
  | 'input_control.changed'
  | 'health.changed'
  | 'state.snapshot'
  | 'pong';

export interface WSMessage {
  type: EventType;
  data: any;
}

export interface KillSwitchState {
  tripped: boolean;
  history: Array<{ tripped: boolean; timestamp: number; reason: string }>;
}

export interface ConfirmationRecord {
  id: string;
  agent_id: string;
  channel: string;
  action: string;
  summary: string;
  created_at: number;
  status: string;
}

export interface AuditEntry {
  timestamp: number;
  type: 'permission_check' | 'mcp_tool_call';
  agent_id: string;
  detail: string;
  allowed: boolean;
  error?: string;
}

export interface ChatMessage {
  role: 'user' | 'assistant';
  text: string;
  timestamp: number;
  error?: boolean;
  agent?: string;
  tool_calls?: ToolCall[];
}

export interface ToolCall {
  domain: string;
  action: string;
  resource: string;
  agent_id: string;
  allowed: boolean;
  error?: string;
}

const API_BASE = window.location.origin;
const WS_BASE = window.location.origin.replace('http', 'ws');

export async function apiPost(path: string, body: any, token: string | null): Promise<any> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) headers['Authorization'] = `Bearer ${token}`;
  const res = await fetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    credentials: 'same-origin',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ error: res.statusText }));
    throw new Error(err.error || res.statusText);
  }
  return res.json();
}

export function createWebSocket(
  token: string | null,
  onMessage: (msg: WSMessage) => void,
  subs: string[] = [],
): WebSocket {
  const url = new URL(WS_BASE);
  url.pathname = '/ws';
  if (token) url.searchParams.set('token', token);
  url.searchParams.set('subscribe', subs.join(','));
  const ws = new WebSocket(url.toString());
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data) as WSMessage;
      onMessage(msg);
    } catch { /* ignore malformed */ }
  };
  return ws;
}
