import React from 'react';
import {
  AbsoluteFill,
  Audio,
  OffthreadVideo,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import { RoleBadgeColors, StudioBackground } from './TitleCard';

export const SceneFrame: React.FC<{
  chapterNumber: string;
  role: 'EMPLOYEE' | 'MANAGER' | 'ADMIN';
  roleLabel: string;
  chapterTitle: string;
  consequenceAlert: string;
  narration: string;
  highlights: string[];
  videoFile?: string;
  audioFile?: string;
  staticPlate?: boolean;
}> = ({
  chapterNumber,
  role,
  roleLabel,
  chapterTitle,
  consequenceAlert,
  narration,
  highlights,
  videoFile,
  audioFile,
  staticPlate = false,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const introProgress = staticPlate
    ? 1
    : spring({ frame, fps, config: { damping: 24, stiffness: 130 } });
  const outroFade = staticPlate
    ? 1
    : interpolate(frame, [durationInFrames - 8, durationInFrames], [1, 0], {
        extrapolateLeft: 'clamp',
        extrapolateRight: 'clamp',
      });
  const palette = RoleBadgeColors[role];

  return (
    <AbsoluteFill style={{ opacity: outroFade }}>
      <StudioBackground />
      {audioFile ? <Audio src={staticFile(audioFile)} /> : null}

      {/* Top Studio Header Strip */}
      <div
        style={{
          position: 'absolute',
          top: 20,
          left: 56,
          right: 56,
          height: 52,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          opacity: introProgress,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
          <span
            style={{
              padding: '6px 16px',
              borderRadius: 999,
              background: palette.bg,
              border: `1.5px solid ${palette.border}`,
              color: palette.text,
              fontSize: 15,
              fontWeight: 800,
              letterSpacing: '0.06em',
            }}
          >
            CHAPTER {chapterNumber} · {roleLabel}
          </span>
          <span style={{ color: '#f1f5f9', fontSize: 21, fontWeight: 750 }}>
            {chapterTitle}
          </span>
        </div>

        <div
          style={{
            padding: '5px 14px',
            borderRadius: 999,
            background: 'rgba(245, 158, 11, 0.14)',
            border: '1px solid rgba(245, 158, 11, 0.42)',
            color: '#fcd34d',
            fontSize: 14,
            fontWeight: 750,
            maxWidth: 640,
            whiteSpace: 'nowrap',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
          }}
        >
          {consequenceAlert}
        </div>
      </div>

      {/* Main Live Browser Recording Container */}
      <div
        style={{
          position: 'absolute',
          top: 82,
          left: 72,
          right: 72,
          bottom: 132,
          borderRadius: 20,
          overflow: 'hidden',
          border: '1.5px solid rgba(255, 255, 255, 0.14)',
          boxShadow: '0 24px 64px rgba(0, 0, 0, 0.65)',
          background: '#05070c',
          transform: `scale(${interpolate(introProgress, [0, 1], [0.99, 1])})`,
        }}
      >
        {!staticPlate && videoFile ? (
          <OffthreadVideo
            src={staticFile(videoFile)}
            style={{
              width: '100%',
              height: '100%',
              objectFit: 'contain',
            }}
          />
        ) : null}
      </div>

      {/* Bottom Narration & Key Rules Lower-Third */}
      <div
        style={{
          position: 'absolute',
          left: 72,
          right: 72,
          bottom: 22,
          height: 92,
          borderRadius: 16,
          background: 'rgba(12, 16, 26, 0.92)',
          border: `1px solid ${palette.border}`,
          padding: '0 26px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 24,
          opacity: introProgress,
        }}
      >
        <div
          style={{
            color: '#e2e8f0',
            fontSize: 19,
            fontWeight: 550,
            lineHeight: 1.35,
            flex: 1,
          }}
        >
          {narration}
        </div>
        <div style={{ display: 'flex', gap: 10, flexShrink: 0, flexWrap: 'wrap', maxWidth: 560, justifyContent: 'flex-end' }}>
          {highlights.slice(0, 2).map((h, i) => (
            <span
              key={i}
              style={{
                padding: '6px 14px',
                borderRadius: 10,
                background: 'rgba(255, 255, 255, 0.06)',
                border: '1px solid rgba(255, 255, 255, 0.14)',
                color: palette.text,
                fontSize: 14,
                fontWeight: 700,
              }}
            >
              {h}
            </span>
          ))}
        </div>
      </div>
    </AbsoluteFill>
  );
};
