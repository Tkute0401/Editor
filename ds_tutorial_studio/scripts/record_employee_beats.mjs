import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn, execFileSync } from 'node:child_process';
import { chromium } from 'playwright-core';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const STUDIO_ROOT = path.resolve(__dirname, '..');
const REPO_ROOT = path.resolve(STUDIO_ROOT, '..');
const STORAGE_ROOT = process.env.VIDEO_EDITOR_STORAGE_ROOT || path.join(REPO_ROOT, '.video_editor_storage');
const EXE_EXT = process.platform === 'win32' ? '.exe' : '';
const DS_ROOT = process.env.DS_APP_DIR || path.resolve(REPO_ROOT, '..', 'ds');
const PORT = Number(process.env.DS_TUTORIAL_PORT || 3056);
const BASE_URL = process.env.DS_BASE_URL || `http://localhost:${PORT}`;

const CHROME_PATH =
  process.env.CHROME_PATH ||
  [
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  ].find((p) => fs.existsSync(p));

const FFMPEG_PATH =
  process.env.FFMPEG_PATH ||
  path.join(STORAGE_ROOT, 'tools_cache', 'bin', `ffmpeg${EXE_EXT}`);
const FFPROBE_PATH =
  process.env.FFPROBE_PATH ||
  path.join(STORAGE_ROOT, 'tools_cache', 'bin', `ffprobe${EXE_EXT}`);

const TMP_DIR = path.join(STUDIO_ROOT, '.tmp_beat_recordings');
const BEATS_DIR = path.join(STUDIO_ROOT, 'public', 'footage_beats');
const AUDIO_MANIFEST_PATH = path.join(STUDIO_ROOT, 'src', 'audio-manifest.json');
const FOOTAGE_MANIFEST_PATH = path.join(STUDIO_ROOT, 'src', 'footage-manifest.json');
const AUTH_STATE_PATH = path.join(TMP_DIR, 'riya_auth.json');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function getCurrentMonthKeyIST() {
  const ist = new Date(Date.now() + 5.5 * 60 * 60 * 1000);
  return `${ist.getUTCFullYear()}-${String(ist.getUTCMonth() + 1).padStart(2, '0')}`;
}

function getWeekdayInCurrentMonthIST(preferDay = 18) {
  const ist = new Date(Date.now() + 5.5 * 60 * 60 * 1000);
  const d = new Date(Date.UTC(ist.getUTCFullYear(), ist.getUTCMonth(), preferDay));
  if (d.getUTCDay() === 0) d.setUTCDate(preferDay + 1);
  return d.toISOString().slice(0, 10);
}

async function waitForServer(url, timeoutMs = 120000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url);
      if (res.ok) return;
    } catch {
      // booting
    }
    await sleep(700);
  }
  throw new Error(`Server timeout at ${url}`);
}

function killProcessTree(proc) {
  if (!proc?.pid) return;
  try {
    execFileSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { stdio: 'ignore' });
  } catch {
    // ignore
  }
}

async function startIsolatedServer() {
  console.log(`[server] Starting isolated InMemoryDB ds server on port ${PORT}...`);
  const child = spawn('cmd.exe', ['/c', 'npx', 'next', 'dev', '-p', String(PORT)], {
    cwd: DS_ROOT,
    env: { ...process.env, DATABASE_URL: ' ', PORT: String(PORT) },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  await waitForServer(BASE_URL);
  await fetch(BASE_URL).catch(() => null);
  console.log(`[server] Isolated server ready at ${BASE_URL}`);
  return child;
}

class ApiClient {
  constructor(baseUrl) {
    this.baseUrl = baseUrl;
    this.cookie = '';
  }
  async request(method, route, body) {
    const headers = { 'Content-Type': 'application/json' };
    if (this.cookie) headers.Cookie = this.cookie;
    const res = await fetch(`${this.baseUrl}${route}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const sc = res.headers.get('set-cookie');
    if (sc) this.cookie = sc.split(';')[0];
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(`${method} ${route} -> ${res.status}: ${data.error || ''}`);
    return data;
  }
}

async function seedDemoData() {
  const adminApi = new ApiClient(BASE_URL);
  await adminApi.request('POST', '/api/auth/login', { email: 'tanmay@firm.com', password: 'password123' });

  const users = (await adminApi.request('GET', '/api/users')).users || [];
  const ensureUser = async (payload) => {
    const hit = users.find((u) => u.email.toLowerCase() === payload.email.toLowerCase());
    if (hit) return hit;
    return (await adminApi.request('POST', '/api/users', payload)).user;
  };

  await ensureUser({
    name: 'Meera Patel',
    email: 'meera@firm.com',
    role: 'MANAGER',
    designation: 'Creative Lead · Motion & Reels',
    password: 'password123',
    phone: '+919820011223',
  });
  const riya = await ensureUser({
    name: 'Riya Sharma',
    email: 'riya@firm.com',
    role: 'EMPLOYEE',
    designation: 'Senior Video Editor',
    password: 'password123',
    phone: '+919820044556',
  });

  await adminApi.request('PUT', '/api/attendance/office', {
    label: 'Digital Supremacy HQ',
    lat: 19.076,
    lng: 72.8777,
    radius_m: 500,
  });

  const currentMonth = getCurrentMonthKeyIST();
  const todayIST = new Date(Date.now() + 5.5 * 60 * 60 * 1000).toISOString().slice(0, 10);

  await adminApi.request('POST', '/api/clients', {
    client_name: 'Arthenic',
    month: currentMonth,
    target_reels: 15,
    completed_reels: 6,
    target_graphics: 15,
    completed_graphics: 5,
    notes: 'Priority luxury skincare retainer — high-hook reels + carousel posts',
  });

  const mgrApi = new ApiClient(BASE_URL);
  await mgrApi.request('POST', '/api/auth/login', { email: 'meera@firm.com', password: 'password123' });
  await mgrApi.request('POST', '/api/tasks', {
    title: 'Shoot Arthenic Festive Teaser B-Roll',
    due_date: todayIST,
    is_urgent: true,
    assignee_id: riya.id,
    client_name: 'Arthenic',
    deliverable_type: 'REEL',
    deliverable_stage: 'PRE_PRODUCTION',
    category: 'Reel',
  });
}

async function attachCursor(page) {
  await page.addInitScript(() => {
    window.addEventListener('DOMContentLoaded', () => {
      if (document.getElementById('ds-tutorial-cursor')) return;
      const style = document.createElement('style');
      style.textContent = `
        #ds-tutorial-cursor {
          position: fixed;
          width: 24px;
          height: 24px;
          border-radius: 999px;
          border: 2.5px solid #00f0ff;
          background: rgba(0, 240, 255, 0.22);
          box-shadow: 0 0 18px rgba(0, 240, 255, 0.7);
          pointer-events: none;
          z-index: 2147483647;
          transform: translate(-50%, -50%) scale(1);
          transition: transform 0.14s ease;
          left: -100px;
          top: -100px;
        }
        #ds-tutorial-cursor.clicking {
          transform: translate(-50%, -50%) scale(0.72);
          background: rgba(255, 196, 0, 0.45);
          border-color: #ffc400;
        }
      `;
      document.head.appendChild(style);
      const dot = document.createElement('div');
      dot.id = 'ds-tutorial-cursor';
      document.body.appendChild(dot);
      document.addEventListener('mousemove', (e) => {
        dot.style.left = `${e.clientX}px`;
        dot.style.top = `${e.clientY}px`;
      }, true);
      document.addEventListener('mousedown', () => {
        dot.classList.add('clicking');
        setTimeout(() => dot.classList.remove('clicking'), 240);
      }, true);
    });
  });
}

async function hoverMove(page, locator) {
  await locator.waitFor({ state: 'visible', timeout: 20000 });
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 14 });
    await sleep(220);
  }
}

async function smoothClick(page, locator, pauseAfter = 600) {
  await hoverMove(page, locator);
  await locator.click();
  await sleep(pauseAfter);
}

async function smoothType(page, locator, text, pauseAfter = 450) {
  await hoverMove(page, locator);
  await locator.click();
  await locator.fill('');
  await locator.type(text, { delay: 36 });
  await sleep(pauseAfter);
}

function transcodeBeat(webmPath, mp4Path, targetSec) {
  execFileSync(
    FFMPEG_PATH,
    [
      '-y',
      '-i',
      webmPath,
      '-vf',
      `scale=1920:1080:flags=lanczos,tpad=stop_mode=clone:stop_duration=3,fps=30`,
      '-t',
      targetSec.toFixed(2),
      '-c:v',
      'libx264',
      '-preset',
      'fast',
      '-crf',
      '18',
      '-g',
      '1',
      '-bf',
      '0',
      '-pix_fmt',
      'yuv420p',
      '-movflags',
      '+faststart',
      mp4Path,
    ],
    { stdio: 'pipe' }
  );

  const probe = JSON.parse(
    execFileSync(
      FFPROBE_PATH,
      ['-v', 'quiet', '-print_format', 'json', '-show_format', mp4Path],
      { encoding: 'utf8' }
    )
  );
  const dur = Number(probe.format?.duration || targetSec);
  return {
    durationSec: Number(dur.toFixed(2)),
    durationInFrames: Math.max(30, Math.round(dur * 30)),
  };
}

async function main() {
  const audioList = JSON.parse(fs.readFileSync(AUDIO_MANIFEST_PATH, 'utf8'));
  const audioById = new Map(audioList.map((a) => [a.id, a]));

  fs.rmSync(TMP_DIR, { recursive: true, force: true });
  fs.mkdirSync(TMP_DIR, { recursive: true });
  fs.mkdirSync(BEATS_DIR, { recursive: true });

  const serverProc = await startIsolatedServer();
  let browser;
  const recordedBeats = [];

  try {
    await seedDemoData();
    browser = await chromium.launch({
      executablePath: CHROME_PATH,
      headless: true,
      args: ['--no-sandbox', '--disable-dev-shm-usage'],
    });

    const recordBeat = async (id, { useAuth = true, geo = { latitude: 19.076, longitude: 72.8777 }, navigate = true }, fn) => {
      const audioEntry = audioById.get(id);
      const targetSec = audioEntry ? audioEntry.durationSec + 0.65 : 8.0;
      const beatTmp = path.join(TMP_DIR, id);
      fs.mkdirSync(beatTmp, { recursive: true });

      console.log(`[beat] Recording ${id} (target=${targetSec.toFixed(2)}s)...`);
      const context = await browser.newContext({
        viewport: { width: 1920, height: 1080 },
        deviceScaleFactor: 1,
        permissions: ['geolocation'],
        geolocation: geo,
        storageState: useAuth && fs.existsSync(AUTH_STATE_PATH) ? AUTH_STATE_PATH : undefined,
        recordVideo: { dir: beatTmp, size: { width: 1920, height: 1080 } },
      });
      const page = await context.newPage();
      await attachCursor(page);

      const startedAt = Date.now();
      let videoPath;
      try {
        if (navigate) {
          await page.goto(BASE_URL, { waitUntil: 'networkidle' });
          await sleep(500);
        }
        await fn(page, context, startedAt, targetSec * 1000);
        const remaining = targetSec * 1000 - (Date.now() - startedAt);
        if (remaining > 200) {
          await sleep(remaining);
        }
      } finally {
        const vid = page.video();
        await context.close();
        videoPath = await vid.path();
      }

      const outMp4 = path.join(BEATS_DIR, `${id}.mp4`);
      const stats = transcodeBeat(videoPath, outMp4, targetSec);
      console.log(`[beat] Saved ${id}.mp4 (${stats.durationSec}s / ${stats.durationInFrames}f)`);
      recordedBeats.push({ id, file: `footage_beats/${id}.mp4`, ...stats });
    };

    // 01a: Login screen -> sign in -> save cookie storageState
    await recordBeat('01a_login', { useAuth: false }, async (page, context) => {
      await smoothType(page, page.locator('#login-email'), 'riya@firm.com', 500);
      await smoothType(page, page.locator('#login-password'), 'password123', 400);
      const eyeBtn = page.locator('button[title="Show password"]').first();
      if (await eyeBtn.isVisible().catch(() => false)) {
        await smoothClick(page, eyeBtn, 700);
      }
      await smoothClick(page, page.locator('button[type="submit"]'), 1800);
      await page.getByText('My Tasks').first().waitFor({ state: 'visible', timeout: 20000 });
      await context.storageState({ path: AUTH_STATE_PATH });
    });

    // 01b: Navbar modules, 4 themes, streak, sound, notifications, Settings & Profile
    await recordBeat('01b_themes_settings', {}, async (page) => {
      for (const theme of ['LILAC', 'VICTORIAN', 'GOTHIC', 'DIGITAL']) {
        await smoothClick(page, page.locator('button', { hasText: theme }).first(), 950);
      }
      await smoothClick(page, page.locator('button[title*="Sounds"]').first(), 700);
      await smoothClick(page, page.locator('button[title*="Sounds"]').first(), 600);
      await smoothClick(page, page.locator('button', { hasText: 'RS' }).first(), 750);
      await smoothClick(page, page.locator('button', { hasText: 'Settings & Profile' }).first(), 1500);
    });

    // 02a: Attendance POS rules spotlight (Office vs WFH toggle hover before Check-In)
    await recordBeat('02a_attendance_rules', {}, async (page) => {
      await hoverMove(page, page.locator('button', { hasText: 'Office' }).first());
      await sleep(1200);
      await smoothClick(page, page.locator('button', { hasText: 'WFH' }).first(), 1600);
      await smoothClick(page, page.locator('button', { hasText: 'Office' }).first(), 1600);
      await hoverMove(page, page.locator('button', { hasText: 'Check In (Office)' }).first());
    });

    // 02b: Outside 500m Geofence Check-In modal
    await recordBeat('02b_geofence_modal', { geo: { latitude: 19.091, longitude: 72.891 } }, async (page) => {
      await smoothClick(page, page.locator('button', { hasText: 'Check In (Office)' }).first(), 1500);
      const geoInput = page.locator('textarea[placeholder*="On-site client shoot"]').first();
      await smoothType(page, geoInput, 'On-site client shoot at Bandra studio', 1400);
      await smoothClick(page, page.locator('button', { hasText: 'Confirm Check-In' }).first(), 1400);
    });

    // 02c: Location Mismatch Check-Out (>500m from Check-In) + Yesterday unclosed lock explanation
    await recordBeat('02c_checkout_mismatch', { geo: { latitude: 19.122, longitude: 72.848 } }, async (page) => {
      await smoothClick(page, page.locator('button', { hasText: 'Check Out' }).first(), 1500);
      await smoothClick(page, page.locator('button', { hasText: 'Work From Home' }).first(), 1000);
      const mismatchInput = page.locator('textarea[placeholder*="Travelled to client shoot"]').first();
      await smoothType(page, mismatchInput, 'Returned home after shoot wrap for evening edits', 1500);
      await smoothClick(page, page.locator('button', { hasText: 'Confirm Check-Out' }).first(), 1400);
    });

    // 02d: Personal Monthly Attendance History
    await recordBeat('02d_my_history', {}, async (page) => {
      await smoothClick(page, page.locator('button[title="View my monthly attendance history"]').first(), 2200);
    });

    // 03a: Quick Task Bar + P0 Urgent + Client Sync (Arthenic -> Reel / Production / Qty)
    await recordBeat('03a_create_sync', {}, async (page) => {
      const quickInput = page.locator('input[placeholder*="What needs to be shipped"]').first();
      await smoothType(page, quickInput, 'Edit Arthenic Glow Serum Reel v1', 700);
      await smoothClick(page, page.locator('button[title="Toggle P0 Urgent Flag"]').first(), 800);
      const clientSelect = page.locator('form select').first();
      await hoverMove(page, clientSelect);
      await clientSelect.selectOption('Arthenic');
      await sleep(1800);
      await smoothClick(page, page.locator('button', { hasText: 'Create Deliverable' }).first(), 1800);
    });

    // 03b: Start task, Attach Asset link, and Blocker Modal workflow
    await recordBeat('03b_start_asset_blocker', {}, async (page) => {
      await smoothClick(page, page.locator('button', { hasText: 'Start' }).first(), 1100);
      const attachBtn = page.locator('button', { hasText: 'Attach Asset' }).first();
      if (await attachBtn.isVisible().catch(() => false)) {
        await smoothClick(page, attachBtn, 600);
        const urlBox = page.locator('input[placeholder*="Paste Google Drive"]').first();
        await smoothType(page, urlBox, 'https://drive.google.com/file/d/arthenic-v1', 500);
        await smoothClick(page, page.locator('button', { hasText: 'Save' }).first(), 900);
      }
      await smoothClick(page, page.locator('button', { hasText: 'Blocked?' }).first(), 900);
      const blockerReason = page.locator('input[placeholder*="Brand guidelines"]').first();
      await smoothType(page, blockerReason, 'Waiting for updated brand color palette', 900);
      await smoothClick(page, page.locator('button', { hasText: 'Confirm Blocker' }).first(), 1200);
      const resolveBtn = page.locator('button', { hasText: 'Resolve Blocker' }).first();
      await resolveBtn.waitFor({ state: 'visible', timeout: 10000 });
      const nudgeBtn = page.locator('button', { hasText: 'Nudge' }).first();
      if (await nudgeBtn.isVisible().catch(() => false)) {
        await smoothClick(page, nudgeBtn, 700);
      }
      await smoothClick(page, resolveBtn, 1200);
    });

    // 03c: Submit for Review -> Pick Assigned Manager -> Send to Review
    await recordBeat('03c_submit_review', {}, async (page) => {
      const resolveFallback = page.locator('button', { hasText: 'Resolve Blocker' }).first();
      if (await resolveFallback.isVisible().catch(() => false)) {
        await smoothClick(page, resolveFallback, 800);
      }
      const startFallback = page.locator('button', { hasText: 'Start' }).first();
      if (!(await page.locator('button', { hasText: 'Submit for Review' }).first().isVisible().catch(() => false)) && (await startFallback.isVisible().catch(() => false))) {
        await smoothClick(page, startFallback, 800);
      }
      await smoothClick(page, page.locator('button', { hasText: 'Submit for Review' }).first(), 1400);
      await hoverMove(page, page.locator('form select').first());
      await sleep(900);
      const linkInput = page.locator('input[placeholder*="https://drive.google.com"]').first();
      await smoothType(page, linkInput, 'https://drive.google.com/file/d/arthenic-teaser-v1', 900);
      await smoothClick(page, page.locator('button', { hasText: 'Send to Review' }).first(), 1800);
    });

    // 04a: Client Deliverables Pipeline Sync (Advance card -> Production)
    await recordBeat('04a_client_pipeline', {}, async (page) => {
      await smoothClick(page, page.locator('button', { hasText: 'Client Deliverables' }).first(), 2000);
      const toProd = page.locator('button', { hasText: '➔ Production' }).first();
      if (await toProd.isVisible().catch(() => false)) {
        await smoothClick(page, toProd, 1800);
      }
    });

    // 04b: Leave Applications & Working Days Formula + Apply for Leave
    await recordBeat('04b_leave_math', {}, async (page) => {
      await smoothClick(page, page.locator('button', { hasText: 'Leave Applications' }).first(), 2500);
      await smoothClick(page, page.locator('button', { hasText: 'Apply for Leave' }).first(), 1400);
      const leaveDate = getWeekdayInCurrentMonthIST(18);
      const dates = page.locator('form input[type="date"]');
      await dates.nth(0).fill(leaveDate);
      await dates.nth(1).fill(leaveDate);
      await sleep(900);
      await smoothType(page, page.locator('textarea[placeholder*="Enter reason for leave request"]').first(), 'Dental appointment and recovery rest', 900);
      await smoothClick(page, page.locator('button', { hasText: 'Submit Leave Request' }).first(), 1800);
    });

    // Merge into footage-manifest.json preserving existing Manager/Admin clips (05..08)
    const existing = fs.existsSync(FOOTAGE_MANIFEST_PATH)
      ? JSON.parse(fs.readFileSync(FOOTAGE_MANIFEST_PATH, 'utf8'))
      : [];
    const nonEmployee = existing.filter((e) => /^0[5-8]_/.test(e.id));
    const merged = [...recordedBeats, ...nonEmployee];
    fs.writeFileSync(FOOTAGE_MANIFEST_PATH, JSON.stringify(merged, null, 2));
    console.log(`[done] Recorded ${recordedBeats.length} Employee beat clips -> ${FOOTAGE_MANIFEST_PATH}`);
  } finally {
    if (browser) await browser.close();
    killProcessTree(serverProc);
  }
}

main().catch((err) => {
  console.error('[fatal]', err);
  process.exit(1);
});
