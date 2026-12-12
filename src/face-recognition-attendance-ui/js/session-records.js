import { api } from './api.js';
import { realtimeEvents } from './events.js';

export class SessionRecords {
  constructor(onChange, poll = false) {
    this.onChange = onChange;
    this.poll = poll;
    this.rows = [];
    this.version = 0;
    this.unsubscribe = realtimeEvents.subscribe(event => this.handleRealtimeEvent(event));
  }
  handleRealtimeEvent(event) {
    if (this.destroyed || !this.id || !event) return;
    if (event.type === 'attendance_recorded' && String(event.session_id) === String(this.id)) {
      const record = event.attendance;
      if (record?.student_id && !this.rows.some(row => row.student_id === record.student_id)) {
        this.rows = [...this.rows, record];
        this.loaded = true;
        this.error = '';
        this.updatedAt = new Date();
        this.onChange();
      } else {
        void this.reload();
      }
      return;
    }
    if ((event.type === 'session_status_changed' && String(event.session_id) === String(this.id))
        || event.type === 'student_updated') {
      void this.reload();
    }
  }
  select(id) {
    if (this.id === id) return;
    this.id = id;
    this.rows = [];
    this.loaded = false;
    this.error = '';
    return this.reload();
  }
  async reload() {
    clearTimeout(this.timer);
    this.controller?.abort();
    const version = ++this.version;
    if (!this.id || this.destroyed) { this.loading = false; this.onChange(); return; }
    this.controller = new AbortController();
    this.loading = true;
    this.onChange();
    try {
      const rows = await api.attendance(this.id, this.controller.signal);
      if (version !== this.version || this.destroyed) return;
      this.rows = rows;
      this.loaded = true;
      this.error = '';
      this.updatedAt = new Date();
    } catch (error) {
      if (version !== this.version || this.destroyed) return;
      this.error = error.message;
    } finally {
      if (version === this.version && !this.destroyed) {
        this.loading = false;
        this.onChange();
        if (this.poll) this.schedule();
      }
    }
  }
  schedule() {
    const interval = realtimeEvents.connected ? 25000 : 10000;
    this.timer = setTimeout(() => {
      if (document.hidden) this.schedule();
      else this.reload();
    }, interval);
  }
  destroy() {
    this.destroyed = true;
    this.version++;
    this.unsubscribe?.();
    clearTimeout(this.timer);
    this.controller?.abort();
  }
}
