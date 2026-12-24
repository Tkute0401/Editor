import React, { useEffect, useRef, useState } from "react";
import {
  AbsoluteFill,
  continueRender,
  delayRender,
  interpolate,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { VRM, VRMLoaderPlugin } from "@pixiv/three-vrm";

export interface VrmCharacterTestProps {
  durationInFrames: number;
  fps: number;
  width: number;
  height: number;
}

export const defaultVrmCharacterTestProps: VrmCharacterTestProps = {
  durationInFrames: 180,
  fps: 30,
  width: 1080,
  height: 1920,
};

function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v));
}

function smoothstep(edge0: number, edge1: number, x: number): number {
  const t = clamp01((x - edge0) / (edge1 - edge0));
  return t * t * (3 - 2 * t);
}

export const VrmCharacterTest: React.FC<VrmCharacterTestProps> = () => {
  const frame = useCurrentFrame();
  const { fps, width, height } = useVideoConfig();
  const containerRef = useRef<HTMLDivElement>(null);

  const [ready, setReady] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [handle] = useState(() => delayRender("Loading 3D VRM character"));

  const threeRef = useRef<{
    renderer: THREE.WebGLRenderer;
    scene: THREE.Scene;
    camera: THREE.PerspectiveCamera;
    vrm: VRM | null;
    pedestal: THREE.Mesh;
  } | null>(null);

  // Initialize Three.js scene and load VRM once
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: false,
      preserveDrawingBuffer: true,
    });
    renderer.setSize(width, height);
    renderer.setPixelRatio(1);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.08;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;

    container.innerHTML = "";
    container.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color("#141923");
    scene.fog = new THREE.Fog("#141923", 6.5, 14);

    const camera = new THREE.PerspectiveCamera(34, width / height, 0.1, 30);
    camera.position.set(0, 1.3, 2.7);
    camera.lookAt(0, 1.05, 0);

    // 3-point studio / golden-hour lighting
    const hemiLight = new THREE.HemisphereLight("#dbeafe", "#27272a", 0.75);
    scene.add(hemiLight);

    const keyLight = new THREE.DirectionalLight("#fff1d6", 2.1);
    keyLight.position.set(2.4, 3.8, 2.6);
    keyLight.castShadow = true;
    keyLight.shadow.mapSize.set(1024, 1024);
    keyLight.shadow.camera.near = 0.5;
    keyLight.shadow.camera.far = 12;
    keyLight.shadow.bias = -0.0005;
    scene.add(keyLight);

    const fillLight = new THREE.DirectionalLight("#93c5fd", 0.65);
    fillLight.position.set(-2.5, 1.8, 1.8);
    scene.add(fillLight);

    const rimLight = new THREE.DirectionalLight("#f59e0b", 1.25);
    rimLight.position.set(-1.5, 2.6, -2.5);
    scene.add(rimLight);

    // Studio floor & subtle pedestal
    const floorGeo = new THREE.CircleGeometry(6, 64);
    const floorMat = new THREE.MeshStandardMaterial({
      color: "#1a2230",
      roughness: 0.88,
      metalness: 0.08,
    });
    const floor = new THREE.Mesh(floorGeo, floorMat);
    floor.rotation.x = -Math.PI / 2;
    floor.receiveShadow = true;
    scene.add(floor);

    const pedestalGeo = new THREE.CylinderGeometry(0.68, 0.74, 0.05, 48);
    const pedestalMat = new THREE.MeshStandardMaterial({
      color: "#243044",
      roughness: 0.55,
      metalness: 0.25,
    });
    const pedestal = new THREE.Mesh(pedestalGeo, pedestalMat);
    pedestal.position.y = 0.025;
    pedestal.receiveShadow = true;
    scene.add(pedestal);

    const grid = new THREE.PolarGridHelper(3.5, 12, 6, 64, 0x334155, 0x1e293b);
    grid.position.y = 0.002;
    scene.add(grid);

    threeRef.current = { renderer, scene, camera, vrm: null, pedestal };

    const loader = new GLTFLoader();
    loader.register((parser) => new VRMLoaderPlugin(parser));

    let cancelled = false;
    loader.load(
      staticFile("models/character.vrm"),
      (gltf) => {
        if (cancelled) return;
        const vrm = gltf.userData.vrm as VRM | undefined;
        if (!vrm) {
          setLoadError("No VRM data found in GLTF userData");
          continueRender(handle);
          return;
        }

        vrm.scene.traverse((obj) => {
          obj.frustumCulled = false;
          if ((obj as THREE.Mesh).isMesh) {
            obj.castShadow = true;
            // Prevent self-shadow acne / dark triangle glitches on thin cloth & hair
            obj.receiveShadow = false;
          }
        });

        // Place character feet cleanly on pedestal
        vrm.scene.position.set(0, 0.05, 0);
        scene.add(vrm.scene);

        if (threeRef.current) {
          threeRef.current.vrm = vrm;
        }
        setReady(true);
        continueRender(handle);
      },
      undefined,
      (err) => {
        if (cancelled) return;
        setLoadError(String(err));
        continueRender(handle);
      }
    );

    return () => {
      cancelled = true;
      renderer.dispose();
    };
  }, [handle, width, height]);

  const t = frame / fps;

  // Determine current phase label for HUD
  let phaseLabel = "Natural Idle + Wave (Happy)";
  if (t >= 2.0 && t < 4.0) {
    phaseLabel = "Close-Up Expressions (Surprised -> Speech)";
  } else if (t >= 4.0) {
    phaseLabel = "360° Turnaround + Relaxed Smile";
  }

  // Per-frame deterministic 3D rig + facial expression update
  useEffect(() => {
    const ctx = threeRef.current;
    if (!ready || !ctx || !ctx.vrm) return;

    const { renderer, scene, camera, vrm } = ctx;
    const humanoid = vrm.humanoid;
    const expr = vrm.expressionManager;

    // 1. Natural human breathing & subtle weight shift
    const breath = Math.sin(t * 2.2);
    const sway = Math.sin(t * 1.1);

    const hips = humanoid.getNormalizedBoneNode("hips");
    const spine = humanoid.getNormalizedBoneNode("spine");
    const chest = humanoid.getNormalizedBoneNode("chest");
    const neck = humanoid.getNormalizedBoneNode("neck");
    const head = humanoid.getNormalizedBoneNode("head");

    const lShoulder = humanoid.getNormalizedBoneNode("leftShoulder");
    const rShoulder = humanoid.getNormalizedBoneNode("rightShoulder");
    const lUpperArm = humanoid.getNormalizedBoneNode("leftUpperArm");
    const lLowerArm = humanoid.getNormalizedBoneNode("leftLowerArm");
    const lHand = humanoid.getNormalizedBoneNode("leftHand");
    const rUpperArm = humanoid.getNormalizedBoneNode("rightUpperArm");
    const rLowerArm = humanoid.getNormalizedBoneNode("rightLowerArm");
    const rHand = humanoid.getNormalizedBoneNode("rightHand");

    const lUpperLeg = humanoid.getNormalizedBoneNode("leftUpperLeg");
    const rUpperLeg = humanoid.getNormalizedBoneNode("rightUpperLeg");

    if (hips) {
      hips.rotation.set(0, sway * 0.04, sway * 0.025);
    }
    if (spine) {
      spine.rotation.set(breath * 0.025, 0, -sway * 0.015);
    }
    if (chest) {
      chest.rotation.set(breath * 0.03, 0, 0);
    }
    if (neck) {
      neck.rotation.set(Math.sin(t * 1.6) * 0.04, Math.sin(t * 0.9) * 0.08, 0);
    }
    if (head) {
      const headNod =
        t >= 2.0 && t < 4.0 ? Math.sin((t - 2.0) * 6.0) * 0.05 : 0;
      head.rotation.set(
        headNod - breath * 0.02,
        Math.sin(t * 1.2) * 0.1,
        Math.cos(t * 0.85) * 0.04
      );
    }

    // Relaxed natural arms (VRM 1.0 normalized space: left arm +X -> -Z lowers; right arm -X -> +Z lowers)
    const armDown = 1.12;
    if (lShoulder) lShoulder.rotation.set(0, 0, -0.05);
    if (rShoulder) rShoulder.rotation.set(0, 0, 0.05);
    if (lUpperArm) {
      lUpperArm.rotation.set(0.08, 0.04, -armDown - breath * 0.025);
    }
    if (lLowerArm) {
      lLowerArm.rotation.set(0, 0.16 + Math.sin(t * 1.4) * 0.04, -0.08);
    }
    if (lHand) {
      lHand.rotation.set(0, 0, -0.06);
    }

    // Right arm waves gently in phase 1 (0 - 2.2s), then relaxes naturally at side
    const waveWeight =
      smoothstep(0.15, 0.55, t) * (1 - smoothstep(1.9, 2.35, t));
    const waveAngle = Math.sin(t * 7.5) * 0.22;
    if (rUpperArm) {
      rUpperArm.rotation.set(
        -0.25 * waveWeight + 0.06 * (1 - waveWeight),
        -0.1 * waveWeight,
        armDown * (1 - waveWeight) - 0.15 * waveWeight + breath * 0.025
      );
    }
    if (rLowerArm) {
      rLowerArm.rotation.set(
        0.15 * waveWeight,
        -0.16 * (1 - waveWeight),
        0.08 * (1 - waveWeight) - (1.25 * waveWeight + waveAngle * waveWeight)
      );
    }
    if (rHand) {
      rHand.rotation.set(0, 0, 0.06 * (1 - waveWeight) + waveAngle * 0.35 * waveWeight);
    }

    if (lUpperLeg) {
      lUpperLeg.rotation.set(-0.02, 0, 0.03);
    }
    if (rUpperLeg) {
      rUpperLeg.rotation.set(0.02, 0, -0.03);
    }

    // 2. Real 3D facial expressions via VRM ExpressionManager
    if (expr) {
      // Natural eye blinks at ~0.8s, ~2.6s, ~4.7s
      const blinkAt = (center: number) =>
        Math.exp(-Math.pow((t - center) / 0.06, 2));
      const blinkVal = clamp01(blinkAt(0.85) + blinkAt(2.65) + blinkAt(4.75));

      const happyVal =
        smoothstep(0.3, 0.7, t) * (1 - smoothstep(2.0, 2.3, t)) * 0.9 +
        smoothstep(4.2, 4.7, t) * 0.75;

      const surprisedVal =
        smoothstep(2.1, 2.4, t) * (1 - smoothstep(2.9, 3.2, t)) * 0.95;

      const talkWindow =
        smoothstep(2.95, 3.15, t) * (1 - smoothstep(3.9, 4.15, t));
      const aaVal =
        talkWindow * clamp01(0.5 + 0.5 * Math.sin((t - 3.0) * 14.0)) * 0.8;
      const ohVal =
        talkWindow * clamp01(0.5 + 0.5 * Math.cos((t - 3.0) * 10.0)) * 0.45;

      expr.setValue("blink", blinkVal);
      expr.setValue("happy", clamp01(happyVal));
      expr.setValue("surprised", clamp01(surprisedVal));
      expr.setValue("aa", clamp01(aaVal));
      expr.setValue("oh", clamp01(ohVal));
    }

    // 3. Camera choreography: front hero -> face close-up -> 360 turnaround
    let camRadius = 2.75;
    let camY = 1.25;
    let lookY = 1.02;
    let orbitAngle = 0;

    if (t < 2.0) {
      const p = smoothstep(0, 2.0, t);
      camRadius = interpolate(p, [0, 1], [2.85, 2.45]);
      camY = interpolate(p, [0, 1], [1.2, 1.32]);
      lookY = interpolate(p, [0, 1], [0.98, 1.15]);
      orbitAngle = interpolate(p, [0, 1], [-0.15, 0.15]);
    } else if (t < 4.0) {
      const p = smoothstep(2.0, 4.0, t);
      // Close-up on face & upper torso
      const zoomIn = smoothstep(2.0, 2.6, t) * (1 - smoothstep(3.7, 4.0, t));
      camRadius = interpolate(zoomIn, [0, 1], [2.45, 1.18]);
      camY = interpolate(zoomIn, [0, 1], [1.32, 1.48]);
      lookY = interpolate(zoomIn, [0, 1], [1.15, 1.42]);
      orbitAngle = interpolate(p, [0, 1], [0.15, -0.2]);
    } else {
      const p = smoothstep(4.0, 6.0, t);
      camRadius = interpolate(p, [0, 0.5, 1], [2.45, 2.8, 2.65]);
      camY = interpolate(p, [0, 1], [1.32, 1.25]);
      lookY = interpolate(p, [0, 1], [1.15, 1.05]);
      orbitAngle = interpolate(p, [0, 1], [-0.2, Math.PI * 2 - 0.1]);
    }

    camera.position.set(
      Math.sin(orbitAngle) * camRadius,
      camY,
      Math.cos(orbitAngle) * camRadius
    );
    camera.lookAt(0, lookY, 0);

    // Reset SpringBones so out-of-order Remotion workers never whip hair or sleeves
    vrm.springBoneManager?.reset();
    vrm.update(0);
    renderer.render(scene, camera);
  }, [frame, fps, ready, t]);

  return (
    <AbsoluteFill style={{ backgroundColor: "#141923" }}>
      <div
        ref={containerRef}
        style={{ width: "100%", height: "100%", position: "relative" }}
      />

      {loadError && (
        <div
          style={{
            position: "absolute",
            inset: 40,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            color: "#fca5a5",
            fontSize: 32,
            fontFamily: "sans-serif",
            background: "rgba(0,0,0,0.8)",
            padding: 32,
            borderRadius: 16,
          }}
        >
          VRM Load Error: {loadError}
        </div>
      )}

      {/* Subtle top HUD */}
      <div
        style={{
          position: "absolute",
          top: 56,
          left: 48,
          right: 48,
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          fontFamily: "Inter, Segoe UI, sans-serif",
          pointerEvents: "none",
        }}
      >
        <div
          style={{
            background: "rgba(15, 23, 42, 0.72)",
            border: "1px solid rgba(148, 163, 184, 0.25)",
            padding: "12px 22px",
            borderRadius: 999,
            color: "#f8fafc",
            fontSize: 22,
            fontWeight: 600,
            letterSpacing: "0.04em",
          }}
        >
          3D VRM CHARACTER • STEP 1 CHECK
        </div>
        <div
          style={{
            background: "rgba(15, 23, 42, 0.72)",
            border: "1px solid rgba(251, 191, 36, 0.35)",
            padding: "12px 20px",
            borderRadius: 999,
            color: "#fde68a",
            fontSize: 20,
            fontWeight: 600,
          }}
        >
          {t.toFixed(1)}s / 6.0s
        </div>
      </div>

      {/* Bottom status pill */}
      <div
        style={{
          position: "absolute",
          bottom: 72,
          left: 48,
          right: 48,
          display: "flex",
          justifyContent: "center",
          fontFamily: "Inter, Segoe UI, sans-serif",
          pointerEvents: "none",
        }}
      >
        <div
          style={{
            background: "rgba(15, 23, 42, 0.78)",
            border: "1px solid rgba(148, 163, 184, 0.28)",
            padding: "14px 28px",
            borderRadius: 16,
            color: "#e2e8f0",
            fontSize: 24,
            fontWeight: 500,
          }}
        >
          {phaseLabel}
        </div>
      </div>
    </AbsoluteFill>
  );
};
