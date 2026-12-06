// Viewer floor grid: one shader-drawn plane instead of line geometry, so lines
// stay one pixel wide, filter out before they alias and fade with distance.
// The plane keeps the GridHelper contract the camera frame and shadow
// controller rely on: local units of the old 4-unit, 20-division grid, placed
// through position/scale/visible.

import * as THREE from 'three/webgpu';
import { abs, color, fract, fwidth, length, max, min, positionGeometry, smoothstep } from 'three/tsl';

const MINOR_SPACING = 0.2;
const MAJOR_SPACING = 1;
// Local half-extent of the drawn plane; the fade ends well inside it.
const HALF_EXTENT = 12;
const FADE_START = 1.5;
const FADE_END = 6.5;
const LINE_COLOR = 0x8b949e;
const MINOR_ALPHA = 0.12;
const MAJOR_ALPHA = 0.28;

// Coverage of the nearest line of a square lattice, about one pixel wide and
// box-filtered by the coordinate's screen-space derivative.
function lineCoverage(point, spacing) {
  const coord = point.div(spacing);
  const width = max(fwidth(coord), 1e-6);
  const distance = abs(fract(coord.sub(0.5)).sub(0.5)).div(width);
  const coverage = min(distance.x, distance.y).min(1).oneMinus();
  // Once a cell spans only a few pixels its lines would moire; fade them out.
  return coverage.mul(smoothstep(0.15, 0.4, max(width.x, width.y)).oneMinus());
}

export function createViewerGrid() {
  const point = positionGeometry.xy;
  const minor = lineCoverage(point, MINOR_SPACING).mul(MINOR_ALPHA);
  const major = lineCoverage(point, MAJOR_SPACING).mul(MAJOR_ALPHA);
  const distanceFade = smoothstep(FADE_START, FADE_END, length(point)).oneMinus();
  const material = new THREE.MeshBasicNodeMaterial({
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
  });
  material.colorNode = color(LINE_COLOR);
  material.opacityNode = max(minor, major).mul(distanceFade);
  const grid = new THREE.Mesh(new THREE.PlaneGeometry(HALF_EXTENT * 2, HALF_EXTENT * 2), material);
  grid.rotation.x = -Math.PI / 2;
  grid.userData.isViewerGrid = true;
  // A viewer aid, never a picking, shadow or light-handle blocker.
  grid.raycast = () => {};
  return grid;
}
