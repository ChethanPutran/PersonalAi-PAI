import test from 'node:test';
import assert from 'node:assert/strict';
import { streamUrl, decodeOutput, parseFrame, inputFrame, resizeFrame, openErrorText } from '../../../src/pai/api/admin/static/js/terminal_client.js';

test('stream url uses wss on https, carries only a ticket and the size', () => {
  const u = streamUrl({ protocol: 'https:', host: 'pai.example' }, 'trm_ab', 'tk', 100, 30);
  assert.equal(u, 'wss://pai.example/api/v1/terminal/trm_ab/stream?ticket=tk&cols=100&rows=30');
  assert.ok(streamUrl({ protocol: 'http:', host: 'h:8000' }, 's', 't', 1, 1).startsWith('ws://h:8000/'));
  assert.ok(!u.includes('token'));
});

test('output stays bytes so split UTF-8 survives', () => {
  const euro = Buffer.from('€');                                   // 3 bytes
  const a = decodeOutput(euro.subarray(0, 2).toString('base64'));
  const b = decodeOutput(euro.subarray(2).toString('base64'));
  assert.equal(new TextDecoder().decode(new Uint8Array([...a, ...b])), '€');
});

test('frames are parsed strictly', () => {
  assert.deepEqual(parseFrame('{"type":"ready"}'), { type: 'ready' });
  assert.equal(parseFrame('nope'), null);
  assert.equal(parseFrame('{"type":"output","data":5}'), null);
  assert.equal(parseFrame('{"type":"bogus"}'), null);
  assert.deepEqual(parseFrame('{"type":"exit","code":3,"reason":"done"}'), { type: 'exit', code: 3, reason: 'done' });
  assert.equal(parseFrame('{"type":"exit"}').reason, 'The session ended.');
  assert.deepEqual([...parseFrame(`{"type":"output","data":"${Buffer.from('hi').toString('base64')}"}`).bytes], [104, 105]);
});

test('outgoing frames and error text', () => {
  assert.deepEqual(JSON.parse(inputFrame('ls\n')), { type: 'input', data: 'ls\n' });
  assert.deepEqual(JSON.parse(resizeFrame(80, 24)), { type: 'resize', cols: 80, rows: 24 });
  assert.match(openErrorText(429), /wrong passwords/);
  assert.equal(openErrorText(403, 'Wrong password.'), 'Wrong password.');
});
