import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const ROOT = process.cwd();
const REPO_ROOT = path.resolve(ROOT, '..');
const STORAGE_ROOT = process.env.VIDEO_EDITOR_STORAGE_ROOT || path.join(REPO_ROOT, '.video_editor_storage');
const EXE_EXT = process.platform === 'win32' ? '.exe' : '';
const BUNDLE_DIR = path.join(ROOT, 'out', 'bundle');
const TMP_DIR = path.join(ROOT, '.tmp_render');
const OUT_DIR = path.join(ROOT, 'out');
const FFMPEG =
  process.env.FFMPEG_PATH ||
  path.join(STORAGE_ROOT, 'tools_cache', 'bin', `ffmpeg${EXE_EXT}`);
const FFPROBE =
  process.env.FFPROBE_PATH ||
  path.join(STORAGE_ROOT, 'tools_cache', 'bin', `ffprobe${EXE_EXT}`);

const TRACKS = {
  EMPLOYEE: {
    output: 'employee-tutorial.mp4',
    badge: 'ROLE TRACK 01 · EMPLOYEE',
    title: 'Employee Daily Discipline & Execution Guide',
    subtitle: 'GPS Check-In/Out, 10:30 AM Half-Day rules, Tasks, Client Sync & Leaves',
    chapters: [
      { id: '01_login_themes', beats: ['01a_login', '01b_themes_settings'] },
      {
        id: '02_employee_attendance',
        beats: ['02a_attendance_rules', '02b_geofence_modal', '02c_checkout_mismatch', '02d_my_history'],
      },
      { id: '03_employee_tasks', beats: ['03a_create_sync', '03b_start_asset_blocker', '03c_submit_review'] },
      { id: '04_employee_clients_leaves', beats: ['04a_client_pipeline', '04b_leave_math'] },
    ],
  },
  MANAGER: {
    output: 'manager-tutorial.mp4',
    badge: 'ROLE TRACK 02 · MANAGER',
    title: 'Manager Review Queue & Team Control',
    subtitle: 'Deliverable Sign-Off, Kudos, Revision Notes & Admin Task Isolation',
    chapters: [
      { id: '01_login_themes', beats: ['01a_login', '01b_themes_settings'] },
      { id: '05_manager_review_assign', beats: ['05_manager_review_assign'] },
    ],
  },
  ADMIN: {
    output: 'admin-tutorial.mp4',
    badge: 'ROLE TRACK 03 · ADMIN',
    title: 'Admin Governance, GPS & Payroll Reports',
    subtitle: 'Employee CRUD, 500m HQ GPS, Monthly Attendance & Leave Deduction CSV',
    chapters: [
      { id: '01_login_themes', beats: ['01a_login', '01b_themes_settings'] },
      { id: '06_admin_settings_gps', beats: ['06_admin_settings_gps'] },
      { id: '07_admin_attendance_clients', beats: ['07_admin_attendance_clients'] },
      { id: '08_admin_leaves_report', beats: ['08_admin_leaves_report'] },
    ],
  },
  ALL: {
    output: 'complete-tutorial.mp4',
    badge: 'DIGITAL SUPREMACY PERFORMANCE OS',
    title: 'Complete Action & Consequence Video Tutorial',
    subtitle: 'Every click, attendance rule, client sync, review flow & Admin control explained',
    chapters: [
      { id: '01_login_themes', beats: ['01a_login', '01b_themes_settings'] },
      {
        id: '02_employee_attendance',
        beats: ['02a_attendance_rules', '02b_geofence_modal', '02c_checkout_mismatch', '02d_my_history'],
      },
      { id: '03_employee_tasks', beats: ['03a_create_sync', '03b_start_asset_blocker', '03c_submit_review'] },
      { id: '04_employee_clients_leaves', beats: ['04a_client_pipeline', '04b_leave_math'] },
      { id: '05_manager_review_assign', beats: ['05_manager_review_assign'] },
      { id: '06_admin_settings_gps', beats: ['06_admin_settings_gps'] },
      { id: '07_admin_attendance_clients', beats: ['07_admin_attendance_clients'] },
      { id: '08_admin_leaves_report', beats: ['08_admin_leaves_report'] },
    ],
  },
};

function run(cmd, args, label) {
  console.log(`\n▶ ${label}`);
  execFileSync(cmd, args, { stdio: 'inherit', shell: cmd.endsWith('.cmd') });
}

function npxRemotion(args, label) {
  run('cmd.exe', ['/c', 'npx', 'remotion', ...args], label);
}

function writeProps(name, obj) {
  const p = path.join(TMP_DIR, `props_${name}.json`);
  fs.writeFileSync(p, JSON.stringify(obj), 'utf8');
  return p;
}

function probeDurationSec(filePath) {
  const out = execFileSync(
    FFPROBE,
    ['-v', 'error', '-show_entries', 'format=duration', '-of', 'default=nw=1:nk=1', filePath],
    { encoding: 'utf8' }
  );
  return parseFloat(out.trim()) || 0;
}

function normalizeAVSegment(inputPath, outPath, { silent = false } = {}) {
  const dur = probeDurationSec(inputPath);
  const commonVideo = [
    '-c:v', 'libx264',
    '-profile:v', 'high',
    '-level:v', '4.1',
    '-pix_fmt', 'yuv420p',
    '-r', '30',
    '-video_track_timescale', '30000',
    '-preset', 'fast',
    '-crf', '18',
  ];
  if (silent) {
    run(
      FFMPEG,
      [
        '-y',
        '-i', inputPath,
        '-f', 'lavfi',
        '-t', dur.toFixed(3),
        '-i', 'anullsrc=channel_layout=stereo:sample_rate=48000',
        '-map', '0:v:0',
        '-map', '1:a:0',
        ...commonVideo,
        '-c:a', 'aac',
        '-b:a', '192k',
        '-ar', '48000',
        '-ac', '2',
        '-shortest',
        outPath,
      ],
      `Normalize silent clip -> ${path.basename(outPath)}`
    );
    return;
  }

  run(
    FFMPEG,
    [
      '-y',
      '-i', inputPath,
      '-af', 'aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo',
      ...commonVideo,
      '-c:a', 'aac',
      '-b:a', '192k',
      '-ar', '48000',
      '-ac', '2',
      outPath,
    ],
    `Normalize AV clip -> ${path.basename(outPath)}`
  );
}

function ensureBundle(forceRebundle) {
  if (!forceRebundle && fs.existsSync(path.join(BUNDLE_DIR, 'index.html'))) {
    return;
  }
  npxRemotion(['bundle', 'src/index.ts', `--out-dir=${BUNDLE_DIR}`], 'Bundle Remotion project');
}

function renderTrackParts(selectedTracks, footageById, audioById) {
  const neededIntros = new Set(selectedTracks);
  const neededOutros = new Set(selectedTracks);
  const neededBumpers = new Set();
  const neededBeats = new Set();

  for (const t of selectedTracks) {
    for (const ch of TRACKS[t].chapters) {
      neededBumpers.add(ch.id);
      for (const b of ch.beats) {
        neededBeats.add(b);
      }
    }
  }

  for (const t of neededIntros) {
    const segPath = path.join(TMP_DIR, `seg_intro_${t}.mp4`);
    if (fs.existsSync(segPath)) continue;
    const rawPath = path.join(TMP_DIR, `raw_intro_${t}.mp4`);
    const spec = TRACKS[t];
    const propsFile = writeProps(`intro_${t}`, {
      track: t,
      badge: spec.badge,
      title: spec.title,
      subtitle: spec.subtitle,
    });
    if (!fs.existsSync(rawPath)) {
      npxRemotion(
        ['render', BUNDLE_DIR, 'IntroClip', rawPath, `--props=${propsFile}`, '--concurrency=3', '--x264-preset=fast'],
        `Render IntroClip (${t})`
      );
    }
    normalizeAVSegment(rawPath, segPath);
  }

  for (const t of neededOutros) {
    const segPath = path.join(TMP_DIR, `seg_outro_${t}.mp4`);
    if (fs.existsSync(segPath)) continue;
    const rawPath = path.join(TMP_DIR, `raw_outro_${t}.mp4`);
    const propsFile = writeProps(`outro_${t}`, { track: t });
    if (!fs.existsSync(rawPath)) {
      npxRemotion(
        ['render', BUNDLE_DIR, 'OutroClip', rawPath, `--props=${propsFile}`, '--concurrency=3', '--x264-preset=fast'],
        `Render OutroClip (${t})`
      );
    }
    normalizeAVSegment(rawPath, segPath);
  }

  for (const chId of neededBumpers) {
    const segPath = path.join(TMP_DIR, `seg_bumper_${chId}.mp4`);
    if (fs.existsSync(segPath)) continue;
    const rawPath = path.join(TMP_DIR, `raw_bumper_${chId}.mp4`);
    const propsFile = writeProps(`bumper_${chId}`, { chapterId: chId });
    if (!fs.existsSync(rawPath)) {
      npxRemotion(
        ['render', BUNDLE_DIR, 'BumperClip', rawPath, `--props=${propsFile}`, '--concurrency=3', '--x264-preset=fast'],
        `Render BumperClip (${chId})`
      );
    }
    normalizeAVSegment(rawPath, segPath, { silent: true });
  }

  for (const beatId of neededBeats) {
    const segPath = path.join(TMP_DIR, `seg_beat_${beatId}.mp4`);
    if (fs.existsSync(segPath)) continue;

    const platePath = path.join(TMP_DIR, `plate_${beatId}.png`);
    if (!fs.existsSync(platePath)) {
      const propsFile = writeProps(`plate_${beatId}`, { beatId });
      npxRemotion(
        ['still', BUNDLE_DIR, 'ScenePlate', platePath, `--props=${propsFile}`],
        `Render ScenePlate (${beatId})`
      );
    }

    const footageMeta = footageById.get(beatId);
    const audioMeta = audioById.get(beatId);
    if (!footageMeta || !audioMeta) {
      throw new Error(`Missing footage or audio manifest entry for beat "${beatId}"`);
    }

    const footagePath = path.join(ROOT, 'public', footageMeta.file);
    const audioPath = path.join(ROOT, 'public', audioMeta.file);
    const videoFrames = footageMeta.durationInFrames;
    const audioFrames = audioMeta.durationInFrames;
    const targetFrames = Math.max(videoFrames, audioFrames + 18);
    const segDur = targetFrames / 30;
    const fadeOutStart = Math.max(0.5, segDur - 0.27);

    // SceneFrame border box: top=82, left=72, right=72, bottom=132 (y=82..948, x=72..1848)
    // Scale to fit interior height 860px & center horizontally at (W-w)/2 without touching rounded borders
    const filter = [
      `[1:v]fps=30,tpad=stop_mode=clone:stop_duration=10,scale=1768:860:force_original_aspect_ratio=decrease,trim=duration=${segDur.toFixed(4)},setpts=PTS-STARTPTS[vid]`,
      `[0:v][vid]overlay=(W-w)/2:85:shortest=1,fade=t=in:st=0:d=0.25,fade=t=out:st=${fadeOutStart.toFixed(4)}:d=0.27,format=yuv420p[vout]`,
      `[2:a]aresample=48000,pan=stereo|c0=c0|c1=c0,apad,atrim=duration=${segDur.toFixed(4)},asetpts=PTS-STARTPTS[aout]`,
    ].join(';');

    run(
      FFMPEG,
      [
        '-y',
        '-framerate', '30', '-loop', '1', '-t', segDur.toFixed(4), '-i', platePath,
        '-i', footagePath,
        '-i', audioPath,
        '-filter_complex', filter,
        '-map', '[vout]',
        '-map', '[aout]',
        '-c:v', 'libx264',
        '-profile:v', 'high',
        '-level:v', '4.1',
        '-pix_fmt', 'yuv420p',
        '-r', '30',
        '-video_track_timescale', '30000',
        '-preset', 'fast',
        '-crf', '18',
        '-c:a', 'aac',
        '-b:a', '192k',
        '-ar', '48000',
        '-ac', '2',
        '-t', segDur.toFixed(4),
        segPath,
      ],
      `Composite beat (${beatId}) [${segDur.toFixed(2)}s]`
    );
  }
}

function stitchTrack(trackName) {
  const spec = TRACKS[trackName];
  const segments = [path.join(TMP_DIR, `seg_intro_${trackName}.mp4`)];
  for (const ch of spec.chapters) {
    segments.push(path.join(TMP_DIR, `seg_bumper_${ch.id}.mp4`));
    for (const b of ch.beats) {
      segments.push(path.join(TMP_DIR, `seg_beat_${b}.mp4`));
    }
  }
  segments.push(path.join(TMP_DIR, `seg_outro_${trackName}.mp4`));

  const listPath = path.join(TMP_DIR, `concat_${trackName}.txt`);
  const listContent = segments.map((s) => `file '${s.replace(/\\/g, '/')}'`).join('\n') + '\n';
  fs.writeFileSync(listPath, listContent, 'utf8');

  const outFile = path.join(OUT_DIR, spec.output);
  run(
    FFMPEG,
    [
      '-y',
      '-f', 'concat',
      '-safe', '0',
      '-i', listPath,
      '-c:v', 'copy',
      '-c:a', 'aac',
      '-b:a', '192k',
      '-ar', '48000',
      '-ac', '2',
      '-movflags', '+faststart',
      outFile,
    ],
    `Stitch ${trackName} -> out/${spec.output}`
  );
}

function main() {
  const args = process.argv.slice(2);
  let trackArg = null;
  let forceRebundle = false;
  let cleanTmp = false;
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--track' && args[i + 1]) {
      trackArg = args[++i].toUpperCase();
    } else if (args[i] === '--rebundle') {
      forceRebundle = true;
    } else if (args[i] === '--fresh') {
      cleanTmp = true;
    }
  }

  const selectedTracks = trackArg
    ? [trackArg]
    : ['EMPLOYEE', 'MANAGER', 'ADMIN', 'ALL'];

  for (const t of selectedTracks) {
    if (!TRACKS[t]) {
      throw new Error(`Unknown track "${t}". Valid values: ${Object.keys(TRACKS).join(', ')}`);
    }
  }

  if (cleanTmp && fs.existsSync(TMP_DIR)) {
    fs.rmSync(TMP_DIR, { recursive: true, force: true });
  }
  fs.mkdirSync(TMP_DIR, { recursive: true });
  fs.mkdirSync(OUT_DIR, { recursive: true });

  const footageManifest = JSON.parse(
    fs.readFileSync(path.join(ROOT, 'src', 'footage-manifest.json'), 'utf8')
  );
  const audioManifest = JSON.parse(
    fs.readFileSync(path.join(ROOT, 'src', 'audio-manifest.json'), 'utf8')
  );
  const footageById = new Map(footageManifest.map((m) => [m.id, m]));
  const audioById = new Map(audioManifest.map((m) => [m.id, m]));

  ensureBundle(forceRebundle);
  renderTrackParts(selectedTracks, footageById, audioById);
  for (const t of selectedTracks) {
    stitchTrack(t);
  }
  console.log('\n✅ All requested tutorial videos rendered cleanly into out/.');
}

main();
