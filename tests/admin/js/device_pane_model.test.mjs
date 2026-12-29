// The admin Devices page model (boards AdminDevices / AdminDeviceDetail) and its live figures (PAI-DEV-021 live view).
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  pickDevice, fmtBits, figureRows, sparkSlots, sparkCaption, uptimeFigures, shortDuration, appendLivePoint, liveLabel, utcIso,
} from '../../../src/pai/api/admin/static/js/device_pane_model.js';
import { barTone } from '../../../src/pai/api/admin/static/js/admin_quiet_model.js';

const devs = [{ id: 'a', status: 'offline' }, { id: 'b', status: 'online' }, { id: 'c', status: 'online', connected: true }];

test('the page shows the linked device, else the one open, else a connected one', () => {
  assert.equal(pickDevice(devs, { param: 'a' }), 'a');
  assert.equal(pickDevice(devs, { param: 'gone', selected: 'b' }), 'b');
  assert.equal(pickDevice(devs, {}), 'c');
  assert.equal(pickDevice([devs[0], devs[1]], {}), 'b');
  assert.equal(pickDevice([devs[0]], { selected: 'deleted' }), 'a');
  assert.equal(pickDevice([], {}), null);
});

test('meters use the board colours: accent, orange above 70 %, red above 85 %', () => {
  assert.equal(barTone(70), 'ok');
  assert.equal(barTone(78), 'warn');
  assert.equal(barTone(86), 'danger');
});

test('network speeds are written in bits like the board', () => {
  assert.equal(fmtBits(3.1e6 / 8), '3.1 Mbit/s');
  assert.equal(fmtBits(420e3 / 8), '420 kbit/s');
  assert.equal(fmtBits(null), '—');
});

const latest = {
  received_at: '2026-12-17T10:00:00Z', stale: false,
  network: { kind: 'ethernet', rx_bps: 3.1e6 / 8, tx_bps: 420e3 / 8, rtt_ms: 4.2 },
  battery: null, pai: { cpu_percent: 1.2, rss: 186 * 1024 * 1024, tasks_running: 1 },
  gpus: [{ name: 'RTX', util: 30, mem_total: 1024, mem_used: 512 }], thermal: 'moderate',
};

test('the rows under the meters: network, temperature and PAI itself, each with its own label', () => {
  assert.deepEqual(figureRows({ ...latest, cpu: { percent: 5 } }, { hasBattery: false }), [
    ['Network', 'ethernet · down 3.1 Mbit/s · up 420 kbit/s · 4 ms to PAI'],
    ['Battery', 'This device has no battery'],
    ['Temperature', 'moderate throttling'],
    ['PAI itself', 'CPU 1.2% · memory 186 MB · 1 task running'],
  ]);
  assert.deepEqual(figureRows(null), []);
});

test('a figure the device could not give says why', () => {
  const phone = new Map(figureRows({ cpu: { percent: null }, network: { kind: 'none' }, battery: { percent: 64 } }, { platform: 'android' }));
  assert.match(phone.get('CPU'), /Android does not let apps/);
  assert.equal(phone.get('Network'), 'not connected');
  assert.equal(phone.has('Battery'), false); // it has a meter
  const desktop = new Map(figureRows({ cpu: { percent: null }, network: { kind: 'unknown' } }, { platform: 'linux' }));
  assert.equal(desktop.get('CPU'), 'Not reported yet');
  assert.equal(desktop.get('Network'), 'Not reported');
  assert.equal(desktop.get('Battery'), 'Not reported');
});

test('24 slots over the range; an hour with no figures stays empty, never 0', () => {
  const since = '2026-12-16T10:00:00Z', until = '2026-12-17T10:00:00Z';
  const pts = [
    { bucket_start: '2026-12-16T10:05:00Z', cpu_avg: 10 }, { bucket_start: '2026-12-16T10:10:00Z', cpu_avg: 30 },
    { bucket_start: '2026-12-17T09:55:00Z', cpu_avg: 80 }, { bucket_start: '2026-12-15T00:00:00Z', cpu_avg: 99 },
    { bucket_start: '2026-12-16T12:00:00Z', cpu_avg: null },
  ];
  const s = sparkSlots(pts, { since, until });
  assert.equal(s.length, 24);
  assert.equal(s[0].value, 20);
  assert.equal(s[23].value, 80);
  assert.equal(s[2].value, null);
  assert.equal(s[2].pct, 0);
  assert.deepEqual(sparkSlots(pts, { since: until, until: since }), []);
  assert.equal(sparkCaption('24h'), 'CPU, 24 h ago');
});

test('history figures and durations in the board wording', () => {
  assert.deepEqual(uptimeFigures({ uptime_pct: 98.6, connections: 3, longest_offline_seconds: 1140 }, shortDuration),
    [['Uptime', '98.6%'], ['Connections', '3'], ['Longest offline', '19 min']]);
  assert.equal(shortDuration(6600), '1 h 50 min');
  assert.equal(shortDuration(7200), '2 h');
  assert.equal(shortDuration(3 * 86400), '3 days');
  assert.deepEqual(uptimeFigures(null, shortDuration), []);
});

test('a live sample joins the newest bucket (weighted) or starts a new one, without refetching', () => {
  const pts = [{ bucket_start: '2026-12-17T10:00:00.000Z', samples: 3, cpu_avg: 10, cpu_max: 12, mem_used_pct_avg: 50 }];
  const s = (at, cpu) => ({ received_at: at, cpu: { percent: cpu }, memory: { used_pct: 50 }, gpus: [], network: {}, pai: {} });
  const same = appendLivePoint(pts, s('2026-12-17T10:02:00Z', 30), 300);
  assert.equal(same.length, 1);
  assert.equal(same[0].cpu_avg, 15);
  assert.equal(same[0].cpu_max, 30);
  assert.equal(same[0].samples, 4);
  assert.equal(pts[0].cpu_avg, 10);                                          // the stored points are not changed
  assert.equal(appendLivePoint(same, s('2026-12-17T10:02:00Z', 90), 300), same);   // the same sample twice: nothing
  const next = appendLivePoint(same, s('2026-12-17T10:06:00Z', 40), 300);
  assert.equal(next.length, 2);
  assert.equal(next[1].bucket_start, '2026-12-17T10:05:00.000Z');
  assert.equal(next[1].cpu_avg, 40);
  assert.equal(appendLivePoint(pts, null), pts);
});

test('the live label and naive stored times', () => {
  assert.equal(liveLabel('paused', 1, () => 'x'), 'Paused');
  assert.equal(liveLabel('live', null, () => 'x'), 'Live · waiting for a heartbeat');
  assert.equal(liveLabel('live', 5, () => '12:00:05'), 'Live · updated 12:00:05');
  assert.equal(utcIso('2026-12-17T10:24:10.4'), '2026-12-17T10:24:10.4Z');
  assert.equal(utcIso('2026-12-17T10:24:10+00:00'), '2026-12-17T10:24:10+00:00');
  assert.equal(utcIso(null), null);
});
