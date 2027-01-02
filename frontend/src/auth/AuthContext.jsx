import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { api, SIGNED_OUT_EVENT } from '../api';

// Who is signed in, the mode (individual or enterprise), and whether first-time setup is
// open. Loaded once, again after signing in or out, and whenever a request finds the
// session gone.
const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [state, setState] = useState({ loading: true, user: null, mode: 'individual', needsSetup: false, providers: [], error: null });

  const refresh = useCallback(async () => {
    try {
      const s = await api.getAuthState();
      setState({ loading: false, user: s.user, mode: s.mode, needsSetup: s.needs_setup, providers: s.providers || [], listener: s.listener || 'main', canAskToJoin: Boolean(s.can_ask_to_join), error: null });
      return s.user;
    } catch (err) {
      setState((prev) => ({ ...prev, loading: false, error: err.message || 'Satyank is not reachable.' }));
      return null;
    }
  }, []);

  const signedIn = useCallback((user) => setState((prev) => ({ ...prev, user, needsSetup: false })), []);

  const signOut = useCallback(async () => {
    try {
      await api.signOut();
    } finally {
      await refresh();
    }
  }, [refresh]);

  useEffect(() => {
    refresh();
    const onSignedOut = () => refresh();
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
  }, [refresh]);

  const value = useMemo(() => ({ ...state, refresh, signedIn, signOut }), [state, refresh, signedIn, signOut]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  return useContext(AuthContext);
}

// In the desktop app: asks again which Satyank this is (backend/desktop.py). Null in a
// browser. Resolves to { restart: true } on a teacher's own computer, where Satyank must
// be opened again first.
export function useDesktopChoice() {
  const [ready, setReady] = useState(() => Boolean(window.pywebview?.api?.change_server));
  useEffect(() => {
    const check = () => setReady(Boolean(window.pywebview?.api?.change_server));
    window.addEventListener('pywebviewready', check);
    check();
    return () => window.removeEventListener('pywebviewready', check);
  }, []);
  return ready ? () => window.pywebview.api.change_server() : null;
}

export const ROLE_LABELS = { admin: 'Admin', teacher: 'Teacher', student: 'Student' };
