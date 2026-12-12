import { wsUrl } from './events.js';
import { toast } from './ui.js';
import { clockLabel } from './utils.js';

export const PACKET_KEYFRAME = 1;
export const PACKET_SKIN_ROI = 2;
export const FRAME_WIDTH = 640;
export const FRAME_HEIGHT = 480;
export const SKIN_REGIONS = [
  [0.25, 0.15, 0.75, 0.35],
  [0.10, 0.50, 0.40, 0.72],
  [0.60, 0.50, 0.90, 0.72],
];

export function resolveFrameTimestamp(nowMs, metadata, state) {
  const mt = metadata?.mediaTime;
  if (typeof mt === 'number' && Number.isFinite(mt) && mt > (state.lastRawMediaTime ?? -1)) {
    state.lastRawMediaTime = mt;
    return mt;
  }
  return Number(nowMs) / 1000;
}

export function computeCenterCrop(videoWidth, videoHeight, targetAspect = 4 / 3) {
  const vw = Math.max(1, Number(videoWidth) || FRAME_WIDTH);
  const vh = Math.max(1, Number(videoHeight) || FRAME_HEIGHT);
  const currentAspect = vw / vh;
  if (Math.abs(currentAspect - targetAspect) < 1e-3) {
    return { sx: 0, sy: 0, sw: vw, sh: vh };
  }
  if (currentAspect > targetAspect) {
    const sw = Math.round(vh * targetAspect);
    return { sx: Math.floor((vw - sw) / 2), sy: 0, sw, sh: vh };
  }
  const sh = Math.round(vw / targetAspect);
  return { sx: 0, sy: Math.floor((vh - sh) / 2), sw: vw, sh };
}

export function computeSkinRoiBoxes(bbox, width = FRAME_WIDTH, height = FRAME_HEIGHT) {
  if (!Array.isArray(bbox) || bbox.length < 4) return null;
  let [x1, y1, x2, y2] = bbox.map(v => Math.trunc(Number(v)));
  x1 = Math.min(Math.max(x1, 0), width);
  x2 = Math.min(Math.max(x2, 0), width);
  y1 = Math.min(Math.max(y1, 0), height);
  y2 = Math.min(Math.max(y2, 0), height);
  const w = x2 - x1;
  const h = y2 - y1;
  if (Math.min(w, h) < 20) return null;
  return SKIN_REGIONS.map(([left, top, right, bottom]) => [
    x1 + Math.trunc(left * w),
    y1 + Math.trunc(top * h),
    x1 + Math.trunc(right * w),
    y1 + Math.trunc(bottom * h),
  ]);
}

export function buildKeyframePacket(timestampSec, imageBytes) {
  const bytes = imageBytes instanceof Uint8Array ? imageBytes : new Uint8Array(imageBytes);
  const packet = new Uint8Array(16 + bytes.byteLength);
  const view = new DataView(packet.buffer);
  view.setUint8(0, PACKET_KEYFRAME);
  view.setFloat64(8, Number(timestampSec), true);
  packet.set(bytes, 16);
  return packet;
}

export function buildSkinRoiPacket(timestampSec, rgba, strideWidth, originX, originY, roiBoxes, seq = 0, grid = 4) {
  if (!roiBoxes || roiBoxes.length !== 3) return null;
  const blockCount = roiBoxes.length * grid * grid;
  const packet = new Uint8Array(16 + blockCount * 16);
  const view = new DataView(packet.buffer);
  view.setUint8(0, PACKET_SKIN_ROI);
  view.setUint8(1, grid);
  view.setUint16(2, blockCount, true);
  view.setUint32(4, seq >>> 0, true);
  view.setFloat64(8, Number(timestampSec), true);

  let offset = 16;
  let totalPixels = 0;
  for (const [rx1, ry1, rx2, ry2] of roiBoxes) {
    const rw = rx2 - rx1;
    const rh = ry2 - ry1;
    for (let gy = 0; gy < grid; gy++) {
      const cy1 = ry1 + Math.floor((gy * rh) / grid);
      const cy2 = ry1 + Math.floor(((gy + 1) * rh) / grid);
      for (let gx = 0; gx < grid; gx++) {
        const cx1 = rx1 + Math.floor((gx * rw) / grid);
        const cx2 = rx1 + Math.floor(((gx + 1) * rw) / grid);
        let sumR = 0;
        let sumG = 0;
        let sumB = 0;
        let count = 0;
        for (let y = cy1; y < cy2; y++) {
          let rowIdx = ((y - originY) * strideWidth + (cx1 - originX)) * 4;
          for (let x = cx1; x < cx2; x++) {
            sumR += rgba[rowIdx];
            sumG += rgba[rowIdx + 1];
            sumB += rgba[rowIdx + 2];
            count++;
            rowIdx += 4;
          }
        }
        totalPixels += count;
        view.setFloat32(offset, sumR, true);
        view.setFloat32(offset + 4, sumG, true);
        view.setFloat32(offset + 8, sumB, true);
        view.setFloat32(offset + 12, count, true);
        offset += 16;
      }
    }
  }
  return totalPixels >= 100 ? packet : null;
}

const STATE_COLORS = {
  PRESENT: '#10b981',
  LATE: '#f59e0b',
  ALREADY_PRESENT: '#10b981',
  COMPLETED: '#10b981',
  REGISTERED: '#10b981',
  VERIFYING_LIVENESS: '#06b6d4',
  CAPTURING: '#3b82f6',
  UNKNOWN: '#f59e0b',
  TOO_FAR: '#f59e0b',
  OFF_CENTER: '#f59e0b',
  BAD_LIGHTING: '#f59e0b',
  MOVING: '#f59e0b',
  MULTIPLE_FACES: '#ef4444',
  UNENROLLED: '#ef4444',
  FAKE: '#ef4444',
  SESSION_CLOSED: '#94a3b8',
};

export class RealtimeCameraController {
  constructor(root, {
    mode = 'attendance',
    getEndpoint,
    onEvent = () => {},
    onStateChange = () => {},
    idleMessage = 'Bấm “Bắt đầu quét Realtime” để mở camera và xử lý trực tiếp qua WebSocket.',
  }) {
    this.root = root;
    this.mode = mode;
    this.getEndpoint = getEndpoint;
    this.onEvent = onEvent;
    this.onStateChange = onStateChange;
    this.idleMessage = idleMessage;
    this.running = false;
    this.opening = false;
    this.version = 0;
    this.seq = 0;
    this.overlayState = null;
    this.trackedBox = null;
    this.keyframeBusy = false;
    this.awaitingKeyframe = false;
    this.lastKeyframeSentAt = 0;
    this.lastFrameMediaTime = -1;
    this.lastRawMediaTime = -1;

    root.innerHTML = `
      <div class="camera-box realtime-stage">
        <video playsinline muted aria-label="Luồng camera trực tiếp"></video>
        <canvas class="camera-overlay" width="${FRAME_WIDTH}" height="${FRAME_HEIGHT}" aria-hidden="true"></canvas>
        <div class="camera-live-pill" data-live-pill hidden><span class="live-dot"></span><span data-live-label>LIVE · 30 FPS</span></div>
      </div>
      <div class="realtime-progress-wrap" data-progress-wrap hidden>
        <div class="realtime-progress-bar"><div class="realtime-progress-fill" data-progress-fill style="width:0%"></div></div>
        <span class="small muted" data-progress-text>0%</span>
      </div>
      <p class="capture-status" role="status" aria-live="polite">${this.idleMessage}</p>
      <div class="toolbar capture-actions">
        <button type="button" class="btn-primary" data-toggle-stream>Bắt đầu quét Realtime</button>
        <button type="button" class="btn-outline" data-rearm hidden>Thu thêm mẫu khác</button>
      </div>
      <p class="muted small">${mode === 'registration'
        ? 'Camera 640 × 480 · Phát hiện mặt trực tiếp & tự động gộp 5 mẫu ArcFace chuẩn trong ~1 giây qua WebSocket.'
        : 'Camera 640 × 480 · 30 FPS · Nhận diện tức thời (< 0.3 giây) & trích xuất tín hiệu mạch POS không nén qua WebSocket.'}</p>`;

    this.video = root.querySelector('video');
    this.overlay = root.querySelector('.camera-overlay');
    this.overlayCtx = this.overlay.getContext('2d');
    this.livePill = root.querySelector('[data-live-pill]');
    this.liveLabel = root.querySelector('[data-live-label]');
    this.progressWrap = root.querySelector('[data-progress-wrap]');
    this.progressFill = root.querySelector('[data-progress-fill]');
    this.progressText = root.querySelector('[data-progress-text]');
    this.statusNode = root.querySelector('.capture-status');
    this.toggleButton = root.querySelector('[data-toggle-stream]');
    this.rearmButton = root.querySelector('[data-rearm]');

    this.workCanvas = document.createElement('canvas');
    this.workCanvas.width = FRAME_WIDTH;
    this.workCanvas.height = FRAME_HEIGHT;
    this.workCtx = this.workCanvas.getContext('2d', { willReadFrequently: true });

    this.encodeCanvas = document.createElement('canvas');
    this.encodeCanvas.width = FRAME_WIDTH;
    this.encodeCanvas.height = FRAME_HEIGHT;
    this.encodeCtx = this.encodeCanvas.getContext('2d');

    this.toggleButton.onclick = () => (this.running ? this.stop() : this.start());
    this.rearmButton.onclick = () => this.rearm();
    this.drawGuideOnly();
  }

  setDisabled(disabled, reason = '') {
    this.disabled = Boolean(disabled);
    if (this.disabled && this.running) this.stop(reason || this.idleMessage);
    if (!this.running && reason) this.statusNode.textContent = reason;
    this.updateControls();
  }

  updateControls() {
    this.toggleButton.disabled = Boolean(this.opening || (this.disabled && !this.running));
    this.toggleButton.textContent = this.opening
      ? 'Đang kết nối…'
      : this.running ? 'Dừng quét Realtime' : 'Bắt đầu quét Realtime';
    this.toggleButton.className = this.running ? 'btn-outline' : 'btn-primary';
    this.livePill.hidden = !this.running;
  }

  rearm() {
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.rearmButton.hidden = true;
      this.socket.send(JSON.stringify({ type: 'arm' }));
    }
  }

  reconnectEndpoint() {
    if (!this.running) return;
    const path = this.getEndpoint?.();
    if (!path) {
      this.stop();
      return;
    }
    this.openSocket(path, this.version);
  }

  async start() {
    if (this.running || this.opening || this.disabled || this.destroyed) return;
    const endpoint = this.getEndpoint?.();
    if (!endpoint) {
      toast('Hãy chọn đối tượng hợp lệ trước khi bắt đầu.', true);
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof globalThis.WebSocket !== 'function') {
      const msg = 'Trình duyệt không hỗ trợ Camera / WebSocket. Hãy mở trên Chrome hoặc Edge tại localhost/HTTPS.';
      this.statusNode.textContent = msg;
      toast(msg, true);
      return;
    }

    const version = ++this.version;
    this.opening = true;
    this.updateControls();
    try {
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          video: { width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 30, min: 24, max: 31 } },
        });
      } catch {
        stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: true });
      }
      if (this.destroyed || version !== this.version) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      this.stream = stream;
      this.video.srcObject = stream;
      await this.video.play();
      if (this.destroyed || version !== this.version) return;

      this.running = true;
      this.lastFrameMediaTime = -1;
      this.lastRawMediaTime = -1;
      this.seq = 0;
      this.overlayState = null;
      this.trackedBox = null;
      this.rearmButton.hidden = true;
      this.openSocket(endpoint, version);
      this.scheduleNextFrame(version);
      this.onStateChange(true);
    } catch (error) {
      if (this.destroyed || version !== this.version) return;
      this.stop();
      const message = error.name === 'NotAllowedError'
        ? 'Quyền camera bị từ chối. Hãy cấp quyền camera cho trình duyệt.'
        : error.name === 'NotFoundError'
          ? 'Không tìm thấy thiết bị camera. Kiểm tra kết nối webcam.'
          : error.message || 'Không thể mở camera.';
      this.statusNode.textContent = message;
      toast(message, true);
    } finally {
      this.opening = false;
      this.updateControls();
    }
  }

  openSocket(path, version) {
    if (this.socket) {
      const prev = this.socket;
      this.socket = null;
      if (prev.readyState <= WebSocket.OPEN) prev.close();
    }
    this.trackedBox = null;
    this.overlayState = null;
    this.awaitingKeyframe = false;
    const socket = new WebSocket(wsUrl(path));
    socket.binaryType = 'arraybuffer';
    this.socket = socket;
    this.statusNode.textContent = 'Đang kết nối luồng WebSocket thời gian thực…';

    socket.onopen = () => {
      if (this.socket !== socket || version !== this.version) return;
      this.liveLabel.textContent = this.mode === 'registration' ? 'LIVE · ĐĂNG KÝ' : 'LIVE · 30 FPS';
      this.statusNode.textContent = 'Đã kết nối Realtime. Đưa khuôn mặt vào giữa khung hướng dẫn.';
    };

    socket.onmessage = event => {
      if (this.socket !== socket || version !== this.version || typeof event.data !== 'string') return;
      let msg;
      try { msg = JSON.parse(event.data); } catch { return; }
      this.handleServerMessage(msg);
    };

    socket.onerror = () => { /* Handled in onclose. */ };

    socket.onclose = () => {
      if (this.socket !== socket || version !== this.version || !this.running) return;
      this.socket = null;
      this.trackedBox = null;
      this.liveLabel.textContent = 'ĐANG KẾT NỐI LẠI…';
      clearTimeout(this.wsRetryTimer);
      this.wsRetryTimer = setTimeout(() => {
        if (this.running && version === this.version) {
          const nextPath = this.getEndpoint?.();
          if (nextPath) this.openSocket(nextPath, version);
        }
      }, 1500);
    };
  }

  handleServerMessage(msg) {
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'frame_state' || msg.type === 'status' || msg.type === 'registered' || msg.type === 'error') {
      this.awaitingKeyframe = false;
    }

    if (msg.type === 'error') {
      this.statusNode.textContent = msg.detail || 'Lỗi xử lý luồng Realtime.';
      if (msg.status === 404 || msg.status === 503) {
        toast(msg.detail || 'Không thể bắt đầu phiên Realtime.', true);
        this.stop(msg.detail);
      }
      this.onEvent(msg);
      return;
    }

    if (msg.type === 'armed') {
      this.overlayState = { state: 'CAPTURING', progress: 0, target: msg.target || 5 };
      this.rearmButton.hidden = true;
      this.setProgress(0, '0%');
      this.statusNode.textContent = 'Sẵn sàng thu mẫu mới. Nhìn thẳng vào camera và giữ yên.';
      return;
    }

    if (msg.type === 'registered') {
      this.overlayState = {
        state: 'REGISTERED',
        bbox: msg.bbox,
        landmarks: msg.landmarks,
        label: `Đã lưu mẫu #${msg.embedding_id}`,
        progressRatio: 1,
      };
      this.rearmButton.hidden = false;
      this.setProgress(100, `Hoàn tất (${msg.samples_used || 5}/${msg.samples_used || 5} mẫu)`);
      this.statusNode.textContent = `Đã đăng ký khuôn mặt thành công (Mẫu #${msg.embedding_id}).`;
      this.drawOverlay();
      this.onEvent(msg);
      return;
    }

    if (msg.type === 'status') {
      // Registration live frame update
      const ratio = msg.target ? Math.min(1, (msg.progress || 0) / msg.target) : 0;
      this.overlayState = {
        state: msg.state,
        bbox: msg.bbox,
        bboxes: msg.bboxes,
        landmarks: msg.landmarks,
        label: msg.state === 'CAPTURING'
          ? `Thu mẫu ${msg.progress}/${msg.target}`
          : msg.state === 'COMPLETED' ? 'Đã lưu mẫu' : null,
        progressRatio: ratio,
      };
      this.rearmButton.hidden = msg.state !== 'COMPLETED';
      if (msg.state === 'CAPTURING' || msg.state === 'COMPLETED') {
        this.setProgress(Math.round(ratio * 100), `${msg.progress || 0} / ${msg.target || 5} khung chuẩn`);
      } else {
        this.hideProgress();
      }
      if (msg.message) this.statusNode.textContent = msg.message;
      this.drawOverlay();
      this.onEvent(msg);
      return;
    }

    if (msg.type === 'frame_state') {
      const live = msg.liveness || {};
      const ratio = typeof live.progress === 'number' ? live.progress : 0;
      this.trackedBox = msg.state === 'VERIFYING_LIVENESS' && msg.bbox ? msg.bbox : null;
      const studentName = msg.match ? `${msg.match.full_name} (${Number(msg.match.similarity).toFixed(2)})` : null;
      this.overlayState = {
        state: msg.state,
        bbox: msg.bbox,
        bboxes: msg.bboxes,
        landmarks: msg.landmarks,
        roiBoxes: msg.roi_boxes,
        label: studentName || (msg.state === 'UNKNOWN' ? 'Chưa nhận diện được' : null),
        sublabel: live.bpm != null ? `${Number(live.bpm).toFixed(1)} BPM` : null,
        progressRatio: msg.state === 'VERIFYING_LIVENESS' ? ratio : (msg.state === 'PRESENT' ? 1 : 0),
      };
      if (msg.state === 'VERIFYING_LIVENESS') {
        const bpmText = live.bpm != null ? ` · ${Number(live.bpm).toFixed(1)} BPM` : '';
        this.setProgress(Math.round(ratio * 100), `Đo tín hiệu mạch ${Math.round(ratio * 100)}%${bpmText}`);
      } else if (msg.state === 'PRESENT' || msg.state === 'LATE' || msg.state === 'ALREADY_PRESENT') {
        this.setProgress(100, msg.state === 'LATE' ? 'Đã ghi nhận (Đi muộn)' : 'Đã ghi nhận có mặt');
      } else {
        this.hideProgress();
      }
      if (msg.message) this.statusNode.textContent = msg.message;
      this.drawOverlay();
      this.onEvent(msg);
      return;
    }

    if (msg.type === 'pulse_progress') {
      const live = msg.liveness || {};
      const ratio = typeof live.progress === 'number' ? live.progress : 0;
      if (this.overlayState) {
        this.overlayState.progressRatio = ratio;
        if (live.bpm != null) this.overlayState.sublabel = `${Number(live.bpm).toFixed(1)} BPM`;
      }
      const bpmText = live.bpm != null ? ` · ${Number(live.bpm).toFixed(1)} BPM` : '';
      this.setProgress(Math.round(ratio * 100), `Xác thực mạch POS ${Math.round(ratio * 100)}%${bpmText}`);
      if (msg.match) {
        this.statusNode.textContent = `Đang xác thực mạch cho ${msg.match.full_name}… (${Math.round(ratio * 100)}%${bpmText})`;
      }
      this.drawOverlay();
      this.onEvent(msg);
      return;
    }

    if (msg.type === 'attendance_result') {
      this.trackedBox = msg.status === 'FAKE' ? this.trackedBox : null;
      const checkTime = clockLabel(msg.attendance?.check_time || new Date());
      const confirmed = msg.status === 'PRESENT' || msg.status === 'LATE' || msg.status === 'ALREADY_PRESENT';
      if (this.overlayState) {
        this.overlayState.state = msg.status;
        this.overlayState.progressRatio = msg.status === 'FAKE' ? 0 : 1;
        if (confirmed) {
          this.overlayState.sublabel = msg.status === 'LATE'
            ? `Đi muộn · ${checkTime}`
            : msg.status === 'ALREADY_PRESENT'
              ? `Đã có mặt · ${checkTime}`
              : `Đã điểm danh · ${checkTime}`;
        } else if (msg.liveness?.bpm != null) {
          this.overlayState.sublabel = `${Number(msg.liveness.bpm).toFixed(1)} BPM`;
        }
      }
      if (confirmed) {
        const statusText = msg.status === 'LATE'
          ? `Đi muộn lúc ${checkTime}`
          : msg.status === 'ALREADY_PRESENT'
            ? `Đã điểm danh trước đó (${checkTime})`
            : `Đã điểm danh lúc ${checkTime}`;
        this.setProgress(100, `${statusText} · ${Number(msg.liveness?.bpm || 0).toFixed(1)} BPM`);
        this.statusNode.textContent = msg.status === 'ALREADY_PRESENT'
          ? `✓ Sinh viên ${msg.match?.full_name || ''} (${msg.match?.student_id || ''}) đã điểm danh trước đó (lúc ${checkTime}). Mời sinh viên tiếp theo!`
          : `✓ Đã xác nhận điểm danh${msg.status === 'LATE' ? ' (Đi muộn)' : ''}: ${msg.match?.full_name || ''} (${msg.match?.student_id || ''}) lúc ${checkTime}. Mời sinh viên tiếp theo!`;
      } else if (msg.status === 'FAKE') {
        this.setProgress(0, 'Đang tự động đo lại…');
        this.statusNode.textContent = msg.liveness?.bpm == null
          ? 'Chưa đo rõ tín hiệu mạch — hãy giữ yên và tăng ánh sáng, hệ thống đang tự đo lại…'
          : `Nhịp mạch trung bình (${Number(msg.liveness.bpm).toFixed(1)} BPM) ≤ 70 BPM — giữ yên để đo lại…`;
      }
      this.drawOverlay();
      this.onEvent(msg);
    }
  }

  setProgress(percent, label) {
    this.progressWrap.hidden = false;
    this.progressFill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
    this.progressText.textContent = label;
  }

  hideProgress() {
    this.progressWrap.hidden = true;
    this.progressFill.style.width = '0%';
  }

  scheduleNextFrame(version) {
    if (!this.running || this.destroyed || version !== this.version) return;
    if (typeof this.video.requestVideoFrameCallback === 'function') {
      this.vfcHandle = this.video.requestVideoFrameCallback((now, metadata) => {
        this.onVideoFrame(version, resolveFrameTimestamp(now, metadata, this));
      });
    } else {
      this.rafHandle = requestAnimationFrame(now => {
        if (now - (this.lastRafAt || 0) >= 31) {
          this.lastRafAt = now;
          this.onVideoFrame(version, now / 1000);
        } else {
          this.scheduleNextFrame(version);
        }
      });
    }
  }

  onVideoFrame(version, mediaTimeSec) {
    if (!this.running || this.destroyed || version !== this.version) return;
    this.scheduleNextFrame(version);

    const ws = this.socket;
    if (!ws || ws.readyState !== WebSocket.OPEN || this.video.readyState < 2) return;
    if (mediaTimeSec <= this.lastFrameMediaTime) return;
    this.lastFrameMediaTime = mediaTimeSec;

    const crop = computeCenterCrop(this.video.videoWidth, this.video.videoHeight);

    // 1. 30 Hz lossless skin-ROI spatial block stream when verifying rPPG liveness
    if (this.mode === 'attendance' && this.trackedBox && ws.bufferedAmount < 256 * 1024) {
      const roiBoxes = computeSkinRoiBoxes(this.trackedBox, FRAME_WIDTH, FRAME_HEIGHT);
      if (roiBoxes) {
        this.workCtx.drawImage(this.video, crop.sx, crop.sy, crop.sw, crop.sh, 0, 0, FRAME_WIDTH, FRAME_HEIGHT);
        const cx1 = Math.min(roiBoxes[0][0], roiBoxes[1][0], roiBoxes[2][0]);
        const cy1 = Math.min(roiBoxes[0][1], roiBoxes[1][1], roiBoxes[2][1]);
        const cx2 = Math.max(roiBoxes[0][2], roiBoxes[1][2], roiBoxes[2][2]);
        const cy2 = Math.max(roiBoxes[0][3], roiBoxes[1][3], roiBoxes[2][3]);
        const cw = cx2 - cx1;
        const ch = cy2 - cy1;
        if (cw > 4 && ch > 4) {
          const imageData = this.workCtx.getImageData(cx1, cy1, cw, ch);
          const packet = buildSkinRoiPacket(mediaTimeSec, imageData.data, cw, cx1, cy1, roiBoxes, this.seq++);
          if (packet) ws.send(packet);
        }
      }
    }

    // 2. ~5.5 Hz asynchronous JPEG keyframe stream for server YOLO detection + ArcFace matching
    const nowMs = performance.now();
    const ackTimedOut = (nowMs - this.lastKeyframeSentAt) > 650;
    if (!this.keyframeBusy && (!this.awaitingKeyframe || ackTimedOut)
        && (nowMs - this.lastKeyframeSentAt) >= 180
        && ws.bufferedAmount < 256 * 1024) {
      this.keyframeBusy = true;
      this.lastKeyframeSentAt = nowMs;
      const frameTimestamp = mediaTimeSec;
      this.encodeCtx.drawImage(this.video, crop.sx, crop.sy, crop.sw, crop.sh, 0, 0, FRAME_WIDTH, FRAME_HEIGHT);
      this.encodeCanvas.toBlob(blob => {
        this.keyframeBusy = false;
        if (!blob || !this.running || version !== this.version || this.socket !== ws || ws.readyState !== WebSocket.OPEN) return;
        blob.arrayBuffer().then(buffer => {
          if (!this.running || version !== this.version || this.socket !== ws || ws.readyState !== WebSocket.OPEN) return;
          this.awaitingKeyframe = true;
          ws.send(buildKeyframePacket(frameTimestamp, new Uint8Array(buffer)));
        }).catch(() => {});
      }, 'image/jpeg', 0.82);
    }
  }

  drawGuideOnly() {
    const ctx = this.overlayCtx;
    ctx.clearRect(0, 0, FRAME_WIDTH, FRAME_HEIGHT);
    ctx.save();
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.45)';
    ctx.lineWidth = 2;
    ctx.setLineDash([8, 8]);
    ctx.beginPath();
    ctx.ellipse(FRAME_WIDTH / 2, FRAME_HEIGHT / 2, 118, 154, 0, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();
  }

  drawOverlay() {
    const ctx = this.overlayCtx;
    ctx.clearRect(0, 0, FRAME_WIDTH, FRAME_HEIGHT);
    const info = this.overlayState;
    if (!info) {
      this.drawGuideOnly();
      return;
    }
    const color = STATE_COLORS[info.state] || '#3b82f6';

    if (!info.bbox && !info.bboxes?.length) {
      this.drawGuideOnly();
      return;
    }

    if (info.bboxes?.length) {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 2.5;
      for (const b of info.bboxes) {
        ctx.strokeRect(b[0], b[1], b[2] - b[0], b[3] - b[1]);
      }
      ctx.restore();
      return;
    }

    const [x1, y1, x2, y2] = info.bbox;
    const bw = x2 - x1;
    const bh = y2 - y1;

    ctx.save();
    // Subtle corner-highlighted bounding box
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.5;
    ctx.strokeRect(x1, y1, bw, bh);

    // Draw rPPG forehead & cheek ROI regions when measuring pulse
    if (Array.isArray(info.roiBoxes)) {
      ctx.strokeStyle = 'rgba(34, 211, 238, 0.78)';
      ctx.fillStyle = 'rgba(34, 211, 238, 0.14)';
      ctx.lineWidth = 1.5;
      for (const [rx1, ry1, rx2, ry2] of info.roiBoxes) {
        ctx.fillRect(rx1, ry1, rx2 - rx1, ry2 - ry1);
        ctx.strokeRect(rx1, ry1, rx2 - rx1, ry2 - ry1);
      }
    }

    // Draw 5 facial landmarks
    if (Array.isArray(info.landmarks)) {
      ctx.fillStyle = '#38bdf8';
      for (const [lx, ly] of info.landmarks) {
        ctx.beginPath();
        ctx.arc(lx, ly, 3, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    // Draw progress bar under bbox
    if (info.progressRatio > 0) {
      const barY = Math.min(FRAME_HEIGHT - 8, y2 + 6);
      ctx.fillStyle = 'rgba(15, 23, 42, 0.72)';
      ctx.fillRect(x1, barY, bw, 6);
      ctx.fillStyle = color;
      ctx.fillRect(x1, barY, bw * Math.min(1, info.progressRatio), 6);
    }

    // Draw top floating label pill
    const pillText = [info.label, info.sublabel].filter(Boolean).join(' · ');
    if (pillText) {
      ctx.font = '600 13px Inter, Segoe UI, sans-serif';
      const textWidth = ctx.measureText(pillText).width;
      const pillW = Math.min(FRAME_WIDTH - 12, textWidth + 20);
      const pillX = Math.max(6, Math.min(x1, FRAME_WIDTH - pillW - 6));
      const pillY = y1 > 34 ? y1 - 30 : Math.min(FRAME_HEIGHT - 30, y2 + 14);
      ctx.fillStyle = 'rgba(15, 23, 42, 0.86)';
      ctx.fillRect(pillX, pillY, pillW, 24);
      ctx.fillStyle = color;
      ctx.fillRect(pillX, pillY, 4, 24);
      ctx.fillStyle = '#f8fafc';
      ctx.fillText(pillText, pillX + 11, pillY + 16, pillW - 16);
    }
    ctx.restore();
  }

  stop(customMessage) {
    this.version++;
    this.running = false;
    this.opening = false;
    this.keyframeBusy = false;
    this.awaitingKeyframe = false;
    this.trackedBox = null;
    this.overlayState = null;
    clearTimeout(this.wsRetryTimer);
    if (this.vfcHandle && typeof this.video.cancelVideoFrameCallback === 'function') {
      this.video.cancelVideoFrameCallback(this.vfcHandle);
    }
    cancelAnimationFrame(this.rafHandle);
    if (this.socket) {
      const s = this.socket;
      this.socket = null;
      if (s.readyState <= WebSocket.OPEN) s.close();
    }
    this.stream?.getTracks().forEach(track => track.stop());
    this.stream = null;
    this.video.srcObject = null;
    this.rearmButton.hidden = true;
    this.hideProgress();
    this.drawGuideOnly();
    this.statusNode.textContent = customMessage || this.idleMessage;
    this.updateControls();
    if (!this.destroyed) this.onStateChange(false);
  }

  destroy() {
    this.destroyed = true;
    this.stop();
  }
}
