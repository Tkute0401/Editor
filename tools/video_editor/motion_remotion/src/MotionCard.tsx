import React from "react";
import {
  AbsoluteFill,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export type MotionTemplate =
  | "title_card"
  | "stat_card"
  | "callout"
  | "split_label"
  | "glow_statement"
  | "numbered_card"
  | "kinetic_slate"
  | "borderless_glow"
  | "sunburst_collage"
  | "growth_bars_scene"
  | "carousel_cards"
  | "crt_monitor_frame"
  | "hook_collage_opener"
  | "glass_toast"
  | "terminal_toast"
  | "kinetic_callout_svg"
  | "code_diff_scene";

export type WordTimingItem = {
  word: string;
  start: number;
  end: number;
};

export type MotionCardProps = {
  template: MotionTemplate;
  headline: string;
  subtext: string;
  accentColor: string;
  width: number;
  height: number;
  durationInFrames: number;
  fps: number;
  yAnchor?: "top" | "middle" | "bottom" | "chest_glow" | "fullscreen";
  badgeText?: string;
  wordTimings?: WordTimingItem[];
  imageDataUris?: string[];
  tiltDeg?: number;
  watermarkZones?: string[];
};

export const defaultMotionCardProps: MotionCardProps = {
  template: "title_card",
  headline: "KEY INSIGHT",
  subtext: "",
  accentColor: "#FFD600",
  width: 1080,
  height: 1920,
  durationInFrames: 60,
  fps: 30,
  yAnchor: "top",
  badgeText: "",
  wordTimings: [],
  imageDataUris: [],
  tiltDeg: 0,
  watermarkZones: [],
};

function anchorPaddingTop(yAnchor: MotionCardProps["yAnchor"], isVertical: boolean): string {
  switch (yAnchor) {
    case "chest_glow":
      return isVertical ? "1120px" : "66%";
    case "middle":
      return isVertical ? "806px" : "36%";
    case "bottom":
      return isVertical ? "1420px" : "74%";
    default:
      return isVertical ? "220px" : "6%";
  }
}

export const MotionCard: React.FC<MotionCardProps> = ({
  template,
  headline,
  subtext,
  accentColor,
  yAnchor = "top",
  badgeText = "",
  wordTimings = [],
  imageDataUris = [],
  tiltDeg = 0,
  watermarkZones = [],
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames, width, height } = useVideoConfig();
  const elapsedSec = frame / Math.max(1, fps);

  const enter = spring({
    frame,
    fps,
    config: { damping: 14, stiffness: 185, mass: 0.72 },
  });

  const exitStart = Math.max(10, durationInFrames - 8);
  const exitOpacity = interpolate(frame, [exitStart, durationInFrames - 1], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const translateY = interpolate(enter, [0, 1], [44, 0]);
  const scale = interpolate(enter, [0, 1], [0.91, 1]);
  const isVertical = height > width;
  const baseFontSize = Math.round((isVertical ? width : height) * 0.052);
  const rotCss = Math.abs(tiltDeg) > 0.05 ? ` rotate(${tiltDeg}deg)` : "";

  if (template === "borderless_glow") {
    const words = headline.trim().split(/\s+/).filter(Boolean);
    const totalDurSec = durationInFrames / Math.max(1, fps);
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "transparent",
          justifyContent: "flex-start",
          alignItems: "center",
          paddingTop: anchorPaddingTop(yAnchor || "chest_glow", isVertical),
        }}
      >
        <div
          style={{
            opacity: enter * exitOpacity,
            transform: `translateY(${translateY}px) scale(${scale})${rotCss}`,
            background: "radial-gradient(ellipse at center, rgba(6,10,18,0.68) 0%, rgba(6,10,18,0.28) 55%, rgba(6,10,18,0) 80%)",
            padding: "28px 46px",
            maxWidth: "90%",
            textAlign: "center",
            fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          }}
        >
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              justifyContent: "center",
              gap: "12px 16px",
            }}
          >
            {words.map((w, idx) => {
              const wt = wordTimings[idx];
              const wStart = wt ? wt.start : (idx / Math.max(1, words.length)) * (totalDurSec * 0.78);
              const active = elapsedSec >= wStart;
              const isAccent = idx >= words.length - Math.max(1, Math.floor(words.length / 3));
              return (
                <span
                  key={`${w}_${idx}`}
                  style={{
                    fontSize: Math.round(baseFontSize * 1.18),
                    fontWeight: 900,
                    letterSpacing: -0.8,
                    lineHeight: 1.08,
                    textTransform: "uppercase",
                    color: active ? (isAccent ? accentColor : "#FFFFFF") : "rgba(255,255,255,0.42)",
                    textShadow: active
                      ? `0 0 28px ${accentColor}, 0 4px 16px rgba(0,0,0,0.85)`
                      : "0 2px 10px rgba(0,0,0,0.65)",
                    transform: active ? "scale(1.04)" : "scale(0.98)",
                    transition: "none",
                  }}
                >
                  {w}
                </span>
              );
            })}
          </div>
          {subtext ? (
            <div
              style={{
                marginTop: 10,
                color: accentColor,
                fontSize: Math.round(baseFontSize * 0.52),
                fontWeight: 800,
                letterSpacing: 1.2,
                textTransform: "uppercase",
                textShadow: "0 2px 14px rgba(0,0,0,0.9)",
              }}
            >
              {subtext}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "hook_collage_opener") {
    const words = headline.trim().split(/\s+/).filter(Boolean);
    const totalDurSec = durationInFrames / Math.max(1, fps);
    const pulse = 0.55 + 0.45 * Math.sin((frame / Math.max(1, fps)) * Math.PI * 5.0);
    const barPct = interpolate(frame, [4, Math.min(durationInFrames - 4, 24)], [0, 100], {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
    });
    const cards = (imageDataUris || []).slice(0, 3);
    const isFs = yAnchor === "fullscreen";
    return (
      <AbsoluteFill
        style={{
          background: isFs
            ? "radial-gradient(circle at 50% 35%, #161B26 0%, #0A0D14 75%)"
            : "transparent",
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          opacity: exitOpacity,
        }}
      >
        {/* Subtle animated halftone/editorial grid across top zone or fullscreen */}
        <AbsoluteFill
          style={{
            height: isFs ? "100%" : "44%",
            backgroundImage:
              "linear-gradient(rgba(255,255,255,0.05) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.05) 1px, transparent 1px)",
            backgroundSize: "48px 48px",
            maskImage: isFs ? undefined : "linear-gradient(to bottom, rgba(0,0,0,0.85) 0%, rgba(0,0,0,0) 100%)",
            WebkitMaskImage: isFs ? undefined : "linear-gradient(to bottom, rgba(0,0,0,0.85) 0%, rgba(0,0,0,0) 100%)",
          }}
        />

        {/* Top-left pulsing live status pill + top-right frame counter chip */}
        <div
          style={{
            position: "absolute",
            top: isVertical ? 196 : 32,
            left: 52,
            right: 52,
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 10,
              background: "rgba(10,14,22,0.86)",
              border: `1.5px solid ${accentColor}`,
              borderRadius: 999,
              padding: "9px 18px",
              boxShadow: "0 10px 26px rgba(0,0,0,0.45)",
            }}
          >
            <div
              style={{
                width: 11,
                height: 11,
                borderRadius: "50%",
                backgroundColor: "#EF4444",
                opacity: pulse,
                boxShadow: "0 0 12px #EF4444",
              }}
            />
            <span style={{ color: "#F8FAFC", fontSize: 22, fontWeight: 800, letterSpacing: 1.1 }}>
              {badgeText || "LIVE BUILD LOG"}
            </span>
          </div>
          <div
            style={{
              background: accentColor,
              color: "#090D16",
              borderRadius: 10,
              padding: "8px 16px",
              fontSize: 21,
              fontWeight: 900,
              letterSpacing: 0.8,
              boxShadow: "0 8px 20px rgba(0,0,0,0.35)",
            }}
          >
            00:{String(Math.min(59, Math.floor(elapsedSec))).padStart(2, "0")} // HOOK
          </div>
        </div>

        {/* Staggered tilted mini proof/UI cutout badges docked safely in top 13%-34% band */}
        {cards.length > 0 ? (
          <div
            style={{
              position: "absolute",
              top: isVertical ? (isFs ? "46%" : "23%") : "28%",
              left: 36,
              right: 36,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "flex-start",
              gap: 16,
            }}
          >
            {cards.map((uri, i) => {
              const s = spring({
                frame: Math.max(0, frame - (4 + i * 6)),
                fps,
                config: { damping: 12, stiffness: 210, mass: 0.7 },
              });
              const tilts = [-6.5, 2.0, 6.0];
              const offsetsY = [0, -14, 6];
              return (
                <div
                  key={i}
                  style={{
                    flex: 1,
                    opacity: s,
                    transform: `translateY(${interpolate(s, [0, 1], [38, offsetsY[i] || 0])}px) scale(${interpolate(s, [0, 1], [0.76, 1])}) rotate(${tilts[i] || 0}deg)`,
                    background: "#FFFFFF",
                    padding: 7,
                    borderRadius: 16,
                    boxShadow: "0 18px 40px rgba(0,0,0,0.52)",
                    border: "2px solid rgba(255,255,255,0.9)",
                    overflow: "hidden",
                  }}
                >
                  <img
                    src={uri}
                    style={{
                      width: "100%",
                      height: isVertical ? (isFs ? 280 : 185) : 160,
                      objectFit: "cover",
                      borderRadius: 10,
                      display: "block",
                    }}
                  />
                </div>
              );
            })}
          </div>
        ) : null}

        {/* Kinetic word-synced headline + glowing wipe underline */}
        <div
          style={{
            position: "absolute",
            top: isVertical ? (isFs ? 310 : 272) : "12%",
            left: 44,
            right: 44,
            textAlign: "center",
            opacity: frame < 4 ? Math.max(0.95, enter) : enter,
            transform: `translateY(${frame < 4 ? 0 : translateY}px) scale(${frame < 4 ? 1 : scale})${rotCss}`,
          }}
        >
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              justifyContent: "center",
              gap: "10px 22px",
            }}
          >
            {words.map((w, idx) => {
              const wt = wordTimings[idx];
              const wStart = wt ? wt.start : (idx / Math.max(1, words.length)) * (totalDurSec * 0.72);
              const active = elapsedSec >= wStart;
              const isAccent = idx >= words.length - Math.max(1, Math.floor(words.length / 3));
              return (
                <span
                  key={`${w}_${idx}`}
                  style={{
                    fontSize: Math.round(baseFontSize * 1.12),
                    fontWeight: 900,
                    letterSpacing: -0.7,
                    lineHeight: 1.06,
                    textTransform: "uppercase",
                    color: active ? (isAccent ? accentColor : "#FFFFFF") : "rgba(255,255,255,0.78)",
                    textShadow: active
                      ? `0 0 26px ${accentColor}, 0 4px 18px rgba(0,0,0,0.96)`
                      : "0 3px 16px rgba(0,0,0,0.95)",
                    transform: active ? "scale(1.06)" : "scale(0.99)",
                  }}
                >
                  {w}
                </span>
              );
            })}
          </div>
          <div
            style={{
              margin: "12px auto 0",
              width: `${barPct * 0.62}%`,
              height: 6,
              borderRadius: 999,
              background: `linear-gradient(90deg, ${accentColor}, #FFFFFF)`,
              boxShadow: `0 0 18px ${accentColor}`,
            }}
          />
          {subtext ? (
            <div
              style={{
                marginTop: 10,
                color: "#E2E8F0",
                fontSize: Math.round(baseFontSize * 0.46),
                fontWeight: 800,
                letterSpacing: 1.0,
                textTransform: "uppercase",
                textShadow: "0 2px 12px rgba(0,0,0,0.95)",
              }}
            >
              {subtext}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "sunburst_collage") {
    const rayAngle = interpolate(frame, [0, Math.max(1, durationInFrames)], [0, 22]);
    const clipSpring = spring({ frame: Math.max(0, frame - 4), fps, config: { damping: 10, stiffness: 210 } });
    const clipY = interpolate(clipSpring, [0, 1], [-80, -34]);
    const highlightPct = interpolate(frame, [8, 22], [100, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "#e4c17a",
          overflow: "hidden",
          justifyContent: "center",
          alignItems: "center",
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
        }}
      >
        <div
          style={{
            position: "absolute",
            width: Math.max(width, height) * 1.8,
            height: Math.max(width, height) * 1.8,
            background: "repeating-conic-gradient(from 0deg, #e0bb6e 0deg 10deg, #f3dcab 10deg 20deg)",
            transform: `rotate(${rayAngle}deg)`,
          }}
        />
        <div
          style={{
            position: "absolute",
            inset: 0,
            background: "radial-gradient(circle at 50% 48%, rgba(0,0,0,0) 35%, rgba(45,25,5,0.44) 100%)",
          }}
        />
        <div
          style={{
            position: "relative",
            opacity: enter * exitOpacity,
            transform: `translateY(${translateY * 1.3}px) scale(${scale})`,
            width: isVertical ? "68%" : "44%",
            padding: "76px 48px",
            background: "#faf6ed",
            borderRadius: 16,
            borderTop: "42px solid #e6dfd1",
            boxShadow: "0 30px 75px rgba(0,0,0,0.46)",
            textAlign: "center",
          }}
        >
          <div
            style={{
              position: "absolute",
              top: clipY,
              right: 54,
              width: 120,
              height: 76,
              borderRadius: 14,
              background: accentColor || "#b91c1c",
              border: "5px solid rgba(0,0,0,0.3)",
              boxShadow: "0 12px 24px rgba(0,0,0,0.35)",
            }}
          />
          {badgeText ? (
            <div style={{ fontSize: 28, fontWeight: 800, letterSpacing: 4, color: "#52525b", textTransform: "uppercase", marginBottom: 18 }}>
              {badgeText}
            </div>
          ) : null}
          <div style={{ fontSize: Math.round(baseFontSize * 1.32), fontWeight: 900, lineHeight: 1.04, color: "#b91c1c", textTransform: "uppercase" }}>
            {headline}
          </div>
          {subtext ? (
            <div
              style={{
                marginTop: 28,
                display: "inline-block",
                background: "#fde047",
                color: "#18181b",
                fontSize: Math.round(baseFontSize * 0.56),
                fontWeight: 800,
                padding: "12px 24px",
                borderRadius: 10,
                clipPath: `inset(0 ${highlightPct}% 0 0)`,
              }}
            >
              {subtext}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "growth_bars_scene") {
    const barHeights = [22, 34, 46, 58, 72, 88, 100];
    const lineProg = interpolate(frame, [4, Math.max(8, durationInFrames - 8)], [0, 1], {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
    });
    const pctNum = Math.round(lineProg * 100);
    const pathLen = 920;
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "#070B14",
          background: "radial-gradient(circle at 50% 25%, #11192C 0%, #070B14 78%)",
          justifyContent: "space-between",
          alignItems: "center",
          padding: isVertical ? "230px 7% 430px" : "8% 10%",
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          opacity: exitOpacity,
        }}
      >
        <AbsoluteFill
          style={{
            backgroundImage:
              "linear-gradient(rgba(255,255,255,0.04) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.04) 1px, transparent 1px)",
            backgroundSize: "54px 54px",
            pointerEvents: "none",
          }}
        />
        <div style={{ textAlign: "center", opacity: enter, transform: `translateY(${translateY}px)`, width: "100%" }}>
          {badgeText ? (
            <div
              style={{
                display: "inline-block",
                padding: "8px 20px",
                borderRadius: 999,
                background: "rgba(255,255,255,0.08)",
                border: `1.5px solid ${accentColor}66`,
                fontSize: Math.round(baseFontSize * 0.42),
                fontWeight: 800,
                letterSpacing: 3,
                color: accentColor,
                marginBottom: 18,
              }}
            >
              {badgeText}
            </div>
          ) : null}
          <div style={{ fontSize: Math.round(baseFontSize * 1.18), fontWeight: 900, color: "#FFFFFF", lineHeight: 1.06 }}>
            {headline}
          </div>
          {subtext ? (
            <div style={{ marginTop: 12, fontSize: Math.round(baseFontSize * 0.58), fontStyle: "italic", fontWeight: 700, color: accentColor }}>
              {subtext}
            </div>
          ) : null}
          <div
            style={{
              margin: "26px auto 0",
              display: "inline-flex",
              alignItems: "center",
              gap: 14,
              background: "rgba(15, 23, 42, 0.85)",
              border: "1.5px solid rgba(255,255,255,0.14)",
              borderRadius: 18,
              padding: "14px 28px",
              boxShadow: `0 12px 32px rgba(0,0,0,0.45), 0 0 28px ${accentColor}33`,
            }}
          >
            <span style={{ color: "#94A3B8", fontSize: 24, fontWeight: 700, letterSpacing: 1 }}>COMPOUNDING INDEX</span>
            <span style={{ color: accentColor, fontSize: 34, fontWeight: 900 }}>+{pctNum}%</span>
          </div>
        </div>

        {/* Animated SVG trend curve arching above rising bars */}
        <div style={{ position: "relative", width: "92%", height: isVertical ? "52%" : "56%", display: "flex", alignItems: "flex-end", gap: 20 }}>
          <svg
            viewBox="0 0 900 460"
            style={{ position: "absolute", top: 0, left: 0, width: "100%", height: "100%", overflow: "visible", pointerEvents: "none" }}
          >
            <path
              d="M 40 390 C 210 370, 360 280, 520 205 C 670 135, 760 72, 860 28"
              fill="none"
              stroke={accentColor}
              strokeWidth="8"
              strokeLinecap="round"
              strokeDasharray={pathLen}
              strokeDashoffset={pathLen * (1 - lineProg)}
              style={{ filter: `drop-shadow(0 0 14px ${accentColor})` }}
            />
          </svg>
          {barHeights.map((pct, i) => {
            const barSp = spring({ frame: Math.max(0, frame - i * 3), fps, config: { damping: 14, stiffness: 150 } });
            return (
              <div
                key={i}
                style={{
                  flex: 1,
                  height: `${pct * barSp}%`,
                  background: `linear-gradient(180deg, ${accentColor} 0%, rgba(15,23,42,0.92) 96%)`,
                  borderRadius: "16px 16px 6px 6px",
                  borderTop: "2px solid rgba(255,255,255,0.45)",
                  boxShadow: `0 0 28px ${accentColor}44, 0 18px 34px rgba(0,0,0,0.4)`,
                }}
              />
            );
          })}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "carousel_cards") {
    const slideX = interpolate(frame, [0, Math.max(1, durationInFrames)], [150, -190]);
    const labels = imageDataUris.length > 0 ? imageDataUris : ["01 // BUGS HIT", "02 // ROOT FIX", "03 // SHIPPED"];
    const progPct = interpolate(frame, [0, Math.max(1, durationInFrames - 1)], [18, 100], {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
    });
    return (
      <AbsoluteFill
        style={{
          background: `radial-gradient(circle at 50% 42%, #172033 0%, #080C15 80%)`,
          justifyContent: "space-between",
          alignItems: "center",
          padding: isVertical ? "230px 0 440px" : "7% 0",
          overflow: "hidden",
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          opacity: exitOpacity,
        }}
      >
        {/* Subtle ambient accent glow */}
        <div
          style={{
            position: "absolute",
            top: "26%",
            width: 680,
            height: 680,
            borderRadius: "50%",
            background: accentColor,
            opacity: 0.14,
            filter: "blur(120px)",
          }}
        />
        <div style={{ textAlign: "center", opacity: enter, transform: `translateY(${translateY}px)`, padding: "0 48px", zIndex: 2 }}>
          <div
            style={{
              display: "inline-block",
              padding: "8px 20px",
              borderRadius: 999,
              background: "rgba(255,255,255,0.08)",
              border: `1px solid ${accentColor}66`,
              color: "#CBD5E1",
              fontSize: 22,
              fontWeight: 800,
              letterSpacing: 2.2,
              marginBottom: 16,
            }}
          >
            {badgeText || "LIVE BUILD SNAPSHOT"}
          </div>
          <div style={{ fontSize: Math.round(baseFontSize * 0.72), color: "#E2E8F0", fontWeight: 700 }}>{headline}</div>
          {subtext ? (
            <div style={{ fontSize: Math.round(baseFontSize * 1.38), color: accentColor, fontWeight: 900, lineHeight: 1.06, marginTop: 6 }}>
              {subtext}
            </div>
          ) : null}
        </div>

        <div style={{ perspective: 1200, width: "100%", display: "flex", justifyContent: "center", zIndex: 2 }}>
          <div style={{ display: "flex", gap: 32, transform: `translateX(${slideX}px)` }}>
            {labels.map((itemVal, idx) => {
              const rotY = (idx - 1) * -9;
              return (
                <div
                  key={idx}
                  style={{
                    width: isVertical ? 660 : 450,
                    height: isVertical ? 480 : 340,
                    background: "#0B111E",
                    borderRadius: 28,
                    overflow: "hidden",
                    border: "2px solid rgba(255,255,255,0.22)",
                    boxShadow: `0 28px 65px rgba(0,0,0,0.58), 0 0 36px ${accentColor}28`,
                    transform: `rotateY(${rotY}deg) scale(${idx === 1 ? 1.04 : 0.96})`,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    flexShrink: 0,
                    padding: 8,
                  }}
                >
                  {itemVal.startsWith("data:") || itemVal.startsWith("http") ? (
                    <img src={itemVal} style={{ width: "100%", height: "100%", objectFit: "contain", borderRadius: 20 }} />
                  ) : (
                    <div style={{ color: "#FFFFFF", fontSize: 38, fontWeight: 900 }}>{itemVal}</div>
                  )}
                </div>
              );
            })}
          </div>
        </div>

        {/* Bottom cohesive progress footer filling vertical 9:16 stage */}
        <div style={{ width: "74%", zIndex: 2, opacity: enter }}>
          <div style={{ display: "flex", justifyContent: "space-between", color: "#94A3B8", fontSize: 22, fontWeight: 700, marginBottom: 10 }}>
            <span>DEPLOY VERIFIED</span>
            <span style={{ color: accentColor }}>{Math.round(progPct)}%</span>
          </div>
          <div style={{ height: 10, borderRadius: 999, background: "rgba(255,255,255,0.12)", overflow: "hidden" }}>
            <div style={{ width: `${progPct}%`, height: "100%", background: accentColor, borderRadius: 999, boxShadow: `0 0 16px ${accentColor}` }} />
          </div>
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "glass_toast") {
    const pulse = 0.5 + 0.5 * Math.sin(elapsedSec * Math.PI * 4.0);
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "transparent",
          justifyContent: "flex-start",
          alignItems: "center",
          paddingTop: anchorPaddingTop(yAnchor, isVertical),
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
        }}
      >
        <div
          style={{
            opacity: enter * exitOpacity,
            transform: `translateY(${translateY}px) scale(${scale})${rotCss}`,
            background: "rgba(10, 15, 28, 0.82)",
            backdropFilter: "blur(18px)",
            WebkitBackdropFilter: "blur(18px)",
            border: "1.5px solid rgba(255, 255, 255, 0.18)",
            borderRadius: 26,
            padding: "14px 20px",
            maxWidth: isVertical ? "64%" : "46%",
            boxShadow: `0 18px 46px rgba(0, 0, 0, 0.48), 0 0 24px ${accentColor}26`,
            display: "flex",
            alignItems: "center",
            gap: 16,
          }}
        >
          <div
            style={{
              width: 40,
              height: 40,
              borderRadius: 12,
              background: `${accentColor}24`,
              border: `1.5px solid ${accentColor}`,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              flexShrink: 0,
            }}
          >
            <div style={{ width: 14, height: 14, borderRadius: "50%", background: accentColor, opacity: pulse, boxShadow: `0 0 12px ${accentColor}` }} />
          </div>
          <div style={{ flex: 1, minWidth: 0 }}>
            {badgeText ? (
              <div style={{ fontSize: 19, fontWeight: 800, letterSpacing: 1.5, color: accentColor, textTransform: "uppercase", marginBottom: 3 }}>
                {badgeText}
              </div>
            ) : null}
            <div style={{ color: "#F8FAFC", fontSize: Math.round(baseFontSize * 0.62), fontWeight: 800, lineHeight: 1.15 }}>
              {headline}
            </div>
            {subtext ? (
              <div style={{ marginTop: 4, color: "#E2E8F0", fontSize: Math.round(baseFontSize * 0.48), fontWeight: 500, lineHeight: 1.22 }}>
                {subtext}
              </div>
            ) : null}
          </div>
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "terminal_toast") {
    const typedLen = Math.max(1, Math.round(interpolate(frame, [2, Math.max(6, Math.round(durationInFrames * 0.58))], [0, headline.length], { extrapolateLeft: "clamp", extrapolateRight: "clamp" })));
    const visibleCmd = headline.slice(0, typedLen);
    const barFill = interpolate(frame, [2, Math.max(6, Math.round(durationInFrames * 0.72))], [8, 100], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "transparent",
          justifyContent: "flex-start",
          alignItems: "center",
          paddingTop: anchorPaddingTop(yAnchor, isVertical),
          fontFamily: "Consolas, Monaco, Courier New, monospace",
        }}
      >
        <div
          style={{
            opacity: enter * exitOpacity,
            transform: `translateY(${translateY}px) scale(${scale})${rotCss}`,
            width: isVertical ? "64%" : "48%",
            background: "rgba(9, 13, 22, 0.90)",
            border: "1.5px solid rgba(255,255,255,0.16)",
            borderRadius: 20,
            overflow: "hidden",
            boxShadow: `0 22px 50px rgba(0,0,0,0.52), 0 0 26px ${accentColor}22`,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "8px 16px", background: "rgba(255,255,255,0.06)" }}>
            <div style={{ display: "flex", gap: 8 }}>
              <span style={{ width: 11, height: 11, borderRadius: "50%", background: "#EF4444" }} />
              <span style={{ width: 11, height: 11, borderRadius: "50%", background: "#F59E0B" }} />
              <span style={{ width: 11, height: 11, borderRadius: "50%", background: "#10B981" }} />
            </div>
            <span style={{ color: accentColor, fontSize: 18, fontWeight: 700 }}>{badgeText || "PROD // LOG"}</span>
          </div>
          <div style={{ padding: "12px 18px 14px" }}>
            <div style={{ color: "#F8FAFC", fontSize: Math.round(baseFontSize * 0.54), fontWeight: 700, lineHeight: 1.22 }}>
              <span style={{ color: accentColor }}>$ </span>
              {visibleCmd}
              <span style={{ opacity: frame % 12 < 6 ? 1 : 0, color: accentColor }}>|</span>
            </div>
            {subtext ? (
              <div style={{ marginTop: 5, color: "#CBD5E1", fontSize: Math.round(baseFontSize * 0.46), fontFamily: "Inter, Segoe UI, sans-serif" }}>
                {subtext}
              </div>
            ) : null}
            <div style={{ marginTop: 12, height: 6, borderRadius: 999, background: "rgba(255,255,255,0.1)", overflow: "hidden" }}>
              <div style={{ width: `${barFill}%`, height: "100%", background: accentColor, borderRadius: 999 }} />
            </div>
          </div>
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "kinetic_callout_svg") {
    const strokeP = interpolate(frame, [3, Math.max(8, durationInFrames - 6)], [1, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "transparent",
          justifyContent: "flex-start",
          alignItems: "center",
          paddingTop: anchorPaddingTop(yAnchor, isVertical),
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
        }}
      >
        <div style={{ opacity: enter * exitOpacity, transform: `translateY(${translateY}px) scale(${scale})${rotCss}`, textAlign: "center", maxWidth: "82%" }}>
          <div style={{ color: "#FFFFFF", fontSize: Math.round(baseFontSize * 0.96), fontWeight: 900, textShadow: `0 0 24px ${accentColor}, 0 4px 16px rgba(0,0,0,0.9)` }}>
            {headline}
          </div>
          <svg width="420" height="44" viewBox="0 0 420 44" style={{ display: "block", margin: "4px auto 0", overflow: "visible" }}>
            <path
              d="M 14 26 Q 160 6, 406 20"
              fill="none"
              stroke={accentColor}
              strokeWidth="7"
              strokeLinecap="round"
              strokeDasharray="410"
              strokeDashoffset={410 * strokeP}
              style={{ filter: `drop-shadow(0 0 10px ${accentColor})` }}
            />
          </svg>
          {subtext ? (
            <div style={{ marginTop: 4, color: "#E2E8F0", fontSize: Math.round(baseFontSize * 0.46), fontWeight: 700, textShadow: "0 2px 12px rgba(0,0,0,0.9)" }}>
              {subtext}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "code_diff_scene") {
    const stepFrac = frame / Math.max(1, durationInFrames);
    const isFixed = stepFrac > 0.56;
    const strokeP = interpolate(frame, [4, Math.max(10, Math.round(durationInFrames * 0.6))], [1, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
    const imgs = (imageDataUris || []).slice(0, 2);
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "#070A12",
          background: "radial-gradient(circle at 30% 25%, #161E33 0%, #070A12 80%)",
          justifyContent: "center",
          alignItems: "center",
          padding: isVertical ? "220px 8% 430px" : "8%",
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          opacity: exitOpacity,
        }}
      >
        <AbsoluteFill
          style={{
            backgroundImage:
              "linear-gradient(rgba(255,255,255,0.035) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.035) 1px, transparent 1px)",
            backgroundSize: "50px 50px",
            pointerEvents: "none",
          }}
        />
        <div
          style={{
            position: "absolute",
            width: 560,
            height: 560,
            borderRadius: "50%",
            background: isFixed ? "#10B981" : accentColor,
            opacity: 0.16,
            filter: "blur(110px)",
          }}
        />
        <div style={{ width: "100%", perspective: 1100, zIndex: 2 }}>
          <div style={{ textAlign: "center", marginBottom: 30, opacity: enter }}>
            <span
              style={{
                display: "inline-block",
                padding: "8px 18px",
                borderRadius: 999,
                background: isFixed ? "rgba(16,185,129,0.18)" : "rgba(239,68,68,0.18)",
                border: `1.5px solid ${isFixed ? "#10B981" : "#EF4444"}`,
                color: isFixed ? "#34D399" : "#FCA5A5",
                fontSize: 22,
                fontWeight: 800,
                letterSpacing: 1.8,
              }}
            >
              {badgeText || (isFixed ? "PATCH APPLIED" : "RUNTIME WATCH")}
            </span>
            <div style={{ marginTop: 14, color: "#FFFFFF", fontSize: Math.round(baseFontSize * 1.06), fontWeight: 900, lineHeight: 1.08 }}>
              {headline}
            </div>
          </div>

          {/* 3D tilted code & status stage */}
          <div
            style={{
              background: "rgba(12, 17, 29, 0.92)",
              borderRadius: 26,
              border: "1.5px solid rgba(255,255,255,0.16)",
              boxShadow: "0 30px 70px rgba(0,0,0,0.6)",
              padding: "26px 28px",
              transform: `rotateX(5deg) rotateY(${interpolate(stepFrac, [0, 1], [-4, 3])}deg) scale(${scale})`,
            }}
          >
            <div style={{ fontFamily: "Consolas, monospace", fontSize: 25, lineHeight: 1.55, color: "#E2E8F0" }}>
              <div style={{ color: "#94A3B8" }}>01 // runtime watch</div>
              <div style={{ background: isFixed ? "rgba(16,185,129,0.16)" : "rgba(239,68,68,0.18)", padding: "6px 12px", borderRadius: 10, marginTop: 6, color: isFixed ? "#6EE7B7" : "#FCA5A5" }}>
                {isFixed ? "+ status: 200 OK // edge case resolved" : "- Error: unhandled daily edge case"}
              </div>
              {subtext ? <div style={{ marginTop: 10, color: accentColor, fontWeight: 700 }}>{"> "}{subtext}</div> : null}
            </div>
            <svg width="100%" height="26" viewBox="0 0 600 26" style={{ marginTop: 14 }}>
              <path
                d="M 4 13 L 596 13"
                fill="none"
                stroke={isFixed ? "#10B981" : accentColor}
                strokeWidth="5"
                strokeLinecap="round"
                strokeDasharray="600"
                strokeDashoffset={600 * strokeP}
              />
            </svg>
          </div>

          {imgs.length > 0 ? (
            <div style={{ display: "flex", gap: 18, marginTop: 26 }}>
              {imgs.map((uri, i) => (
                <div
                  key={i}
                  style={{
                    flex: 1,
                    borderRadius: 20,
                    overflow: "hidden",
                    border: "1.5px solid rgba(255,255,255,0.2)",
                    boxShadow: "0 18px 40px rgba(0,0,0,0.48)",
                    transform: `rotate(${i === 0 ? -2.5 : 2.5}deg)`,
                  }}
                >
                  <img src={uri} style={{ width: "100%", height: isVertical ? 260 : 160, objectFit: "contain", background: "#0B111E", display: "block" }} />
                </div>
              ))}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "crt_monitor_frame") {
    const pill1 = spring({ frame: Math.max(0, frame - 4), fps, config: { damping: 12, stiffness: 190 } });
    const pill2 = spring({ frame: Math.max(0, frame - 10), fps, config: { damping: 12, stiffness: 190 } });
    const avoidTopRight = watermarkZones.includes("top_right");
    return (
      <AbsoluteFill style={{ backgroundColor: "transparent", justifyContent: "center", alignItems: "center", opacity: enter * exitOpacity }}>
        {/* Transparent aperture bezel framing talking head in center while keeping corner watermarks clear */}
        <div
          style={{
            position: "relative",
            width: isVertical ? "84%" : "58%",
            height: isVertical ? "44%" : "68%",
            borderRadius: 34,
            border: "24px solid #E7DEC8",
            boxShadow: avoidTopRight ? "0 24px 60px rgba(0,0,0,0.45), inset 0 0 24px rgba(0,0,0,0.45)" : `0 0 0 1800px rgba(235,230,220,0.88), inset 0 0 24px rgba(0,0,0,0.45)`,
            backgroundColor: "transparent",
          }}
        >
          {headline ? (
            <div
              style={{
                position: "absolute",
                top: -54,
                ...(avoidTopRight ? { left: -20 } : { right: -20 }),
                transform: `scale(${pill1})`,
                background: "#FFFFFF",
                color: "#0F172A",
                fontFamily: "Inter, Segoe UI, sans-serif",
                fontWeight: 900,
                fontSize: Math.round(baseFontSize * 0.72),
                padding: "14px 28px",
                borderRadius: 16,
                boxShadow: "0 14px 30px rgba(0,0,0,0.22)",
              }}
            >
              {headline}
            </div>
          ) : null}
          {subtext ? (
            <div
              style={{
                position: "absolute",
                bottom: -58,
                left: -20,
                transform: `scale(${pill2})`,
                background: accentColor,
                color: "#0F172A",
                fontFamily: "Inter, Segoe UI, sans-serif",
                fontWeight: 900,
                fontSize: Math.round(baseFontSize * 0.72),
                padding: "14px 28px",
                borderRadius: 16,
                boxShadow: "0 14px 30px rgba(0,0,0,0.24)",
              }}
            >
              {subtext}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "stat_card") {
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "transparent",
          justifyContent: "flex-start",
          alignItems: "center",
          paddingTop: anchorPaddingTop(yAnchor, isVertical),
        }}
      >
        <div
          style={{
            opacity: enter * exitOpacity,
            transform: `translateY(${translateY}px) scale(${scale})${rotCss}`,
            background: "rgba(12, 14, 20, 0.88)",
            border: `4px solid ${accentColor}`,
            borderRadius: 24,
            padding: "26px 42px",
            maxWidth: "84%",
            textAlign: "center",
            boxShadow: "0 18px 44px rgba(0,0,0,0.45)",
            fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          }}
        >
          <div
            style={{
              color: accentColor,
              fontSize: Math.round(baseFontSize * 1.35),
              fontWeight: 900,
              letterSpacing: -1,
              lineHeight: 1.08,
            }}
          >
            {headline}
          </div>
          {subtext ? (
            <div
              style={{
                marginTop: 10,
                color: "#F8FAFC",
                fontSize: Math.round(baseFontSize * 0.56),
                fontWeight: 600,
                lineHeight: 1.25,
              }}
            >
              {subtext}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "callout" || template === "split_label") {
    const alignBottom = yAnchor === "bottom" || template === "callout";
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "transparent",
          justifyContent: alignBottom ? "flex-end" : "center",
          alignItems: "center",
          paddingBottom: alignBottom ? (isVertical ? "22%" : "14%") : 0,
        }}
      >
        <div
          style={{
            opacity: enter * exitOpacity,
            transform: `translateY(${translateY}px) scale(${scale})${rotCss}`,
            background: accentColor,
            color: "#090B10",
            borderRadius: 18,
            padding: "16px 32px",
            maxWidth: "82%",
            textAlign: "center",
            boxShadow: "0 14px 36px rgba(0,0,0,0.42)",
            fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          }}
        >
          <div
            style={{
              fontSize: Math.round(baseFontSize * 0.88),
              fontWeight: 900,
              letterSpacing: 0.4,
              lineHeight: 1.12,
              textTransform: "uppercase",
            }}
          >
            {headline}
          </div>
          {subtext ? (
            <div
              style={{
                marginTop: 6,
                fontSize: Math.round(baseFontSize * 0.48),
                fontWeight: 700,
                opacity: 0.88,
              }}
            >
              {subtext}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "glow_statement") {
    const glowScale = interpolate(enter, [0, 1], [0.88, 1.0]);
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "transparent",
          justifyContent: "flex-start",
          alignItems: "center",
          paddingTop: anchorPaddingTop(yAnchor, isVertical),
        }}
      >
        <div
          style={{
            opacity: enter * exitOpacity,
            transform: `translateY(${translateY}px) scale(${glowScale})${rotCss}`,
            background: "radial-gradient(circle at 50% 45%, rgba(16,24,42,0.92), rgba(8,10,16,0.86))",
            border: `2px solid ${accentColor}`,
            borderRadius: 26,
            padding: "24px 38px",
            maxWidth: "86%",
            textAlign: "center",
            boxShadow: `0 0 38px ${accentColor}66, 0 18px 42px rgba(0,0,0,0.55)`,
            fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          }}
        >
          <div
            style={{
              color: "#FFFFFF",
              fontSize: Math.round(baseFontSize * 1.06),
              fontWeight: 900,
              letterSpacing: -0.6,
              lineHeight: 1.12,
              textShadow: `0 0 22px ${accentColor}`,
            }}
          >
            {headline}
          </div>
          {subtext ? (
            <div
              style={{
                marginTop: 10,
                color: accentColor,
                fontSize: Math.round(baseFontSize * 0.52),
                fontWeight: 700,
                letterSpacing: 0.4,
              }}
            >
              {subtext}
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    );
  }

  if (template === "numbered_card") {
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "transparent",
          justifyContent: "flex-start",
          alignItems: "center",
          paddingTop: anchorPaddingTop(yAnchor, isVertical),
        }}
      >
        <div
          style={{
            opacity: enter * exitOpacity,
            transform: `translateY(${translateY}px) scale(${scale})${rotCss}`,
            display: "flex",
            flexDirection: "row",
            alignItems: "center",
            gap: 20,
            background: "rgba(12, 14, 22, 0.90)",
            border: "2px solid rgba(255,255,255,0.16)",
            borderRadius: 22,
            padding: "20px 30px",
            maxWidth: "86%",
            boxShadow: "0 18px 42px rgba(0,0,0,0.48)",
            fontFamily: "Inter, Segoe UI, Arial, sans-serif",
          }}
        >
          <div
            style={{
              background: accentColor,
              color: "#0A0C12",
              fontWeight: 900,
              fontSize: Math.round(baseFontSize * 0.85),
              borderRadius: 14,
              padding: "10px 18px",
              minWidth: 74,
              textAlign: "center",
            }}
          >
            {badgeText || headline.slice(0, 5)}
          </div>
          <div style={{ flex: 1 }}>
            <div
              style={{
                color: "#FFFFFF",
                fontSize: Math.round(baseFontSize * 0.78),
                fontWeight: 800,
                lineHeight: 1.15,
              }}
            >
              {badgeText ? headline : headline.length > 5 ? headline.slice(5).trim() || subtext : subtext || headline}
            </div>
            {subtext ? (
              <div
                style={{
                  marginTop: 6,
                  color: "#CBD5E1",
                  fontSize: Math.round(baseFontSize * 0.46),
                  fontWeight: 600,
                }}
              >
                {subtext}
              </div>
            ) : null}
          </div>
        </div>
      </AbsoluteFill>
    );
  }

  // Default: title_card / kinetic_slate
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "transparent",
        justifyContent: "flex-start",
        alignItems: "center",
        paddingTop: anchorPaddingTop(yAnchor, isVertical),
      }}
    >
      <div
        style={{
          opacity: enter * exitOpacity,
          transform: `translateY(${translateY}px) scale(${scale})${rotCss}`,
          background: "rgba(10, 12, 18, 0.84)",
          borderLeft: `10px solid ${accentColor}`,
          borderRadius: 18,
          padding: "22px 34px",
          maxWidth: "84%",
          boxShadow: "0 16px 40px rgba(0,0,0,0.45)",
          fontFamily: "Inter, Segoe UI, Arial, sans-serif",
        }}
      >
        <div
          style={{
            color: "#FFFFFF",
            fontSize: baseFontSize,
            fontWeight: 900,
            lineHeight: 1.12,
            letterSpacing: -0.5,
          }}
        >
          {headline}
        </div>
        {subtext ? (
          <div
            style={{
              marginTop: 8,
              color: accentColor,
              fontSize: Math.round(baseFontSize * 0.54),
              fontWeight: 700,
              lineHeight: 1.25,
            }}
          >
            {subtext}
          </div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};
