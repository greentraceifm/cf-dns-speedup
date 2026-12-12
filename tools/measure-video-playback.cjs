'use strict';

const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const http = require('node:http');
const { once } = require('node:events');

// Same public object as --measure-video. These observations never grant eligibility.
const videoUrl = 'https://video.twimg.com/amplify_video/2110094814733651969/vid/avc1/1920x1080/Iw3FOQxVrNtU6UEJ.mp4';
const size = 2451219;
const digest = 'cb06e0a7090d6973e5e91dec1e46571a930c79132bf9c19e7fb12f2f286bd6f7';

function verifyReference(body) {
  if (body.length !== size || createHash('sha256').update(body).digest('hex') !== digest) {
    throw new Error('reference object changed');
  }
  return body;
}

function readReference() {
  const body = execFileSync(process.platform === 'win32' ? 'curl.exe' : 'curl', [
    '-qfsS', '--proto', '=https', '--connect-timeout', '8', '--max-time', '28',
    '--max-filesize', String(size), '-H', 'Accept-Encoding: identity', videoUrl,
  ], { maxBuffer: size + 1, timeout: 31000, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'] });
  return verifyReference(body);
}

async function withLoopback(body, run) {
  const server = http.createServer((req, res) => {
    if (req.method !== 'GET' || req.url !== '/control.mp4') {
      return res.writeHead(404).end();
    }
    const range = req.headers.range;
    const match = /^bytes=(\d+)-(\d*)$/.exec(range);
    const start = match ? Number(match[1]) : 0;
    const end = match?.[2] ? Math.min(Number(match[2]), body.length - 1) : body.length - 1;
    if ((range !== undefined && !match) || start > end) {
      return res.writeHead(416, { 'Content-Range': `bytes */${body.length}` }).end();
    }
    if (match) res.setHeader('Content-Range', `bytes ${start}-${end}/${body.length}`);
    res.writeHead(match ? 206 : 200, {
      'Accept-Ranges': 'bytes', 'Content-Type': 'video/mp4', 'Cache-Control': 'no-store',
      'Content-Length': end - start + 1,
    }).end(body.subarray(start, end + 1));
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  try {
    return await run(`http://127.0.0.1:${server.address().port}/control.mp4`);
  } finally {
    const closed = once(server, 'close');
    server.close();
    server.closeAllConnections();
    await closed;
  }
}

function playbackWaits(events, stopMs) {
  const waits = [];
  let playingMs = null;
  let start = null;
  for (const [event, ms] of events) {
    if (event === 'playing') {
      playingMs ??= ms;
      if (start !== null) waits.push({ start, duration: ms - start, resumed: true });
      start = null;
    } else if (event === 'waiting' && playingMs !== null) {
      start ??= ms;
    }
  }
  if (start !== null) waits.push({ start, duration: stopMs - start, resumed: false });
  return { playingMs, waits };
}

function observeRanges(cdp, url) {
  const requests = new Map();
  cdp.on('Network.requestWillBeSent', ({ requestId, request, timestamp }) => {
    if (request.url !== url) return;
    const range = request.headers.Range ?? request.headers.range;
    const offset = /^bytes=(\d+)-/.exec(range);
    requests.set(requestId, { timestamp, sample: {
      offset: offset ? Number(offset[1]) : null, received: 0, status: null,
    } });
  });
  cdp.on('Network.responseReceived', ({ requestId, response, timestamp }) => {
    const entry = requests.get(requestId);
    if (!entry || response.url !== url) return;
    const contentRange = response.headers['content-range'] ?? response.headers['Content-Range'];
    Object.assign(entry.sample, {
      status: response.status, protocol: response.protocol, diskCache: Boolean(response.fromDiskCache),
      reused: response.connectionReused, headersMs: Math.round((timestamp - entry.timestamp) * 1000),
      objectBytes: Number(/\/(\d+)$/.exec(contentRange)?.[1]) || null,
    });
  });
  cdp.on('Network.dataReceived', ({ requestId, dataLength }) => {
    const entry = requests.get(requestId);
    if (entry) entry.sample.received += dataLength;
  });
  return () => Array.from(requests.values(), entry => entry.sample);
}

async function play(browser, url) {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  try {
    const page = await context.newPage();
    const cdp = await context.newCDPSession(page);
    const ranges = observeRanges(cdp, url);
    await cdp.send('Network.enable');
    const started = new Date().toISOString();
    const { events, ...metrics } = await page.evaluate(src => new Promise(resolve => {
      const video = document.createElement('video');
      video.muted = true;
      document.body.append(video);
      const start = performance.now();
      const ms = () => Math.round(performance.now() - start);
      const events = [];
      let metadataMs = null;
      let firstFrameMs = null;
      video.requestVideoFrameCallback(() => { firstFrameMs = ms(); });
      video.onloadedmetadata = () => { metadataMs = ms(); };
      for (const event of ['playing', 'waiting', 'stalled']) {
        video.addEventListener(event, () => events.push([event, ms()]));
      }
      const timeout = setTimeout(() => finish('timeout'), 35000);
      function finish(result) {
        clearTimeout(timeout);
        const { totalVideoFrames, droppedVideoFrames } = video.getVideoPlaybackQuality();
        resolve({
          result, events, metadataMs, firstFrameMs, stopMs: ms(), playedSeconds: video.currentTime,
          frames: totalVideoFrames, dropped: droppedVideoFrames, errorCode: video.error?.code ?? null,
        });
        video.pause();
      }
      video.onended = () => finish('ended');
      video.onerror = () => finish('error');
      video.src = src;
      video.play().catch(() => finish('rejected'));
    }), url);
    return { started, ...metrics, ...playbackWaits(events, metrics.stopMs), events, requests: ranges() };
  } finally {
    await context.close();
  }
}

async function main() {
  if (process.argv.length !== 2) throw new Error('no arguments supported');
  const browser = await require('playwright').chromium.launch({ channel: 'chrome', headless: true });
  try {
    // Play over the normal network before fetching the separately hashed control.
    const remote = await play(browser, videoUrl);
    console.log(JSON.stringify({ path: 'default', ...remote }));
    const local = await withLoopback(readReference(), url => play(browser, url));
    console.log(JSON.stringify({ path: 'loopback', referenceSha256: digest, ...local }));
    if ([local, remote].some(p => p.result !== 'ended' || p.firstFrameMs === null ||
        !p.requests.length || p.requests.some(r => r.status !== 206 || r.objectBytes !== size || r.diskCache))) {
      process.exitCode = 2;
    }
  } finally {
    await browser.close();
  }
}

module.exports = { withLoopback, playbackWaits, observeRanges, verifyReference };
if (require.main === module) {
  main().catch(error => {
    console.error('Playback check failed:', error.code ?? error.message.split('\n')[0]);
    process.exitCode = 1;
  });
}
