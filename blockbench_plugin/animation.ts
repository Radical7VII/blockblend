/// <reference types="blockbench-types" />

// Blockbench 5 AnimationItem.all concatenates Animation.all and
// AnimationController.all. Only the former are Actions with animators.
export function animationItems(): _Animation[] {
  return typeof AnimationItem === 'undefined' ? []
    : AnimationItem.all.filter(a => !('states' in a));
}

type Handles = Pick<KeyframeOptions, 'bezier_linked' | 'bezier_left_time' |
  'bezier_right_time' | 'bezier_left_value' | 'bezier_right_value'>;

export function handles(key: Handles & {interpolation: string}): Handles {
  if (key.interpolation !== 'bezier') return {};
  return {
    bezier_linked: key.bezier_linked ?? true,
    bezier_left_time: [...(key.bezier_left_time ?? [-.1, -.1, -.1])],
    bezier_right_time: [...(key.bezier_right_time ?? [.1, .1, .1])],
    bezier_left_value: [...(key.bezier_left_value ?? [0, 0, 0])],
    bezier_right_value: [...(key.bezier_right_value ?? [0, 0, 0])],
  };
}
