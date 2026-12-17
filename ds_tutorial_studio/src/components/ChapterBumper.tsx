import React from 'react';
import { AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig } from 'remotion';
import { TutorialChapterSpec } from '../tutorial-data';
import { RoleBadgeColors, StudioBackground } from './TitleCard';

export const ChapterBumper: React.FC<{ chapter: TutorialChapterSpec }> = ({ chapter }) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const slide = spring({ frame, fps, config: { damping: 20, stiffness: 120 } });
  const fadeOut = interpolate(frame, [durationInFrames - 12, durationInFrames], [1, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const palette = RoleBadgeColors[chapter.role];

  return (
    <AbsoluteFill style={{ opacity: fadeOut }}>
      <StudioBackground />
      <AbsoluteFill
        style={{
          justifyContent: 'center',
          padding: '80px 140px',
          transform: `translateY(${interpolate(slide, [0, 1], [28, 0])}px)`,
          opacity: slide,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 22, marginBottom: 24 }}>
          <div
            style={{
              fontSize: 64,
              fontWeight: 900,
              color: palette.text,
              lineHeight: 1,
              fontVariantNumeric: 'tabular-nums',
            }}
          >
            {chapter.number}
          </div>
          <div
            style={{
              padding: '8px 20px',
              borderRadius: 999,
              background: palette.bg,
              border: `1.5px solid ${palette.border}`,
              color: palette.text,
              fontSize: 20,
              fontWeight: 800,
              letterSpacing: '0.08em',
            }}
          >
            {chapter.roleLabel}
          </div>
        </div>

        <h2
          style={{
            margin: 0,
            fontSize: 64,
            fontWeight: 850,
            color: '#f8fafc',
            letterSpacing: '-0.025em',
            lineHeight: 1.12,
            maxWidth: 1400,
          }}
        >
          {chapter.title}
        </h2>

        <p
          style={{
            margin: '18px 0 36px',
            fontSize: 28,
            color: '#94a3b8',
            fontWeight: 500,
            maxWidth: 1220,
            lineHeight: 1.4,
          }}
        >
          {chapter.subtitle}
        </p>

        <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
          {chapter.highlights.map((item, idx) => (
            <div
              key={idx}
              style={{
                padding: '12px 24px',
                borderRadius: 14,
                background: 'rgba(15, 23, 42, 0.85)',
                border: `1px solid ${palette.border}`,
                color: '#e2e8f0',
                fontSize: 21,
                fontWeight: 700,
              }}
            >
              {item}
            </div>
          ))}
        </div>
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
