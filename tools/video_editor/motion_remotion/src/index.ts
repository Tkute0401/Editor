import React from "react";
import { Composition, registerRoot } from "remotion";
import {
  MotionCard,
  MotionCardProps,
  defaultMotionCardProps,
} from "./MotionCard";
import {
  AnimatedBroll,
  AnimatedBrollProps,
  defaultAnimatedBrollProps,
} from "./AnimatedBroll";
import {
  DirectedDemo,
  DirectedDemoProps,
  defaultDirectedDemoProps,
} from "./DirectedDemo";
import {
  AnimePlayground,
  AnimePlaygroundProps,
  defaultAnimePlaygroundProps,
} from "./AnimePlayground";
import {
  VrmCharacterTest,
  VrmCharacterTestProps,
  defaultVrmCharacterTestProps,
} from "./VrmCharacterTest";
import {
  VrmPlayground,
  VrmPlaygroundProps,
  defaultVrmPlaygroundProps,
} from "./VrmPlayground";
import {
  VrmSoccerMatch,
  VrmSoccerMatchProps,
  defaultVrmSoccerMatchProps,
} from "./VrmSoccerMatch";

const Root: React.FC = () => {
  return React.createElement(
    React.Fragment,
    null,
    React.createElement(Composition<any, MotionCardProps>, {
      id: "MotionCard",
      component: MotionCard,
      durationInFrames: defaultMotionCardProps.durationInFrames,
      fps: defaultMotionCardProps.fps,
      width: defaultMotionCardProps.width,
      height: defaultMotionCardProps.height,
      defaultProps: defaultMotionCardProps,
      calculateMetadata: ({ props }: { props: MotionCardProps }) => ({
        durationInFrames: Math.max(15, props.durationInFrames || 60),
        fps: props.fps || 30,
        width: props.width || 1080,
        height: props.height || 1920,
      }),
    }),
    React.createElement(Composition<any, AnimatedBrollProps>, {
      id: "AnimatedBroll",
      component: AnimatedBroll,
      durationInFrames: defaultAnimatedBrollProps.durationInFrames,
      fps: defaultAnimatedBrollProps.fps,
      width: defaultAnimatedBrollProps.width,
      height: defaultAnimatedBrollProps.height,
      defaultProps: defaultAnimatedBrollProps,
      calculateMetadata: ({ props }: { props: AnimatedBrollProps }) => ({
        durationInFrames: Math.max(30, props.durationInFrames || 150),
        fps: props.fps || 30,
        width: props.width || 1920,
        height: props.height || 1080,
      }),
    }),
    React.createElement(Composition<any, DirectedDemoProps>, {
      id: "DirectedDemo",
      component: DirectedDemo,
      durationInFrames: defaultDirectedDemoProps.durationInFrames,
      fps: defaultDirectedDemoProps.fps,
      width: defaultDirectedDemoProps.width,
      height: defaultDirectedDemoProps.height,
      defaultProps: defaultDirectedDemoProps,
    }),
    React.createElement(Composition<any, AnimePlaygroundProps>, {
      id: "AnimePlayground",
      component: AnimePlayground,
      durationInFrames: defaultAnimePlaygroundProps.durationInFrames,
      fps: defaultAnimePlaygroundProps.fps,
      width: defaultAnimePlaygroundProps.width,
      height: defaultAnimePlaygroundProps.height,
      defaultProps: defaultAnimePlaygroundProps,
    }),
    React.createElement(Composition<any, VrmCharacterTestProps>, {
      id: "VrmCharacterTest",
      component: VrmCharacterTest,
      durationInFrames: defaultVrmCharacterTestProps.durationInFrames,
      fps: defaultVrmCharacterTestProps.fps,
      width: defaultVrmCharacterTestProps.width,
      height: defaultVrmCharacterTestProps.height,
      defaultProps: defaultVrmCharacterTestProps,
    }),
    React.createElement(Composition<any, VrmPlaygroundProps>, {
      id: "VrmPlayground",
      component: VrmPlayground,
      durationInFrames: defaultVrmPlaygroundProps.durationInFrames,
      fps: defaultVrmPlaygroundProps.fps,
      width: defaultVrmPlaygroundProps.width,
      height: defaultVrmPlaygroundProps.height,
      defaultProps: defaultVrmPlaygroundProps,
    }),
    React.createElement(Composition<any, VrmSoccerMatchProps>, {
      id: "VrmSoccerMatch",
      component: VrmSoccerMatch,
      durationInFrames: defaultVrmSoccerMatchProps.durationInFrames,
      fps: defaultVrmSoccerMatchProps.fps,
      width: defaultVrmSoccerMatchProps.width,
      height: defaultVrmSoccerMatchProps.height,
      defaultProps: defaultVrmSoccerMatchProps,
    })
  );
};

registerRoot(Root);
