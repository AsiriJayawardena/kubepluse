/**
 * Short names for the generated API types (src/api/schema.d.ts, from core's OpenAPI document).
 * Aliases only: never declare an API shape by hand (AGENTS.md rule 21). Regenerate the schema with
 * `pnpm gen:api` when the API changes.
 */
import type { components } from './schema';

type Schemas = components['schemas'];

export type Overview = Schemas['Overview'];
export type SeverityCounts = Schemas['SeverityCounts'];
export type LastAssessment = Schemas['LastAssessment'];

export type Node = Schemas['Node'];
export type NodeDetail = Schemas['NodeDetail'];
export type NodeList = Schemas['NodeList'];
export type AgentStatus = Schemas['AgentStatus'];

export type Finding = Schemas['Finding'];
export type FindingDetail = Schemas['FindingDetail'];
export type FindingList = Schemas['FindingList'];
export type FindingHistoryItem = Schemas['FindingHistoryItem'];
export type ObjectRef = Schemas['ObjectRef'];
export type Severity = Finding['severity'];

export type Assessment = Schemas['Assessment'];
export type AssessmentDetail = Schemas['AssessmentDetail'];
export type AssessmentList = Schemas['AssessmentList'];
export type AssessmentCreate = Schemas['AssessmentCreate'];
export type AssessmentCreated = Schemas['AssessmentCreated'];
export type AssessmentPhase = Assessment['phase'];

export type KbEntry = Schemas['KbEntry'];
export type KbEntrySummary = Schemas['KbEntrySummary'];
export type KbList = Schemas['KbList'];
export type KbSource = Schemas['KbSource'];

export type Change = Schemas['Change'];
export type ChangeList = Schemas['ChangeList'];
export type ChangeDiffOp = Schemas['ChangeDiffOp'];
export type ChangeActor = Change['actor'];

export type Timeline = Schemas['Timeline'];
export type TimelineItem = Schemas['TimelineItem'];
export type TimelineType = TimelineItem['type'];

export type Problem = Schemas['Problem'];
