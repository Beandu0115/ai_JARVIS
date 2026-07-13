import { useEffect, useRef, useCallback, useState } from 'react';
import { createWebSocket, EventType, WSMessage } from '../lib/api';

export function useWebSocket(
  token: string | null,
  subscriptions: EventType[],
) {
  const wsRef = useRef<WebSocket | null>(null);
  const [connected, setConnected] = useState(false);
  const [lastMessage, setLastMessage] = useState<WSMessage | null>(null);
  const reconnectTimer = useRef<number>();
  const reconnectDelay = useRef(1000);

  const connect = useCallback(() => {
    if (wsRef.current?.readyState === WebSocket.OPEN) return;
    const ws = createWebSocket(token, (msg) => {
      setLastMessage(msg);
      reconnectDelay.current = 1000;
    }, subscriptions);
    ws.onopen = () => {
      setConnected(true);
      reconnectDelay.current = 1000;
    };
    ws.onclose = () => {
      setConnected(false);
      const delay = reconnectDelay.current;
      reconnectDelay.current = Math.min(delay * 2, 30000);
      reconnectTimer.current = window.setTimeout(connect, delay);
    };
    wsRef.current = ws;
  }, [token, subscriptions.join(',')]);

  useEffect(() => {
    connect();
    return () => {
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
      wsRef.current?.close();
    };
  }, [connect]);

  return { connected, lastMessage, reconnect: connect };
}
