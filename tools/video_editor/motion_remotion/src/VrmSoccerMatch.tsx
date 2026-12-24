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

export interface VrmSoccerMatchProps {
  durationInFrames: number;
  fps: number;
  width: number;
  height: number;
}

export const defaultVrmSoccerMatchProps: VrmSoccerMatchProps = {
  durationInFrames: 750, // 25s @ 30fps matching reference
  fps: 30,
  width: 1280,
  height: 720,
};

function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v));
}

function smootherstep(edge0: number, edge1: number, x: number): number {
  const t = clamp01((x - edge0) / (edge1 - edge0));
  return t * t * t * (t * (t * 6 - 15) + 10);
}

function mix(a: number, b: number, t: number): number {
  return a + (b - a) * clamp01(t);
}

function createSoccerBallTexture(): THREE.CanvasTexture {
  const canvas = document.createElement("canvas");
  canvas.width = 512;
  canvas.height = 256;
  const ctx = canvas.getContext("2d")!;
  ctx.fillStyle = "#f8fafc";
  ctx.fillRect(0, 0, 512, 256);

  ctx.fillStyle = "#0f172a";
  const spots: [number, number, number][] = [
    [64, 64, 24],
    [192, 64, 24],
    [320, 64, 24],
    [448, 64, 24],
    [128, 160, 24],
    [256, 160, 24],
    [384, 160, 24],
    [0, 160, 24],
    [512, 160, 24],
  ];
  for (const [cx, cy, r] of spots) {
    ctx.beginPath();
    for (let i = 0; i < 5; i++) {
      const a = (i * 2 * Math.PI) / 5 - Math.PI / 2;
      const px = cx + Math.cos(a) * r;
      const py = cy + Math.sin(a) * r;
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.closePath();
    ctx.fill();
  }
  ctx.strokeStyle = "#475569";
  ctx.lineWidth = 3;
  for (let x = 0; x <= 512; x += 64) {
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x + 32, 256);
    ctx.stroke();
  }

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

function createTurfTexture(): THREE.CanvasTexture {
  const canvas = document.createElement("canvas");
  canvas.width = 512;
  canvas.height = 512;
  const ctx = canvas.getContext("2d")!;
  for (let i = 0; i < 8; i++) {
    ctx.fillStyle = i % 2 === 0 ? "#4ade80" : "#22c55e";
    ctx.fillRect(0, i * 64, 512, 64);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  tex.repeat.set(8, 8);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

function createToonGradient(): THREE.DataTexture {
  const colors = new Uint8Array([145, 255]);
  const tex = new THREE.DataTexture(colors, 2, 1, THREE.RedFormat);
  tex.minFilter = THREE.NearestFilter;
  tex.magFilter = THREE.NearestFilter;
  tex.needsUpdate = true;
  return tex;
}

function apply2DAnimeLook(
  vrm: VRM,
  shirtHex: string,
  hairHex: string,
  shortsHex: string
) {
  const shirtCol = new THREE.Color(shirtHex);
  const hairCol = new THREE.Color(hairHex);
  const shortsCol = new THREE.Color(shortsHex);
  const outlineCol = new THREE.Color("#1e1b2e");

  vrm.scene.traverse((obj) => {
    const mesh = obj as THREE.Mesh;
    if (!mesh.isMesh) return;
    mesh.frustumCulled = false;
    mesh.castShadow = true;
    mesh.receiveShadow = false;

    const mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
    mats.forEach((m: any) => {
      if (!m) return;
      const name = (m.name || mesh.name || "").toLowerCase();

      // Force crisp 2-tone anime cel shading on MToonMaterial
      if (typeof m.shadingToonyFactor === "number") {
        m.shadingToonyFactor = 0.96;
        m.shadingShiftFactor = -0.1;
        m.rimLightingMixFactor = 0.15;
        m.parametricRimLiftFactor = 0.2;
        if (m.outlineWidthMode !== undefined && !m.isOutline) {
          m.outlineWidthMode = "worldCoordinates";
          m.outlineWidthFactor = 0.004;
          if (m.outlineColorFactor) m.outlineColorFactor.copy(outlineCol);
        }
        m.needsUpdate = true;
      }

      if (
        name.includes("top") ||
        name.includes("shirt") ||
        name.includes("cloth") ||
        name.includes("body_02")
      ) {
        if (m.color) m.color.copy(shirtCol);
        if (m.uniforms?.litFactor) m.uniforms.litFactor.value.copy(shirtCol);
        if (m.shadeColorFactor) {
          m.shadeColorFactor.copy(shirtCol).multiplyScalar(0.68);
        }
      } else if (name.includes("hair")) {
        if (m.color) m.color.multiply(hairCol);
        if (m.shadeColorFactor) {
          m.shadeColorFactor.multiply(hairCol).multiplyScalar(0.75);
        }
      } else if (
        name.includes("bottom") ||
        name.includes("short") ||
        name.includes("pant")
      ) {
        if (m.color) m.color.copy(shortsCol);
        if (m.shadeColorFactor) {
          m.shadeColorFactor.copy(shortsCol).multiplyScalar(0.65);
        }
      }
    });
  });
}

function poseRunner(
  vrm: VRM,
  phase: number,
  speedAmp: number,
  armWave = 0,
  leanForward = 0.14
) {
  const h = vrm.humanoid;
  const hips = h.getNormalizedBoneNode("hips");
  const spine = h.getNormalizedBoneNode("spine");
  const chest = h.getNormalizedBoneNode("chest");
  const neck = h.getNormalizedBoneNode("neck");
  const head = h.getNormalizedBoneNode("head");
  const lUpperArm = h.getNormalizedBoneNode("leftUpperArm");
  const lLowerArm = h.getNormalizedBoneNode("leftLowerArm");
  const rUpperArm = h.getNormalizedBoneNode("rightUpperArm");
  const rLowerArm = h.getNormalizedBoneNode("rightLowerArm");
  const lUpperLeg = h.getNormalizedBoneNode("leftUpperLeg");
  const lLowerLeg = h.getNormalizedBoneNode("leftLowerLeg");
  const rUpperLeg = h.getNormalizedBoneNode("rightUpperLeg");
  const rLowerLeg = h.getNormalizedBoneNode("rightLowerLeg");

  const swing = Math.sin(phase);
  const vel = Math.cos(phase);

  if (hips) {
    hips.rotation.set(0.08 * speedAmp, swing * 0.1 * speedAmp, -vel * 0.04 * speedAmp);
  }
  if (spine) {
    spine.rotation.set(leanForward * speedAmp, -swing * 0.08 * speedAmp, 0);
  }
  if (chest) {
    chest.rotation.set(0.04 * speedAmp, -swing * 0.08 * speedAmp, 0);
  }
  if (neck) neck.rotation.set(-0.04 * speedAmp, 0, 0);
  if (head) head.rotation.set(-0.05 * speedAmp, 0, 0);

  const lKnee =
    (Math.pow(Math.max(0, vel), 0.72) * 1.35 +
      Math.pow(Math.max(0, swing) * Math.max(0, -vel) * 2, 0.9) * 0.25) *
    speedAmp;
  const rKnee =
    (Math.pow(Math.max(0, -vel), 0.72) * 1.35 +
      Math.pow(Math.max(0, -swing) * Math.max(0, vel) * 2, 0.9) * 0.25) *
    speedAmp;

  if (lUpperLeg) lUpperLeg.rotation.set(-swing * 0.65 * speedAmp - 0.05 * speedAmp, 0, 0.03);
  if (lLowerLeg) lLowerLeg.rotation.set(lKnee + 0.06, 0, 0);
  if (rUpperLeg) rUpperLeg.rotation.set(swing * 0.65 * speedAmp - 0.05 * speedAmp, 0, -0.03);
  if (rLowerLeg) rLowerLeg.rotation.set(rKnee + 0.06, 0, 0);

  const armDown = 1.28;
  if (lUpperArm) {
    lUpperArm.rotation.set(
      0.08 - swing * 0.6 * speedAmp,
      0.05,
      -armDown
    );
  }
  if (lLowerArm) lLowerArm.rotation.set(0, -(0.35 + 0.85 * speedAmp), 0);

  if (rUpperArm) {
    rUpperArm.rotation.set(
      (0.08 + swing * 0.6 * speedAmp) * (1 - armWave) - 0.85 * armWave,
      -0.05,
      armDown * (1 - armWave) - 0.2 * armWave
    );
  }
  if (rLowerArm) {
    rLowerArm.rotation.set(0, (0.35 + 0.85 * speedAmp) * (1 - armWave) + 0.25 * armWave, 0);
  }

  // Relaxed inward finger curl
  for (const side of ["left", "right"] as const) {
    const s = side === "left" ? -1 : 1;
    for (const f of ["Index", "Middle", "Ring", "Little"] as const) {
      const p = h.getNormalizedBoneNode(`${side}${f}Proximal`);
      const i = h.getNormalizedBoneNode(`${side}${f}Intermediate`);
      if (p) p.rotation.set(0, 0, s * 0.35);
      if (i) i.rotation.set(0, 0, s * 0.42);
    }
  }
}

export const VrmSoccerMatch: React.FC<VrmSoccerMatchProps> = () => {
  const frame = useCurrentFrame();
  const { fps, width, height } = useVideoConfig();
  const containerRef = useRef<HTMLDivElement>(null);

  const [ready, setReady] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [handle] = useState(() => delayRender("Loading 3D Soccer Match"));

  const sceneRef = useRef<{
    renderer: THREE.WebGLRenderer;
    scene: THREE.Scene;
    camera: THREE.PerspectiveCamera;
    players: VRM[]; // [0]=BlueGirl, [1]=PinkGirl, [2]=GreyBoy, [3]=Keeper
    ball: THREE.Mesh;
    ballShadow: THREE.Mesh;
    energyAura: THREE.Group;
    windStreaks: THREE.Group;
    lookTarget: THREE.Object3D;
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
    // Flat vibrant anime color space instead of 3D filmic tone mapping
    renderer.toneMapping = THREE.NoToneMapping;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;

    container.innerHTML = "";
    container.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color("#7dd3fc");
    scene.fog = new THREE.FogExp2("#bae6fd", 0.012);

    const camera = new THREE.PerspectiveCamera(42, width / height, 0.1, 100);

    // Bright Anime Daytime Stadium Lighting
    const hemi = new THREE.HemisphereLight("#e0f2fe", "#15803d", 0.78);
    scene.add(hemi);

    const sun = new THREE.DirectionalLight("#fffbeb", 1.85);
    sun.position.set(10, 16, 8);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.camera.left = -16;
    sun.shadow.camera.right = 16;
    sun.shadow.camera.top = 16;
    sun.shadow.camera.bottom = -16;
    sun.shadow.bias = -0.0005;
    scene.add(sun);

    const fill = new THREE.DirectionalLight("#bae6fd", 0.45);
    fill.position.set(-8, 6, 8);
    scene.add(fill);

    // Sky dome
    const sky = new THREE.Mesh(
      new THREE.SphereGeometry(60, 32, 16),
      new THREE.ShaderMaterial({
        side: THREE.BackSide,
        depthWrite: false,
        uniforms: {
          topColor: { value: new THREE.Color("#2563eb") },
          bottomColor: { value: new THREE.Color("#bae6fd") },
        },
        vertexShader: `varying vec3 wp; void main(){ wp = (modelMatrix * vec4(position,1.0)).xyz; gl_Position = projectionMatrix * viewMatrix * vec4(wp,1.0); }`,
        fragmentShader: `uniform vec3 topColor; uniform vec3 bottomColor; varying vec3 wp; void main(){ float h = clamp(normalize(wp).y, 0.0, 1.0); gl_FragColor = vec4(mix(bottomColor, topColor, pow(h, 0.65)), 1.0); }`,
      })
    );
    scene.add(sky);

    const toonGrad = createToonGradient();

    // Soccer Pitch Turf (2D anime cel-shaded)
    const turf = new THREE.Mesh(
      new THREE.PlaneGeometry(50, 40),
      new THREE.MeshToonMaterial({ map: createTurfTexture(), gradientMap: toonGrad })
    );
    turf.rotation.x = -Math.PI / 2;
    turf.receiveShadow = true;
    scene.add(turf);

    // White Chalk Lines (Touchline, Penalty Box, Center Line)
    const lineMat = new THREE.MeshBasicMaterial({ color: "#f8fafc" });
    const addLine = (x: number, z: number, w: number, d: number) => {
      const m = new THREE.Mesh(new THREE.PlaneGeometry(w, d), lineMat);
      m.rotation.x = -Math.PI / 2;
      m.position.set(x, 0.008, z);
      scene.add(m);
    };
    addLine(0, 6.5, 28, 0.14); // near touchline
    addLine(0, -10.5, 28, 0.14); // far touchline
    addLine(0, -2.0, 0.14, 17); // halfway line
    addLine(11.5, -2.0, 0.14, 9.5); // penalty box front
    addLine(13.5, 2.75, 4.0, 0.14);
    addLine(13.5, -6.75, 4.0, 0.14);

    // Soccer Goal at x = +15.2, z = -2.0
    const goalGroup = new THREE.Group();
    goalGroup.position.set(15.2, 0, -2.0);
    goalGroup.rotation.y = -Math.PI / 2;
    const postMat = new THREE.MeshStandardMaterial({ color: "#f8fafc", roughness: 0.35 });
    const postGeo = new THREE.CylinderGeometry(0.06, 0.06, 2.4, 12);
    const leftPost = new THREE.Mesh(postGeo, postMat);
    leftPost.position.set(-2.4, 1.2, 0);
    leftPost.castShadow = true;
    const rightPost = new THREE.Mesh(postGeo, postMat);
    rightPost.position.set(2.4, 1.2, 0);
    rightPost.castShadow = true;
    const crossBar = new THREE.Mesh(
      new THREE.CylinderGeometry(0.06, 0.06, 4.9, 12),
      postMat
    );
    crossBar.rotation.z = Math.PI / 2;
    crossBar.position.set(0, 2.4, 0);
    crossBar.castShadow = true;
    const netMat = new THREE.MeshBasicMaterial({
      color: "#e2e8f0",
      wireframe: true,
      transparent: true,
      opacity: 0.55,
    });
    const netBack = new THREE.Mesh(new THREE.PlaneGeometry(4.8, 2.4, 24, 12), netMat);
    netBack.position.set(0, 1.2, -1.1);
    const netTop = new THREE.Mesh(new THREE.PlaneGeometry(4.8, 1.1, 24, 6), netMat);
    netTop.rotation.x = Math.PI / 2;
    netTop.position.set(0, 2.4, -0.55);
    goalGroup.add(leftPost, rightPost, crossBar, netBack, netTop);
    scene.add(goalGroup);

    // Background stadium fence & trees
    const fenceMat = new THREE.MeshBasicMaterial({
      color: "#94a3b8",
      wireframe: true,
      transparent: true,
      opacity: 0.45,
    });
    const fence = new THREE.Mesh(new THREE.PlaneGeometry(42, 3.2, 42, 4), fenceMat);
    fence.position.set(0, 1.6, -12.5);
    scene.add(fence);

    const trunkMat = new THREE.MeshToonMaterial({ color: "#78350f", gradientMap: toonGrad });
    const leafMat = new THREE.MeshToonMaterial({ color: "#22c55e", gradientMap: toonGrad });
    for (let tx = -16; tx <= 16; tx += 5.5) {
      const tg = new THREE.Group();
      tg.position.set(tx, 0, -14.8);
      const tr = new THREE.Mesh(new THREE.CylinderGeometry(0.2, 0.28, 2.2, 8), trunkMat);
      tr.position.y = 1.1;
      const cr = new THREE.Mesh(new THREE.SphereGeometry(1.6, 12, 10), leafMat);
      cr.position.y = 3.1;
      tg.add(tr, cr);
      scene.add(tg);
    }

    // Soccer Ball (2D anime toon shader + ink outline) + Shadow
    const ball = new THREE.Mesh(
      new THREE.SphereGeometry(0.18, 24, 24),
      new THREE.MeshToonMaterial({ map: createSoccerBallTexture(), gradientMap: toonGrad })
    );
    const ballOutline = new THREE.Mesh(
      new THREE.SphereGeometry(0.192, 24, 24),
      new THREE.MeshBasicMaterial({ color: "#0f172a", side: THREE.BackSide })
    );
    ball.add(ballOutline);
    ball.castShadow = true;
    scene.add(ball);

    const ballShadow = new THREE.Mesh(
      new THREE.CircleGeometry(0.2, 20),
      new THREE.MeshBasicMaterial({ color: "#000000", transparent: true, opacity: 0.28 })
    );
    ballShadow.rotation.x = -Math.PI / 2;
    ballShadow.position.y = 0.012;
    scene.add(ballShadow);

    // Wind streaks for Shot 1
    const windStreaks = new THREE.Group();
    const streakMat = new THREE.MeshBasicMaterial({
      color: "#ffffff",
      transparent: true,
      opacity: 0.65,
      side: THREE.DoubleSide,
    });
    for (let i = 0; i < 4; i++) {
      const arc = new THREE.Mesh(new THREE.RingGeometry(0.28 + i * 0.14, 0.31 + i * 0.14, 24, 1, 0, Math.PI * 0.7), streakMat);
      arc.rotation.x = -Math.PI / 2;
      arc.position.y = 0.05 + i * 0.04;
      windStreaks.add(arc);
    }
    scene.add(windStreaks);

    // Neon-yellow lightning energy aura for Shot 8 (14s..16s)
    const energyAura = new THREE.Group();
    const glowBall = new THREE.Mesh(
      new THREE.SphereGeometry(0.28, 24, 24),
      new THREE.MeshBasicMaterial({
        color: "#fef08a",
        transparent: true,
        opacity: 0.85,
        blending: THREE.AdditiveBlending,
      })
    );
    const outerGlow = new THREE.Mesh(
      new THREE.SphereGeometry(0.46, 24, 24),
      new THREE.MeshBasicMaterial({
        color: "#facc15",
        transparent: true,
        opacity: 0.35,
        blending: THREE.AdditiveBlending,
      })
    );
    energyAura.add(glowBall, outerGlow);
    const boltMat = new THREE.MeshBasicMaterial({
      color: "#fef9c3",
      transparent: true,
      opacity: 0.9,
      blending: THREE.AdditiveBlending,
    });
    for (let i = 0; i < 12; i++) {
      const bolt = new THREE.Mesh(new THREE.ConeGeometry(0.025, 1.35, 4), boltMat);
      bolt.rotation.set(i * 0.52, i * 1.05, i * 0.78);
      energyAura.add(bolt);
    }
    energyAura.visible = false;
    scene.add(energyAura);

    const lookTarget = new THREE.Object3D();
    scene.add(lookTarget);

    sceneRef.current = {
      renderer,
      scene,
      camera,
      players: [],
      ball,
      ballShadow,
      energyAura,
      windStreaks,
      lookTarget,
    };

    const loader = new GLTFLoader();
    loader.register((parser) => new VRMLoaderPlugin(parser));

    let cancelled = false;
    Promise.all([
      loader.loadAsync(staticFile("models/character.vrm")),
      loader.loadAsync(staticFile("models/character.vrm")),
      loader.loadAsync(staticFile("models/character.vrm")),
      loader.loadAsync(staticFile("models/character.vrm")),
    ])
      .then((gltfs) => {
        if (cancelled) return;
        const configs: [string, string, string][] = [
          ["#1d4ed8", "#6b4423", "#0f172a"], // [0] Blue Girl Striker
          ["#ec4899", "#833b3b", "#1e293b"], // [1] Pink Girl Striker
          ["#cbd5e1", "#94a3b8", "#334155"], // [2] Grey Defender
          ["#0f172a", "#475569", "#0f172a"], // [3] Goalkeeper
        ];
        const vrms: VRM[] = [];
        gltfs.forEach((g, idx) => {
          const vrm = g.userData.vrm as VRM;
          const [shirt, hair, shorts] = configs[idx];
          apply2DAnimeLook(vrm, shirt, hair, shorts);
          scene.add(vrm.scene);
          vrms.push(vrm);
        });
        if (sceneRef.current) {
          sceneRef.current.players = vrms;
        }
        setReady(true);
        continueRender(handle);
      })
      .catch((err) => {
        if (cancelled) return;
        setLoadError(String(err));
        continueRender(handle);
      });

    return () => {
      cancelled = true;
      renderer.dispose();
    };
  }, [handle, width, height]);

  const t = frame / fps;

  useEffect(() => {
    const ctx = sceneRef.current;
    if (!ready || !ctx || ctx.players.length < 4) return;

    const { renderer, scene, camera, players, ball, ballShadow, energyAura, windStreaks } = ctx;
    const [blueGirl, pinkGirl, greyBoy, keeper] = players;

    // Default visibility & neutral facial expressions
    players.forEach((p) => {
      p.scene.visible = true;
      p.expressionManager?.setValue("happy", 0);
      p.expressionManager?.setValue("surprised", 0);
      p.expressionManager?.setValue("angry", 0);
      p.expressionManager?.setValue("blink", 0);
      p.expressionManager?.setValue("aa", 0);
    });
    energyAura.visible = false;
    windStreaks.visible = false;
    camera.rotation.order = "YXZ";

    let camPos = new THREE.Vector3(0, 1.5, 4);
    let camLook = new THREE.Vector3(0, 1.0, 0);
    let dutchRoll = 0;

    if (t < 2.0) {
      // SHOT 1 (0..2s): Spinning soccer ball skimming across green turf with wind streaks
      const p = smootherstep(0, 2.0, t);
      const bx = mix(-1.2, 1.6, p);
      const bz = mix(0.8, -0.3, p);
      ball.position.set(bx, 0.22 + Math.sin(p * Math.PI) * 0.14, bz);
      ball.rotation.set(t * 14, t * 9, t * 6);
      windStreaks.visible = true;
      windStreaks.position.set(bx - 0.15, 0.02, bz);
      windStreaks.rotation.y = t * 5;
      players.forEach((pl) => (pl.scene.visible = false));
      camPos.set(bx - 0.6, 0.52, bz + 1.45);
      camLook.set(bx + 0.35, 0.2, bz);
    } else if (t < 4.0) {
      // SHOT 2 (2..4s): Side-tracking run of Blue Girl while Grey Boy crosses foreground
      const p = smootherstep(2.0, 4.0, t);
      const gx = mix(-2.0, 1.8, p);
      blueGirl.scene.position.set(gx, 0, -0.5);
      blueGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(blueGirl, t * 9.5, 0.9);
      blueGirl.expressionManager?.setValue("angry", 0.35);

      const fx = mix(gx + 1.4, gx - 1.5, smootherstep(2.6, 3.8, t));
      greyBoy.scene.position.set(fx, 0, 1.45);
      greyBoy.scene.rotation.set(0, -Math.PI / 2, 0);
      poseRunner(greyBoy, t * 10.5, 1.0);

      pinkGirl.scene.visible = false;
      keeper.scene.visible = false;
      ball.position.set(gx + 0.7, 0.18, -0.5);

      camPos.set(gx, 1.25, 2.35);
      camLook.set(gx + 0.2, 1.05, -0.4);
    } else if (t < 6.0) {
      // SHOT 3 (4..6s): Over-the-shoulder reaction of Grey Boy watching Blue & Pink race downfield
      const p = smootherstep(4.0, 6.0, t);
      greyBoy.scene.position.set(-0.75, 0, 1.2);
      greyBoy.scene.rotation.set(0, Math.PI * 0.85, 0);
      poseRunner(greyBoy, 0, 0);
      greyBoy.humanoid.getNormalizedBoneNode("head")?.rotation.set(0, -0.45, 0);
      greyBoy.expressionManager?.setValue("surprised", 0.45);

      const rx = mix(1.0, 4.2, p);
      blueGirl.scene.position.set(rx, 0, -2.5);
      blueGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(blueGirl, t * 9.2, 0.9);

      pinkGirl.scene.position.set(rx + 1.2, 0, -3.1);
      pinkGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(pinkGirl, t * 9.5 + 1.2, 0.95);

      keeper.scene.visible = false;
      ball.position.set(rx + 1.7, 0.18, -2.9);

      camPos.set(-1.35, 1.48, 2.15);
      camLook.set(0.8, 1.2, -1.8);
    } else if (t < 8.0) {
      // SHOT 4 (6..8s): Wide goal-box shot as Grey defender sprints across foreground
      const p = smootherstep(6.0, 8.0, t);
      blueGirl.scene.position.set(8.5, 0, -1.5);
      blueGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(blueGirl, t * 6, 0.35);

      pinkGirl.scene.position.set(9.8, 0, -2.6);
      pinkGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(pinkGirl, t * 6 + 1, 0.35);

      keeper.scene.position.set(14.6, 0, -2.0);
      keeper.scene.rotation.set(0, -Math.PI / 2, 0);
      poseRunner(keeper, 0, 0);

      const cx = mix(5.5, 11.5, p);
      greyBoy.scene.position.set(cx, 0, 0.8);
      greyBoy.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(greyBoy, t * 10.5, 1.0);

      ball.position.set(9.1, 0.18, -2.0);
      camPos.set(6.2, 1.55, 2.5);
      camLook.set(11.5, 1.15, -2.0);
    } else if (t < 10.0) {
      // SHOT 5 (8..10s): High-angle overhead shot of Blue & Pink dribbling & passing
      const p = smootherstep(8.0, 10.0, t);
      const px = mix(8.0, 10.8, p);
      blueGirl.scene.position.set(px, 0, -1.2);
      blueGirl.scene.rotation.set(0, Math.PI / 2 - 0.3, 0);
      poseRunner(blueGirl, t * 8.5, 0.85);

      pinkGirl.scene.position.set(px + 0.9, 0, -2.5);
      pinkGirl.scene.rotation.set(0, Math.PI / 2 + 0.25, 0);
      poseRunner(pinkGirl, t * 8.5 + 1.5, 0.85);

      greyBoy.scene.visible = false;
      keeper.scene.visible = false;
      const pass = 0.5 + 0.5 * Math.sin(p * Math.PI * 2);
      ball.position.set(px + 0.5, 0.18, mix(-1.3, -2.4, pass));

      camPos.set(px - 0.8, 5.2, 0.6);
      camLook.set(px + 0.5, 0.5, -1.8);
    } else if (t < 12.0) {
      // SHOT 6 (10..12s): Intense two-shot close-up of Blue & Pink Girls
      const p = smootherstep(10.0, 12.0, t);
      blueGirl.scene.position.set(-0.34, 0, 0);
      blueGirl.scene.rotation.set(0, 0.12, 0);
      poseRunner(blueGirl, 0, 0);
      blueGirl.humanoid.getNormalizedBoneNode("spine")?.rotation.set(0.18, 0, 0);
      blueGirl.expressionManager?.setValue("angry", 0.55);
      blueGirl.expressionManager?.setValue("aa", 0.35);

      pinkGirl.scene.position.set(0.34, 0, 0);
      pinkGirl.scene.rotation.set(0, -0.12, 0);
      poseRunner(pinkGirl, 0, 0);
      pinkGirl.humanoid.getNormalizedBoneNode("spine")?.rotation.set(0.18, 0, 0);
      pinkGirl.expressionManager?.setValue("surprised", 0.45);
      pinkGirl.expressionManager?.setValue("aa", 0.25);

      greyBoy.scene.visible = false;
      keeper.scene.visible = false;
      ball.position.set(0, -5, 0);

      camPos.set(0, 1.42, mix(1.25, 1.05, p));
      camLook.set(0, 1.38, 0);
    } else if (t < 14.0) {
      // SHOT 7 (12..14s): Pink Girl shoots past diving Goalkeeper
      const p = smootherstep(12.0, 14.0, t);
      pinkGirl.scene.position.set(11.4, 0, -1.8);
      pinkGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(pinkGirl, 0, 0);
      const kickP = smootherstep(12.2, 12.65, t);
      pinkGirl.humanoid.getNormalizedBoneNode("rightUpperLeg")?.rotation.set(-0.95 * kickP, 0, 0);

      blueGirl.scene.position.set(10.5, 0, -2.5);
      blueGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(blueGirl, 0, 0);

      // Diving goalkeeper!
      const dive = smootherstep(12.5, 13.6, t);
      keeper.scene.position.set(14.5, mix(0.0, 0.35, Math.sin(dive * Math.PI)), mix(-2.0, -3.2, dive));
      keeper.scene.rotation.set(0, -Math.PI / 2, dive * 1.35);
      poseRunner(keeper, 0, 0);

      greyBoy.scene.visible = false;
      const shotFlight = smootherstep(12.45, 13.8, t);
      ball.position.set(mix(11.8, 15.6, shotFlight), mix(0.2, 0.9, shotFlight), mix(-1.8, -1.3, shotFlight));

      camPos.set(9.2, 1.5, 2.2);
      camLook.set(13.8, 1.05, -2.0);
    } else if (t < 16.0) {
      // SHOT 8 (14..16s): Glowing yellow-lightning energy ball hitting the net!
      const p = smootherstep(14.0, 16.0, t);
      players.forEach((pl) => (pl.scene.visible = false));
      const bx = mix(13.6, 15.9, p);
      ball.position.set(bx, 1.25, -2.0);
      ball.rotation.set(t * 20, t * 15, 0);
      energyAura.visible = true;
      energyAura.position.copy(ball.position);
      energyAura.rotation.set(t * 8, t * 12, t * 6);
      energyAura.scale.setScalar(1.0 + Math.sin(t * 25) * 0.15);

      camPos.set(12.6, 1.3, -0.4);
      camLook.copy(ball.position);
    } else if (t < 18.0) {
      // SHOT 9 (16..18s): Ball rolling past chalk touchline
      const p = smootherstep(16.0, 18.0, t);
      players.forEach((pl) => (pl.scene.visible = false));
      const bx = mix(-1.5, 1.2, p);
      const bz = mix(5.8, 6.9, p);
      ball.position.set(bx, 0.18, bz);
      ball.rotation.set(t * 6, 0, -t * 6);

      camPos.set(bx - 0.5, 0.65, bz + 1.4);
      camLook.set(bx + 0.2, 0.2, 6.5);
    } else if (t < 19.0) {
      // SHOT 10A (18..19s): Dutch-angle wide sprint
      const p = smootherstep(18.0, 19.0, t);
      const sx = mix(4.0, 8.5, p);
      blueGirl.scene.position.set(sx, 0, 1.5);
      blueGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(blueGirl, t * 11, 1.0);
      pinkGirl.scene.position.set(sx - 2.2, 0, -1.5);
      pinkGirl.scene.rotation.set(0, Math.PI / 2, 0);
      poseRunner(pinkGirl, t * 10, 0.9);
      greyBoy.scene.visible = false;
      keeper.scene.visible = false;
      ball.position.set(sx + 0.8, 0.18, 1.5);

      camPos.set(sx + 1.8, 1.4, 4.2);
      camLook.set(sx, 1.05, 0.5);
      dutchRoll = -0.22;
    } else if (t < 21.0) {
      // SHOT 10B (19..21s): Intense close-up smirk
      const p = smootherstep(19.0, 21.0, t);
      greyBoy.scene.position.set(0, 0, 0);
      greyBoy.scene.rotation.set(0, 0, 0);
      poseRunner(greyBoy, 0, 0);
      greyBoy.expressionManager?.setValue("happy", 0.28);
      greyBoy.expressionManager?.setValue("angry", 0.35);
      blueGirl.scene.visible = false;
      pinkGirl.scene.visible = false;
      keeper.scene.visible = false;
      ball.position.set(0, -5, 0);

      camPos.set(0, 1.46, mix(0.9, 0.72, p));
      camLook.set(0, 1.44, 0);
    } else if (t < 22.0) {
      // SHOT 10C (21..22s): Ball kicked straight toward the camera lens
      const p = smootherstep(21.0, 22.0, t);
      blueGirl.scene.position.set(0, 0, -2.5);
      blueGirl.scene.rotation.set(0, 0, 0);
      poseRunner(blueGirl, 0, 0);
      pinkGirl.scene.visible = false;
      greyBoy.scene.visible = false;
      keeper.scene.visible = false;
      ball.position.set(0, mix(0.3, 1.35, p), mix(-1.8, 1.9, p));
      ball.rotation.set(t * 18, t * 10, 0);

      camPos.set(0, 1.35, 2.4);
      camLook.set(0, 1.1, -1.0);
    } else if (t < 24.0) {
      // SHOT 10D (22..24s): Wide mid-air volley kick toward goal (full striker framed on left!)
      const p = smootherstep(22.0, 24.0, t);
      blueGirl.scene.position.set(9.6, 0.85, -1.1);
      blueGirl.scene.rotation.set(0, Math.PI / 2, -0.95);
      poseRunner(blueGirl, 0, 0);
      blueGirl.humanoid.getNormalizedBoneNode("rightUpperLeg")?.rotation.set(-1.15, 0, 0);
      blueGirl.humanoid.getNormalizedBoneNode("leftLowerLeg")?.rotation.set(1.1, 0, 0);

      // Defender reaching in foreground right
      greyBoy.scene.position.set(11.2, 0, 0.6);
      greyBoy.scene.rotation.set(0, Math.PI * 0.65, 0);
      poseRunner(greyBoy, 0, 0, 1.0);

      keeper.scene.position.set(14.5, 0.4, -2.3);
      keeper.scene.rotation.set(0, -Math.PI / 2, 1.1);
      poseRunner(keeper, 0, 0);
      pinkGirl.scene.visible = false;

      ball.position.set(mix(10.2, 15.3, p), mix(1.15, 1.45, p), mix(-1.2, -2.0, p));
      camPos.set(6.7, 1.55, 2.5);
      camLook.set(11.3, 1.1, -1.4);
      dutchRoll = 0.12;
    } else {
      // SHOT 10E (24..25s): Victory ball slamming into back of net
      const p = smootherstep(24.0, 25.0, t);
      players.forEach((pl) => (pl.scene.visible = false));
      ball.position.set(mix(15.3, 16.0, p), 1.3, -2.0);
      ball.rotation.set(t * 16, t * 12, 0);
      camPos.set(14.0, 1.25, -0.7);
      camLook.set(16.0, 1.25, -2.0);
    }

    ballShadow.position.set(ball.position.x, 0.012, ball.position.z);
    ballShadow.scale.setScalar(clamp01(1.1 - ball.position.y * 0.25));

    camera.position.copy(camPos);
    camera.lookAt(camLook);
    if (dutchRoll !== 0) {
      camera.rotation.z += dutchRoll;
    }

    players.forEach((p) => {
      p.springBoneManager?.reset();
      p.update(0);
    });
    renderer.render(scene, camera);
  }, [frame, fps, ready, t]);

  // Anime-style English subtitles matching reference beats
  let subtitle = "";
  if (t >= 2.1 && t < 3.9) subtitle = "Keep pushing down the wing!";
  else if (t >= 4.1 && t < 5.9) subtitle = "They're breaking through—cover the box!";
  else if (t >= 10.1 && t < 11.9) subtitle = "Now! Take the shot!";
  else if (t >= 19.1 && t < 20.9) subtitle = "Heh... not bad.";
  else if (t >= 22.1 && t < 23.9) subtitle = "Finish it!";

  return (
    <AbsoluteFill style={{ backgroundColor: "#7dd3fc" }}>
      <div
        ref={containerRef}
        style={{ width: "100%", height: "100%", position: "relative" }}
      />
      {subtitle && (
        <div
          style={{
            position: "absolute",
            bottom: 40,
            left: 60,
            right: 60,
            textAlign: "center",
            fontFamily: "Inter, Segoe UI, sans-serif",
            fontSize: 34,
            fontWeight: 800,
            color: "#ffffff",
            textShadow:
              "0 3px 0 #0f172a, -2px -2px 0 #0f172a, 2px -2px 0 #0f172a, -2px 2px 0 #0f172a, 2px 2px 0 #0f172a, 0 6px 14px rgba(0,0,0,0.6)",
            letterSpacing: "0.02em",
            pointerEvents: "none",
          }}
        >
          {subtitle}
        </div>
      )}
      {loadError && (
        <div
          style={{
            position: "absolute",
            inset: 40,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            color: "#fca5a5",
            fontSize: 28,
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
