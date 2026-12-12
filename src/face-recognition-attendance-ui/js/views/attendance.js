import { api } from '../api.js';
import { state, refreshData } from '../state.js';
import { VideoInput } from '../camera.js';
import { RealtimeCameraController } from '../realtime-camera.js';
import { SessionRecords } from '../session-records.js';
import { header, badge, fillSelect, toast, emptyRow, attendanceTable, livenessResult } from '../ui.js';
import { escapeHtml as esc, sessionLabel, timeLabel, clockLabel, sessionScheduleState, wallClockInZone } from '../utils.js';

export function attendance(root, navigate, options = {}) {
  let saving = false;
  let mode = 'realtime';
  let targetSession = options.sessionId;
  let activeSessionValue = '';
  let lastAlreadyNotifiedStudent = '';

  root.innerHTML = header(
    'Điểm danh',
    'Mở buổi học để nhận diện khuôn mặt & xác thực tín hiệu mạch POS trực tiếp qua WebSocket 30 FPS.',
    '<button type="button" id="manage-sessions" class="btn-outline">Quản lý buổi học</button>',
  ) + `
    <section class="card">
      <div class="session-toolbar">
        <label>Buổi học<select id="attendance-session"></select></label>
        <div id="session-status"></div>
        <button type="button" id="open-session" class="btn-primary" disabled>Mở điểm danh</button>
        <button type="button" id="close-session" class="btn-outline" disabled>Đóng buổi học</button>
      </div>
      <p class="muted" id="session-detail"></p>
    </section>
    <div class="two-columns">
      <section class="card">
        <div class="card-header">
          <h2>Camera điểm danh</h2>
          <div class="mode-switch" role="tablist" aria-label="Chế độ điểm danh">
            <button type="button" class="active" data-mode="realtime" role="tab" aria-selected="true">Realtime (Tự động)</button>
            <button type="button" data-mode="clip" role="tab" aria-selected="false">Quay clip 8 giây</button>
          </div>
        </div>
        <div id="attendance-realtime-pane"><div id="attendance-live-camera"></div></div>
        <div id="attendance-clip-pane" hidden>
          <div id="attendance-camera"></div>
          <button type="button" id="recognize-btn" class="btn-primary full-width" disabled>Nhận diện &amp; điểm danh</button>
        </div>
      </section>
      <section class="card" aria-live="polite">
        <h2>Kết quả nhận diện trực tiếp</h2>
        <div id="recognition-result" class="result-card">
          <p class="muted">Chọn buổi đang mở và bật quét Realtime. Hệ thống tự động nhận diện khuôn mặt trong &lt; 0.3 giây và đo nhịp mạch POS liên tục để ghi điểm danh.</p>
        </div>
        <p class="notice">Sinh viên cần đăng ký khuôn mặt và thuộc học phần. Mỗi sinh viên chỉ ghi điểm danh một lần trong mỗi buổi; kết quả được đẩy tức thời tới mọi màn hình.</p>
      </section>
    </div>
    <section class="card">
      <div class="card-header">
        <div><h2>Kết quả điểm danh của buổi</h2><p class="muted" id="attendance-count"></p></div>
        <span id="attendance-live-sync" class="status-badge success">Đồng bộ Realtime</span>
      </div>
      <p id="attendance-error" class="notice error" role="alert" hidden></p>
      <div class="table-responsive">
        <table class="data-table">
          <thead><tr><th>Sinh viên</th><th>Mã sinh viên</th><th>Thời gian</th><th>Trạng thái</th><th>Độ tương đồng</th></tr></thead>
          <tbody id="attendance-tbody"></tbody>
        </table>
      </div>
    </section>`;

  const select = root.querySelector('#attendance-session');
  const submit = root.querySelector('#recognize-btn');
  const result = root.querySelector('#recognition-result');
  const realtimePane = root.querySelector('#attendance-realtime-pane');
  const clipPane = root.querySelector('#attendance-clip-pane');
  const currentSession = () => state.sessions.find(row => String(row.session_id) === select.value);

  const explanations = {
    PRESENT: 'Đã ghi nhận điểm danh đúng giờ. Nhịp mạch POS trung bình vượt ngưỡng 70 BPM.',
    LATE: 'Đã ghi nhận điểm danh (Đi muộn sau mốc giờ quy định). Nhịp mạch POS trung bình vượt ngưỡng 70 BPM.',
    ALREADY_PRESENT: 'Xác thực người thật thành công — sinh viên đã điểm danh trước đó trong buổi này (không ghi trùng).',
    UNKNOWN: 'Không tìm thấy mẫu khuôn mặt phù hợp. Kiểm tra việc đăng ký khuôn mặt.',
    COLLECTING: 'Đã khớp khuôn mặt nhưng chưa đủ tín hiệu mạch nên chưa ghi điểm danh.',
  };

  function renderRealtimeCard(msg) {
    if (msg.type === 'attendance_result') {
      const tz = state.config?.timezone || 'Asia/Ho_Chi_Minh';
      const checkClock = clockLabel(msg.attendance?.check_time || new Date(), tz);
      const isNewRecord = msg.status === 'PRESENT' || msg.status === 'LATE';
      const isConfirmed = isNewRecord || msg.status === 'ALREADY_PRESENT';
      const explain = msg.status === 'FAKE'
        ? (msg.liveness?.bpm == null
            ? 'Chưa đo được nhịp mạch rõ ràng. Hãy giữ yên, đảm bảo đủ sáng — hệ thống đang tự đo lại.'
            : 'Nhịp mạch trung bình nhỏ hơn hoặc bằng 70 BPM nên chưa ghi điểm danh. Hệ thống đang tự đo lại.')
        : msg.status === 'PRESENT'
          ? `Đã xác nhận điểm danh đúng giờ lúc ${checkClock}. Nhịp mạch POS trung bình vượt ngưỡng 70 BPM.`
          : msg.status === 'LATE'
            ? `Đã xác nhận điểm danh (Đi muộn) lúc ${checkClock}. Nhịp mạch POS trung bình vượt ngưỡng 70 BPM.`
            : (explanations[msg.status] || msg.status);
      const timeMetric = isConfirmed
        ? `<dl class="metrics"><div><dt>Thời gian ghi nhận</dt><dd>${esc(timeLabel(msg.attendance?.check_time || new Date()))}</dd></div></dl>`
        : '';
      result.innerHTML = livenessResult(msg)
        + (msg.match ? `<h3>${esc(msg.match.full_name)}</h3><p>${esc(msg.match.student_id)} · Độ tương đồng ${Number(msg.match.similarity).toFixed(3)}</p>` : '')
        + timeMetric
        + `<p>${esc(explain)}</p>`;
      if (isNewRecord) {
        lastAlreadyNotifiedStudent = msg.match?.student_id || '';
        if (!state.realtimeConnected) {
          const lateTag = msg.status === 'LATE' ? ' (Đi muộn)' : '';
          toast(`✓ Đã điểm danh${lateTag}: ${msg.match?.full_name || msg.match?.student_id} · lúc ${checkClock}`);
        }
      } else if (msg.status === 'ALREADY_PRESENT' && msg.match && lastAlreadyNotifiedStudent !== msg.match.student_id) {
        lastAlreadyNotifiedStudent = msg.match.student_id;
        toast(`Đã điểm danh trước đó: ${msg.match.full_name} (${msg.match.student_id}) · lúc ${checkClock}`);
      }
      return;
    }

    if (msg.type === 'pulse_progress' && msg.match) {
      const live = msg.liveness || {};
      const pct = Math.round((live.progress || 0) * 100);
      result.innerHTML = `<div class="result-title">${badge('VERIFYING_LIVENESS')}</div>
        <h3>${esc(msg.match.full_name)}</h3>
        <p>${esc(msg.match.student_id)} · Độ tương đồng ${Number(msg.match.similarity).toFixed(3)}</p>
        <dl class="metrics">
          <div><dt>Tiến độ xác thực POS</dt><dd>${pct}% (${live.frames || 0}/${live.required_frames || 150} khung)</dd></div>
          <div><dt>Nhịp mạch tức thời</dt><dd>${live.bpm == null ? 'Đang thu 4 giây đầu…' : `${Number(live.bpm).toFixed(1)} BPM`}</dd></div>
          <div><dt>Cửa sổ mạch hợp lệ</dt><dd>${live.bpm_count || 0} / 3</dd></div>
        </dl>`;
      return;
    }

    if (msg.type === 'frame_state') {
      if (msg.state === 'NO_FACE') {
        lastAlreadyNotifiedStudent = '';
        return;
      }
      if (msg.state === 'UNKNOWN') {
        result.innerHTML = livenessResult({ status: 'UNKNOWN', liveness: { status: 'NOT_CHECKED' } })
          + `<p>${esc(msg.message || explanations.UNKNOWN)}</p>`;
        return;
      }
      if (msg.state === 'UNENROLLED' && msg.match) {
        result.innerHTML = `<div class="result-title">${badge('UNENROLLED')}</div>
          <h3>${esc(msg.match.full_name)}</h3>
          <p>${esc(msg.match.student_id)} · Độ tương đồng ${Number(msg.match.similarity).toFixed(3)}</p>
          <p class="error-text">${esc(msg.message)}</p>`;
        return;
      }
      if ((msg.state === 'ALREADY_PRESENT' || msg.state === 'PRESENT' || msg.state === 'LATE') && msg.match) {
        const checkedAt = msg.attendance?.check_time ? ` lúc ${timeLabel(msg.attendance.check_time)}` : '';
        result.innerHTML = `<div class="result-title">${badge(msg.state)}</div>
          <h3>${esc(msg.match.full_name)}</h3>
          <p>${esc(msg.match.student_id)} · Độ tương đồng ${Number(msg.match.similarity).toFixed(3)}</p>
          <p>Sinh viên đã được ghi nhận có mặt${esc(checkedAt)}. Mời sinh viên tiếp theo.</p>`;
        return;
      }
      if (msg.state === 'VERIFYING_LIVENESS' && msg.match) {
        const live = msg.liveness || {};
        const pct = Math.round((live.progress || 0) * 100);
        result.innerHTML = `<div class="result-title">${badge('VERIFYING_LIVENESS')}</div>
          <h3>${esc(msg.match.full_name)}</h3>
          <p>${esc(msg.match.student_id)} · Độ tương đồng ${Number(msg.match.similarity).toFixed(3)}</p>
          <dl class="metrics">
            <div><dt>Tiến độ xác thực POS</dt><dd>${pct}%</dd></div>
            <div><dt>Nhịp mạch</dt><dd>${live.bpm == null ? 'Đang thu mẫu…' : `${Number(live.bpm).toFixed(1)} BPM`}</dd></div>
          </dl>`;
      }
    }
  }

  const liveCamera = new RealtimeCameraController(root.querySelector('#attendance-live-camera'), {
    mode: 'attendance',
    idleMessage: 'Chọn buổi học đang mở và bấm “Bắt đầu quét Realtime” để điểm danh liên tục.',
    getEndpoint: () => {
      const session = currentSession();
      return session?.status === 'OPEN' ? `/ws/sessions/${encodeURIComponent(session.session_id)}/attendance` : '';
    },
    onEvent: renderRealtimeCard,
  });

  const clipCamera = new VideoInput(root.querySelector('#attendance-camera'), () => updateControls(), state.config?.record_seconds || 8, { allowUpload: false });
  const feed = new SessionRecords(renderRecords, true);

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
    } else {
      liveCamera.stop();
      realtimePane.hidden = true;
      clipPane.hidden = false;
    }
    updateControls();
  }

  root.querySelectorAll('[data-mode]').forEach(btn => {
    btn.onclick = () => setMode(btn.dataset.mode);
  });

  function updateControls() {
    const session = currentSession();
    const sched = session ? sessionScheduleState(session, state.config) : null;
    const openBtn = root.querySelector('#open-session');
    const closeBtn = root.querySelector('#close-session');
    const canAttendNow = Boolean(session?.status === 'OPEN' && sched?.canOpen);

    select.disabled = saving;
    submit.disabled = saving || !clipCamera.file || clipCamera.recording || !canAttendNow;

    openBtn.hidden = !session || session.status === 'OPEN' || Boolean(sched?.expired);
    openBtn.textContent = session?.status === 'CLOSED' ? 'Mở lại điểm danh' : 'Mở điểm danh';
    openBtn.disabled = saving || !session || !sched?.canOpen;

    closeBtn.hidden = session?.status !== 'OPEN';
    closeBtn.disabled = saving || session?.status !== 'OPEN';

    root.querySelector('#session-status').innerHTML = session ? badge(sched?.expired ? 'CLOSED' : session.status) : '';
    root.querySelector('#session-detail').textContent = session
      ? `${session.course_id} · Phòng ${session.room || 'chưa xác định'} · ${session.enrolled_count} sinh viên · ${session.start_time.slice(0, 5)}–${session.end_time.slice(0, 5)}${sched?.hint ? ` · ${sched.hint}` : ''}`
      : 'Chưa có buổi học. Tạo buổi học hôm nay trong mục Học phần & buổi học.';

    if (mode === 'realtime') {
      if (!session) {
        liveCamera.setDisabled(true, 'Chưa có buổi học nào được chọn.');
      } else if (sched?.expired) {
        liveCamera.setDisabled(true, 'Buổi học đã quá giờ kết thúc theo lịch và đã khóa điểm danh.');
      } else if (!sched?.canOpen) {
        liveCamera.setDisabled(true, `${sched?.hint || 'Ngoài khung giờ học'}. Hệ thống chỉ mở điểm danh đúng ngày và khung giờ buổi học.`);
      } else if (session.status !== 'OPEN') {
        liveCamera.setDisabled(true, 'Buổi học đang trong khung giờ hợp lệ. Bấm “Mở điểm danh” để bật quét Realtime.');
      } else {
        liveCamera.setDisabled(false, !liveCamera.running ? 'Buổi học đang mở. Bấm “Bắt đầu quét Realtime” để điểm danh tự động.' : '');
      }
    }
  }

  function renderRecords() {
    root.querySelector('#attendance-error').hidden = !feed.error;
    root.querySelector('#attendance-error').textContent = feed.error ? `${feed.error} Danh sách chưa được cập nhật.` : '';
    const syncBadge = root.querySelector('#attendance-live-sync');
    syncBadge.textContent = state.realtimeConnected ? 'Đồng bộ Realtime' : 'Tự đồng bộ';
    syncBadge.className = `status-badge ${state.realtimeConnected ? 'success' : 'neutral'}`;
    root.querySelector('#attendance-count').textContent = feed.loaded
      ? `${feed.rows.length} sinh viên đã điểm danh · Cập nhật lúc ${clockLabel(feed.updatedAt)}`
      : feed.loading ? 'Đang tải kết quả…' : 'Chọn buổi học để xem kết quả.';
    root.querySelector('#attendance-tbody').innerHTML = feed.loaded ? attendanceTable(feed.rows)
      : emptyRow(5, feed.loading ? 'Đang tải…' : 'Chưa có kết quả để hiển thị.');
  }

  async function changeStatus(status) {
    if (saving || !select.value) return;
    saving = true;
    clipCamera.setBusy(true);
    if (status !== 'OPEN') liveCamera.stop('Buổi học đã đóng điểm danh.');
    updateControls();
    try {
      await api.setSessionStatus(select.value, status);
      toast(status === 'OPEN' ? 'Đã mở điểm danh.' : 'Đã đóng buổi học.');
      currentSession().status = status;
      await refreshData({ silent: true });
      await feed.reload();
    } catch (error) {
      toast(error.message, true);
    } finally {
      saving = false;
      clipCamera.setBusy(false);
      updateControls();
    }
  }

  root.querySelector('#open-session').onclick = () => changeStatus('OPEN');
  root.querySelector('#close-session').onclick = () => changeStatus('CLOSED');
  root.querySelector('#manage-sessions').onclick = () => navigate('courses');

  select.onchange = () => {
    const nextVal = select.value;
    const changed = activeSessionValue && activeSessionValue !== nextVal;
    activeSessionValue = nextVal;
    clipCamera.clear();
    if (changed && liveCamera.running) {
      if (currentSession()?.status === 'OPEN') liveCamera.reconnectEndpoint();
      else liveCamera.stop();
    }
    result.innerHTML = '<p class="muted">Sẵn sàng nhận diện cho buổi học đã chọn.</p>';
    updateControls();
    feed.select(select.value);
  };

  submit.onclick = async () => {
    if (saving || !clipCamera.file || currentSession()?.status !== 'OPEN') return;
    const id = select.value;
    const file = clipCamera.file;
    saving = true;
    clipCamera.setBusy(true);
    updateControls();
    submit.textContent = 'Đang phân tích video…';
    result.textContent = 'Đang so khớp khuôn mặt, sau đó kiểm tra tín hiệu mạch nếu khớp…';
    try {
      const response = await api.recognize(id, file);
      const explain = response.status === 'FAKE'
        ? (response.liveness?.bpm == null
            ? 'Chưa đo được nhịp mạch. Hãy giữ yên, đảm bảo khuôn mặt đủ sáng rồi quay lại.'
            : 'Chưa ghi điểm danh vì nhịp mạch trung bình nhỏ hơn hoặc bằng 70 BPM.')
        : (explanations[response.status] || response.status);
      result.innerHTML = livenessResult(response)
        + (response.match ? `<h3>${esc(response.match.full_name)}</h3><p>${esc(response.match.student_id)} · Độ tương đồng ${Number(response.match.similarity).toFixed(3)}</p>` : '')
        + (response.attendance?.check_time ? `<dl class="metrics"><div><dt>Thời gian xác nhận</dt><dd>${esc(timeLabel(response.attendance.check_time))}</dd></div></dl>` : '')
        + `<p>${esc(explain)}</p>`;
      if ((response.status === 'PRESENT' || response.status === 'LATE') && !state.realtimeConnected) {
        const lateTag = response.status === 'LATE' ? ' (Đi muộn)' : '';
        toast(`✓ Đã điểm danh${lateTag}: ${response.match?.full_name || response.match?.student_id} · lúc ${clockLabel(response.attendance?.check_time || new Date())}`);
      }
      clipCamera.clear();
      await feed.reload();
      await refreshData({ silent: true });
    } catch (error) {
      result.innerHTML = `<p class="error-text">${esc(error.message)}</p>`;
      if (error.status === 409) await refreshData({ silent: true });
    } finally {
      saving = false;
      clipCamera.setBusy(false);
      submit.textContent = 'Nhận diện & điểm danh';
      updateControls();
    }
  };

  function refresh() {
    fillSelect(select, state.sessions, row => row.session_id, sessionLabel, 'Chọn buổi học');
    if (targetSession && state.sessions.some(row => String(row.session_id) === String(targetSession))) {
      select.value = targetSession;
      targetSession = null;
    } else if (!select.value && state.sessions.length) {
      const tz = state.config?.timezone || 'Asia/Ho_Chi_Minh';
      const today = wallClockInZone(new Date(), tz).date;
      const preferred = state.sessions.find(row => row.status === 'OPEN' && sessionScheduleState(row, state.config).canOpen)
        || state.sessions.find(row => sessionScheduleState(row, state.config).canOpen)
        || state.sessions.find(row => row.session_date === today)
        || state.sessions[0];
      select.value = preferred.session_id;
    }
    activeSessionValue = select.value;
    updateControls();
    renderRecords();
    feed.select(select.value);
  }

  const scheduleTimer = setInterval(updateControls, 1000);
  refresh();
  return {
    refresh,
    reload: () => feed.reload(),
    canLeave: () => !saving,
    destroy() {
      clearInterval(scheduleTimer);
      liveCamera.destroy();
      clipCamera.destroy();
      feed.destroy();
    },
  };
}
