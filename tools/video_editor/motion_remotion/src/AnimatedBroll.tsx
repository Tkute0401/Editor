import React from "react";
import {
  AbsoluteFill,
  Img,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export type AnimatedBrollScene =
  | "balance_scale"
  | "civic_hubs"
  | "constituency_grid"
  | "hemicycle_expansion"
  | "parliament_blueprint"
  | "population_vs_frozen"
  | "india_balance_map";

export type AnimatedBrollProps = {
  scene: AnimatedBrollScene;
  width: number;
  height: number;
  durationInFrames: number;
  fps: number;
  imageDataUri?: string;
};

export const defaultAnimatedBrollProps: AnimatedBrollProps = {
  scene: "balance_scale",
  width: 1920,
  height: 1080,
  durationInFrames: 150,
  fps: 30,
  imageDataUri: "",
};

const BaseArtwork: React.FC<{ imageDataUri?: string }> = ({ imageDataUri }) =>
  imageDataUri ? (
    <Img
      src={imageDataUri}
      style={{
        position: "absolute",
        inset: 0,
        width: "100%",
        height: "100%",
        objectFit: "cover",
      }}
    />
  ) : null;

const BalanceScaleScene: React.FC<{ imageDataUri?: string }> = ({ imageDataUri }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const tilt = Math.sin((frame / fps) * 2.1) * 4.5;
  const pulse = 0.65 + 0.35 * Math.sin(frame * 0.16);
  const rise = spring({ frame, fps, config: { damping: 14 } });

  return (
    <AbsoluteFill style={{ backgroundColor: "#080E1A" }}>
      <BaseArtwork imageDataUri={imageDataUri} />
      <svg width="1920" height="1080" viewBox="0 0 1920 1080" style={{ position: "absolute", inset: 0 }}>
        {/* Animated balance gauge arc & rocking needle at fulcrum */}
        <path
          d="M 800 320 A 180 180 0 0 1 1120 320"
          fill="none"
          stroke="rgba(245,158,11,0.45)"
          strokeWidth="3"
          strokeDasharray="10 10"
        />
        <line
          x1="960"
          y1="380"
          x2="960"
          y2="230"
          stroke="#FBBF24"
          strokeWidth="4"
          strokeLinecap="round"
          transform={`rotate(${tilt * 2.2} 960 380)`}
        />
        <circle cx="960" cy="380" r={12 + 4 * pulse} fill="#F59E0B" opacity={0.85} />
        {/* Animated energy rings pulsing over left (seats) & right (population) pans */}
        <ellipse
          cx="480"
          cy={590 - tilt * 6}
          rx={210 * rise}
          ry={34 * rise}
          fill="none"
          stroke="#F59E0B"
          strokeWidth="3"
          opacity={0.45 * pulse}
        />
        <ellipse
          cx="1440"
          cy={550 + tilt * 6}
          rx={220 * rise}
          ry={36 * rise}
          fill="none"
          stroke="#60A5FA"
          strokeWidth="3"
          opacity={0.55 * pulse}
        />
      </svg>
    </AbsoluteFill>
  );
};

const CivicHubsScene: React.FC<{ imageDataUri?: string }> = ({ imageDataUri }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // Sequential reveal: School (0..38) -> Arrow1 (30..65) -> Factory (55..90) -> Arrow2 (82..115) -> Hospital (105..145)
  const schoolReveal = interpolate(frame, [0, 32], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const a1 = interpolate(frame, [26, 60], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const factoryReveal = interpolate(frame, [52, 82], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const a2 = interpolate(frame, [78, 112], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const hospitalReveal = interpolate(frame, [104, 134], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });

  const fPop = spring({ frame: Math.max(0, frame - 52), fps, config: { damping: 14 } });
  const hPop = spring({ frame: Math.max(0, frame - 104), fps, config: { damping: 14 } });

  return (
    <AbsoluteFill style={{ backgroundColor: "#080E1A" }}>
      {/* Dimmed blueprint base + bright animated progressive mask */}
      <div style={{ position: "absolute", inset: 0, opacity: 0.22 }}>
        <BaseArtwork imageDataUri={imageDataUri} />
      </div>
      <div
        style={{
          position: "absolute",
          inset: 0,
          clipPath: `inset(0 ${Math.max(0, (1 - Math.max(schoolReveal * 0.36, factoryReveal * 0.68, hospitalReveal)) * 100)}% 0 0)`,
        }}
      >
        <BaseArtwork imageDataUri={imageDataUri} />
      </div>
      <svg width="1920" height="1080" viewBox="0 0 1920 1080" style={{ position: "absolute", inset: 0 }}>
        {/* Animated Arrow 1: School -> Factory */}
        {a1 > 0.02 && (
          <>
            <line x1="600" y1="540" x2={600 + 185 * a1} y2="540" stroke="#FBBF24" strokeWidth="6" strokeLinecap="round" />
            <circle cx={600 + 185 * a1} cy="540" r="11" fill="#FEF08A" />
          </>
        )}
        {/* Animated Arrow 2: Factory -> Hospital */}
        {a2 > 0.02 && (
          <>
            <line x1="1135" y1="540" x2={1135 + 185 * a2} y2="540" stroke="#FBBF24" strokeWidth="6" strokeLinecap="round" />
            <circle cx={1135 + 185 * a2} cy="540" r="11" fill="#FEF08A" />
          </>
        )}
        {/* Activation halos as arrows arrive */}
        {fPop > 0.05 && (
          <circle cx="960" cy="540" r={175 * fPop} fill="none" stroke="#F59E0B" strokeWidth="3" opacity={0.45 * (1 - fPop * 0.5)} />
        )}
        {hPop > 0.05 && (
          <circle cx="1550" cy="540" r={175 * hPop} fill="none" stroke="#60A5FA" strokeWidth="3" opacity={0.45 * (1 - hPop * 0.5)} />
        )}
      </svg>
    </AbsoluteFill>
  );
};

const HemicycleExpansionScene: React.FC<{ imageDataUri?: string }> = ({ imageDataUri }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // Phase 1: Inner blue hemicycle glows (0..25)
  // Phase 2: Radial wave bumps outward from inner blue ring to outer gold ring (22..95)
  const bump = spring({ frame: Math.max(0, frame - 22), fps, config: { damping: 12, stiffness: 70 } });
  const outerClipR = interpolate(bump, [0, 1], [290, 920]);
  const waveScale = interpolate(bump, [0, 1], [0.46, 1.0]);
  const pulse = 0.6 + 0.4 * Math.sin(frame * 0.14);

  return (
    <AbsoluteFill style={{ backgroundColor: "#080E1A" }}>
      {/* Dimmed background grid */}
      <div style={{ position: "absolute", inset: 0, opacity: 0.28 }}>
        <BaseArtwork imageDataUri={imageDataUri} />
      </div>
      {/* Inner Blue Hemicycle always crisp; Outer Golden Hemicycle expands radially via circle clipPath */}
      <div
        style={{
          position: "absolute",
          inset: 0,
          clipPath: `circle(${outerClipR}px at 960px 835px)`,
        }}
      >
        <BaseArtwork imageDataUri={imageDataUri} />
      </div>
      <svg width="1920" height="1080" viewBox="0 0 1920 1080" style={{ position: "absolute", inset: 0 }}>
        {/* Expanding Golden Shockwave Arc from blue ring -> yellow ring */}
        <g transform={`translate(960, 835) scale(${waveScale}) translate(-960, -835)`} opacity={interpolate(bump, [0, 0.2, 0.9, 1], [0, 0.9, 0.6, 0.25])}>
          <path
            d="M 270 835 A 690 690 0 0 1 1650 835"
            fill="none"
            stroke="#FBBF24"
            strokeWidth="5"
          />
        </g>
        {/* Subtle pulsing inner blue halo */}
        <path
          d="M 650 835 A 310 310 0 0 1 1270 835"
          fill="none"
          stroke="#60A5FA"
          strokeWidth="3"
          opacity={0.5 * pulse}
        />
      </svg>
    </AbsoluteFill>
  );
};

const ConstituencyGridScene: React.FC<{ imageDataUri?: string }> = ({ imageDataUri }) => {
  const frame = useCurrentFrame();
  const rot = frame * 0.7;
  const scanX = interpolate(frame % 90, [0, 90], [180, 1740]);
  const pulse = 0.6 + 0.4 * Math.sin(frame * 0.16);
  return (
    <AbsoluteFill style={{ backgroundColor: "#080E1A" }}>
      <BaseArtwork imageDataUri={imageDataUri} />
      <svg width="1920" height="1080" viewBox="0 0 1920 1080" style={{ position: "absolute", inset: 0 }}>
        <circle
          cx="1320"
          cy="540"
          r="330"
          fill="none"
          stroke="rgba(245,158,11,0.55)"
          strokeWidth="3"
          strokeDasharray="24 18"
          transform={`rotate(${rot} 1320 540)`}
        />
        <circle
          cx="1320"
          cy="540"
          r="240"
          fill="none"
          stroke="rgba(96,165,250,0.55)"
          strokeWidth="2.5"
          strokeDasharray="14 20"
          transform={`rotate(${-rot * 1.2} 1320 540)`}
        />
        <line x1={scanX} y1="120" x2={scanX} y2="960" stroke="rgba(245,158,11,0.35)" strokeWidth="3" />
        <circle cx="760" cy="520" r={10 + 5 * pulse} fill="#FBBF24" opacity="0.85" />
      </svg>
    </AbsoluteFill>
  );
};

const ParliamentBlueprintScene: React.FC<{ imageDataUri?: string }> = ({ imageDataUri }) => {
  const frame = useCurrentFrame();
  const reveal = interpolate(frame, [0, 48], [0, 1], { extrapolateRight: "clamp" });
  const pulse = 0.55 + 0.45 * Math.sin(frame * 0.14);
  return (
    <AbsoluteFill style={{ backgroundColor: "#080E1A" }}>
      <div style={{ position: "absolute", inset: 0, opacity: 0.25 }}>
        <BaseArtwork imageDataUri={imageDataUri} />
      </div>
      <div style={{ position: "absolute", inset: 0, clipPath: `inset(0 ${(1 - reveal) * 100}% 0 0)` }}>
        <BaseArtwork imageDataUri={imageDataUri} />
      </div>
      <svg width="1920" height="1080" viewBox="0 0 1920 1080" style={{ position: "absolute", inset: 0 }}>
        <circle cx="960" cy="360" r={140 + 18 * pulse} fill="none" stroke="#FBBF24" strokeWidth="2.5" opacity={0.45 * pulse} />
        <line x1={1920 * reveal} y1="80" x2={1920 * reveal} y2="1000" stroke="#60A5FA" strokeWidth="3" opacity={reveal < 0.98 ? 0.7 : 0} />
      </svg>
    </AbsoluteFill>
  );
};

const PopulationVsFrozenScene: React.FC<{ imageDataUri?: string }> = ({ imageDataUri }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const c1 = spring({ frame, fps, config: { damping: 14 } });
  const c2 = spring({ frame: Math.max(0, frame - 16), fps, config: { damping: 14 } });
  const c3 = spring({ frame: Math.max(0, frame - 32), fps, config: { damping: 14 } });
  const lockPop = spring({ frame: Math.max(0, frame - 48), fps, config: { damping: 12 } });
  const pulse = 0.6 + 0.4 * Math.sin(frame * 0.15);

  // Use vertical clipPath bands for the 3 rising columns + right lock box
  const leftRevealTop = Math.round((1 - Math.max(c1 * 0.35, c2 * 0.65, c3)) * 85);

  return (
    <AbsoluteFill style={{ backgroundColor: "#080E1A" }}>
      <div style={{ position: "absolute", inset: 0, opacity: 0.25 }}>
        <BaseArtwork imageDataUri={imageDataUri} />
      </div>
      <div style={{ position: "absolute", inset: 0, clipPath: `inset(${leftRevealTop}% 0 0 0)` }}>
        <BaseArtwork imageDataUri={imageDataUri} />
      </div>
      <svg width="1920" height="1080" viewBox="0 0 1920 1080" style={{ position: "absolute", inset: 0 }}>
        {/* Golden lock pulse ring on the right frozen parliament */}
        {lockPop > 0.1 && (
          <circle
            cx="1425"
            cy="525"
            r={95 + 30 * pulse}
            fill="none"
            stroke="#F59E0B"
            strokeWidth="3.5"
            opacity={0.55 * lockPop * pulse}
          />
        )}
      </svg>
    </AbsoluteFill>
  );
};

const IndiaBalanceMapScene: React.FC<{ imageDataUri?: string }> = ({ imageDataUri }) => {
  const frame = useCurrentFrame();
  const ringRot = frame * 0.6;
  const arcOffset = -frame * 6;
  const pulse = 1 + 0.28 * Math.sin(frame * 0.14);

  return (
    <AbsoluteFill style={{ backgroundColor: "#080E1A" }}>
      <BaseArtwork imageDataUri={imageDataUri} />
      <svg width="1920" height="1080" viewBox="0 0 1920 1080" style={{ position: "absolute", inset: 0 }}>
        <circle
          cx="960"
          cy="540"
          r="390"
          fill="none"
          stroke="rgba(96,165,250,0.45)"
          strokeWidth="2.5"
          strokeDasharray="24 18"
          transform={`rotate(${ringRot} 960 540)`}
        />
        <circle
          cx="960"
          cy="540"
          r="460"
          fill="none"
          stroke="rgba(245,158,11,0.35)"
          strokeWidth="2"
          strokeDasharray="14 22"
          transform={`rotate(${-ringRot * 0.8} 960 540)`}
        />
        <path
          d="M 885 330 Q 1080 510 895 795"
          fill="none"
          stroke="#FBBF24"
          strokeWidth="4"
          strokeDasharray="28 36"
          strokeDashoffset={arcOffset}
        />
        <path
          d="M 895 795 Q 720 530 885 330"
          fill="none"
          stroke="#60A5FA"
          strokeWidth="4"
          strokeDasharray="28 36"
          strokeDashoffset={arcOffset}
        />
        <circle cx="885" cy="330" r={11 * pulse} fill="#60A5FA" opacity="0.85" />
        <circle cx="895" cy="795" r={11 * pulse} fill="#FBBF24" opacity="0.85" />
      </svg>
    </AbsoluteFill>
  );
};

export const AnimatedBroll: React.FC<AnimatedBrollProps> = (props) => {
  switch (props.scene) {
    case "balance_scale":
      return <BalanceScaleScene imageDataUri={props.imageDataUri} />;
    case "civic_hubs":
      return <CivicHubsScene imageDataUri={props.imageDataUri} />;
    case "constituency_grid":
      return <ConstituencyGridScene imageDataUri={props.imageDataUri} />;
    case "hemicycle_expansion":
      return <HemicycleExpansionScene imageDataUri={props.imageDataUri} />;
    case "parliament_blueprint":
      return <ParliamentBlueprintScene imageDataUri={props.imageDataUri} />;
    case "population_vs_frozen":
      return <PopulationVsFrozenScene imageDataUri={props.imageDataUri} />;
    case "india_balance_map":
      return <IndiaBalanceMapScene imageDataUri={props.imageDataUri} />;
    default:
      return <BalanceScaleScene imageDataUri={props.imageDataUri} />;
  }
};
