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
const PORT = Number(process.env.DS_TUTORIAL_PORT || 3055);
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

const TMP_DIR = path.join(STUDIO_ROOT, '.tmp_recordings');
const FOOTAGE_DIR = path.join(STUDIO_ROOT, 'public', 'footage');
const MANIFEST_PATH = path.join(STUDIO_ROOT, 'src', 'footage-manifest.json');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function ensureCleanDir(dir) {
  fs.mkdirSync(dir, { recursive: true });
}

function getCurrentMonthKeyIST() {
  const now = new Date();
  const ist = new Date(now.getTime() + 5.5 * 60 * 60 * 1000);
  const y = ist.getUTCFullYear();
  const m = String(ist.getUTCMonth() + 1).padStart(2, '0');
  return `${y}-${m}`;
}

function getWeekdayInCurrentMonthIST(preferDay = 15) {
  const now = new Date();
  const ist = new Date(now.getTime() + 5.5 * 60 * 60 * 1000);
  const y = ist.getUTCFullYear();
  const m = ist.getUTCMonth();
  const d = new Date(Date.UTC(y, m, preferDay));
  if (d.getUTCDay() === 0) {
    d.setUTCDate(preferDay + 1);
  }
  return d.toISOString().slice(0, 10);
}

async function waitForServer(url, timeoutMs = 90000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url);
      if (res.ok) return;
    } catch {
      // server still booting
    }
    await sleep(800);
  }
  throw new Error(`Timed out waiting for ds server at ${url}`);
}

function killProcessTree(proc) {
  if (!proc || !proc.pid) return;
  try {
    if (process.platform === 'win32') {
      execFileSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { stdio: 'ignore' });
    } else {
      proc.kill('SIGTERM');
    }
  } catch {
    // ignore already exited
  }
}

async function startIsolatedServer() {
  if (process.env.DS_BASE_URL) {
    console.log(`[server] Using external DS_BASE_URL=${BASE_URL}`);
    await waitForServer(BASE_URL);
    return null;
  }

  console.log(`[server] Starting isolated InMemoryDB ds server on port ${PORT}...`);
  const env = {
    ...process.env,
    // Deliberate single space overrides .env.local so src/lib/db.ts selects InMemoryDB and never touches Neon.
    DATABASE_URL: ' ',
    PORT: String(PORT),
  };

  const child = spawn(
    process.platform === 'win32' ? 'cmd.exe' : 'npx',
    process.platform === 'win32'
      ? ['/c', 'npx', 'next', 'dev', '-p', String(PORT)]
      : ['next', 'dev', '-p', String(PORT)],
    {
      cwd: DS_ROOT,
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
    }
  );

  child.stdout.on('data', (chunk) => {
    const line = chunk.toString().trim();
    if (line.includes('Ready in') || line.includes('Error')) {
      console.log(`[ds] ${line}`);
    }
  });
  child.stderr.on('data', (chunk) => {
    const line = chunk.toString().trim();
    if (line && !line.includes('ExperimentalWarning')) {
      console.error(`[ds:err] ${line}`);
    }
  });

  await waitForServer(BASE_URL, 120000);
  // Pre-compile root page before recording begins so Scene 01 opens cleanly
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

    const setCookie = res.headers.get('set-cookie');
    if (setCookie) {
      this.cookie = setCookie.split(';')[0];
    }

    const text = await res.text();
    let json = {};
    try {
      json = text ? JSON.parse(text) : {};
    } catch {
      json = { raw: text };
    }
    if (!res.ok) {
      throw new Error(`${method} ${route} -> ${res.status}: ${json.error || text}`);
    }
    return json;
  }

  async login(email, password) {
    return this.request('POST', '/api/auth/login', { email, password });
  }
}

async function seedDemoData() {
  console.log('[seed] Seeding isolated demo users, office GPS, clients, and tasks...');
  const adminApi = new ApiClient(BASE_URL);
  await adminApi.login('tanmay@firm.com', 'password123');

  const existingUsers = (await adminApi.request('GET', '/api/users')).users || [];
  const findOrCreateUser = async (payload) => {
    const hit = existingUsers.find((u) => u.email.toLowerCase() === payload.email.toLowerCase());
    if (hit) return hit;
    const created = await adminApi.request('POST', '/api/users', payload);
    return created.user;
  };

  const meera = await findOrCreateUser({
    name: 'Meera Patel',
    email: 'meera@firm.com',
    role: 'MANAGER',
    designation: 'Creative Lead · Motion & Reels',
    password: 'password123',
    phone: '+919820011223',
  });

  const riya = await findOrCreateUser({
    name: 'Riya Sharma',
    email: 'riya@firm.com',
    role: 'EMPLOYEE',
    designation: 'Senior Video Editor',
    password: 'password123',
    phone: '+919820044556',
  });

  const arjun = await findOrCreateUser({
    name: 'Arjun Verma',
    email: 'arjun@firm.com',
    role: 'EMPLOYEE',
    designation: 'Brand Designer',
    password: 'password123',
    phone: '+919820077889',
  });

  // Configure Office GPS HQ (Mumbai Bandra Kurla / studio coordinates)
  await adminApi.request('PUT', '/api/attendance/office', {
    label: 'Digital Supremacy HQ',
    lat: 19.076,
    lng: 72.8777,
    radius_m: 500,
  });

  const currentMonth = getCurrentMonthKeyIST();
  const todayIST = new Date(Date.now() + 5.5 * 60 * 60 * 1000).toISOString().slice(0, 10);

  // Create retainer clients
  const { clients = [] } = await adminApi.request('GET', `/api/clients?month=${currentMonth}`);
  if (!clients.find((c) => c.client_name === 'Arthenic')) {
    await adminApi.request('POST', '/api/clients', {
      client_name: 'Arthenic',
      month: currentMonth,
      target_reels: 15,
      completed_reels: 6,
      target_graphics: 15,
      completed_graphics: 5,
      notes: 'Priority luxury skincare retainer — high-hook reels + carousel posts',
    });
  }
  if (!clients.find((c) => c.client_name === 'Styling Spacio')) {
    await adminApi.request('POST', '/api/clients', {
      client_name: 'Styling Spacio',
      month: currentMonth,
      target_reels: 10,
      completed_reels: 4,
      target_graphics: 4,
      completed_graphics: 2,
      notes: 'Architectural interior showcase reels',
    });
  }

  // Create realistic initial tasks
  await adminApi.request('POST', '/api/tasks', {
    title: 'Q4 Retainer Margin Review (Admin Strategy)',
    due_date: todayIST,
    is_urgent: true,
    assignee_id: 'u-admin-tanmay',
    category: 'Operations',
  });

  const managerApi = new ApiClient(BASE_URL);
  await managerApi.login('meera@firm.com', 'password123');
  await managerApi.request('POST', '/api/tasks', {
    title: 'Shoot Arthenic Festive Teaser B-Roll',
    due_date: todayIST,
    is_urgent: true,
    assignee_id: riya.id,
    client_name: 'Arthenic',
    deliverable_type: 'REEL',
    deliverable_stage: 'PRE_PRODUCTION',
    category: 'Reel',
  });
  await managerApi.request('POST', '/api/tasks', {
    title: 'Design Styling Spacio Carousel Grid',
    due_date: todayIST,
    is_urgent: false,
    assignee_id: arjun.id,
    client_name: 'Styling Spacio',
    deliverable_type: 'GRAPHIC',
    deliverable_stage: 'PRODUCTION',
    category: 'Design',
  });

  console.log('[seed] Seeded HQ GPS, Meera (Manager), Riya & Arjun (Employees), Arthenic & Styling Spacio.');
  return { meera, riya, arjun, currentMonth, todayIST };
}

async function attachTutorialCursor(page) {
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
          transition: transform 0.14s ease, opacity 0.15s ease;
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

      document.addEventListener(
        'mousemove',
        (e) => {
          dot.style.left = `${e.clientX}px`;
          dot.style.top = `${e.clientY}px`;
        },
        true
      );
      document.addEventListener(
        'mousedown',
        () => {
          dot.classList.add('clicking');
          setTimeout(() => dot.classList.remove('clicking'), 240);
        },
        true
      );
    });
  });
}

async function smoothClick(page, locator, pauseAfter = 850) {
  await locator.waitFor({ state: 'visible', timeout: 25000 });
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 14 });
    await sleep(180);
  }
  await locator.click();
  await sleep(pauseAfter);
}

async function smoothType(page, locator, text, pauseAfter = 550) {
  await locator.waitFor({ state: 'visible', timeout: 25000 });
  const box = await locator.boundingBox();
  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 10 });
  }
  await locator.click();
  await locator.fill('');
  await locator.type(text, { delay: 32 });
  await sleep(pauseAfter);
}

async function uiLogin(page, email, password = 'password123') {
  await page.goto(BASE_URL, { waitUntil: 'networkidle' });
  await sleep(700);
  await smoothType(page, page.locator('#login-email'), email, 300);
  await smoothType(page, page.locator('#login-password'), password, 300);
  await smoothClick(page, page.locator('button[type="submit"]'), 1600);
  await page.getByText('My Tasks').first().waitFor({ state: 'visible', timeout: 15000 });
  await sleep(700);
}

function transcodeWebmToMp4(webmPath, mp4Path) {
  execFileSync(
    FFMPEG_PATH,
    [
      '-y',
      '-i',
      webmPath,
      '-vf',
      'scale=1920:1080:flags=lanczos',
      '-c:v',
      'libx264',
      '-preset',
      'medium',
      '-crf',
      '18',
      '-pix_fmt',
      'yuv420p',
      '-r',
      '30',
      '-movflags',
      '+faststart',
      mp4Path,
    ],
    { stdio: 'pipe' }
  );

  const probeJson = execFileSync(
    FFPROBE_PATH,
    ['-v', 'quiet', '-print_format', 'json', '-show_format', '-show_streams', mp4Path],
    { encoding: 'utf8' }
  );
  const parsed = JSON.parse(probeJson);
  const durationSec = Number(parsed.format?.duration || 10);
  return {
    durationSec: Number(durationSec.toFixed(2)),
    durationInFrames: Math.max(30, Math.round(durationSec * 30)),
  };
}

async function recordScene(browser, name, geoCoords, fn) {
  console.log(`[record] Capturing scene "${name}"...`);
  const sceneTmp = path.join(TMP_DIR, name);
  fs.rmSync(sceneTmp, { recursive: true, force: true });
  ensureCleanDir(sceneTmp);

  const context = await browser.newContext({
    viewport: { width: 1920, height: 1080 },
    deviceScaleFactor: 1,
    permissions: ['geolocation'],
    geolocation: geoCoords || { latitude: 19.076, longitude: 72.8777 },
    recordVideo: {
      dir: sceneTmp,
      size: { width: 1920, height: 1080 },
    },
  });

  const page = await context.newPage();
  await attachTutorialCursor(page);

  let videoPath;
  try {
    await fn(page, context);
    await sleep(900);
  } finally {
    const vid = page.video();
    await context.close();
    videoPath = await vid.path();
  }

  const outMp4 = path.join(FOOTAGE_DIR, `${name}.mp4`);
  const stats = transcodeWebmToMp4(videoPath, outMp4);
  console.log(`[record] Saved ${name}.mp4 (${stats.durationSec}s / ${stats.durationInFrames} frames)`);
  return {
    id: name,
    file: `footage/${name}.mp4`,
    ...stats,
  };
}

async function main() {
  if (!CHROME_PATH || !fs.existsSync(CHROME_PATH)) {
    throw new Error(`Chrome/Edge binary not found at ${CHROME_PATH}`);
  }
  if (!fs.existsSync(FFMPEG_PATH)) {
    throw new Error(`ffmpeg binary not found at ${FFMPEG_PATH}`);
  }

  ensureCleanDir(TMP_DIR);
  ensureCleanDir(FOOTAGE_DIR);

  const serverProc = await startIsolatedServer();
  let browser;
  const manifest = [];

  try {
    const seed = await seedDemoData();

    browser = await chromium.launch({
      executablePath: CHROME_PATH,
      headless: true,
      args: ['--no-sandbox', '--disable-dev-shm-usage'],
    });

    // SCENE 01: Login & 4 Theme Skins (Employee: Riya)
    manifest.push(
      await recordScene(browser, '01_login_themes', { latitude: 19.076, longitude: 72.8777 }, async (page) => {
        await uiLogin(page, 'riya@firm.com');
        await smoothClick(page, page.locator('button', { hasText: 'LILAC' }).first(), 900);
        await smoothClick(page, page.locator('button', { hasText: 'VICTORIAN' }).first(), 900);
        await smoothClick(page, page.locator('button', { hasText: 'GOTHIC' }).first(), 900);
        await smoothClick(page, page.locator('button', { hasText: 'DIGITAL' }).first(), 1000);
      })
    );

    // SCENE 02: Attendance POS — Outside 500m Geofence Check-In + >500m Location Mismatch Check-Out + History
    manifest.push(
      await recordScene(browser, '02_employee_attendance', { latitude: 19.091, longitude: 72.891 }, async (page, context) => {
        await uiLogin(page, 'riya@firm.com');
        // Click Check In (Office) while GPS is ~1.9 km outside HQ -> triggers Outside Office Geofence modal
        await smoothClick(page, page.locator('button', { hasText: 'Check In (Office)' }).first(), 1000);
        const geoInput = page.locator('textarea[placeholder*="On-site client shoot"]').first();
        await smoothType(page, geoInput, 'On-site client shoot at Bandra studio', 500);
        await smoothClick(page, page.locator('button', { hasText: 'Confirm Check-In' }).first(), 1300);

        // Move GPS to Riya's home (>3km away) before Check Out -> triggers Location Mismatch modal
        await context.setGeolocation({ latitude: 19.122, longitude: 72.848 });
        await smoothClick(page, page.locator('button', { hasText: 'Check Out' }).first(), 1000);
        await smoothClick(page, page.locator('button', { hasText: 'Work From Home' }).first(), 500);
        const mismatchInput = page.locator('textarea[placeholder*="Travelled to client shoot"]').first();
        await smoothType(page, mismatchInput, 'Returned home after shoot wrap for evening edits', 500);
        await smoothClick(page, page.locator('button', { hasText: 'Confirm Check-Out' }).first(), 1300);

        // Open Personal Monthly History
        await smoothClick(page, page.locator('button[title="View my monthly attendance history"]').first(), 1600);
      })
    );

    // SCENE 03: Employee Tasks — Create Client-Linked Task, Start, Submit for Review with Link
    manifest.push(
      await recordScene(browser, '03_employee_tasks', { latitude: 19.076, longitude: 72.8777 }, async (page) => {
        await uiLogin(page, 'riya@firm.com');
        const quickInput = page.locator('input[placeholder*="What needs to be shipped"]').first();
        await smoothType(page, quickInput, 'Edit Arthenic Glow Serum Reel v1', 400);

        // Pick client Arthenic
        const clientSelect = page.locator('form select').first();
        await clientSelect.selectOption('Arthenic');
        await sleep(500);
        await smoothClick(page, page.locator('button', { hasText: 'Create Deliverable' }).first(), 1100);

        // Start assigned Shoot Arthenic Festive Teaser B-Roll task
        await smoothClick(page, page.locator('button', { hasText: 'Start' }).first(), 1000);

        // Submit for review with deliverable link
        await smoothClick(page, page.locator('button', { hasText: 'Submit for Review' }).first(), 900);
        const linkInput = page.locator('input[placeholder*="https://drive.google.com"]').first();
        await smoothType(page, linkInput, 'https://drive.google.com/file/d/arthenic-teaser-v1', 500);
        await smoothClick(page, page.locator('button', { hasText: 'Send to Review' }).first(), 1600);
      })
    );

    // SCENE 04: Client Deliverables 3-Stage Pipeline & Leave Applications (Employee)
    manifest.push(
      await recordScene(browser, '04_employee_clients_leaves', { latitude: 19.076, longitude: 72.8777 }, async (page) => {
        await uiLogin(page, 'riya@firm.com');
        await smoothClick(page, page.locator('button', { hasText: 'Client Deliverables' }).first(), 1200);
        // Advance Pre-Prod task -> Production if visible
        const toProd = page.locator('button', { hasText: '➔ Production' }).first();
        if (await toProd.isVisible().catch(() => false)) {
          await smoothClick(page, toProd, 1100);
        }

        // Open Leave Applications & apply for 1 Medical Leave
        await smoothClick(page, page.locator('button', { hasText: 'Leave Applications' }).first(), 1200);
        await smoothClick(page, page.locator('button', { hasText: 'Apply for Leave' }).first(), 900);

        const targetLeaveDate = getWeekdayInCurrentMonthIST(18);
        const dateInputs = page.locator('form input[type="date"]');
        await dateInputs.nth(0).fill(targetLeaveDate);
        await dateInputs.nth(1).fill(targetLeaveDate);
        await sleep(400);

        const reasonBox = page.locator('textarea[placeholder*="Enter reason for leave request"]').first();
        await smoothType(page, reasonBox, 'Dental appointment and recovery rest', 450);
        await smoothClick(page, page.locator('button', { hasText: 'Submit Leave Request' }).first(), 1400);
      })
    );

    // SCENE 05: Manager Review Queue, Kudos Sign-Off & Task Isolation
    manifest.push(
      await recordScene(browser, '05_manager_review_assign', { latitude: 19.076, longitude: 72.8777 }, async (page) => {
        await uiLogin(page, 'meera@firm.com');
        await smoothClick(page, page.locator('button', { hasText: 'Team Board' }).first(), 1300);

        // Open Review & Sign-Off for Riya's submitted deliverable
        const reviewBtn = page.locator('button', { hasText: 'Review & Sign-Off' }).first();
        if (await reviewBtn.isVisible().catch(() => false)) {
          await smoothClick(page, reviewBtn, 950);
          await smoothClick(page, page.locator('button', { hasText: 'Pixel Perfect' }).first(), 600);
          await smoothClick(page, page.locator('button', { hasText: 'Sign Off & Complete Task' }).first(), 1400);
        }

        // Scroll slightly to show isolated manager Team Workload (zero Admin strategy tasks visible!)
        await page.mouse.wheel(0, 420);
        await sleep(1200);
      })
    );

    // SCENE 06: Admin Settings — Employee Roster Edit + Add User + Office GPS Setup
    manifest.push(
      await recordScene(browser, '06_admin_settings_gps', { latitude: 19.076, longitude: 72.8777 }, async (page) => {
        await uiLogin(page, 'tanmay@firm.com');
        // Open Settings via avatar menu (TK -> Settings & Profile)
        await smoothClick(page, page.locator('button', { hasText: 'TK' }).first(), 500);
        await smoothClick(page, page.locator('button', { hasText: 'Settings & Profile' }).first(), 1000);

        // Show + Add User tab
        await smoothClick(page, page.locator('button', { hasText: '+ Add User' }).first(), 900);
        await smoothType(page, page.locator('input[placeholder*="Full Name"]').first(), 'Vikram Joshi', 300);
        await smoothType(page, page.locator('input[placeholder*="Email (e.g."]').first(), 'vikram@firm.com', 300);
        await smoothType(page, page.locator('input[placeholder="Designation"]').first(), 'Motion Designer', 300);
        await smoothClick(page, page.locator('button', { hasText: '+ Add to Workforce' }).first(), 1100);

        // Switch to Office GPS tab & confirm HQ coordinates
        await smoothClick(page, page.locator('button', { hasText: 'Office GPS' }).first(), 1000);
        await smoothClick(page, page.locator('button', { hasText: 'Save Office Coordinates' }).first(), 1200);
      })
    );

    // SCENE 07: Admin Team Board — Monthly Attendance Report & Client Deliverables Add Client
    manifest.push(
      await recordScene(browser, '07_admin_attendance_clients', { latitude: 19.076, longitude: 72.8777 }, async (page) => {
        await uiLogin(page, 'tanmay@firm.com');
        await smoothClick(page, page.locator('button', { hasText: 'Team Board' }).first(), 1200);
        // Scroll down to Admin-only Team Monthly Attendance Report
        const attendanceHeading = page.getByText(/Monthly Attendance Report/i).first();
        await attendanceHeading.scrollIntoViewIfNeeded();
        await sleep(1400);

        // Switch to Client Deliverables & add a new retainer account
        await page.evaluate(() => window.scrollTo(0, 0));
        await sleep(400);
        await smoothClick(page, page.locator('button', { hasText: 'Client Deliverables' }).first(), 1100);
        await smoothClick(page, page.locator('button', { hasText: 'Add Client' }).first(), 900);
        await smoothType(page, page.locator('input[placeholder*="Apex Fitness"]').first(), 'Veda Botanicals', 400);
        await smoothClick(page, page.locator('form button[type="submit"]').first(), 1300);
      })
    );

    // SCENE 08: Admin Leave Approvals & Month-Wise Employee Report
    manifest.push(
      await recordScene(browser, '08_admin_leaves_report', { latitude: 19.076, longitude: 72.8777 }, async (page) => {
        await uiLogin(page, 'tanmay@firm.com');
        await smoothClick(page, page.locator('button', { hasText: 'Leave Applications' }).first(), 1200);

        // Approve Riya's pending leave request
        const noteInput = page.locator('input[placeholder*="Optional admin note"]').first();
        if (await noteInput.isVisible().catch(() => false)) {
          await smoothType(page, noteInput, 'Approved — rest well', 400);
          await smoothClick(page, page.locator('button', { hasText: 'Approve' }).first(), 1200);
        }

        // Scroll to showcase full Month-Wise Employee Report table
        await page.mouse.wheel(0, 380);
        await sleep(1600);
      })
    );

    fs.writeFileSync(MANIFEST_PATH, JSON.stringify(manifest, null, 2));
    console.log(`[done] Recorded ${manifest.length} tutorial scenes -> ${MANIFEST_PATH}`);
  } finally {
    if (browser) await browser.close();
    killProcessTree(serverProc);
  }
}

main().catch((err) => {
  console.error('[fatal]', err);
  process.exit(1);
});
