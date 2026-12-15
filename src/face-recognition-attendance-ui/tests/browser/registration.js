import { registration } from '../../js/views/registration.js';
import { attendance } from '../../js/views/attendance.js';
import { wallClockInZone } from '../../js/utils.js';
import { api } from '../../js/api.js';
import { state } from '../../js/state.js';

const tests = [];
const test = (name, view, run) => tests.push({ name, view, run });
const assert = (value, message) => { if (!value) throw new Error(message); };
const students = [
  { student_id: 'TEST-A', full_name: 'Test Student A', status: 'ACTIVE' },
  { student_id: 'TEST-B', full_name: 'Test Student B', status: 'ACTIVE' },
];

function mount(view) {
  state.students = students.map(student => ({ ...student }));
  state.config = {};
  state.sessions = [{
    session_id: 7, course_id: 'TEST', status: 'CLOSED', session_date: wallClockInZone().date,
    start_time: '00:00', end_time: '24:00', enrolled_count: 2,
  }];
  const root = document.createElement('div');
  document.body.append(root);
  const page = view(root, () => {});
  const find = selector => root.querySelector(selector);
  return {
    root, page, find,
    toggle: find('[data-toggle-stream]'),
    choose(id) {
      const select = find('#registration-student');
      select.value = id;
      select.dispatchEvent(new Event('change'));
    },
    destroy() { page.destroy(); root.remove(); },
  };
}

function mockCamera() {
  const originalSocket = globalThis.WebSocket;
  const originalGetUserMedia = navigator.mediaDevices.getUserMedia;
  const originalPlay = HTMLMediaElement.prototype.play;
  const originalApi = { ...api };
  const sockets = [];
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    constructor(url) {
      this.path = new URL(url).pathname;
      sockets.push(this);
    }
    receive(message) { this.onmessage({ data: JSON.stringify(message) }); }
    close() { this.readyState = 3; }
  };
  navigator.mediaDevices.getUserMedia = async () => new MediaStream();
  HTMLMediaElement.prototype.play = async () => {};
  Object.assign(api, {
    students: async () => state.students, courses: async () => [], enrollments: async () => [],
    sessions: async () => state.sessions, config: async () => state.config, attendance: async () => [],
    setSessionStatus: async () => {},
  });
  return {
    sockets,
    restore() {
      Object.assign(api, originalApi);
      globalThis.WebSocket = originalSocket;
      navigator.mediaDevices.getUserMedia = originalGetUserMedia;
      HTMLMediaElement.prototype.play = originalPlay;
    },
  };
}

for (const view of [registration, attendance]) {
  test(`${view.name} only offers the realtime camera`, view, ui => {
    assert(ui.toggle && ui.root.querySelectorAll('video').length === 1, 'Expected one live camera');
    assert(!ui.find('[data-mode], [data-record], input[type=file], #register-face, #recognize-btn'), 'Found clip controls');
    assert(!/quay clip|tải video/i.test(ui.root.textContent), 'Found obsolete instructions');
  });
}

test('registration follows the selected student and ignores stale results', registration, async (ui, camera) => {
  assert(ui.toggle.disabled, 'Choose a student first');
  ui.choose('TEST-A');
  assert(!ui.toggle.disabled, 'An active student can start scanning');
  await ui.toggle.onclick();
  const [first] = camera.sockets;
  assert(first.path === '/ws/students/TEST-A/register', 'Incorrect registration endpoint');
  ui.choose('TEST-B');
  const second = camera.sockets[1];
  assert(first.readyState === 3 && second.path === '/ws/students/TEST-B/register', 'Switch registration streams');
  first.receive({ type: 'registered', student_id: 'TEST-A', embedding_id: 1 });
  assert(ui.find('#registration-result').hidden, 'Ignore results for the previous student');
  second.receive({ type: 'registered', student_id: 'TEST-B', embedding_id: 2 });
  assert(ui.find('#registration-result').textContent.includes('TEST-B'), 'Show the registration result');
  assert(state.students[1].face_registered, 'Update the selected profile');
  ui.choose('');
  assert(ui.toggle.disabled && second.readyState === 3, 'Stop when selection is cleared');
});

test('attendance scans only during an open session', attendance, async (ui, camera) => {
  assert(ui.toggle.disabled, 'Closed session must disable scanning');
  await ui.find('#open-session').onclick();
  assert(!ui.toggle.disabled, 'Open session must allow scanning');
  await ui.toggle.onclick();
  const [socket] = camera.sockets;
  assert(socket.path === '/ws/sessions/7/attendance', 'Incorrect attendance endpoint');
  socket.receive({ type: 'attendance_result', status: 'PRESENT',
    match: { ...students[0], similarity: 0.95 }, liveness: { status: 'REAL', bpm: 75 } });
  assert(ui.find('#recognition-result').textContent.includes('TEST-A'), 'Show the live result');
  await ui.find('#close-session').onclick();
  assert(ui.toggle.disabled && socket.readyState === 3, 'Closing the session must stop scanning');
});

window.registrationTests = (async () => {
  const results = [];
  for (const { name, view, run } of tests) {
    const camera = mockCamera();
    const ui = mount(view);
    try {
      await run(ui, camera);
      results.push({ name, passed: true });
    } catch (error) {
      results.push({ name, passed: false, error: error.message });
    } finally { ui.destroy(); camera.restore(); }
  }
  document.querySelector('#test-results').textContent = results.map(result =>
    `${result.passed ? 'PASS' : 'FAIL'} ${result.name}${result.error ? `: ${result.error}` : ''}`).join('\n');
  return results;
})();
