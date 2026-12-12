export function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
}

export function localDate(date = new Date()) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

export function dateLabel(date) {
  return date ? new Date(`${date}T12:00:00`).toLocaleDateString('vi-VN') : '—';
}

export function timeLabel(value) {
  return value ? new Date(value).toLocaleString('vi-VN') : '—';
}

export function clockLabel(value = new Date(), timeZone = 'Asia/Ho_Chi_Minh') {
  const date = value instanceof Date ? value : new Date(value ?? Date.now());
  if (Number.isNaN(date.getTime())) return '—';
  try {
    return date.toLocaleTimeString('vi-VN', {
      timeZone,
      hour12: false,
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return date.toLocaleTimeString('vi-VN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }
}

export function wallClockInZone(date = new Date(), timeZone = 'Asia/Ho_Chi_Minh') {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat('en-GB', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(date).map(part => [part.type, part.value]),
  );
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    secondsOfDay: Number(parts.hour) * 3600 + Number(parts.minute) * 60 + Number(parts.second),
    clock: `${parts.hour}:${parts.minute}:${parts.second}`,
  };
}

function parseHmSeconds(text) {
  const [h = '0', m = '0', s = '0'] = String(text || '00:00').split(':');
  return Number(h) * 3600 + Number(m) * 60 + Number(s);
}

function formatHm(totalSeconds) {
  const clamped = Math.max(0, Math.min(86399, Math.floor(totalSeconds)));
  const hh = String(Math.floor(clamped / 3600)).padStart(2, '0');
  const mm = String(Math.floor((clamped % 3600) / 60)).padStart(2, '0');
  return `${hh}:${mm}`;
}

export function sessionScheduleState(session, config = null, now = new Date()) {
  if (!session?.session_date || !session?.start_time || !session?.end_time) {
    return { expired: false, canOpen: false, isLateWindow: false, hint: '' };
  }
  const tz = config?.timezone || 'Asia/Ho_Chi_Minh';
  const earlyMin = Number(config?.early_open_minutes ?? 30);
  const lateMin = Number(config?.late_after_minutes ?? 15);
  const wall = wallClockInZone(now, tz);
  const startSec = parseHmSeconds(session.start_time);
  const endSec = parseHmSeconds(session.end_time);
  const openFromSec = Math.max(0, startSec - earlyMin * 60);
  const lateAfterSec = Math.min(endSec, startSec + lateMin * 60);

  if (wall.date > session.session_date || (wall.date === session.session_date && wall.secondsOfDay >= endSec)) {
    return {
      expired: true,
      canOpen: false,
      isLateWindow: false,
      hint: 'Đã quá giờ kết thúc theo lịch — buổi học tự động đóng',
    };
  }
  if (wall.date < session.session_date) {
    return {
      expired: false,
      canOpen: false,
      isLateWindow: false,
      hint: `Chưa đến ngày học (${dateLabel(session.session_date)})`,
    };
  }
  if (wall.secondsOfDay < openFromSec) {
    return {
      expired: false,
      canOpen: false,
      isLateWindow: false,
      hint: `Mở điểm danh từ ${formatHm(openFromSec)} hôm nay (trước giờ học ${earlyMin} phút)`,
    };
  }
  const isLateWindow = wall.secondsOfDay > lateAfterSec;
  return {
    expired: false,
    canOpen: true,
    isLateWindow,
    hint: isLateWindow
      ? `Đang trong khung Đi muộn (sau ${formatHm(lateAfterSec)} đến ${session.end_time.slice(0, 5)})`
      : `Đang trong khung Đúng giờ (sau ${formatHm(lateAfterSec)} tính Đi muộn · tự đóng lúc ${session.end_time.slice(0, 5)})`,
  };
}

export function sessionLabel(session) {
  return `${session.course_name || session.course_id} · ${dateLabel(session.session_date)} · ${session.start_time.slice(0, 5)} · #${session.session_id}`;
}

export function formValues(form) {
  return Object.fromEntries([...new FormData(form)].map(([key, value]) => [key, typeof value === 'string' ? value.trim() || null : value]));
}

export function rosterRows(students, enrollments, session, logs) {
  if (!session) return [];
  const enrolled = new Set(enrollments.filter(row => row.course_id === session.course_id).map(row => row.student_id));
  const byId = new Map(logs.map(row => [row.student_id, row]));
  logs.forEach(row => enrolled.add(row.student_id));
  const byStudent = new Map(students.map(row => [row.student_id, row]));
  return [...enrolled].sort().map(id => {
    const log = byId.get(id);
    return { student_id: id, full_name: log?.full_name || byStudent.get(id)?.full_name || id,
      class_name: byStudent.get(id)?.class_name || '', check_time: log?.check_time || null,
      similarity: log?.similarity ?? null,
      status: log?.status || (session.status === 'CLOSED' ? 'ABSENT' : 'PENDING') };
  });
}

export function csvText(rows) {
  return '\uFEFF' + rows.map(row => row.map(value => {
    let text = String(value ?? '');
    if (/^[\s]*[=+@-]/.test(text) || /^[\t\r\n]/.test(text)) text = `'${text}`;
    return `"${text.replace(/"/g, '""')}"`;
  }).join(',')).join('\r\n');
}

export function downloadCsv(name, rows) {
  const url = URL.createObjectURL(new Blob([csvText(rows)], { type: 'text/csv;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
