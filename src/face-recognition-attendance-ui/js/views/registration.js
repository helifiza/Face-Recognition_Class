import { state, refreshData } from '../state.js';
import { RealtimeCameraController } from '../realtime-camera.js';
import { header, badge, fillSelect, toast } from '../ui.js';
import { escapeHtml as esc } from '../utils.js';

export function registration(root, navigate, options = {}) {
  let targetStudent = options.studentId;
  let selectedStudentId = '';

  root.innerHTML = header(
    'Đăng ký khuôn mặt',
    'Quét trực tiếp qua WebSocket Realtime (~1 giây) để lưu mẫu ArcFace. Không kiểm tra rPPG khi đăng ký.',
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
        <h2>Thu nhận khuôn mặt</h2>
        <div id="registration-live-camera"></div>
      </section>
    </div>
    <section id="registration-result" class="card result-card" aria-live="polite" hidden></section>`;

  const select = root.querySelector('#registration-student');
  const result = root.querySelector('#registration-result');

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

  function profile(allowSwitchReset = true) {
    const student = selectedStudent();
    const nextStudentId = student ? String(student.student_id) : '';
    const switchedStudent = allowSwitchReset && selectedStudentId && selectedStudentId !== nextStudentId;
    selectedStudentId = nextStudentId;
    if (switchedStudent && liveCamera.running) {
      if (student) liveCamera.reconnectEndpoint();
      else liveCamera.stop();
    }
    root.querySelector('#registration-profile').innerHTML = student
      ? `<strong>${esc(student.full_name)}</strong>
         <p>${esc(student.student_id)} · ${esc(student.class_name || 'Chưa có lớp')}</p>
         <p><span class="status-badge ${student.face_registered ? 'success' : 'warning'}">${student.face_registered ? 'Đã có mẫu khuôn mặt' : 'Chưa đăng ký khuôn mặt'}</span></p>`
      : '<p>Chọn sinh viên đang hoạt động hoặc tạo hồ sơ mới trước khi đăng ký.</p>';
    if (!liveCamera.running) syncRealtimeAvailability();
    else if (!student) liveCamera.setDisabled(true, 'Sinh viên đã chọn không còn ở trạng thái hoạt động.');
  }

  select.onchange = () => { result.hidden = true; profile(true); };
  root.querySelector('#add-student').onclick = () => navigate('students');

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
    destroy: () => liveCamera.destroy(),
  };
}
