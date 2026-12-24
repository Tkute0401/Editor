import React, { useEffect, useRef, useState } from "react";
import {
  AbsoluteFill,
  continueRender,
  delayRender,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { VRM, VRMLoaderPlugin } from "@pixiv/three-vrm";

export interface VrmPlaygroundProps {
  durationInFrames: number;
  fps: number;
  width: number;
  height: number;
}

export const defaultVrmPlaygroundProps: VrmPlaygroundProps = {
  durationInFrames: 450,
  fps: 30,
  width: 1080,
  height: 1920,
};

function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v));
}

// Quintic smootherstep (C2 continuous: zero velocity & zero acceleration snaps at keyframes)
function smootherstep(edge0: number, edge1: number, x: number): number {
  const t = clamp01((x - edge0) / (edge1 - edge0));
  return t * t * t * (t * (t * 6 - 15) + 10);
}

function mix(a: number, b: number, t: number): number {
  return a + (b - a) * clamp01(t);
}

function lerpAngle(a: number, b: number, t: number): number {
  const diff = ((b - a + Math.PI * 3) % (Math.PI * 2)) - Math.PI;
  return a + diff * clamp01(t);
}

type Keyframe = { t: number; v: number };

// C2-continuous piecewise keyframe evaluator (eliminates PPT-style cut boundaries)
function evalTrack(keys: Keyframe[], t: number): number {
  if (t <= keys[0].t) return keys[0].v;
  for (let i = 0; i < keys.length - 1; i++) {
    const k0 = keys[i];
    const k1 = keys[i + 1];
    if (t <= k1.t) {
      return mix(k0.v, k1.v, smootherstep(k0.t, k1.t, t));
    }
  }
  return keys[keys.length - 1].v;
}

function evalAngleTrack(keys: Keyframe[], t: number): number {
  if (t <= keys[0].t) return keys[0].v;
  for (let i = 0; i < keys.length - 1; i++) {
    const k0 = keys[i];
    const k1 = keys[i + 1];
    if (t <= k1.t) {
      return lerpAngle(k0.v, k1.v, smootherstep(k0.t, k1.t, t));
    }
  }
  return keys[keys.length - 1].v;
}

// Integral of smooth speed envelope so gait phase slows smoothly to a stop without foot-sliding
function evalIntegralPhase(
  t: number,
  tStart: number,
  tEnd: number,
  freq: number
): number {
  const steps = 40;
  const dt = Math.max(0, Math.min(t, tEnd) - tStart) / steps;
  if (dt <= 0) return 0;
  let sum = 0;
  for (let i = 0; i < steps; i++) {
    const ti = tStart + (i + 0.5) * dt;
    const env =
      smootherstep(tStart, tStart + 0.35, ti) *
      (1 - smootherstep(tEnd - 0.65, tEnd, ti));
    sum += env * freq * dt;
  }
  return sum;
}

function computeLegGait(phase: number, runBlend: number, active: number) {
  const hipAmp = mix(0.42, 0.64, runBlend) * active;
  const kneeSwingPeak = mix(0.96, 1.38, runBlend) * active;
  const kneeLoadingPeak = mix(0.26, 0.36, runBlend) * active;

  const swing = Math.sin(phase);
  const vel = Math.cos(phase);

  const swingFlex = Math.pow(Math.max(0, vel), 0.72) * kneeSwingPeak;
  const strikeWindow = Math.max(0, swing) * Math.max(0, -vel);
  const loadingFlex = Math.pow(strikeWindow * 2.0, 0.9) * kneeLoadingPeak;

  const hipX = -swing * hipAmp - 0.06 * active;
  const kneeX = swingFlex + loadingFlex + 0.06 * active;
  const footX = -0.24 * swingFlex + 0.22 * Math.max(0, -swing) * active;

  return { hipX, kneeX, footX };
}

function applyRelaxedFingers(
  h: VRM["humanoid"],
  side: "left" | "right",
  curlBase: number
) {
  const sign = side === "left" ? -1 : 1;
  const fingers = ["Index", "Middle", "Ring", "Little"] as const;
  fingers.forEach((f, idx) => {
    const prox = h.getNormalizedBoneNode(`${side}${f}Proximal`);
    const inter = h.getNormalizedBoneNode(`${side}${f}Intermediate`);
    const dist = h.getNormalizedBoneNode(`${side}${f}Distal`);
    const curl = curlBase + idx * 0.07;
    if (prox) prox.rotation.set(0, 0, sign * curl);
    if (inter) inter.rotation.set(0, 0, sign * (curl * 1.15));
    if (dist) dist.rotation.set(0, 0, sign * (curl * 0.75));
  });
  const thumb = h.getNormalizedBoneNode(`${side}ThumbProximal`);
  if (thumb) thumb.rotation.set(0.12, -sign * 0.22, sign * 0.16);
}

export const VrmPlayground: React.FC<VrmPlaygroundProps> = () => {
  const frame = useCurrentFrame();
  const { fps, width, height } = useVideoConfig();
  const containerRef = useRef<HTMLDivElement>(null);

  const [ready, setReady] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [handle] = useState(() => delayRender("Loading 3D VRM Playground"));

  const sceneRef = useRef<{
    renderer: THREE.WebGLRenderer;
    scene: THREE.Scene;
    camera: THREE.PerspectiveCamera;
    vrm: VRM | null;
    lookTarget: THREE.Object3D;
    ball: THREE.Mesh;
    ballShadow: THREE.Mesh;
    swingPivot: THREE.Group;
    trees: THREE.Group[];
  } | null>(null);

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
    renderer.toneMappingExposure = 1.1;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;

    container.innerHTML = "";
    container.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color("#fcd9a8");
    scene.fog = new THREE.FogExp2("#f6d5a9", 0.025);

    const camera = new THREE.PerspectiveCamera(40, width / height, 0.1, 60);

    // Balanced golden-hour lighting
    const hemi = new THREE.HemisphereLight("#fff7ed", "#4d7c0f", 0.68);
    scene.add(hemi);

    const sun = new THREE.DirectionalLight("#ffe4b5", 1.75);
    sun.position.set(5.5, 8.0, 3.5);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.camera.left = -8;
    sun.shadow.camera.right = 8;
    sun.shadow.camera.top = 8;
    sun.shadow.camera.bottom = -8;
    sun.shadow.camera.near = 1;
    sun.shadow.camera.far = 25;
    sun.shadow.bias = -0.0005;
    scene.add(sun);

    const fill = new THREE.DirectionalLight("#bfdbfe", 0.42);
    fill.position.set(-4.5, 3.0, 4.0);
    scene.add(fill);

    const rim = new THREE.DirectionalLight("#fb923c", 1.2);
    rim.position.set(-5, 4, -6);
    scene.add(rim);

    // Sky dome gradient
    const skyGeo = new THREE.SphereGeometry(35, 32, 16);
    const skyMat = new THREE.ShaderMaterial({
      side: THREE.BackSide,
      depthWrite: false,
      uniforms: {
        topColor: { value: new THREE.Color("#60a5fa") },
        midColor: { value: new THREE.Color("#fde68a") },
        bottomColor: { value: new THREE.Color("#fdba74") },
      },
      vertexShader: `
        varying vec3 vWorldPos;
        void main() {
          vec4 wp = modelMatrix * vec4(position, 1.0);
          vWorldPos = wp.xyz;
          gl_Position = projectionMatrix * viewMatrix * wp;
        }
      `,
      fragmentShader: `
        uniform vec3 topColor;
        uniform vec3 midColor;
        uniform vec3 bottomColor;
        varying vec3 vWorldPos;
        void main() {
          float h = normalize(vWorldPos).y;
          vec3 col = mix(bottomColor, midColor, smoothstep(-0.1, 0.25, h));
          col = mix(col, topColor, smoothstep(0.25, 0.75, h));
          gl_FragColor = vec4(col, 1.0);
        }
      `,
    });
    scene.add(new THREE.Mesh(skyGeo, skyMat));

    const grass = new THREE.Mesh(
      new THREE.CircleGeometry(28, 64),
      new THREE.MeshStandardMaterial({ color: "#65a30d", roughness: 0.92 })
    );
    grass.rotation.x = -Math.PI / 2;
    grass.receiveShadow = true;
    scene.add(grass);

    const court = new THREE.Mesh(
      new THREE.CircleGeometry(5.0, 48),
      new THREE.MeshStandardMaterial({ color: "#fde68a", roughness: 0.95 })
    );
    court.rotation.x = -Math.PI / 2;
    court.position.y = 0.005;
    court.receiveShadow = true;
    scene.add(court);

    // Swing Set (proper A-frame)
    const swingGroup = new THREE.Group();
    swingGroup.position.set(-2.6, 0, -2.3);
    swingGroup.rotation.y = 0.35;
    const metalMat = new THREE.MeshStandardMaterial({
      color: "#334155",
      roughness: 0.4,
      metalness: 0.6,
    });
    const poleGeo = new THREE.CylinderGeometry(0.045, 0.055, 2.58, 12);
    const legPositions: [number, number, number][] = [
      [-1.05, 0.41, -0.32],
      [-1.05, -0.41, 0.32],
      [1.05, 0.41, -0.32],
      [1.05, -0.41, 0.32],
    ];
    for (const [lx, lz, rx] of legPositions) {
      const leg = new THREE.Mesh(poleGeo, metalMat);
      leg.position.set(lx, 1.225, lz);
      leg.rotation.x = rx;
      leg.castShadow = true;
      swingGroup.add(leg);
    }
    const topBar = new THREE.Mesh(
      new THREE.CylinderGeometry(0.05, 0.05, 2.3, 12),
      metalMat
    );
    topBar.rotation.z = Math.PI / 2;
    topBar.position.set(0, 2.45, 0);
    topBar.castShadow = true;
    swingGroup.add(topBar);

    const swingPivot = new THREE.Group();
    swingPivot.position.set(0, 2.45, 0);
    const chainGeo = new THREE.CylinderGeometry(0.012, 0.012, 1.85, 8);
    const chainL = new THREE.Mesh(chainGeo, metalMat);
    chainL.position.set(-0.28, -0.92, 0);
    const chainR = new THREE.Mesh(chainGeo, metalMat);
    chainR.position.set(0.28, -0.92, 0);
    const seat = new THREE.Mesh(
      new THREE.BoxGeometry(0.66, 0.06, 0.28),
      new THREE.MeshStandardMaterial({ color: "#ef4444", roughness: 0.5 })
    );
    seat.position.set(0, -1.85, 0);
    seat.castShadow = true;
    swingPivot.add(chainL, chainR, seat);
    swingGroup.add(swingPivot);
    scene.add(swingGroup);

    // Slide
    const slideGroup = new THREE.Group();
    slideGroup.position.set(2.5, 0, -2.4);
    slideGroup.rotation.y = -0.45;
    const slideMat = new THREE.MeshStandardMaterial({
      color: "#f59e0b",
      roughness: 0.35,
    });
    const platform = new THREE.Mesh(
      new THREE.BoxGeometry(0.9, 0.08, 0.9),
      new THREE.MeshStandardMaterial({ color: "#2563eb", roughness: 0.5 })
    );
    platform.position.set(0, 1.4, 0);
    platform.castShadow = true;
    slideGroup.add(platform);
    for (const [px, pz] of [
      [-0.4, -0.4],
      [0.4, -0.4],
      [-0.4, 0.4],
      [0.4, 0.4],
    ]) {
      const post = new THREE.Mesh(
        new THREE.CylinderGeometry(0.04, 0.04, 1.4, 10),
        metalMat
      );
      post.position.set(px, 0.7, pz);
      post.castShadow = true;
      slideGroup.add(post);
    }
    const chute = new THREE.Mesh(new THREE.BoxGeometry(0.7, 0.07, 2.3), slideMat);
    chute.position.set(0, 0.72, 1.25);
    chute.rotation.x = 0.58;
    chute.castShadow = true;
    slideGroup.add(chute);
    scene.add(slideGroup);

    // Park Trees
    const trees: THREE.Group[] = [];
    const trunkMat = new THREE.MeshStandardMaterial({ color: "#78350f", roughness: 0.9 });
    const leafMat1 = new THREE.MeshStandardMaterial({ color: "#4d7c0f", roughness: 0.85 });
    const leafMat2 = new THREE.MeshStandardMaterial({ color: "#65a30d", roughness: 0.85 });
    const treeCoords: [number, number, number][] = [
      [-5.4, -4.8, 1.1],
      [5.0, -5.2, 1.25],
      [-4.8, 2.2, 0.95],
      [5.5, 1.5, 1.05],
      [0.4, -6.8, 1.35],
    ];
    for (const [tx, tz, sc] of treeCoords) {
      const tg = new THREE.Group();
      tg.position.set(tx, 0, tz);
      tg.scale.setScalar(sc);
      const trunk = new THREE.Mesh(
        new THREE.CylinderGeometry(0.16, 0.24, 2.0, 10),
        trunkMat
      );
      trunk.position.y = 1.0;
      trunk.castShadow = true;
      const crown1 = new THREE.Mesh(new THREE.SphereGeometry(1.15, 16, 12), leafMat1);
      crown1.position.set(0, 2.5, 0);
      crown1.castShadow = true;
      const crown2 = new THREE.Mesh(new THREE.SphereGeometry(0.85, 16, 12), leafMat2);
      crown2.position.set(0.45, 2.2, 0.35);
      crown2.castShadow = true;
      tg.add(trunk, crown1, crown2);
      scene.add(tg);
      trees.push(tg);
    }

    // Bouncing Red Ball + Ground Shadow
    const ball = new THREE.Mesh(
      new THREE.SphereGeometry(0.2, 24, 24),
      new THREE.MeshStandardMaterial({
        color: "#ef4444",
        roughness: 0.35,
        metalness: 0.05,
      })
    );
    ball.castShadow = true;
    scene.add(ball);

    const ballShadow = new THREE.Mesh(
      new THREE.CircleGeometry(0.22, 24),
      new THREE.MeshBasicMaterial({
        color: "#000000",
        transparent: true,
        opacity: 0.28,
      })
    );
    ballShadow.rotation.x = -Math.PI / 2;
    ballShadow.position.y = 0.008;
    scene.add(ballShadow);

    const lookTarget = new THREE.Object3D();
    lookTarget.position.set(0, 1.3, 2.0);
    scene.add(lookTarget);

    sceneRef.current = {
      renderer,
      scene,
      camera,
      vrm: null,
      lookTarget,
      ball,
      ballShadow,
      swingPivot,
      trees,
    };

    const loader = new GLTFLoader();
    loader.register((parser) => new VRMLoaderPlugin(parser));

    let cancelled = false;
    loader.load(
      staticFile("models/character.vrm"),
      (gltf) => {
        if (cancelled) return;
        const vrm = gltf.userData.vrm as VRM | undefined;
        if (!vrm) {
          setLoadError("No VRM data found");
          continueRender(handle);
          return;
        }
        vrm.scene.traverse((obj) => {
          obj.frustumCulled = false;
          if ((obj as THREE.Mesh).isMesh) {
            obj.castShadow = true;
            obj.receiveShadow = false;
          }
        });
        scene.add(vrm.scene);
        if (vrm.lookAt) {
          vrm.lookAt.target = lookTarget;
        }
        if (sceneRef.current) {
          sceneRef.current.vrm = vrm;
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

  useEffect(() => {
    const ctx = sceneRef.current;
    if (!ready || !ctx || !ctx.vrm) return;

    const {
      renderer,
      scene,
      camera,
      vrm,
      lookTarget,
      ball,
      ballShadow,
      swingPivot,
      trees,
    } = ctx;
    const h = vrm.humanoid;
    const expr = vrm.expressionManager;

    swingPivot.rotation.x = Math.sin(t * 1.9) * 0.22;
    trees.forEach((tg, idx) => {
      tg.rotation.z = Math.sin(t * 1.2 + idx) * 0.025;
    });

    // Continuous C2-smooth character path (ZERO abrupt beat cuts or stop lag!)
    const jogHeading = Math.atan2(1.45, 1.65); // +0.72 rad
    const kickFacing = Math.atan2(0.35, 0.38); // +0.74 rad
    const walkHeading = Math.atan2(-0.8, -0.8); // -2.36 rad

    const baseCharX = evalTrack(
      [
        { t: 0.0, v: -1.7 },
        { t: 3.15, v: -0.25 },
        { t: 3.85, v: -0.25 },
        { t: 4.3, v: -0.18 }, // natural step-in toward ball for kick
        { t: 5.05, v: -0.25 },
        { t: 7.75, v: -0.25 },
        { t: 10.45, v: -1.05 },
        { t: 15.0, v: -1.05 },
      ],
      t
    );
    const baseCharZ = evalTrack(
      [
        { t: 0.0, v: -1.3 },
        { t: 3.15, v: 0.35 },
        { t: 3.85, v: 0.35 },
        { t: 4.3, v: 0.42 },
        { t: 5.05, v: 0.35 },
        { t: 7.75, v: 0.35 },
        { t: 10.45, v: -0.45 },
        { t: 15.0, v: -0.45 },
      ],
      t
    );
    const charRotY = evalAngleTrack(
      [
        { t: 0.0, v: jogHeading },
        { t: 2.6, v: jogHeading },
        { t: 3.35, v: kickFacing },
        { t: 5.1, v: kickFacing },
        { t: 6.2, v: 0.45 },
        { t: 7.55, v: 0.45 },
        { t: 8.1, v: walkHeading },
        { t: 10.15, v: walkHeading },
        { t: 11.3, v: 0.32 },
        { t: 12.2, v: 0.25 },
        { t: 15.0, v: 0.25 },
      ],
      t
    );

    // Smooth locomotion envelopes with integral phase (feet stop smoothly without sliding)
    const runEnv =
      smootherstep(0.0, 0.35, t) * (1 - smootherstep(2.5, 3.25, t));
    const walkEnv =
      smootherstep(7.7, 8.15, t) * (1 - smootherstep(9.8, 10.5, t));
    const gaitActive = clamp01(runEnv + walkEnv);
    const runBlend = gaitActive > 0.001 ? clamp01(runEnv / gaitActive) : 0;

    const stridePhase =
      t < 5.5
        ? evalIntegralPhase(t, 0.0, 3.25, 8.4)
        : evalIntegralPhase(t, 7.7, 10.5, 6.2);

    // Natural crouch -> launch -> apex -> landing-cushion jump (5.35s .. 6.70s)
    const crouchDown =
      smootherstep(5.32, 5.58, t) * (1 - smootherstep(5.58, 5.72, t));
    const airU = clamp01((t - 5.65) / 0.46); // 0..1 while airborne (5.65..6.11)
    const airActive = t >= 5.65 && t <= 6.11 ? 1 : 0;
    const airArc = airActive * 4 * airU * (1 - airU); // true parabolic gravity arc
    const landCushion =
      smootherstep(6.05, 6.22, t) * (1 - smootherstep(6.22, 6.62, t));

    const jumpY = airArc * 0.26 - crouchDown * 0.11 - landCushion * 0.1;
    const gaitBob =
      Math.abs(Math.sin(stridePhase)) * mix(0.022, 0.042, runBlend) * gaitActive;
    const charY = gaitBob + jumpY;

    vrm.scene.position.set(baseCharX, charY, baseCharZ);
    vrm.scene.rotation.set(0, charRotY, 0);

    // Ball trajectory synced with foot contact at t = 4.44s
    let ballX = 0.08;
    let ballZ = 0.72;
    let ballY = 0.2;
    if (t >= 4.44) {
      const bt = t - 4.44;
      const travel = smootherstep(0, 2.1, bt);
      ballX = mix(0.08, 1.35, travel);
      ballZ = mix(0.72, -0.45, travel);
      const b1 = Math.max(0, Math.sin(clamp01(bt / 1.0) * Math.PI)) * 1.05;
      const b2 = Math.max(0, Math.sin(clamp01((bt - 1.0) / 0.65) * Math.PI)) * 0.38;
      const b3 = Math.max(0, Math.sin(clamp01((bt - 1.65) / 0.38) * Math.PI)) * 0.1;
      ballY = 0.2 + b1 + b2 + b3;
    }
    ball.position.set(ballX, ballY, ballZ);
    ball.rotation.x = t * 2.5;
    ballShadow.position.set(ballX, 0.008, ballZ);
    ballShadow.scale.setScalar(clamp01(1.1 - (ballY - 0.2) * 0.35));

    // Skeletal Rig Bones
    const hips = h.getNormalizedBoneNode("hips");
    const spine = h.getNormalizedBoneNode("spine");
    const chest = h.getNormalizedBoneNode("chest");
    const neck = h.getNormalizedBoneNode("neck");
    const head = h.getNormalizedBoneNode("head");
    const lShoulder = h.getNormalizedBoneNode("leftShoulder");
    const rShoulder = h.getNormalizedBoneNode("rightShoulder");
    const lUpperArm = h.getNormalizedBoneNode("leftUpperArm");
    const lLowerArm = h.getNormalizedBoneNode("leftLowerArm");
    const lHand = h.getNormalizedBoneNode("leftHand");
    const rUpperArm = h.getNormalizedBoneNode("rightUpperArm");
    const rLowerArm = h.getNormalizedBoneNode("rightLowerArm");
    const rHand = h.getNormalizedBoneNode("rightHand");
    const lUpperLeg = h.getNormalizedBoneNode("leftUpperLeg");
    const lLowerLeg = h.getNormalizedBoneNode("leftLowerLeg");
    const lFoot = h.getNormalizedBoneNode("leftFoot");
    const rUpperLeg = h.getNormalizedBoneNode("rightUpperLeg");
    const rLowerLeg = h.getNormalizedBoneNode("rightLowerLeg");
    const rFoot = h.getNormalizedBoneNode("rightFoot");

    const breath = Math.sin(t * 2.2);
    const sway = Math.sin(t * 1.1);
    const strideAmp = gaitActive * mix(0.45, 0.68, runBlend);

    // Smooth 3-stage biomechanical soccer kick (3.85 .. 5.15)
    const kickPlant = smootherstep(3.85, 4.2, t) * (1 - smootherstep(4.75, 5.15, t));
    const kickWind = smootherstep(3.9, 4.26, t) * (1 - smootherstep(4.26, 4.44, t));
    const kickStrike = smootherstep(4.26, 4.46, t) * (1 - smootherstep(4.62, 5.1, t));

    const crouchTotal = crouchDown + landCushion * 0.9;
    const idleWeight = (1 - gaitActive) * (1 - kickPlant) * (1 - clamp01(crouchTotal + airArc));

    if (hips) {
      hips.rotation.set(
        strideAmp * 0.06 + 0.14 * crouchTotal,
        Math.sin(stridePhase) * 0.09 * gaitActive - 0.18 * kickWind + 0.22 * kickStrike,
        -Math.cos(stridePhase) * 0.045 * gaitActive +
          (sway * 0.025 + 0.035) * idleWeight +
          0.1 * kickPlant
      );
    }
    if (spine) {
      spine.rotation.set(
        0.09 * strideAmp +
          breath * 0.022 +
          0.12 * kickWind -
          0.16 * kickStrike +
          0.2 * crouchTotal -
          0.08 * airArc,
        -Math.sin(stridePhase) * 0.065 * gaitActive - 0.14 * kickWind + 0.16 * kickStrike,
        -0.07 * kickPlant - 0.025 * idleWeight
      );
    }
    if (chest) {
      chest.rotation.set(
        breath * 0.028,
        -Math.sin(stridePhase) * 0.075 * gaitActive,
        0
      );
    }

    const lookAround =
      t >= 10.3 && t < 11.6 ? Math.sin((t - 10.3) * 2.2) * 0.22 : 0;
    const headPitch =
      t >= 4.5 && t < 6.4
        ? -0.14 * smootherstep(4.5, 5.0, t) * (1 - smootherstep(5.8, 6.4, t))
        : t >= 10.3 && t < 11.5
        ? -0.12
        : breath * 0.02;
    if (neck) neck.rotation.set(headPitch * 0.4, lookAround * 0.4, 0);
    if (head) {
      head.rotation.set(
        headPitch * 0.6,
        lookAround * 0.6 + Math.sin(t * 0.9) * 0.05,
        Math.cos(t * 0.7) * 0.03
      );
    }

    // Legs: Biomechanical Gait + Planted Kick + Crouch-Apex-Cushion Jump
    const lGait = computeLegGait(stridePhase, runBlend, gaitActive);
    const rGait = computeLegGait(stridePhase + Math.PI, runBlend, gaitActive);
    const lSwing = Math.sin(stridePhase);
    const rSwing = -Math.sin(stridePhase);

    const jumpHipFlex = -0.44 * crouchTotal - 0.22 * airArc;
    const jumpKneeFlex = 0.78 * crouchTotal + 0.36 * airArc;
    const jumpFootTilt = -0.28 * crouchTotal + 0.32 * airArc;

    if (lUpperLeg) {
      lUpperLeg.rotation.set(
        lGait.hipX - 0.16 * kickPlant + jumpHipFlex,
        0,
        0.035 + 0.06 * kickPlant
      );
    }
    if (lLowerLeg) {
      lLowerLeg.rotation.set(
        lGait.kneeX + 0.22 * kickPlant + jumpKneeFlex,
        0,
        0
      );
    }
    if (lFoot) lFoot.rotation.set(lGait.footX + jumpFootTilt, 0, 0);

    if (rUpperLeg) {
      rUpperLeg.rotation.set(
        rGait.hipX + 0.58 * kickWind - 0.82 * kickStrike + jumpHipFlex,
        0,
        -0.035 - 0.06 * kickPlant
      );
    }
    if (rLowerLeg) {
      rLowerLeg.rotation.set(
        rGait.kneeX + 1.15 * kickWind + 0.08 * kickStrike + jumpKneeFlex,
        0,
        0
      );
    }
    if (rFoot) {
      rFoot.rotation.set(
        rGait.footX - 0.25 * kickWind + 0.32 * kickStrike + jumpFootTilt,
        0,
        0
      );
    }

    // Arms & Hands: Natural hang + jump anticipation/lift + kick counterbalance + wave
    const armDown = 1.34;
    if (lShoulder) lShoulder.rotation.set(0, 0, -0.06 + breath * 0.015);
    if (rShoulder) rShoulder.rotation.set(0, 0, 0.06 - breath * 0.015);

    const lArmSwing = -lSwing * strideAmp * 0.68;
    const rArmSwing = -rSwing * strideAmp * 0.68;
    const lElbowLag = Math.sin(stridePhase - 0.45);
    const rElbowLag = -Math.sin(stridePhase - 0.45);
    const waveW = smootherstep(11.8, 12.25, t) * (1 - smootherstep(14.3, 14.8, t));
    const waveOsc = Math.sin(t * 7.0) * 0.22;

    const jumpArmX = 0.42 * crouchTotal - 0.85 * airArc;
    const jumpArmZ = 0.18 * airArc;

    if (lUpperArm) {
      lUpperArm.rotation.set(
        0.08 + lArmSwing + 0.36 * kickStrike - 0.38 * kickWind + jumpArmX,
        0.06,
        -armDown - 0.14 * kickPlant - jumpArmZ - breath * 0.015
      );
    }
    if (lLowerArm) {
      lLowerArm.rotation.set(
        0,
        -(
          0.32 +
          (0.72 + 0.2 * lElbowLag) * strideAmp +
          0.25 * kickPlant +
          0.45 * airArc
        ),
        -0.02
      );
    }
    if (lHand) lHand.rotation.set(0.04, 0, 0.05 + 0.06 * lElbowLag * gaitActive);

    if (rUpperArm) {
      rUpperArm.rotation.set(
        (0.08 + rArmSwing - 0.24 * kickWind + 0.22 * kickStrike + jumpArmX) *
          (1 - waveW) -
          0.28 * waveW,
        -0.06 - 0.08 * waveW,
        (armDown + 0.12 * kickPlant + jumpArmZ + breath * 0.015) * (1 - waveW) -
          0.22 * waveW
      );
    }
    if (rLowerArm) {
      rLowerArm.rotation.set(
        0.18 * waveW,
        (0.32 +
          (0.72 + 0.2 * rElbowLag) * strideAmp +
          0.22 * kickPlant +
          0.45 * airArc) *
          (1 - waveW),
        0.02 * (1 - waveW) - (1.28 * waveW + waveOsc * waveW)
      );
    }
    if (rHand) {
      rHand.rotation.set(
        0.04 * (1 - waveW),
        0,
        (-0.05 - 0.06 * rElbowLag * gaitActive) * (1 - waveW) +
          waveOsc * 0.28 * waveW
      );
    }

    applyRelaxedFingers(h, "left", 0.32);
    applyRelaxedFingers(h, "right", mix(0.32, 0.12, waveW));

    // Real 3D Facial Expressions
    if (expr) {
      const blinkAt = (c: number) => Math.exp(-Math.pow((t - c) / 0.06, 2));
      const blink = clamp01(
        blinkAt(1.5) + blinkAt(3.6) + blinkAt(6.8) + blinkAt(9.4) + blinkAt(12.9)
      );

      const happyBase =
        smootherstep(0.2, 1.0, t) * (1 - smootherstep(3.7, 4.1, t)) * 0.42 +
        smootherstep(5.2, 5.6, t) * (1 - smootherstep(7.3, 7.8, t)) * 0.48 +
        smootherstep(11.5, 12.1, t) * 0.44;
      const happyPeak =
        airArc * 0.38 +
        smootherstep(13.3, 13.55, t) * (1 - smootherstep(13.85, 14.1, t)) * 0.36;
      const happy = happyBase + happyPeak;

      const surprised =
        smootherstep(4.4, 4.65, t) * (1 - smootherstep(5.1, 5.45, t)) * 0.85;

      const relaxed =
        smootherstep(8.2, 9.0, t) * (1 - smootherstep(11.2, 11.7, t)) * 0.45;

      const greetTalk =
        smootherstep(12.4, 12.6, t) * (1 - smootherstep(13.8, 14.1, t));
      const aa = greetTalk * clamp01(0.5 + 0.5 * Math.sin((t - 12.4) * 13.0)) * 0.55;
      const oh =
        smootherstep(4.45, 4.65, t) * (1 - smootherstep(5.05, 5.3, t)) * 0.45;

      expr.setValue("blink", blink);
      expr.setValue("happy", clamp01(happy));
      expr.setValue("surprised", clamp01(surprised));
      expr.setValue("relaxed", clamp01(relaxed));
      expr.setValue("aa", clamp01(aa));
      expr.setValue("oh", clamp01(oh));
    }

    // Continuous C2-smooth camera track (ZERO abrupt cuts!)
    const camX = evalTrack(
      [
        { t: 0.0, v: 1.3 },
        { t: 3.4, v: 0.95 },
        { t: 7.4, v: 1.55 },
        { t: 11.4, v: -2.2 },
        { t: 15.0, v: -0.6 },
      ],
      t
    );
    const camY = evalTrack(
      [
        { t: 0.0, v: 1.6 },
        { t: 3.4, v: 1.25 },
        { t: 7.4, v: 1.32 },
        { t: 11.4, v: 1.45 },
        { t: 15.0, v: 1.35 },
      ],
      t
    );
    const camZ = evalTrack(
      [
        { t: 0.0, v: 3.4 },
        { t: 3.4, v: 2.7 },
        { t: 7.4, v: 2.85 },
        { t: 11.4, v: 1.65 },
        { t: 15.0, v: 1.15 },
      ],
      t
    );

    const ballFocus =
      smootherstep(4.55, 5.2, t) * (1 - smootherstep(5.8, 6.9, t));
    const lookX = mix(baseCharX + 0.1 * (1 - smootherstep(7.0, 9.0, t)), (baseCharX + ballX) * 0.5, ballFocus);
    const lookY = mix(
      evalTrack(
        [
          { t: 0.0, v: 1.02 },
          { t: 7.5, v: 1.05 },
          { t: 11.5, v: 1.15 },
          { t: 15.0, v: 1.32 },
        ],
        t
      ),
      0.85,
      ballFocus
    );
    const lookZ = mix(baseCharZ + 0.1, (baseCharZ + ballZ) * 0.5, ballFocus);

    camera.position.set(camX, camY, camZ);
    camera.lookAt(lookX, lookY, lookZ);

    // Eye -> Head -> Torso Lead
    const lookTime = t + 0.18;
    if (lookTime < 4.4) {
      lookTarget.position.set(ballX, ballY + 0.1, ballZ);
    } else if (lookTime < 7.5) {
      lookTarget.position.set(ballX, ballY + 0.25, ballZ);
    } else if (lookTime < 11.2) {
      lookTarget.position.set(-2.3, 1.5, -2.1);
    } else {
      lookTarget.position.set(camX, camY, camZ);
    }

    vrm.springBoneManager?.reset();
    vrm.update(0);
    renderer.render(scene, camera);
  }, [frame, fps, ready, t]);

  return (
    <AbsoluteFill style={{ backgroundColor: "#fcd9a8" }}>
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
            background: "rgba(0,0,0,0.8)",
            padding: 32,
            borderRadius: 16,
          }}
        >
          VRM Load Error: {loadError}
        </div>
      )}
    </AbsoluteFill>
  );
};
