import { useState, useEffect, useCallback } from 'react';

export interface AuthState {
  token: string | null;
  username: string | null;
  isAdmin: boolean;
  loading: boolean;
}

const TOKEN_KEY = 'jarvis_token';
const USERNAME_KEY = 'jarvis_username';

export function useAuth() {
  const [state, setState] = useState<AuthState>({
    token: localStorage.getItem(TOKEN_KEY),
    username: localStorage.getItem(USERNAME_KEY),
    isAdmin: false,
    loading: true,
  });

  useEffect(() => {
    const check = async () => {
      if (!state.token) {
        setState(s => ({ ...s, loading: false }));
        return;
      }
      try {
        const res = await fetch('/api/auth/me', {
          headers: { Authorization: `Bearer ${state.token}` },
        });
        if (!res.ok) throw new Error();
        const data = await res.json();
        setState({
          token: state.token,
          username: data.username,
          isAdmin: data.role === 'admin',
          loading: false,
        });
      } catch {
        localStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(USERNAME_KEY);
        setState({ token: null, username: null, isAdmin: false, loading: false });
      }
    };
    check();
  }, []);

  const login = useCallback(async (username: string, password: string, totp?: string) => {
    const res = await fetch('/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ username, password, totp_code: totp }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ error: 'Login failed' }));
      throw new Error(err.error || 'Login failed');
    }
    const data = await res.json();
    localStorage.setItem(TOKEN_KEY, data.access_token);
    localStorage.setItem(USERNAME_KEY, data.username);
    setState({
      token: data.access_token,
      username: data.username,
      isAdmin: data.role === 'admin',
      loading: false,
    });
  }, []);

  const logout = useCallback(async () => {
    await fetch('/api/logout', {
      method: 'POST',
      headers: { Authorization: `Bearer ${state.token || ''}` },
      credentials: 'same-origin',
    }).catch(() => {});
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USERNAME_KEY);
    setState({ token: null, username: null, isAdmin: false, loading: false });
  }, [state.token]);

  return { ...state, login, logout };
}
