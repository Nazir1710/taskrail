/**
 * The API's types, generated from its OpenAPI document (`npm run api:types`). A Python test
 * fails when openapi.json no longer matches the server.
 */
import type { components } from './schema'

type Schemas = components['schemas']

export type Job = Schemas['JobResponse']
export type JobSummary = Schemas['JobSummary']
export type Attempt = Schemas['AttemptResponse']
export type JobEvent = Schemas['EventResponse']
export type DeadLetter = Schemas['DeadLetterResponse']
export type Worker = Schemas['WorkerResponse']
export type Schedule = Schemas['ScheduleResponse']
export type Occurrence = Schemas['OccurrenceResponse']
export type DefinitionSummary = Schemas['DefinitionSummary']
export type Definition = Schemas['DefinitionResponse']
export type RunSummary = Schemas['RunSummaryResponse']
export type Run = Schemas['RunResponse']
export type RunNode = Schemas['RunNodeResponse']
export type RunEvent = Schemas['RunEventResponse']
export type Overview = Schemas['OverviewResponse']
export type Task = Schemas['TaskResponse']

export type Statistics = Schemas['StatisticsResponse']
export type LatencySummary = Schemas['LatencySummary']
export type Principal = Schemas['PrincipalResponse']
export type Permission = Schemas['Permission']
export type Role = Schemas['Role']
export type Credential = Schemas['CredentialResponse']
export type IssuedCredential = Schemas['IssuedCredentialResponse']
export type CreateCredential = Schemas['CreateCredentialRequest']
export type SubmitJob = Schemas['SubmitJobRequest']
export type CreateSchedule = Schemas['CreateScheduleRequest']
export type UpdateSchedule = Schemas['UpdateScheduleRequest']
export type PublishWorkflow = Schemas['PublishWorkflowRequest']
export type SubmitRun = Schemas['SubmitWorkflowRunRequest']

export interface Page<T> {
  items: T[]
  next_cursor: string | null
}

export interface SequencePage<T> {
  items: T[]
  next_after: number | null
}

export type JobState = JobSummary['state']
export type RunState = RunSummary['state']
