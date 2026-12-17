import React from 'react';
import { AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig } from 'remotion';

export const RoleBadgeColors: Record<string, { bg: string; border: string; text: string }> = {
  EMPLOYEE: {
    bg: 'rgba(0, 240, 255, 0.14)',
    border: 'rgba(0, 240, 255, 0.45)',
    text: '#5ef6ff',
  },
  MANAGER: {
    bg: 'rgba(139, 92, 246, 0.18)',
    border: 'rgba(139, 92, 246, 0.5)',
    text: '#c4b5fd',
  },
  ADMIN: {
    bg: 'rgba(245, 158, 11, 0.16)',
    border: 'rgba(245, 158, 11, 0.5)',
    text: '#fcd34d',
  },
  ALL: {
    bg: 'rgba(16, 185, 129, 0.16)',
    border: 'rgba(16, 185, 129, 0.5)',
    text: '#6ee7b7',
  },
};

export const StudioBackground: React.FC = () => (
  <AbsoluteFill
    style={{
      background:
        'radial-gradient(circle at 18% 20%, rgba(0, 240, 255, 0.14) 0%, transparent 42%), radial-gradient(circle at 84% 78%, rgba(139, 92, 246, 0.15) 0%, transparent 45%), #090b10',
      fontFamily: '"Inter", "Segoe UI", system-ui, sans-serif',
    }}
  >
    <div
      style={{
        position: 'absolute',
        inset: 0,
        backgroundImage:
          'linear-gradient(rgba(255,255,255,0.03) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.03) 1px, transparent 1px)',
        backgroundSize: '64px 64px',
        opacity: 0.7,
      }}
    />
  </AbsoluteFill>
);

export const TitleCard: React.FC<{
  badge: string;
  roleKey: string;
  title: string;
  subtitle: string;
  pills: string[];
}> = ({ badge, roleKey, title, subtitle, pills }) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const enter = spring({ frame, fps, config: { damping: 18, stiffness: 110 } });
  const exit = interpolate(frame, [durationInFrames - 15, durationInFrames], [1, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const palette = RoleBadgeColors[roleKey] || RoleBadgeColors.ALL;

  return (
    <AbsoluteFill style={{ opacity: exit }}>
      <StudioBackground />
      <AbsoluteFill
        style={{
          justifyContent: 'center',
          alignItems: 'center',
          padding: 96,
          textAlign: 'center',
          transform: `translateY(${interpolate(enter, [0, 1], [36, 0])}px) scale(${interpolate(enter, [0, 1], [0.96, 1])})`,
          opacity: enter,
        }}
      >
        <div
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 10,
            padding: '10px 24px',
            borderRadius: 999,
            background: palette.bg,
            border: `1.5px solid ${palette.border}`,
            color: palette.text,
            fontSize: 22,
            fontWeight: 800,
            letterSpacing: '0.08em',
            marginBottom: 28,
          }}
        >
          {badge}
        </div>

        <h1
          style={{
            margin: 0,
            fontSize: 78,
            fontWeight: 900,
            color: '#f8fafc',
            letterSpacing: '-0.03em',
            lineHeight: 1.08,
            maxWidth: 1320,
          }}
        >
          {title}
        </h1>

        <p
          style={{
            margin: '24px 0 42px',
            fontSize: 30,
            color: '#94a3b8',
            fontWeight: 500,
            maxWidth: 1040,
            lineHeight: 1.4,
          }}
        >
          {subtitle}
        </p>

        <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', justifyContent: 'center' }}>
          {pills.map((pill, idx) => (
            <div
              key={idx}
              style={{
                padding: '12px 24px',
                borderRadius: 16,
                background: 'rgba(255, 255, 255, 0.05)',
                border: '1px solid rgba(255, 255, 255, 0.12)',
                color: '#e2e8f0',
                fontSize: 22,
                fontWeight: 650,
              }}
            >
              {pill}
            </div>
          ))}
        </div>
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
