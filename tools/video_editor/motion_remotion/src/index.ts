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
    })
  );
};

registerRoot(Root);
