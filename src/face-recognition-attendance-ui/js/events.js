import { state, refreshData, notifyState } from './state.js';

const STATE_EVENTS = new Set([
  'student_created',
  'student_updated',
  'student_deleted',
  'course_created',
  'enrollment_created',
  'session_created',
  'session_status_changed',
  'face_registered',
  'attendance_recorded',
]);

export function wsUrl(path, loc = globalThis.location) {
  const protocol = loc?.protocol === 'https:' ? 'wss:' : 'ws:';
  const host = loc?.host || 'localhost:8000';
  return `${protocol}//${host}${path}`;
}

export class RealtimeEventBus {
  constructor() {
    this.listeners = new Set();
    this.connected = false;
    this.stopped = true;
    this.backoffMs = 1000;
    this.socket = null;
  }

  subscribe(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  emit(event) {
    this.listeners.forEach(listener => {
      try { listener(event); } catch { /* Keep sibling subscribers isolated. */ }
    });
  }

  start() {
    if (!this.stopped || typeof globalThis.WebSocket !== 'function' || !globalThis.location?.host) return;
    this.stopped = false;
    this.connect();
  }

  connect() {
    if (this.stopped) return;
    clearTimeout(this.reconnectTimer);
    let socket;
    try {
      socket = new WebSocket(wsUrl('/ws/events'));
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.socket = socket;
    const wasDisconnected = !this.connected && state.loaded;

    socket.onopen = () => {
      if (this.socket !== socket) return;
      this.connected = true;
      this.backoffMs = 1000;
      state.realtimeConnected = true;
      notifyState();
      this.startHeartbeat();
      if (wasDisconnected) this.scheduleRefresh();
    };

    socket.onmessage = message => {
      if (this.socket !== socket || typeof message.data !== 'string') return;
      let payload;
      try { payload = JSON.parse(message.data); } catch { return; }
      if (!payload || typeof payload !== 'object') return;
      this.emit(payload);
      if (STATE_EVENTS.has(payload.type)) this.scheduleRefresh();
    };

    socket.onerror = () => { /* Handled by onclose backoff. */ };

    socket.onclose = () => {
      if (this.socket !== socket) return;
      this.stopHeartbeat();
      this.socket = null;
      if (this.connected || state.realtimeConnected) {
        this.connected = false;
        state.realtimeConnected = false;
        notifyState();
      }
      if (!this.stopped) this.scheduleReconnect();
    };
  }

  scheduleRefresh() {
    clearTimeout(this.refreshTimer);
    this.refreshTimer = setTimeout(() => {
      if (!this.stopped) void refreshData({ silent: true });
    }, 120);
  }

  startHeartbeat() {
    this.stopHeartbeat();
    this.heartbeatTimer = setInterval(() => {
      if (this.socket?.readyState === WebSocket.OPEN) {
        this.socket.send(JSON.stringify({ type: 'ping' }));
      }
    }, 20000);
  }

  stopHeartbeat() {
    clearInterval(this.heartbeatTimer);
  }

  scheduleReconnect() {
    clearTimeout(this.reconnectTimer);
    const delay = this.backoffMs;
    this.backoffMs = Math.min(8000, this.backoffMs * 2);
    this.reconnectTimer = setTimeout(() => this.connect(), delay);
  }

  stop() {
    this.stopped = true;
    this.stopHeartbeat();
    clearTimeout(this.reconnectTimer);
    clearTimeout(this.refreshTimer);
    const socket = this.socket;
    this.socket = null;
    this.connected = false;
    state.realtimeConnected = false;
    if (socket && socket.readyState <= WebSocket.OPEN) socket.close();
  }
}

export const realtimeEvents = new RealtimeEventBus();
