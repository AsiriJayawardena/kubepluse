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

export type NodeSeries = Schemas['NodeSeriesOut'];
export type ClusterSeries = Schemas['ClusterSeriesOut'];
export type SeriesFeature = Schemas['FeatureOut'];
export type SeriesFeatureList = Schemas['FeatureList'];

export type Problem = Schemas['Problem'];
export type Readiness = Schemas['Readiness'];
export type ReadinessChecks = Schemas['ReadinessChecks'];
export type DetectorsCheck = Schemas['DetectorsCheck'];
export type EventsCheck = Schemas['EventsCheck'];
export type IncidentsCheck = Schemas['IncidentsCheck'];
export type InformersCheck = Schemas['InformersCheck'];
export type LoopsCheck = Schemas['LoopsCheck'];
export type MetricsStoreCheck = Schemas['MetricsStoreCheck'];
export type StoreCheck = Schemas['StoreCheck'];
export type DetectorCostReport = Schemas['DetectorCostReport'];

export type SettingsView = Schemas['SettingsView'];
export type SettingField = Schemas['SettingField'];
export type SettingsUpdate = Schemas['SettingsUpdate'];
export type About = Schemas['About'];

export type Workload = Schemas['Workload'];
export type WorkloadDetail = Schemas['WorkloadDetail'];
export type WorkloadList = Schemas['WorkloadList'];
export type WorkloadPod = Schemas['WorkloadPod'];
export type WorkloadCondition = Schemas['WorkloadCondition'];
export type WorkloadImage = Schemas['WorkloadImage'];
export type WorkloadStatus = Workload['status'];
export type WorkloadKind = Workload['kind'];

export type Behind = Schemas['Behind'];
export type ClusterMap = Schemas['ClusterMap'];
export type MapApp = Schemas['MapApp'];
export type MapFinding = Schemas['MapFinding'];
export type MapGroup = Schemas['MapGroup'];
export type MapGuard = Schemas['MapGuard'];
export type MapIncident = Schemas['MapIncident'];
export type MapNode = Schemas['MapNode'];
export type MapNodeList = Schemas['MapNodeList'];
export type MapPod = Schemas['MapPod'];
export type MapPodList = Schemas['MapPodList'];
export type MapSelection = Schemas['MapSelection'];
export type MapStates = Schemas['MapStates'];
export type MapWay = Schemas['MapWay'];

export type Rollout = Schemas['Rollout'];
export type RolloutDetail = Schemas['RolloutDetail'];
export type RiskThresholds = Schemas['RiskThresholds'];
export type RolloutList = Schemas['RolloutList'];
export type RolloutStep = Schemas['RolloutStep'];
export type RolloutStepKind = RolloutStep['kind'];
export type RolloutRecommendation = Schemas['RolloutRecommendation'];
export type RolloutAction = RolloutRecommendation['action'];
export type RolloutPhase = Rollout['phase'];
export type RolloutKind = Rollout['kind'];
export type CohortSeries = Schemas['CohortSeries'];
export type CohortPoints = Schemas['CohortPoints'];

export type Remediation = Schemas['Remediation'];
export type RemediationState = Remediation['state'];
export type PullRequest = Schemas['PullRequest'];
export type PullRequestState = PullRequest['state'];
export type Suggestion = Schemas['Suggestion'];
export type SuggestionPatch = Schemas['SuggestionPatch'];
export type ValidationReport = Schemas['ValidationReport'];
export type ValidationStep = Schemas['ValidationStep'];
export type UnsafeFlag = Schemas['UnsafeFlag'];
export type PackSummary = Schemas['PackSummary'];
export type PackItemRef = Schemas['PackItemRef'];
export type AuditItem = Schemas['AuditItem'];
export type AuditList = Schemas['AuditList'];
export type ProviderCallRecord = Schemas['ProviderCallRecord'];
export type AuditAction = Schemas['AuditAction'];

export type IncidentSummary = Schemas['IncidentSummary'];
export type IncidentDetail = Schemas['IncidentDetail'];
export type IncidentList = Schemas['IncidentList'];
export type IncidentMaintenance = Schemas['IncidentMaintenance'];
export type IncidentLastLog = Schemas['IncidentLastLog'];
export type IncidentLogLine = Schemas['IncidentLogLine'];
export type IncidentChange = Schemas['IncidentChange'];
export type IncidentTrigger = Schemas['IncidentTrigger'];
export type IncidentTimelineItem = Schemas['IncidentTimelineItem'];
export type IncidentEntity = Schemas['IncidentEntity'];
export type IncidentAffected = Schemas['IncidentAffected'];
export type IncidentCause = Schemas['IncidentCause'];
export type RollbackProposal = Schemas['RollbackProposal'];
export type IncidentType = IncidentSummary['type'];
export type IncidentSeverity = IncidentSummary['severity'];
export type IncidentState = IncidentSummary['state'];
export type IncidentEntityKind = IncidentEntity['kind'];

export type AnalysisJob = Schemas['AnalysisJob'];
export type AnalysisJobState = AnalysisJob['state'];
export type AnalysisOutcome = NonNullable<AnalysisJob['outcome']>;
export type AnalysisCreated = Schemas['AnalysisCreated'];
export type IncidentAnalysis = Schemas['IncidentAnalysis'];
export type AnalysisAction = Schemas['AnalysisAction'];
export type AnalysisActionKind = AnalysisAction['kind'];
export type AnalysisCheck = Schemas['AnalysisCheck'];
export type DroppedAction = Schemas['DroppedAction'];
export type ActionValidation = Schemas['ActionValidation'];
export type IncidentPackSummary = Schemas['IncidentPackSummary'];
export type IncidentPackItemRef = Schemas['IncidentPackItemRef'];

export type KubeEvent = Schemas['KubeEvent'];
export type KubeEventList = Schemas['KubeEventList'];

export type Fix = Schemas['Fix'];
export type FixSummary = Schemas['FixSummary'];
export type FixState = Fix['state'];
export type FixCandidate = Schemas['FixCandidate'];
export type FixSignal = Schemas['FixSignal'];
export type FixPolicy = Schemas['FixPolicy'];
export type FixTrigger = Schemas['FixTrigger'];
