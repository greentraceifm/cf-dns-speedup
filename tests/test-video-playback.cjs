'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { withLoopback, playbackWaits, observeRanges, verifyReference } = require('../tools/measure-video-playback.cjs');

test('startup buffering and stalled notifications do not count as playback waits', () => {
  assert.deepEqual(playbackWaits([['waiting', 1], ['stalled', 50]], 100), { playingMs: null, waits: [] });
  assert.deepEqual(playbackWaits([['waiting', 5], ['playing', 70], ['stalled', 85]], 100),
    { playingMs: 70, waits: [] });
});

test('retain resumed waits and a wait unfinished at timeout', () => {
  const events = [['playing', 0], ['waiting', 8], ['waiting', 9], ['playing', 12], ['waiting', 20]];
  assert.deepEqual(playbackWaits(events, 35000), { playingMs: 0, waits: [
    { start: 8, duration: 4, resumed: true }, { start: 20, duration: 34980, resumed: false },
  ] });
});

test('reject truncated and same-length substituted reference bytes', () => {
  for (const length of [100, 2451219]) {
    assert.throws(() => verifyReference(Buffer.alloc(length)), /object changed/);
  }
});

test('observe only the requested media and selected metrics', () => {
  const cdp = new EventEmitter();
  const read = observeRanges(cdp, 'target');
  for (const url of ['other', 'target']) {
    cdp.emit('Network.requestWillBeSent', { requestId: url, timestamp: 3,
      request: { url, headers: { range: 'bytes=123-', Cookie: 'ignored' } } });
    cdp.emit('Network.responseReceived', { requestId: url, timestamp: 3.25, response: {
      url, status: 206, protocol: 'h2', connectionReused: true,
      headers: { 'content-range': 'bytes 123-199/200', 'set-cookie': 'ignored' },
    } });
    cdp.emit('Network.dataReceived', { requestId: url, dataLength: 77 });
  }
  assert.deepEqual(read(), [{ offset: 123, status: 206, protocol: 'h2', reused: true,
    headersMs: 250, objectBytes: 200, received: 77, diskCache: false }]);
});

test('control serves only the fixed path, including Chrome byte ranges', async () => {
  await withLoopback(Buffer.from('abcdef'), async url => {
    assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/control\.mp4$/);
    assert.equal(await (await fetch(url)).text(), 'abcdef');
    assert.equal((await fetch(url + '?other')).status, 404);
    assert.equal((await fetch(url, { method: 'POST' })).status, 404);
    for (const [range, text] of [['2-4', 'cde'], ['0-', 'abcdef'], ['5-99', 'f']]) {
      const r = await fetch(url, { headers: { Range: `bytes=${range}` } });
      assert.equal(r.status, 206);
      assert.equal(r.headers.get('cache-control'), 'no-store');
      assert.equal(r.headers.get('content-range'), `bytes ${range[0]}-${Number(range[0]) + text.length - 1}/6`);
      assert.equal(await r.text(), text);
    }
    for (const range of ['bytes=6-', 'bytes=2-1', 'bytes=1-2,4-5', 'bad']) {
      const r = await fetch(url, { headers: { Range: range } });
      assert.equal(r.status, 416);
      assert.equal(r.headers.get('content-range'), 'bytes */6');
    }
  });
});

test('close control even if playback throws', async () => {
  let address;
  await assert.rejects(withLoopback(Buffer.from('x'), async url => {
    address = url;
    throw new Error('playback stopped');
  }), /playback stopped/);
  await assert.rejects(fetch(address), err => err.cause?.code === 'ECONNREFUSED');
});
