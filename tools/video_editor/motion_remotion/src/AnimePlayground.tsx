import React from "react";
import {
  AbsoluteFill,
  Easing,
  Img,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export type AnimePlaygroundProps = {
  width: number;
  height: number;
  fps: number;
  durationInFrames: number;
};

export const defaultAnimePlaygroundProps: AnimePlaygroundProps = {
  width: 1080,
  height: 1920,
  fps: 30,
  durationInFrames: 450,
};

const EASE_OUT = Easing.bezier(0.16, 1, 0.3, 1);

const BEAT_CAPTIONS = [
  { start: 0, end: 105, tag: "AFTER SCHOOL", text: "GOLDEN HOUR AT THE PARK" },
  { start: 105, end: 225, tag: "HEY THERE!", text: "FRIENDS MEET AT THE SWINGS" },
  { start: 225, end: 340, tag: "ZERO SCREENS", text: "LAUGHING, JUMPING, PLAYING" },
  { start: 340, end: 450, tag: "CHILDHOOD", text: "MAKE EVERY EVENING COUNT" },
];

export const AnimePlayground: React.FC<AnimePlaygroundProps> = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const t = frame / fps;

  // Dynamic pose & expression switching from sliced model sheets!
  // Shot 1 (0-105): Boy waving (pose_0) + Girl holding ball (pose_0)
  // Shot 2 (105-225): Boy running (pose_1) -> side profile (pose_2) + Girl cheering (pose_1), close-up reaction inset!
  // Shot 3 (225-340): Girl mid-jump (pose_1) + Boy running (pose_1), close-up expression inset!
  // Shot 4 (340-450): Wide pull-back, Boy waving (pose_0) + Girl holding ball (pose_0)
  const boyPose =
    frame < 105
      ? "sprites/boy_pose_0.png"
      : frame < 185
        ? "sprites/boy_pose_1.png"
        : frame < 225
          ? "sprites/boy_pose_2.png"
          : frame < 340
            ? "sprites/boy_pose_1.png"
            : "sprites/boy_pose_0.png";

  const girlPose =
    frame < 105
      ? "sprites/girl_pose_0.png"
      : frame < 225
        ? "sprites/girl_pose_2.png"
        : frame < 340
          ? "sprites/girl_pose_1.png"
          : "sprites/girl_pose_0.png";

  // Expression reaction bubble cycles through the 4 sliced headshots!
  const exprIdx = Math.floor(frame / 45) % 4;
  const activeExpr =
    frame >= 105 && frame < 225
      ? `sprites/boy_expr_${exprIdx}.png`
      : frame >= 225 && frame < 340
        ? `sprites/girl_expr_${exprIdx}.png`
        : null;

  let bgScale = 1.06;
  let bgX = 0;
  let bgY = 0;

  if (frame < 105) {
    const p = EASE_OUT(frame / 105);
    bgScale = interpolate(p, [0, 1], [1.02, 1.12]);
    bgX = interpolate(p, [0, 1], [18, -10]);
    bgY = interpolate(p, [0, 1], [-24, 10]);
  } else if (frame < 225) {
    const p = EASE_OUT((frame - 105) / 120);
    bgScale = interpolate(p, [0, 1], [1.18, 1.26]);
    bgX = interpolate(p, [0, 1], [70, 35]);
    bgY = interpolate(p, [0, 1], [-15, -35]);
  } else if (frame < 340) {
    const p = EASE_OUT((frame - 225) / 115);
    bgScale = interpolate(p, [0, 1], [1.22, 1.16]);
    bgX = interpolate(p, [0, 1], [-75, -30]);
    bgY = interpolate(p, [0, 1], [-20, -5]);
  } else {
    const p = EASE_OUT((frame - 340) / 110);
    bgScale = interpolate(p, [0, 1], [1.14, 1.04]);
    bgX = interpolate(p, [0, 1], [-12, 0]);
    bgY = interpolate(p, [0, 1], [8, 0]);
  }

  const cutLocal =
    frame >= 105 && frame < 109
      ? 109 - frame
      : frame >= 225 && frame < 229
        ? 229 - frame
        : frame >= 340 && frame < 344
          ? 344 - frame
          : 0;
  const whipBlur = cutLocal * 3.5;

  const boyIn = spring({ frame: Math.max(0, frame - 4), fps, config: { damping: 11, stiffness: 150 } });
  const boyHop = Math.abs(Math.sin(t * 4.5)) * 28;
  const boySq = boyHop < 5 ? 1.05 : 0.97;
  const boyTilt = Math.sin(t * 4.5) * 3.0;
  const boyBaseX =
    frame < 105
      ? 310
      : frame < 225
        ? interpolate(frame, [105, 225], [260, 460])
        : frame < 340
          ? 185
          : 310;
  const boyBaseY = frame >= 105 && frame < 225 ? 1050 : 1120;
  const boyScale = frame >= 105 && frame < 225 ? 1.24 : frame >= 225 && frame < 340 ? 0.88 : 1.02;

  const girlIn = spring({ frame: Math.max(0, frame - 10), fps, config: { damping: 10, stiffness: 145 } });
  const girlJump = Math.abs(Math.sin(t * 3.8 + 0.8)) * 58;
  const girlSq = girlJump < 8 ? 1.06 : 0.96;
  const girlTilt = Math.sin(t * 3.8) * 4.2;
  const girlBaseX =
    frame < 105
      ? 760
      : frame < 225
        ? 880
        : frame < 340
          ? interpolate(frame, [225, 340], [720, 590])
          : 760;
  const girlBaseY = frame >= 225 && frame < 340 ? 1015 : 1085;
  const girlScale = frame >= 225 && frame < 340 ? 1.22 : frame >= 105 && frame < 225 ? 0.86 : 1.02;

  const motes = Array.from({ length: 14 }).map((_, i) => {
    const mx = ((i * 197 + t * (28 + (i % 4) * 9)) % 1140) - 30;
    const my = 220 + ((i * 137) % 1150) + Math.sin(t * 1.8 + i) * 28;
    const sz = 10 + (i % 4) * 5;
    const op = 0.25 + 0.45 * Math.abs(Math.sin(t * 1.5 + i));
    return { mx, my, sz, op };
  });

  const activeBeat = BEAT_CAPTIONS.find((b) => frame >= b.start && frame < b.end) || BEAT_CAPTIONS[0];
  const exprPop = spring({ frame: frame % 45, fps, config: { damping: 11, stiffness: 180 } });

  return (
    <AbsoluteFill style={{ backgroundColor: "#1A1423", overflow: "hidden" }}>
      <div
        style={{
          position: "absolute",
          inset: -60,
          transform: `translate(${bgX}px, ${bgY}px) scale(${bgScale})`,
          filter: whipBlur > 0 ? `blur(${whipBlur}px)` : undefined,
        }}
      >
        <Img src={staticFile("anime_park_bg.jpg")} style={{ width: "100%", height: "100%", objectFit: "cover" }} />
      </div>

      <div
        style={{
          position: "absolute",
          inset: 0,
          background: "radial-gradient(circle at 80% 28%, rgba(253,186,116,0.34), transparent 56%)",
          mixBlendMode: "screen",
          pointerEvents: "none",
        }}
      />

      <div
        style={{
          position: "absolute",
          inset: 0,
          transform: `translate(${bgX * 1.35}px, ${bgY * 1.35}px)`,
          filter: whipBlur > 0 ? `blur(${whipBlur}px)` : undefined,
        }}
      >
        <div
          style={{
            position: "absolute",
            left: boyBaseX,
            top: boyBaseY + 265 * boyScale,
            width: 230 * boyScale,
            height: 44 * boyScale,
            transform: `translate(-50%, -50%) scale(${1.0 - boyHop * 0.005})`,
            borderRadius: "50%",
            backgroundColor: "rgba(20, 24, 16, 0.36)",
            filter: "blur(8px)",
          }}
        />
        <div
          style={{
            position: "absolute",
            left: boyBaseX,
            top: boyBaseY - boyHop + interpolate(boyIn, [0, 1], [160, 0]),
            width: 310 * boyScale,
            height: 580 * boyScale,
            transform: `translate(-50%, -50%) rotate(${boyTilt}deg) scale(${boySq}, ${2 - boySq})`,
            filter: "drop-shadow(0 10px 18px rgba(0,0,0,0.28))",
          }}
        >
          <Img src={staticFile(boyPose)} style={{ width: "100%", height: "100%", objectFit: "contain" }} />
        </div>

        <div
          style={{
            position: "absolute",
            left: girlBaseX,
            top: girlBaseY + 265 * girlScale,
            width: 240 * girlScale,
            height: 46 * girlScale,
            transform: `translate(-50%, -50%) scale(${1.0 - girlJump * 0.004})`,
            borderRadius: "50%",
            backgroundColor: "rgba(20, 24, 16, 0.36)",
            filter: "blur(8px)",
          }}
        />
        <div
          style={{
            position: "absolute",
            left: girlBaseX,
            top: girlBaseY - girlJump + interpolate(girlIn, [0, 1], [180, 0]),
            width: 320 * girlScale,
            height: 580 * girlScale,
            transform: `translate(-50%, -50%) rotate(${girlTilt}deg) scale(${girlSq}, ${2 - girlSq})`,
            filter: "drop-shadow(0 10px 18px rgba(0,0,0,0.28))",
          }}
        >
          <Img src={staticFile(girlPose)} style={{ width: "100%", height: "100%", objectFit: "contain" }} />
        </div>
      </div>

      {/* Anime Expression Reaction Bubble (top-right safe area) */}
      {activeExpr ? (
        <div
          style={{
            position: "absolute",
            top: 140,
            right: 68,
            width: 250,
            height: 250,
            borderRadius: "50%",
            backgroundColor: "rgba(255, 250, 240, 0.94)",
            border: "6px solid #F97316",
            boxShadow: "0 18px 40px rgba(0,0,0,0.45)",
            overflow: "hidden",
            transform: `scale(${0.7 + 0.3 * exprPop})`,
          }}
        >
          <Img src={staticFile(activeExpr)} style={{ width: "100%", height: "100%", objectFit: "contain" }} />
        </div>
      ) : null}

      {motes.map((m, idx) => (
        <div
          key={idx}
          style={{
            position: "absolute",
            left: m.mx,
            top: m.my,
            width: m.sz,
            height: m.sz,
            borderRadius: "50%",
            background: "radial-gradient(circle, rgba(254,240,138,0.95), rgba(251,146,60,0))",
            opacity: m.op,
            pointerEvents: "none",
          }}
        />
      ))}

      <div
        style={{
          position: "absolute",
          bottom: 390,
          left: 72,
          right: 72,
          textAlign: "center",
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
        }}
      >
        <div
          style={{
            display: "inline-block",
            padding: "8px 22px",
            borderRadius: 999,
            backgroundColor: "#F97316",
            color: "#FFFFFF",
            fontSize: 26,
            fontWeight: 900,
            letterSpacing: 1.5,
            boxShadow: "0 8px 20px rgba(0,0,0,0.28)",
          }}
        >
          {activeBeat.tag}
        </div>
        <div
          style={{
            marginTop: 14,
            padding: "16px 26px",
            borderRadius: 22,
            backgroundColor: "rgba(15, 23, 42, 0.86)",
            border: "2px solid rgba(255,255,255,0.22)",
            color: "#FFFFFF",
            fontSize: 38,
            fontWeight: 900,
            boxShadow: "0 16px 36px rgba(0,0,0,0.45)",
          }}
        >
          {activeBeat.text}
        </div>
      </div>
    </AbsoluteFill>
  );
};
