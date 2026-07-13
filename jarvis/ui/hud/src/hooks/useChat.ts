import { useState, useRef, useCallback, useEffect } from 'react';
import { ChatMessage, WSMessage } from '../lib/api';
import { createWebSocket } from '../lib/api';

const WS_SUBSCRIPTIONS: string[] = [
  'chat.token',
  'chat.turn_complete',
  'agent.status',
  'tool.call',
];

interface ToolCall {
  domain: string;
  action: string;
  resource: string;
  agent_id: string;
  allowed: boolean;
  error?: string;
}

interface UseChatState {
  messages: ChatMessage[];
  loading: boolean;
  error: string | null;
  currentAssistant: string;
  currentAgent: string | null;
  currentToolCalls: ToolCall[];
  connected: boolean;
}

const MAX_RECONNECT_DELAY = 30000;
const BASE_RECONNECT_DELAY = 1000;

export function useChat(token: string | null) {
  const [state, setState] = useState<UseChatState>({
    messages: [],
    loading: false,
    error: null,
    currentAssistant: '',
    currentAgent: null,
    currentToolCalls: [],
    connected: false,
  });
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<number>();
  const reconnectDelayRef = useRef(BASE_RECONNECT_DELAY);
  const subsRef = useRef(WS_SUBSCRIPTIONS);
  const mountedRef = useRef(true);

  const connect = useCallback(() => {
    if (wsRef.current?.readyState === WebSocket.OPEN) return;
    const ws = createWebSocket(token, (msg: WSMessage) => {
      const { type, data } = msg;

      if (type === 'chat.token') {
        setState(prev => ({
          ...prev,
          currentAssistant: prev.currentAssistant + (data.token || ''),
        }));
      } else if (type === 'chat.turn_complete') {
        setState(prev => ({
          ...prev,
          loading: false,
          currentAssistant: '',
          currentAgent: null,
          currentToolCalls: [],
        }));
      } else if (type === 'agent.status') {
        if (data.state === 'running' && data.agent_id !== 'conversation') {
          setState(prev => ({ ...prev, currentAgent: data.agent_id }));
        }
      } else if (type === 'tool.call') {
        setState(prev => ({
          ...prev,
          currentToolCalls: [...prev.currentToolCalls, data as ToolCall],
        }));
      }
    }, subsRef.current);

    ws.onopen = () => {
      if (!mountedRef.current) return;
      reconnectDelayRef.current = BASE_RECONNECT_DELAY;
      if (reconnectTimer.current) {
        clearTimeout(reconnectTimer.current);
        reconnectTimer.current = undefined;
      }
      setState(prev => ({ ...prev, connected: true, error: null }));
    };
    ws.onclose = () => {
      if (!mountedRef.current) return;
      setState(prev => ({ ...prev, loading: false, connected: false }));
      const delay = reconnectDelayRef.current;
      reconnectDelayRef.current = Math.min(delay * 2, MAX_RECONNECT_DELAY);
      reconnectTimer.current = window.setTimeout(connect, delay);
    };
    ws.onerror = () => {
      if (!mountedRef.current) return;
      setState(prev => ({ ...prev, connected: false }));
    };
    wsRef.current = ws;
  }, [token]);

  useEffect(() => {
    mountedRef.current = true;
    connect();
    return () => {
      mountedRef.current = false;
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
      wsRef.current?.close();
    };
  }, [connect]);

  const send = useCallback((text: string) => {
    setState(prev => ({
      ...prev,
      messages: [...prev.messages, { role: 'user', text, timestamp: Date.now() }],
      loading: true,
      error: null,
      currentAssistant: '',
      currentAgent: null,
      currentToolCalls: [],
    }));
    const ws = wsRef.current;
    if (ws?.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'chat.start', message: text }));
    } else {
      setState(prev => ({
        ...prev,
        loading: false,
        error: 'WebSocket not connected',
        connected: false,
        messages: [...prev.messages, {
          role: 'assistant',
          text: 'Error: WebSocket not connected',
          timestamp: Date.now(),
          error: true,
        }],
      }));
    }
  }, []);

  const stop = useCallback(() => {
    setState(prev => ({ ...prev, loading: false }));
  }, []);

  return {
    messages: state.messages,
    loading: state.loading,
    error: state.error,
    currentAssistant: state.currentAssistant,
    currentAgent: state.currentAgent,
    currentToolCalls: state.currentToolCalls,
    connected: state.connected,
    send,
    stop,
  };
}
