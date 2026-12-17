import React from 'react';
import { Composition, Still } from 'remotion';
import footageManifestJson from './footage-manifest.json';
import audioManifestJson from './audio-manifest.json';
import { BUMPER_FRAMES } from './tutorial-data';
import {
  BumperClip,
  IntroClip,
  MediaItem,
  OutroClip,
  ScenePlate,
  TutorialVideo,
  TutorialVideoProps,
  computeTrackDurationFrames,
  getIntroFrames,
  getOutroFrames,
} from './TutorialVideo';

const footage = footageManifestJson as MediaItem[];
const audio = audioManifestJson as MediaItem[];

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition
        id="CompletePSTutorial"
        component={TutorialVideo}
        width={1920}
        height={1080}
        fps={30}
        durationInFrames={computeTrackDurationFrames('ALL', footage, audio)}
        defaultProps={
          {
            track: 'ALL',
            badge: 'DIGITAL SUPREMACY PERFORMANCE OS',
            title: 'Complete Action & Consequence Video Tutorial',
            subtitle: 'Every click, attendance rule, client sync, review flow & Admin control explained',
            footage,
            audio,
          } satisfies TutorialVideoProps
        }
      />
      <Composition
        id="EmployeeTutorial"
        component={TutorialVideo}
        width={1920}
        height={1080}
        fps={30}
        durationInFrames={computeTrackDurationFrames('EMPLOYEE', footage, audio)}
        defaultProps={
          {
            track: 'EMPLOYEE',
            badge: 'ROLE TRACK 01 · EMPLOYEE',
            title: 'Employee Daily Discipline & Execution Guide',
            subtitle: 'GPS Check-In/Out, 10:30 AM Half-Day rules, Tasks, Client Sync & Leaves',
            footage,
            audio,
          } satisfies TutorialVideoProps
        }
      />
      <Composition
        id="ManagerTutorial"
        component={TutorialVideo}
        width={1920}
        height={1080}
        fps={30}
        durationInFrames={computeTrackDurationFrames('MANAGER', footage, audio)}
        defaultProps={
          {
            track: 'MANAGER',
            badge: 'ROLE TRACK 02 · MANAGER',
            title: 'Manager Review Queue & Team Control',
            subtitle: 'Deliverable Sign-Off, Kudos, Revision Notes & Admin Task Isolation',
            footage,
            audio,
          } satisfies TutorialVideoProps
        }
      />
      <Composition
        id="AdminTutorial"
        component={TutorialVideo}
        width={1920}
        height={1080}
        fps={30}
        durationInFrames={computeTrackDurationFrames('ADMIN', footage, audio)}
        defaultProps={
          {
            track: 'ADMIN',
            badge: 'ROLE TRACK 03 · ADMIN',
            title: 'Admin Governance, GPS & Payroll Reports',
            subtitle: 'Employee CRUD, 500m HQ GPS, Monthly Attendance & Leave Deduction CSV',
            footage,
            audio,
          } satisfies TutorialVideoProps
        }
      />
      <Composition
        id="IntroClip"
        component={IntroClip}
        width={1920}
        height={1080}
        fps={30}
        durationInFrames={getIntroFrames(audio)}
        defaultProps={{
          track: 'EMPLOYEE' as const,
          badge: 'ROLE TRACK 01 · EMPLOYEE',
          title: 'Employee Daily Discipline & Execution Guide',
          subtitle: 'GPS Check-In/Out, 10:30 AM Half-Day rules, Tasks, Client Sync & Leaves',
        }}
      />
      <Composition
        id="BumperClip"
        component={BumperClip}
        width={1920}
        height={1080}
        fps={30}
        durationInFrames={BUMPER_FRAMES}
        defaultProps={{ chapterId: '01_login_themes' }}
      />
      <Composition
        id="OutroClip"
        component={OutroClip}
        width={1920}
        height={1080}
        fps={30}
        durationInFrames={getOutroFrames(audio)}
        defaultProps={{ track: 'EMPLOYEE' as const }}
      />
      <Still
        id="ScenePlate"
        component={ScenePlate}
        width={1920}
        height={1080}
        defaultProps={{ beatId: '01a_login' }}
      />
    </>
  );
};
