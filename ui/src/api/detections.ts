/** Detections (docs/specs/api.md, "Runtime detections"): aliases of the generated API types. */
import type { components } from './schema';

type Schemas = components['schemas'];

export type Detection = Schemas['Detection'];
export type DetectionList = Schemas['DetectionList'];
export type ContributingSignal = Schemas['DetectionSignal'];
export type NodeDetections = Schemas['NodeDetections'];
export type OverviewDetections = Schemas['DetectionCounts'];
