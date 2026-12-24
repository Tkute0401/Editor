import React from "react";
import {
  AbsoluteFill,
  Easing,
  Img,
  interpolate,
  Sequence,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export type DemoBeat = {
  id: string;
  startSec: number;
  durSec: number;
  caption: string;
};

export type DirectedDemoProps = {
  width: number;
  height: number;
  fps: number;
  durationInFrames: number;
};

const BEATS: DemoBeat[] = [
  { id: "hook", startSec: 0.0, durSec: 4.23, caption: "90% OF ADS BURN MONEY IN 2 SECONDS" },
  { id: "problem", startSec: 4.23, durSec: 5.4, caption: "SLOW INTROS KILL YOUR CTR" },
  { id: "turn", startSec: 9.63, durSec: 4.66, caption: "THE 3-SECOND AGENCY FRAMEWORK" },
  { id: "pillar1", startSec: 14.29, durSec: 5.52, caption: "01. CALL OUT THE PAIN ON FRAME 1" },
  { id: "pillar2", startSec: 19.81, durSec: 5.67, caption: "02. PROOF OVER PROMISES (3.4x ROAS)" },
  { id: "cta", startSec: 25.48, durSec: 4.23, caption: "COMMENT 'SCALE' FOR THE PLAYBOOK" },
];

export const defaultDirectedDemoProps: DirectedDemoProps = {
  width: 1080,
  height: 1920,
  fps: 30,
  durationInFrames: 891,
};

const EASE_OUT = Easing.bezier(0.16, 1, 0.3, 1);
const EASE_IN = Easing.bezier(0.7, 0, 0.84, 0);

/** Hand-drawn / cartoon mascot sprite with spring entrance, squash-stretch, hover & red glow */
const CartoonMascot: React.FC<{
  x: number;
  y: number;
  scale?: number;
  rotateDeg?: number;
  squashX?: number;
  squashY?: number;
}> = ({ x, y, scale = 1, rotateDeg = 0, squashX = 1, squashY = 1 }) => {
  const frame = useCurrentFrame();
  const glow = 0.5 + 0.5 * Math.abs(Math.sin(frame * 0.25));
  return (
    <div
      style={{
        position: "absolute",
        left: x,
        top: y,
        width: 340,
        height: 452,
        transform: `translate(-50%, -50%) rotate(${rotateDeg}deg) scale(${scale * squashX}, ${scale * squashY})`,
        filter: `drop-shadow(0 18px 28px rgba(239,68,68,${0.3 + 0.35 * glow})) drop-shadow(0 14px 24px rgba(0,0,0,0.65))`,
        pointerEvents: "none",
      }}
    >
      <Img
        src={staticFile("chibi_ultron.png")}
        style={{ width: "100%", height: "100%", objectFit: "contain" }}
      />
    </div>
  );
};

const SafeCaptions: React.FC<{ text: string; frame: number; totalFrames: number }> = ({
  text,
  frame,
  totalFrames,
}) => {
  const words = text.split(" ");
  const activeIdx = Math.min(
    words.length - 1,
    Math.floor((frame / Math.max(1, totalFrames * 0.85)) * words.length)
  );
  return (
    <div
      style={{
        position: "absolute",
        bottom: 390,
        left: 72,
        right: 72,
        display: "flex",
        justifyContent: "center",
        flexWrap: "wrap",
        gap: "10px 14px",
        padding: "18px 28px",
        borderRadius: 24,
        backgroundColor: "rgba(9, 13, 24, 0.9)",
        border: "1px solid rgba(255,255,255,0.16)",
        boxShadow: "0 18px 40px rgba(0,0,0,0.5)",
      }}
    >
      {words.map((w, i) => {
        const active = i === activeIdx;
        return (
          <span
            key={i}
            style={{
              fontFamily: "Inter, Segoe UI, Arial, sans-serif",
              fontWeight: 800,
              fontSize: 40,
              letterSpacing: 0.5,
              color: active ? "#FBBF24" : "#F8FAFC",
              transform: active ? "scale(1.08)" : "scale(1)",
              textShadow: active ? "0 0 18px rgba(251,191,36,0.55)" : "none",
            }}
          >
            {w}
          </span>
        );
      })}
    </div>
  );
};

const BeatWrapper: React.FC<{
  durFrames: number;
  hasEntryWhip?: boolean;
  warmBg?: boolean;
  caption: string;
  children: React.ReactNode;
}> = ({ durFrames, hasEntryWhip = true, warmBg = false, caption, children }) => {
  const frame = useCurrentFrame();

  const camScale = interpolate(frame, [0, durFrames], [1.0, 1.06], {
    easing: EASE_OUT,
    extrapolateRight: "clamp",
  });
  const whipBlur = hasEntryWhip && frame < 4 ? (4 - frame) * 4 : 0;
  const entryScale =
    hasEntryWhip && frame < 6
      ? interpolate(frame, [0, 6], [1.14, 1.0], { easing: EASE_OUT })
      : 1.0;
  const exitOpacity =
    frame > durFrames - 5
      ? interpolate(frame, [durFrames - 5, durFrames], [1, 0.35], { easing: EASE_IN })
      : 1;

  return (
    <AbsoluteFill
      style={{
        backgroundColor: warmBg ? "#160D0D" : "#070B14",
        overflow: "hidden",
        opacity: exitOpacity,
      }}
    >
      <div
        style={{
          position: "absolute",
          inset: -120,
          background: warmBg
            ? "radial-gradient(circle at 30% 24%, rgba(239,68,68,0.28), transparent 52%), radial-gradient(circle at 80% 76%, rgba(56,189,248,0.18), transparent 50%)"
            : "radial-gradient(circle at 76% 24%, rgba(239,68,68,0.22), transparent 48%), radial-gradient(circle at 18% 72%, rgba(56,189,248,0.22), transparent 52%)",
          transform: `scale(${camScale * entryScale})`,
          filter: whipBlur > 0 ? `blur(${whipBlur}px)` : undefined,
        }}
      />
      <div
        style={{
          position: "absolute",
          inset: 0,
          backgroundImage:
            "linear-gradient(rgba(255,255,255,0.03) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.03) 1px, transparent 1px)",
          backgroundSize: "120px 120px",
          transform: `scale(${camScale})`,
        }}
      />
      <div
        style={{
          position: "absolute",
          inset: 0,
          transform: `scale(${camScale * entryScale})`,
          filter: whipBlur > 0 ? `blur(${whipBlur}px)` : undefined,
        }}
      >
        {children}
      </div>
      <SafeCaptions text={caption} frame={frame} totalFrames={durFrames} />
    </AbsoluteFill>
  );
};

const HookScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  // Cartoon mascot drops in from top with bouncy squash-and-stretch and lands on top of the card!
  const dropSp = spring({ frame, fps, config: { damping: 9, stiffness: 170 } });
  const cardSp = spring({ frame: Math.max(0, frame - 8), fps, config: { damping: 12, stiffness: 160 } });
  const impact = frame >= 12 && frame <= 18 ? 1.08 : 1.0;
  const hoverY = Math.sin(frame * 0.14) * 14;
  const tilt = Math.sin(frame * 0.1) * 5;
  const mascotY = interpolate(dropSp, [0, 1], [-180, 460]) + hoverY;

  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center", paddingTop: 180, paddingBottom: 240 }}>
      <div
        style={{
          width: 860,
          padding: "56px 46px 44px",
          borderRadius: 36,
          background: "linear-gradient(155deg, rgba(28,18,22,0.94), rgba(12,14,24,0.96))",
          border: "2px solid rgba(239,68,68,0.5)",
          boxShadow: "0 30px 90px rgba(0,0,0,0.7)",
          transform: `translateY(${interpolate(cardSp, [0, 1], [120, 0])}px) scale(${(0.92 + 0.08 * cardSp) * impact})`,
          textAlign: "center",
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
        }}
      >
        <div style={{ fontSize: 64, fontWeight: 900, color: "#F8FAFC", lineHeight: 1.08 }}>
          90% OF AD SPEND
        </div>
        <div style={{ marginTop: 8, fontSize: 70, fontWeight: 900, color: "#FBBF24", lineHeight: 1.08 }}>
          BURNS IN 2.0s
        </div>
        <div
          style={{
            marginTop: 32,
            padding: "20px 28px",
            borderRadius: 20,
            backgroundColor: "rgba(239,68,68,0.18)",
            border: "1px solid rgba(239,68,68,0.5)",
            color: "#FCA5A5",
            fontSize: 40,
            fontWeight: 800,
          }}
        >
          CTR: 0.4% &nbsp;|&nbsp; ROAS: 0.8x
        </div>
      </div>
      <CartoonMascot
        x={540 + Math.sin(frame * 0.07) * 35}
        y={mascotY}
        scale={1.15}
        rotateDeg={tilt}
        squashX={frame < 16 ? 1.06 : 1.0}
        squashY={frame < 16 ? 0.94 : 1.0}
      />
    </AbsoluteFill>
  );
};

const ProblemScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const s = spring({ frame, fps, config: { damping: 14, stiffness: 140 } });
  const drawProg = interpolate(frame, [6, 52], [0, 1], { easing: EASE_OUT, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  // Mascot slides down along the dropping curve!
  const mx = 160 + 680 * drawProg;
  const my = 600 + 270 * Math.pow(drawProg, 0.7) + Math.sin(frame * 0.2) * 10;

  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center", paddingBottom: 220 }}>
      <div
        style={{
          width: 880,
          padding: "46px 44px",
          borderRadius: 36,
          background: "linear-gradient(160deg, rgba(19,27,46,0.95), rgba(9,13,24,0.97))",
          border: "1px solid rgba(56,189,248,0.28)",
          boxShadow: "0 30px 90px rgba(0,0,0,0.65)",
          transform: `translateY(${interpolate(s, [0, 1], [110, 0])}px)`,
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
        }}
      >
        <div style={{ color: "#F87171", fontSize: 28, fontWeight: 800, letterSpacing: 2, textAlign: "center" }}>
          RETENTION DROP-OFF
        </div>
        <div style={{ color: "#F8FAFC", fontSize: 62, fontWeight: 900, textAlign: "center", marginTop: 10 }}>
          WHY VIEWERS SWIPE
        </div>
        <svg width="790" height="330" viewBox="0 0 790 330" style={{ marginTop: 22 }}>
          <path d="M 40 45 C 180 230, 380 275, 750 295" fill="none" stroke="rgba(248,113,113,0.22)" strokeWidth="12" strokeLinecap="round" />
          <path
            d="M 40 45 C 180 230, 380 275, 750 295"
            fill="none"
            stroke="#F87171"
            strokeWidth="12"
            strokeLinecap="round"
            strokeDasharray="820"
            strokeDashoffset={820 * (1 - drawProg)}
          />
        </svg>
        <div
          style={{
            marginTop: 12,
            padding: "18px 28px",
            borderRadius: 18,
            backgroundColor: "rgba(153,27,27,0.7)",
            border: "1px solid rgba(248,113,113,0.5)",
            color: "#FECACA",
            fontSize: 34,
            fontWeight: 800,
            textAlign: "center",
          }}
        >
          AVG HOLD: 1.4s (SCROLL-PAST)
        </div>
      </div>
      <CartoonMascot x={mx} y={my} scale={0.78} rotateDeg={14 * drawProg} />
    </AbsoluteFill>
  );
};

const TurnScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const layers = [
    { label: "01. HOOK", sub: "0.0s – 1.5s Pattern Interrupt", bg: "linear-gradient(135deg,#0284C7,#38BDF8)", delay: 0 },
    { label: "02. RETENTION", sub: "Kinetic Resets + Sound Weight", bg: "linear-gradient(135deg,#1D4ED8,#3B82F6)", delay: 5 },
    { label: "03. OFFER", sub: "Proof-First Conversion CTA", bg: "linear-gradient(135deg,#0F172A,#1E293B)", delay: 10 },
  ];
  const mascotX = interpolate(frame, [0, 40], [180, 860], { easing: EASE_OUT, extrapolateRight: "clamp" });
  const mascotY = 390 + Math.sin(frame * 0.16) * 18;

  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center", paddingTop: 110, paddingBottom: 220, fontFamily: "Inter, Segoe UI, Arial, sans-serif" }}>
      <div style={{ color: "#38BDF8", fontSize: 34, fontWeight: 800, letterSpacing: 2 }}>THE 3-SECOND</div>
      <div style={{ color: "#F8FAFC", fontSize: 64, fontWeight: 900, marginBottom: 38 }}>AGENCY FRAMEWORK</div>
      <div style={{ display: "flex", flexDirection: "column", gap: 22, width: 840 }}>
        {layers.map((l, idx) => {
          const sp = spring({ frame: Math.max(0, frame - l.delay), fps, config: { damping: 12, stiffness: 165 } });
          const bob = Math.sin(frame * 0.08 + idx * 1.4) * 6;
          return (
            <div
              key={l.label}
              style={{
                padding: "32px 38px",
                borderRadius: 28,
                background: l.bg,
                border: "1px solid rgba(255,255,255,0.2)",
                boxShadow: "0 24px 50px rgba(0,0,0,0.45)",
                transform: `translateY(${interpolate(sp, [0, 1], [120, 0]) + bob}px) scale(${0.9 + 0.1 * sp})`,
              }}
            >
              <div style={{ color: "#FFFFFF", fontSize: 42, fontWeight: 900 }}>{l.label}</div>
              <div style={{ color: "rgba(255,255,255,0.85)", fontSize: 28, fontWeight: 600, marginTop: 6 }}>{l.sub}</div>
            </div>
          );
        })}
      </div>
      <CartoonMascot x={mascotX} y={mascotY} scale={0.85} rotateDeg={-8 + Math.sin(frame * 0.12) * 5} />
    </AbsoluteFill>
  );
};

const Pillar1Scene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const leftSp = spring({ frame, fps, config: { damping: 14, stiffness: 140 } });
  const rightSp = spring({ frame: Math.max(0, frame - 6), fps, config: { damping: 11, stiffness: 180 } });
  // Mascot hops from left card to right winning card!
  const hop = interpolate(frame, [10, 42], [0, 1], { easing: EASE_OUT, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const mx = interpolate(hop, [0, 1], [290, 770]);
  const arc = Math.sin(hop * Math.PI) * 140;
  const my = 490 - arc + Math.sin(frame * 0.15) * 10;

  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center", paddingTop: 120, paddingBottom: 220, fontFamily: "Inter, Segoe UI, Arial, sans-serif" }}>
      <div style={{ color: "#38BDF8", fontSize: 30, fontWeight: 800, letterSpacing: 2 }}>PILLAR 01</div>
      <div style={{ color: "#F8FAFC", fontSize: 62, fontWeight: 900, marginBottom: 38 }}>PATTERN INTERRUPT</div>
      <div style={{ display: "flex", gap: 28, width: 880 }}>
        <div
          style={{
            flex: 1,
            padding: "46px 32px",
            borderRadius: 30,
            backgroundColor: "rgba(45,22,28,0.9)",
            border: "2px solid rgba(248,113,113,0.45)",
            transform: `translateY(${interpolate(leftSp, [0, 1], [100, 0])}px)`,
          }}
        >
          <div style={{ color: "#F87171", fontSize: 38, fontWeight: 900 }}>STATIC AD</div>
          <div style={{ color: "#E2E8F0", fontSize: 54, fontWeight: 900, marginTop: 32 }}>0.4% CTR</div>
          <div style={{ color: "#94A3B8", fontSize: 28, marginTop: 14 }}>Flat Hold • Linear</div>
        </div>
        <div
          style={{
            flex: 1,
            padding: "46px 32px",
            borderRadius: 30,
            backgroundColor: "rgba(14,52,44,0.92)",
            border: "2px solid rgba(52,211,153,0.7)",
            boxShadow: "0 0 40px rgba(52,211,153,0.2)",
            transform: `translateY(${interpolate(rightSp, [0, 1], [100, 0])}px) scale(${0.94 + 0.06 * rightSp})`,
          }}
        >
          <div style={{ color: "#34D399", fontSize: 38, fontWeight: 900 }}>DIRECTED</div>
          <div style={{ color: "#FFFFFF", fontSize: 54, fontWeight: 900, marginTop: 32 }}>2.8% CTR</div>
          <div style={{ color: "#A7F3D0", fontSize: 28, marginTop: 14 }}>0.4s Hook Cut • Spring</div>
        </div>
      </div>
      <CartoonMascot x={mx} y={my} scale={0.82} rotateDeg={Math.sin(hop * Math.PI) * 14} />
    </AbsoluteFill>
  );
};

const Pillar2Scene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const sp = spring({ frame, fps, config: { damping: 13, stiffness: 150 } });
  const prog = interpolate(frame, [4, 48], [0, 1], { easing: EASE_OUT, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const roas = (0.8 + (3.4 - 0.8) * prog).toFixed(1);
  // Mascot surfs along the rising ROAS bar!
  const mx = 220 + 640 * prog;
  const my = 470 + Math.sin(frame * 0.2) * 12;

  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center", paddingTop: 110, paddingBottom: 220, fontFamily: "Inter, Segoe UI, Arial, sans-serif" }}>
      <div style={{ color: "#38BDF8", fontSize: 30, fontWeight: 800, letterSpacing: 2 }}>PILLAR 02</div>
      <div style={{ color: "#F8FAFC", fontSize: 60, fontWeight: 900, marginBottom: 38 }}>PROOF OVER PROMISES</div>
      <div
        style={{
          width: 860,
          padding: "54px 48px",
          borderRadius: 34,
          background: "linear-gradient(155deg, rgba(19,29,48,0.95), rgba(10,15,28,0.98))",
          border: "2px solid rgba(56,189,248,0.45)",
          textAlign: "center",
          transform: `scale(${0.92 + 0.08 * sp})`,
        }}
      >
        <div style={{ color: "#34D399", fontSize: 120, fontWeight: 900, lineHeight: 1 }}>{roas}x ROAS</div>
        <div style={{ marginTop: 40, height: 42, borderRadius: 21, backgroundColor: "#1E293B", overflow: "hidden" }}>
          <div style={{ width: `${prog * 100}%`, height: "100%", borderRadius: 21, background: "linear-gradient(90deg,#10B981,#38BDF8)" }} />
        </div>
        <div style={{ color: "#BAE6FD", fontSize: 32, fontWeight: 800, marginTop: 28 }}>+312% 3-SECOND HOLD RATE</div>
      </div>
      <CartoonMascot x={mx} y={my} scale={0.85} rotateDeg={-6 + prog * 12} />
    </AbsoluteFill>
  );
};

const CtaScene: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const sp = spring({ frame, fps, config: { damping: 12, stiffness: 165 } });
  const btnSp = spring({ frame: Math.max(0, frame - 8), fps, config: { damping: 10, stiffness: 200 } });
  const hoverY = Math.sin(frame * 0.16) * 16;

  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center", paddingTop: 180, paddingBottom: 240, fontFamily: "Inter, Segoe UI, Arial, sans-serif" }}>
      <div
        style={{
          width: 860,
          padding: "54px 44px",
          borderRadius: 36,
          background: "linear-gradient(160deg, rgba(28,16,18,0.94), rgba(10,12,20,0.96))",
          border: "2px solid rgba(251,191,36,0.5)",
          textAlign: "center",
          transform: `scale(${0.9 + 0.1 * sp})`,
        }}
      >
        <div style={{ color: "#FDE047", fontSize: 38, fontWeight: 800 }}>WANT THE PLAYBOOK?</div>
        <div
          style={{
            marginTop: 24,
            display: "inline-block",
            padding: "22px 68px",
            borderRadius: 28,
            backgroundColor: "#EF4444",
            color: "#FFFFFF",
            fontSize: 64,
            fontWeight: 900,
            boxShadow: "0 18px 45px rgba(239,68,68,0.5)",
            transform: `scale(${btnSp})`,
          }}
        >
          COMMENT "SCALE"
        </div>
        <div style={{ color: "#CBD5E1", fontSize: 30, fontWeight: 600, marginTop: 22 }}>Sent straight to your DMs</div>
      </div>
      <CartoonMascot x={540} y={480 + hoverY} scale={1.15} rotateDeg={Math.sin(frame * 0.11) * 6} />
    </AbsoluteFill>
  );
};

export const DirectedDemo: React.FC<DirectedDemoProps> = () => {
  const { fps } = useVideoConfig();

  const renderBeat = (b: DemoBeat, durFrames: number) => {
    switch (b.id) {
      case "hook":
        return <BeatWrapper durFrames={durFrames} hasEntryWhip={false} warmBg caption={b.caption}><HookScene /></BeatWrapper>;
      case "problem":
        return <BeatWrapper durFrames={durFrames} caption={b.caption}><ProblemScene /></BeatWrapper>;
      case "turn":
        return <BeatWrapper durFrames={durFrames} caption={b.caption}><TurnScene /></BeatWrapper>;
      case "pillar1":
        return <BeatWrapper durFrames={durFrames} caption={b.caption}><Pillar1Scene /></BeatWrapper>;
      case "pillar2":
        return <BeatWrapper durFrames={durFrames} caption={b.caption}><Pillar2Scene /></BeatWrapper>;
      default:
        return <BeatWrapper durFrames={durFrames} warmBg caption={b.caption}><CtaScene /></BeatWrapper>;
    }
  };

  return (
    <AbsoluteFill style={{ backgroundColor: "#070B14" }}>
      {BEATS.map((b) => {
        const from = Math.round(b.startSec * fps);
        const durFrames = Math.round(b.durSec * fps);
        return (
          <Sequence key={b.id} from={from} durationInFrames={durFrames}>
            {renderBeat(b, durFrames)}
          </Sequence>
        );
      })}
    </AbsoluteFill>
  );
};
