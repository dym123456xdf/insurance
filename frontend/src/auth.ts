import type { AuthSession } from './types';

const STORAGE_KEY = 'insurance-mall-auth-v3';

export const DEFAULT_CREDENTIALS = {
  username: '止小惜',
  password: '123456',
};

export const DEFAULT_SESSION: AuthSession = {
  user: {
    id: 1,
    username: DEFAULT_CREDENTIALS.username,
    email: 'zhixiaoxi@dym.com',
    displayName: '止小惜',
  },
};

export function readSession(): AuthSession | null {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return value ? (JSON.parse(value) as AuthSession) : null;
  } catch {
    window.localStorage.removeItem(STORAGE_KEY);
    return null;
  }
}

export function saveSession(session: AuthSession): void {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
}

export function clearSession(): void {
  window.localStorage.removeItem(STORAGE_KEY);
}
