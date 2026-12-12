import { api } from '../api.js';
import { state, refreshData } from '../state.js';
import { VideoInput } from '../camera.js';
import { RealtimeCameraController } from '../realtime-camera.js';
import { header, badge, fillSelect, toast } from '../ui.js';
import { escapeHtml as esc } from '../utils.js';

export function registration(root, navigate, options = {}) {
  let saving = false;
  let mode = 'realtime';
  let targetStudent = options.studentId;
  let selectedStudentId = '';

  root.innerHTML = header(
    'Đăng ký khuôn mặt',
    'Quét trực tiếp qua WebSocket Realtime (~1 giây) hoặc tải video có sẵn để lưu mẫu ArcFace. Không kiểm tra rPPG khi đăng ký.',
  ) + `
    <div class="two-columns">
      <section class="card">
        <h2>Thông tin sinh viên</h2>
        <label>Sinh viên<select id="registration-student" required></select></label>
        <div id="registration-profile" class="profile-summary muted"></div>
        <button type="button" id="add-student" class="btn-outline">Thêm sinh viên mới</button>
        <p class="notice">Mỗi lần đăng ký thành công sẽ lưu thêm một mẫu khuôn mặt chuẩn hóa 512 chiều và đồng bộ tức thời sang các màn hình khác.</p>
      </section>
      <section class="card">
        <div class="card-header">
          <h2>Thu nhận khuôn mặt</h2>
          <div class="mode-switch" role="tablist" aria-label="Chế độ thu khuôn mặt">
            <button type="button" class="active" data-mode="realtime" role="tab" aria-selected="true">Realtime (WebSocket)</button>
            <button type="button" data-mode="clip" role="tab" aria-selected="false">Quay / tải video</button>
          </div>
        </div>
        <div id="registration-realtime-pane"><div id="registration-live-camera"></div></div>
        <div id="registration-clip-pane" hidden>
          <div id="registration-camera"></div>
          <button type="button" id="register-face" class="btn-primary full-width" aria-describedby="registration-hint" disabled>Lưu khuôn mặt</button>
          <p id="registration-hint" class="muted small" role="status" aria-live="polite"></p>
        </div>
      </section>
    </div>
    <section id="registration-result" class="card result-card" aria-live="polite" hidden></section>`;

  const select = root.querySelector('#registration-student');
  const submit = root.querySelector('#register-face');
  const hint = root.querySelector('#registration-hint');
  const result = root.querySelector('#registration-result');
  const realtimePane = root.querySelector('#registration-realtime-pane');
  const clipPane = root.querySelector('#registration-clip-pane');

  function selectedStudent() {
    return state.students.find(row => String(row.student_id) === select.value && row.status === 'ACTIVE');
  }

  const liveCamera = new RealtimeCameraController(root.querySelector('#registration-live-camera'), {
    mode: 'registration',
    idleMessage: 'Chọn sinh viên và bấm “Bắt đầu quét Realtime” để tự động thu 5 khung mặt chuẩn.',
    getEndpoint: () => {
      const student = selectedStudent();
      return student ? `/ws/students/${encodeURIComponent(student.student_id)}/register` : '';
    },
    onEvent: msg => {
      if (msg.type === 'registered') {
        const student = selectedStudent();
        if (student) student.face_registered = true;
        result.innerHTML = `
          <div class="result-title">${badge('REGISTERED')}</div>
          <h2>Đã lưu mẫu khuôn mặt Realtime</h2>
          <p>Sinh viên: <strong>${esc(student?.full_name || msg.student_id)}</strong> (${esc(msg.student_id)}) · Mẫu #${esc(msg.embedding_id)} · Gộp ${esc(msg.samples_used || 5)} khung chuẩn.</p>`;
        result.hidden = false;
        toast(`Đã đăng ký khuôn mặt cho ${student?.full_name || msg.student_id}.`);
        profile(false);
        void refreshData({ silent: true });
      }
    },
  });

  const clipCamera = new VideoInput(root.querySelector('#registration-camera'), () => {
    result.hidden = true;
    updateSubmit();
  }, state.config?.record_seconds || 8);

  function setMode(nextMode) {
    if (saving || mode === nextMode) return;
    mode = nextMode;
    root.querySelectorAll('[data-mode]').forEach(btn => {
      const active = btn.dataset.mode === mode;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', String(active));
    });
    if (mode === 'realtime') {
      clipCamera.clear();
      clipPane.hidden = true;
      realtimePane.hidden = false;
      syncRealtimeAvailability();
    } else {
      liveCamera.stop();
      realtimePane.hidden = true;
      clipPane.hidden = false;
      updateSubmit();
    }
  }

  root.querySelectorAll('[data-mode]').forEach(btn => {
    btn.onclick = () => setMode(btn.dataset.mode);
  });

  function syncRealtimeAvailability() {
    const student = selectedStudent();
    if (!student) {
      liveCamera.setDisabled(true, 'Chọn sinh viên đang hoạt động ở cột bên trái để bật quét Realtime.');
    } else {
      liveCamera.setDisabled(
        false,
        `Sẵn sàng đăng ký Realtime cho ${student.full_name} (${student.student_id}). Bấm “Bắt đầu quét Realtime”.`,
      );
    }
  }

  function updateSubmit() {
    const student = selectedStudent();
    submit.disabled = Boolean(saving || !student || !clipCamera.file || clipCamera.recording);
    hint.textContent = saving ? 'Đang kiểm tra video. Vui lòng đợi kết quả.'
      : !student ? 'Chọn sinh viên đang hoạt động để đăng ký khuôn mặt.'
        : clipCamera.recording ? 'Đang quay video. Nút lưu sẽ bật khi quay xong.'
          : !clipCamera.file ? 'Chưa có video để gửi. Bấm “Quay video” sau khi bật camera hoặc tải video có sẵn.'
            : `Video đã sẵn sàng. Bấm lưu để đăng ký cho ${student.full_name} (${student.student_id}).`;
  }

  function profile(allowSwitchReset = true) {
    const student = selectedStudent();
    const nextStudentId = student ? String(student.student_id) : '';
    const switchedStudent = allowSwitchReset && selectedStudentId && selectedStudentId !== nextStudentId;
    selectedStudentId = nextStudentId;
    if (switchedStudent) {
      clipCamera.clear();
      if (liveCamera.running) {
        if (student) liveCamera.reconnectEndpoint();
        else liveCamera.stop();
      }
    }
    root.querySelector('#registration-profile').innerHTML = student
      ? `<strong>${esc(student.full_name)}</strong>
         <p>${esc(student.student_id)} · ${esc(student.class_name || 'Chưa có lớp')}</p>
         <p><span class="status-badge ${student.face_registered ? 'success' : 'warning'}">${student.face_registered ? 'Đã có mẫu khuôn mặt' : 'Chưa đăng ký khuôn mặt'}</span></p>`
      : '<p>Chọn sinh viên đang hoạt động hoặc tạo hồ sơ mới trước khi đăng ký.</p>';
    updateSubmit();
    if (!liveCamera.running) syncRealtimeAvailability();
    else if (!student) liveCamera.setDisabled(true, 'Sinh viên đã chọn không còn ở trạng thái hoạt động.');
    if (switchedStudent && !saving && mode === 'clip') {
      hint.textContent = 'Đã đổi sinh viên. Hãy quay hoặc tải video cho sinh viên vừa chọn.';
    }
  }

  select.onchange = () => { result.hidden = true; profile(true); };
  root.querySelector('#add-student').onclick = () => navigate('students');

  submit.onclick = async () => {
    if (saving || clipCamera.recording || !clipCamera.file || !selectedStudent()) return;
    const id = select.value;
    const file = clipCamera.file;
    saving = true;
    select.disabled = true;
    clipCamera.setBusy(true);
    updateSubmit();
    submit.textContent = 'Đang lưu khuôn mặt…';
    result.hidden = false;
    result.textContent = 'Đang gửi video và phân tích khuôn mặt trên máy chủ…';
    try {
      const response = await api.registerFace(id, file);
      clipCamera.clear();
      result.innerHTML = `<div class="result-title">${badge('REGISTERED')}</div><h2>Đã lưu mẫu khuôn mặt</h2><p>Sinh viên: ${esc(id)} · Mẫu #${esc(response.embedding_id)}</p>`;
      result.hidden = false;
      toast('Đăng ký khuôn mặt thành công.');
      await refreshData({ silent: true });
    } catch (error) {
      result.innerHTML = `<h2>Chưa lưu được khuôn mặt</h2><p class="error-text">${esc(error.message)}</p>`;
      result.hidden = false;
    } finally {
      saving = false;
      select.disabled = false;
      clipCamera.setBusy(false);
      submit.textContent = 'Lưu khuôn mặt';
      updateSubmit();
    }
  };

  function refresh() {
    fillSelect(select, state.students.filter(row => row.status === 'ACTIVE'), row => row.student_id,
      row => `${row.student_id} · ${row.full_name}`, 'Chọn sinh viên');
    if (targetStudent && state.students.some(row => row.student_id === targetStudent)) {
      select.value = targetStudent;
      targetStudent = null;
    }
    profile(false);
  }

  refresh();
  return {
    refresh,
    canLeave: () => !saving,
    destroy() {
      liveCamera.destroy();
      clipCamera.destroy();
    },
  };
}
