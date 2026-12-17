import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const STUDIO_ROOT = path.resolve(__dirname, '..');
const REPO_ROOT = path.resolve(STUDIO_ROOT, '..');
const STORAGE_ROOT = process.env.VIDEO_EDITOR_STORAGE_ROOT || path.join(REPO_ROOT, '.video_editor_storage');
const EXE_EXT = process.platform === 'win32' ? '.exe' : '';

const FFMPEG_PATH =
  process.env.FFMPEG_PATH ||
  path.join(STORAGE_ROOT, 'tools_cache', 'bin', `ffmpeg${EXE_EXT}`);
const FFPROBE_PATH =
  process.env.FFPROBE_PATH ||
  path.join(STORAGE_ROOT, 'tools_cache', 'bin', `ffprobe${EXE_EXT}`);

const RAW_DIR = path.join(STUDIO_ROOT, 'public', 'footage');
const SYNC_DIR = path.join(STUDIO_ROOT, 'public', 'footage_synced');
const FOOTAGE_MANIFEST = path.join(STUDIO_ROOT, 'src', 'footage-manifest.json');
const AUDIO_MANIFEST = path.join(STUDIO_ROOT, 'src', 'audio-manifest.json');

fs.mkdirSync(SYNC_DIR, { recursive: true });

const audioList = JSON.parse(fs.readFileSync(AUDIO_MANIFEST, 'utf8'));
const audioById = new Map(audioList.map((a) => [a.id, a]));

const rawFiles = fs
  .readdirSync(RAW_DIR)
  .filter((f) => f.endsWith('.mp4'))
  .sort();

function probe(file) {
  const out = execFileSync(
    FFPROBE_PATH,
    ['-v', 'quiet', '-print_format', 'json', '-show_format', '-show_streams', file],
    { encoding: 'utf8' }
  );
  const parsed = JSON.parse(out);
  const dur = Number(parsed.format?.duration || 10);
  return {
    durationSec: Number(dur.toFixed(2)),
    durationInFrames: Math.max(30, Math.round(dur * 30)),
  };
}

const syncedManifest = [];

for (const fileName of rawFiles) {
  const id = fileName.replace(/\.mp4$/i, '');
  const srcPath = path.join(RAW_DIR, fileName);
  const dstPath = path.join(SYNC_DIR, fileName);
  const srcStats = probe(srcPath);
  const vo = audioById.get(id);
  const targetSec = vo ? Math.max(srcStats.durationSec, vo.durationSec + 0.8) : srcStats.durationSec;

  // Stretch smoothly if narration exceeds raw capture (clamped so video stays smooth), then clone-pad remainder if any
  const ptsFactor = Math.min(1.65, Math.max(1.0, targetSec / srcStats.durationSec));
  const stretchedSec = srcStats.durationSec * ptsFactor;
  const padSec = Math.max(0, targetSec - stretchedSec + 0.1);

  const vfParts = ['scale=1920:1080:flags=lanczos', `setpts=${ptsFactor.toFixed(4)}*PTS`];
  if (padSec > 0.05) {
    vfParts.push(`tpad=stop_mode=clone:stop_duration=${padSec.toFixed(2)}`);
  }
  vfParts.push('fps=30');

  execFileSync(
    FFMPEG_PATH,
    [
      '-y',
      '-i',
      srcPath,
      '-vf',
      vfParts.join(','),
      '-t',
      targetSec.toFixed(2),
      '-c:v',
      'libx264',
      '-preset',
      'veryfast',
      '-crf',
      '19',
      '-g',
      '15',
      '-bf',
      '0',
      '-pix_fmt',
      'yuv420p',
      '-movflags',
      '+faststart',
      dstPath,
    ],
    { stdio: 'pipe' }
  );

  const finalStats = probe(dstPath);
  console.log(`[sync] ${id}.mp4: ${srcStats.durationSec}s -> ${finalStats.durationSec}s (${finalStats.durationInFrames}f)`);
  syncedManifest.push({
    id,
    file: `footage_synced/${fileName}`,
    ...finalStats,
  });
}

fs.writeFileSync(FOOTAGE_MANIFEST, JSON.stringify(syncedManifest, null, 2));
console.log(`[done] Wrote ${syncedManifest.length} zero-B-frame synced clips -> ${FOOTAGE_MANIFEST}`);
