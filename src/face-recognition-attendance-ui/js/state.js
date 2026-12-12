import { api } from './api.js';

export const state = {
  students: [], courses: [], enrollments: [], sessions: [], config: null,
  loaded: false, loading: false, realtimeConnected: false, error: '', updatedAt: null,
};
const listeners = new Set();
let pending;
export function subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); }
export function notifyState() { listeners.forEach(listener => listener()); }

export function refreshData({ silent = false } = {}) {
  if (pending) return pending;
  if (!silent) {
    state.loading = true;
    notifyState();
  }
  pending = (async () => {
    try {
      const [students, courses, enrollments, sessions, config] = await Promise.all([
        api.students(), api.courses(), api.enrollments(), api.sessions(), api.config(),
      ]);
      Object.assign(state, { students, courses, enrollments, sessions, config, loaded: true, error: '', updatedAt: new Date() });
      return true;
    } catch (error) {
      state.error = error.message;
      return false;
    } finally {
      state.loading = false;
      pending = null;
      notifyState();
    }
  })();
  return pending;
}
