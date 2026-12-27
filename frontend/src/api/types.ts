// Aliases over the generated OpenAPI types (src/api/schema.d.ts). Never hand-write API shapes here.
import type { components } from './schema'

type S = components['schemas']

export type AuthState = S['AuthStateOut']
export type Session = S['SessionOut']
export type Settings = S['SettingsOut']
export type SettingsPatch = S['SettingsPatch']
export type Instance = S['InstanceOut']
export type InstanceIn = S['InstanceIn']
export type InstancePatch = S['InstancePatch']
export type InstanceTestIn = S['InstanceTestIn']
export type Client = S['ClientOut']
export type ClientIn = S['ClientIn']
export type ClientPatch = S['ClientPatch']
export type ClientTestIn = S['ClientTestIn']
export type TestResult = S['TestResultOut']
export type MediaServer = S['MediaServerOut']
export type MediaServerIn = S['MediaServerIn']
export type MediaServerPatch = S['MediaServerPatch']
export type MediaServerTestIn = S['MediaServerTestIn']
export type MediaServerKind = S['MediaServerKind']
export type MediaServerCheck = S['MediaServerCheckOut']
export type MediaServerMatch = S['MediaServerMatchOut']
export type PathMapping = S['PathMappingIn']
export type Rule = S['RuleOut']
export type RuleIn = S['RuleIn']
export type RulePatch = S['RulePatch']
export type Exclusion = S['ExclusionOut']
export type ExclusionIn = S['ExclusionIn']
export type Run = S['RunOut']
export type RunStats = S['RunStats']
export type Torrent = S['TorrentOut']
export type Candidate = S['CandidateOut']
export type CandidateStatus = S['CandidateStatus']
export type CandidateVerb = S['CandidateVerb']
export type CandidateSort = S['CandidateSort']
export type SortOrder = S['SortOrder']
export type CandidateActionOut = S['CandidateActionOut']
export type CandidateBulkOut = S['CandidateBulkOut']
export type Audit = S['AuditOut']
export type AuditEvent = S['AuditEvent']
export type Dashboard = S['DashboardOut']
export type SystemStatus = S['SystemStatusOut']
export type Health = S['HealthOut']
export type Mode = S['Mode']
export type RuleAction = S['RuleAction']
export type ReasonCode = S['ReasonCode']
export type Reason = S['ReasonOut']
export type Media = S['MediaOut']
export type MediaStatus = S['MediaStatus']
export type ArrKind = S['ArrKind']
export type ClientKind = S['ClientKind']
export type ErrorCode = S['ErrorCode']
export type ErrorResponse = S['ErrorResponse']
export type RunStatus = S['RunStatus']
export type SeedRequirement = S['SeedRequirement']
export type CrossSeedPolicy = S['CrossSeedPolicy']

export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

/** Secrets come back as this mask; sending it back (or omitting the field) means "unchanged" (SPEC 8.4). */
export const MASK = '********'
