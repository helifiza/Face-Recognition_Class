import test from 'node:test';
import assert from 'node:assert/strict';
import { wsUrl, realtimeEvents } from '../js/events.js';
import {
  PACKET_KEYFRAME,
  PACKET_SKIN_ROI,
  computeCenterCrop,
  computeSkinRoiBoxes,
  buildKeyframePacket,
  buildSkinRoiPacket,
  resolveFrameTimestamp,
} from '../js/realtime-camera.js';
import { SessionRecords } from '../js/session-records.js';
import { api, errorMessage } from '../js/api.js';
import { sessionScheduleState } from '../js/utils.js';

test('wsUrl switches between ws and wss based on page protocol', () => {
  assert.equal(wsUrl('/ws/events', { protocol: 'http:', host: 'localhost:8000' }), 'ws://localhost:8000/ws/events');
  assert.equal(wsUrl('/ws/events', { protocol: 'https:', host: 'class.example.edu' }), 'wss://class.example.edu/ws/events');
});

test('computeCenterCrop preserves 4:3 frames and center-crops 16:9 webcams without stretching', () => {
  assert.deepEqual(computeCenterCrop(640, 480), { sx: 0, sy: 0, sw: 640, sh: 480 });
  assert.deepEqual(computeCenterCrop(1280, 720), { sx: 160, sy: 0, sw: 960, sh: 720 });
});

test('resolveFrameTimestamp prefers strictly increasing mediaTime and falls back when stuck at zero', () => {
  const clock = {};
  assert.equal(resolveFrameTimestamp(1000, { mediaTime: 0.5 }, clock), 0.5);
  assert.equal(resolveFrameTimestamp(1033, { mediaTime: 0.533 }, clock), 0.533);
  // Some MediaStream drivers report constant 0; fallback to performance.now() / 1000
  const zeroClock = {};
  assert.equal(resolveFrameTimestamp(2000, { mediaTime: 0 }, zeroClock), 0);
  assert.equal(resolveFrameTimestamp(2033, { mediaTime: 0 }, zeroClock), 2.033);
});

test('buildKeyframePacket encodes binary header and payload bytes accurately', () => {
  const payload = new Uint8Array([0xff, 0xd8, 0xff, 0xd9]);
  const packet = buildKeyframePacket(3.5, payload);
  assert.equal(packet.byteLength, 20);
  const view = new DataView(packet.buffer);
  assert.equal(view.getUint8(0), PACKET_KEYFRAME);
  assert.equal(view.getFloat64(8, true), 3.5);
  assert.deepEqual([...packet.slice(16)], [0xff, 0xd8, 0xff, 0xd9]);
});

test('buildSkinRoiPacket computes exact lossless spatial RGB sums across forehead and cheeks', () => {
  const width = 640;
  const height = 480;
  const bbox = [100, 100, 300, 300];
  const rois = computeSkinRoiBoxes(bbox, width, height);
  assert.deepEqual(rois, [
    [150, 130, 250, 170], // 100 x 40 = 4000 forehead pixels
    [120, 200, 180, 244], // 60 x 44 = 2640 left cheek pixels
    [220, 200, 280, 244], // 60 x 44 = 2640 right cheek pixels
  ]);

  // Sub-buffer covering [120..280, 130..244] -> 160 x 114
  const ox = 120;
  const oy = 130;
  const cw = 160;
  const ch = 114;
  const rgba = new Uint8Array(cw * ch * 4);
  for (let i = 0; i < cw * ch; i++) {
    rgba[i * 4] = 160;     // R
    rgba[i * 4 + 1] = 130; // G
    rgba[i * 4 + 2] = 110; // B
    rgba[i * 4 + 3] = 255; // A
  }

  const packet = buildSkinRoiPacket(2.25, rgba, cw, ox, oy, rois, 7, 4);
  assert.ok(packet instanceof Uint8Array);
  const view = new DataView(packet.buffer);
  assert.equal(view.getUint8(0), PACKET_SKIN_ROI);
  assert.equal(view.getUint8(1), 4);
  assert.equal(view.getUint16(2, true), 48);
  assert.equal(view.getUint32(4, true), 7);
  assert.equal(view.getFloat64(8, true), 2.25);

  let sumR = 0;
  let sumG = 0;
  let sumB = 0;
  let totalCount = 0;
  for (let block = 0; block < 48; block++) {
    const base = 16 + block * 16;
    sumR += view.getFloat32(base, true);
    sumG += view.getFloat32(base + 4, true);
    sumB += view.getFloat32(base + 8, true);
    totalCount += view.getFloat32(base + 12, true);
  }
  assert.equal(totalCount, 4000 + 2640 + 2640);
  assert.equal(sumR / totalCount, 160);
  assert.equal(sumG / totalCount, 130);
  assert.equal(sumB / totalCount, 110);
});

test('SessionRecords appends realtime attendance_recorded push events immediately without waiting for poll', async () => {
  const original = api.attendance;
  api.attendance = async () => [{ student_id: 'SV01', full_name: 'An', status: 'PRESENT' }];
  let changes = 0;
  const feed = new SessionRecords(() => { changes++; });
  try {
    await feed.select('42');
    assert.equal(feed.rows.length, 1);
    const before = changes;

    // Event for another session is ignored
    realtimeEvents.emit({
      type: 'attendance_recorded',
      session_id: 99,
      attendance: { student_id: 'SV99', full_name: 'Other', status: 'PRESENT' },
    });
    assert.equal(feed.rows.length, 1);

    // Event for active session appends row immediately
    realtimeEvents.emit({
      type: 'attendance_recorded',
      session_id: 42,
      attendance: { student_id: 'SV02', full_name: 'Bình', status: 'PRESENT', similarity: 0.91 },
    });
    assert.equal(feed.rows.length, 2);
    assert.equal(feed.rows[1].student_id, 'SV02');
    assert.ok(changes > before);
  } finally {
    feed.destroy();
    api.attendance = original;
  }
});

test('sessionScheduleState enforces Asia/Ho_Chi_Minh date, early open, late window and automatic expiry', () => {
  const session = { session_date: '2026-12-07', start_time: '18:00:00', end_time: '19:00:00' };
  const config = { timezone: 'Asia/Ho_Chi_Minh', early_open_minutes: 30, late_after_minutes: 15 };

  // 2026-12-07T17:10+07:00 = 10:10Z -> too early
  const early = sessionScheduleState(session, config, new Date('2026-12-07T10:10:00Z'));
  assert.equal(early.canOpen, false);
  assert.equal(early.expired, false);

  // 2026-12-07T17:40+07:00 = 10:40Z -> can open, on time
  const onTime = sessionScheduleState(session, config, new Date('2026-12-07T10:40:00Z'));
  assert.equal(onTime.canOpen, true);
  assert.equal(onTime.isLateWindow, false);

  // 2026-12-07T18:20+07:00 = 11:20Z -> can open, LATE window
  const late = sessionScheduleState(session, config, new Date('2026-12-07T11:20:00Z'));
  assert.equal(late.canOpen, true);
  assert.equal(late.isLateWindow, true);

  // 2026-12-07T19:00+07:00 = 12:00Z -> expired
  const ended = sessionScheduleState(session, config, new Date('2026-12-07T12:00:00Z'));
  assert.equal(ended.canOpen, false);
  assert.equal(ended.expired, true);

  assert.match(errorMessage('Session has already ended'), /quá giờ kết thúc/);
  assert.match(errorMessage('Session can only be opened on its scheduled date'), /đúng ngày học/);
  assert.match(errorMessage('Session can only be opened within 30 minutes before start time'), /30 phút/);
});
