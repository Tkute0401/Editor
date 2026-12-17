import React from 'react';
import { Audio, Series, staticFile } from 'remotion';
import {
  BUMPER_FRAMES,
  FALLBACK_INTRO_FRAMES,
  FALLBACK_OUTRO_FRAMES,
  RoleTrack,
  TUTORIAL_CHAPTERS,
  TutorialChapterSpec,
  getChaptersForTrack,
} from './tutorial-data';
import { TitleCard } from './components/TitleCard';
import { ChapterBumper } from './components/ChapterBumper';
import { SceneFrame } from './components/SceneFrame';

export interface MediaItem {
  id: string;
  file: string;
  durationSec: number;
  durationInFrames: number;
}

export type TutorialVideoProps = {
  track: RoleTrack;
  title: string;
  subtitle: string;
  badge: string;
  footage: MediaItem[];
  audio: MediaItem[];
};

const TRACK_PILLS: Record<RoleTrack, string[]> = {
  EMPLOYEE: ['<10:30 AM Check-In', 'Auto-Leave & Half Days', 'Client Pipeline Sync', 'Assigned Reviewer Only'],
  MANAGER: ['Review & Sign-Off', 'Kudos & Revisions', 'Team Assignment', 'Admin Task Isolation'],
  ADMIN: ['User Roster & Edit', '500m Office GPS Lock', 'Monthly Attendance CSV', 'Leave Ledger & Payroll CSV'],
  ALL: ['Employee Playbook', 'Manager Sign-Off', 'Admin Controls', 'Action & Consequence Rules'],
};

export function getIntroFrames(audio: MediaItem[]): number {
  const intro = audio.find((a) => a.id === '00_intro');
  return Math.max(FALLBACK_INTRO_FRAMES, (intro?.durationInFrames ?? 0) + 18);
}

export function getOutroFrames(audio: MediaItem[]): number {
  const outro = audio.find((a) => a.id === '99_outro');
  return Math.max(FALLBACK_OUTRO_FRAMES, (outro?.durationInFrames ?? 0) + 18);
}

function getClipFrames(
  id: string,
  fallbackFrames: number,
  footageById: Map<string, MediaItem>,
  audioById: Map<string, MediaItem>
): number {
  const videoFrames = footageById.get(id)?.durationInFrames ?? fallbackFrames;
  const audioFrames = audioById.get(id)?.durationInFrames ?? 0;
  return Math.max(videoFrames, audioFrames > 0 ? audioFrames + 18 : 0);
}

function getChapterScenesTotalFrames(
  ch: TutorialChapterSpec,
  footageById: Map<string, MediaItem>,
  audioById: Map<string, MediaItem>
): number {
  if (ch.beats && ch.beats.length > 0) {
    return ch.beats.reduce(
      (sum, b) => sum + getClipFrames(b.id, b.fallbackFrames, footageById, audioById),
      0
    );
  }
  return getClipFrames(ch.id, ch.fallbackFrames, footageById, audioById);
}

export function computeTrackDurationFrames(
  track: RoleTrack,
  footage: MediaItem[],
  audio: MediaItem[]
): number {
  const chapters = getChaptersForTrack(track);
  const footageById = new Map(footage.map((f) => [f.id, f]));
  const audioById = new Map(audio.map((a) => [a.id, a]));
  const chaptersTotal = chapters.reduce(
    (acc, ch) => acc + BUMPER_FRAMES + getChapterScenesTotalFrames(ch, footageById, audioById),
    0
  );
  return getIntroFrames(audio) + chaptersTotal + getOutroFrames(audio);
}

export const IntroClip: React.FC<{
  track: RoleTrack;
  badge: string;
  title: string;
  subtitle: string;
}> = ({ track, badge, title, subtitle }) => (
  <>
    <Audio src={staticFile('audio/00_intro.wav')} />
    <TitleCard
      badge={badge}
      roleKey={track}
      title={title}
      subtitle={subtitle}
      pills={TRACK_PILLS[track]}
    />
  </>
);

export const OutroClip: React.FC<{ track: RoleTrack }> = ({ track }) => (
  <>
    <Audio src={staticFile('audio/99_outro.wav')} />
    <TitleCard
      badge="DIGITAL SUPREMACY · STAY COMPLIANT"
      roleKey={track}
      title="Every Action Counts"
      subtitle="Check in before 10:30 AM IST · Sync Client Stages · Export Monthly Reports"
      pills={['Full Manual: ds/docs/TUTORIALS.md', '4 Paid Half Days Max', 'Sundays Excluded', 'GPS Audit Logged']}
    />
  </>
);

export const BumperClip: React.FC<{ chapterId: string }> = ({ chapterId }) => {
  const ch = TUTORIAL_CHAPTERS.find((c) => c.id === chapterId) || TUTORIAL_CHAPTERS[0];
  return <ChapterBumper chapter={ch} />;
};

export const ScenePlate: React.FC<{ beatId: string }> = ({ beatId }) => {
  for (const ch of TUTORIAL_CHAPTERS) {
    if (ch.beats) {
      const beat = ch.beats.find((b) => b.id === beatId);
      if (beat) {
        return (
          <SceneFrame
            chapterNumber={ch.number}
            role={ch.role}
            roleLabel={ch.roleLabel}
            chapterTitle={ch.title}
            consequenceAlert={beat.consequenceAlert}
            narration={beat.narration}
            highlights={beat.highlights}
            staticPlate
          />
        );
      }
    }
    if (ch.id === beatId) {
      return (
        <SceneFrame
          chapterNumber={ch.number}
          role={ch.role}
          roleLabel={ch.roleLabel}
          chapterTitle={ch.title}
          consequenceAlert={ch.consequenceAlert}
          narration={ch.narration}
          highlights={ch.highlights}
          staticPlate
        />
      );
    }
  }
  const fallback = TUTORIAL_CHAPTERS[0];
  return (
    <SceneFrame
      chapterNumber={fallback.number}
      role={fallback.role}
      roleLabel={fallback.roleLabel}
      chapterTitle={fallback.title}
      consequenceAlert={fallback.consequenceAlert}
      narration={fallback.narration}
      highlights={fallback.highlights}
      staticPlate
    />
  );
};

export const TutorialVideo: React.FC<TutorialVideoProps> = ({
  track,
  title,
  subtitle,
  badge,
  footage,
  audio,
}) => {
  const chapters = getChaptersForTrack(track);
  const footageById = new Map(footage.map((f) => [f.id, f]));
  const audioById = new Map(audio.map((a) => [a.id, a]));
  const introFrames = getIntroFrames(audio);
  const outroFrames = getOutroFrames(audio);
  const introAudio = audioById.get('00_intro');
  const outroAudio = audioById.get('99_outro');

  return (
    <Series>
      <Series.Sequence durationInFrames={introFrames}>
        {introAudio ? <Audio src={staticFile(introAudio.file)} /> : null}
        <TitleCard
          badge={badge}
          roleKey={track}
          title={title}
          subtitle={subtitle}
          pills={TRACK_PILLS[track]}
        />
      </Series.Sequence>

      {chapters.map((chapter) => {
        const beatItems =
          chapter.beats && chapter.beats.length > 0
            ? chapter.beats.map((b) => ({
                id: b.id,
                consequenceAlert: b.consequenceAlert,
                narration: b.narration,
                highlights: b.highlights,
                fallbackFrames: b.fallbackFrames,
                defaultFolder: 'footage_beats',
              }))
            : [
                {
                  id: chapter.id,
                  consequenceAlert: chapter.consequenceAlert,
                  narration: chapter.narration,
                  highlights: chapter.highlights,
                  fallbackFrames: chapter.fallbackFrames,
                  defaultFolder: 'footage_synced',
                },
              ];

        return (
          <React.Fragment key={chapter.id}>
            <Series.Sequence durationInFrames={BUMPER_FRAMES}>
              <ChapterBumper chapter={chapter} />
            </Series.Sequence>
            {beatItems.map((beat) => {
              const clip = footageById.get(beat.id);
              const vo = audioById.get(beat.id);
              const sceneFrames = getClipFrames(beat.id, beat.fallbackFrames, footageById, audioById);
              const videoFile = clip?.file ?? `${beat.defaultFolder}/${beat.id}.mp4`;

              return (
                <Series.Sequence key={beat.id} durationInFrames={sceneFrames}>
                  <SceneFrame
                    chapterNumber={chapter.number}
                    role={chapter.role}
                    roleLabel={chapter.roleLabel}
                    chapterTitle={chapter.title}
                    consequenceAlert={beat.consequenceAlert}
                    narration={beat.narration}
                    highlights={beat.highlights}
                    videoFile={videoFile}
                    audioFile={vo?.file}
                  />
                </Series.Sequence>
              );
            })}
          </React.Fragment>
        );
      })}

      <Series.Sequence durationInFrames={outroFrames}>
        {outroAudio ? <Audio src={staticFile(outroAudio.file)} /> : null}
        <TitleCard
          badge="DIGITAL SUPREMACY · STAY COMPLIANT"
          roleKey={track}
          title="Every Action Counts"
          subtitle="Check in before 10:30 AM IST · Sync Client Stages · Export Monthly Reports"
          pills={['Full Manual: ds/docs/TUTORIALS.md', '4 Paid Half Days Max', 'Sundays Excluded', 'GPS Audit Logged']}
        />
      </Series.Sequence>
    </Series>
  );
};
