export type CaseState =
  | 'DRAFT'
  | 'SUBMITTED'
  | 'ANALYZING'
  | 'INCOMPLETE'
  | 'FAILED'
  | 'CANCELLED'
  | 'INVESTIGATING'
  | 'DEBATING'
  | 'RECONCILING'
  | 'JUDGING'
  | 'VERDICT_READY'
  | 'HUMAN_REVIEW'
  | 'CLOSED';

export type VerdictStatus =
  | 'NOT_JUSTIFIED'
  | 'SIMPLER_ALTERNATIVE'
  | 'CONDITIONALLY_JUSTIFIED'
  | 'JUSTIFIED'
  | 'VALID'
  | 'PARTIALLY_VALID'
  | 'INVALID'
  | 'INSUFFICIENT_EVIDENCE'
  | 'INCONCLUSIVE'
  | 'HIGH_RISK'
  | 'REQUIRES_HUMAN_REVIEW';

export interface EvidenceItem {
  evidence_id: string;
  source_type: string;
  source_reference?: string;
  content: string;
  reliability: number | null;
  strength: number | null;
  timestamp: string;
  provenance_reason: string;
  metadata: Record<string, any>;
  claims_supported: string[];
  claims_contradicted: string[];
}

export interface ClaimItem {
  origin: string;
  source_line?: number;
  original_statement?: string;
  source_evidence_ids: string[];
  claim_id: string;
  statement: string;
  category?: string;
  status: string;
  confidence: number | null;
  supporting_evidence_ids: string[];
  contradicting_evidence_ids: string[];
  is_core_decision_claim: boolean;
}

export interface Obligation {
  assumption_id: string;
  statement: string;
  status: string;
  reason: string;
  blocking: boolean;
  citation?: {evidence_id: string; line: number; quote: string; snapshot: string} | null;
  decision?: {action: string; version: number; reason: string} | null;
}

export interface AssumptionItem {
  decision?: Obligation['decision'];
  assumption_id: string;
  statement: string;
  is_explicit: boolean;
  status: string;
  criticality: number;
}

export interface RequirementItem {
  req_id: string;
  description: string;
  is_critical: boolean;
  is_constraint: boolean;
  status: string;
  satisfaction_score: number | null;
}

export interface RiskItem {
  risk_id: string;
  category: string;
  description: string;
  severity_score: number;
}

export interface AlternativeItem {
  alt_id: string;
  title: string;
  category: string;
  description: string;
  estimated_feasibility: number;
  requirement_fit_score: number;
}

export type DraftInput = Record<string, string | string[] | null>;
export type ProviderScope = { mode: 'DEMO' | 'LIVE'; provider: string; model: string; fallback?: string; destination: string };

export interface DecisionCaseData {
  review_mode?: string;
  comparison_priority?: string;
  complexity_reason?: string;
  current_system?: string;
  raw_text?: string;
  target_metric?: string;
  units?: string;
  workload?: string;
  known_gaps: string[];
  confirmed: boolean;
  inferred_fields: string[];
  included_evidence_ids: string[];
  exclusions: string[];
  provider_scope?: ProviderScope;
  case_id: string;
  title: string;
  problem: string;
  proposed_decision: string;
  context?: string;
  claims: ClaimItem[];
  evidence: EvidenceItem[];
  assumptions: AssumptionItem[];
  requirements: RequirementItem[];
  constraints: RequirementItem[];
  risks: RiskItem[];
  alternatives: AlternativeItem[];
  version: number;
}

export interface GraphNode {
  id: string;
  label: string;
  node_type: string;
  confidence: number | null;
  properties: Record<string, any>;
}

export interface GraphEdge {
  source: string;
  target: string;
  relation: string;
  weight: number;
}

export interface GraphData {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface CaseResponse {
  case_id: string;
  title: string;
  problem: string;
  proposed_decision: string;
  state: CaseState;
  version: number;
  data: DecisionCaseData;
  graph: GraphData;
}

export interface ArgumentItem {
  arg_id: string;
  side: 'PROSECUTION' | 'DEFENSE';
  title: string;
  target_claim_id?: string;
  statement: string;
  severity_or_strength: number;
}

export interface CrossExamTurnItem {
  turn_id: string;
  round_number: number;
  target_claim_id: string;
  challenge: string;
  defense_response: string;
  counter_challenge?: string;
  resolution_state: string;
  unresolved_uncertainty?: string;
}

export interface ReconciledItem {
  reconciliation_id: string;
  topic_or_claim_id: string;
  status: string;
  resolution_rationale: string;
  authority_comparison?: string;
}

interface SelectedPassage {
  evidence_id: string;
  source_id?: string;
  line_start?: number;
  line_end?: number;
  page?: number;
  path?: string;
  path_taken?: string;
  revision?: string;
  snapshot?: string;
  batch?: number;
}

type ScenarioTarget = {kind: string; target_id: string; original: string; units: string};
export type ScenarioChange = ScenarioTarget & {proposed: string; run_id: string; version: number};
export type ScenarioList = {targets: (ScenarioTarget & {label: string})[];
  scenarios: {scenario_id: string; change: ScenarioChange}[]};
export type Scenario = {scenario_id: string; change: ScenarioChange; input: DecisionCaseData;
  failed_limit?:string|null;
  baseline_investigation?: {option:string|null; summary:string};
  baseline: string; baseline_option?: string | null; baseline_reason: string; original_label: string;
  result: {graph_data: GraphData; verdict: VerdictData; report: {markdown_content: string}}};

export type ChallengeTarget = {kind: 'dependency' | 'reasoning'; id: string; statement: string};
type SourceLine = {key:string; source:string; line:number; quote:string; evidence_id:string};
type PreviewLine = SourceLine & {option:string; metric:string; normalized:string; issue?:string; scope?:string; repeat?:boolean};
export type ObservationPreview = {
  explicit:PreviewLine[];
  readings:(PreviewLine & {raw:string; start:number; end:number})[];
  definitions:string[]; options:string[]; checks:Record<string,string>; manual:string[];
  lines:SourceLine[]; skipped:string[];
};
export interface ReviewState {
  investigation?: {option:string|null; summary:string};
  questions?:string[];
  comparison_table?: {option:string; cells:{target_id:string; label:string; hard:boolean; values:string[]; status:string; judgment?:string}[]}[];
  dependencies?: {rules?: {policy?: string}};
  routing_version?: string;
  challenge_targets?: ChallengeTarget[];
  challenge?: {role: string; target: string; kind: string; cohort: string; baseline: string;
    simulated: boolean; attempts: number; status: string; statement: string; reason: string;
    source?: {evidence_id: string; snapshot: string; line: number; quote: string} | null;
    hypothesis?: string; uncertainty?: string; test?: string; reversal?: string};
  obligations?: Obligation[];
  route?: string;
  shortlist?: string[];
  opinions?: {role: string; target: string; text: string}[];
  suggestions?: string[];
  proposed_verdict?: string | null;
  selected_option?: string;
  explanation_label?: string;
  explanation_target?: string|null;
  next_check?: string;
  reversal?: string;
  unknowns?: string[];
  impact?: {baseline?: string; previous_outcome?: string; mode: string; reason: string;
    reused: string[]; recomputed: string[]; affected: string[]; paths: string[][];
    findings: {target_id: string; label: string; before?: string; after?: string; previous?: string; current?: string}[]};
  tasks?: Record<string, {elapsed_ms?: number; status: string; reason: string; effect: string; targets: string[]; required: boolean}>;
  disputes?: {target_id: string; label: string; uncertainty?: string; objection?: string; response?: string; concession: string; stop: string}[];
  options?: {option: string; title: string; cost: string[]; unmet: string[]; test: string; failure: string}[];
  label?: string;
  reason?: string;
  selection?: Record<string, {
    target_id: string;
    role?: string;
    hard_ids: string[];
    paths?: string[];
    flags?: string[];
    gaps?: string[];
    rules?: string;
    limit?: number;
    input_estimate?: number;
    output_reserve?: number;
    batches?: { input_estimate: number }[];
    included?: (SelectedPassage & { reason: string[] })[];
    excluded?: (SelectedPassage & { reason: string })[];
  }>;
  calls?: {
    role: string; attempt: number; mode: string; model: string; status: string;
    target_ids: string[]; evidence_ids: string[]; input_estimate: number;
    output_reserve: number; usage?: Record<string, number>; gap?: string;
  }[];
  run_id: string;
  version: number;
  errors: string[];
  checks: {
    target_id: string;
    kind: string;
    label: string;
    hard: boolean;
    status: string;
    conflict: boolean;
    context?: {line: number; quote: string; evidence_id: string; snapshot?: string;
      option?: string | null; purpose?: string; reason?: string}[];
    gaps: string[];
    citations: {
      option?: string;
      meets?: boolean;
      evidence_id: string;
      source_id: string;
      relation: string;
      reason: string;
      quote: string;
      location: Record<string, string | number | null>;
      snapshot: string;
      revision: string | null;
    }[];
  }[];
}

export interface VerdictData {
  review?: ReviewState & {label: string; outcome: string; objection: string; consequences: string};
  verdict_id: string;
  case_id: string;
  verdict: VerdictStatus;
  confidence: number;
  decision_correctness: {
    status: string;
    confidence: number;
    summary?: string;
  };
  decision_justification: {
    status: string;
    confidence: number;
    summary?: string;
  };
  summary_verdict_rationale: string;
  critical_decision_drivers: string[];
  unresolved_questions: string[];
  missing_information: string[];
  recommended_next_actions: string[];
  counterarguments: ArgumentItem[];
  defense_arguments: ArgumentItem[];
}

export interface CourtEvent {
  sequence: number;
  run_id?: string;
  event_id: string;
  case_id: string;
  phase: string;
  message: string;
  agent?: string;
  data: Record<string, any>;
  timestamp: string;
}

export interface WhatIfScenario {
  scenario_id: string;
  scenario_title: string;
  condition_tested: string;
  verdict_impact: string;
  tipping_point_threshold?: string;
  recommended_pivot?: string;
  rationale: string;
}

export interface SensitivityData {
  most_fragile_assumptions: string[];
  critical_cost_or_risk_thresholds: string[];
  scenarios: WhatIfScenario[];
  robustness_score: number;
}

export type Portfolio = {
  items: (Pick<CaseResponse, 'case_id' | 'version' | 'title' | 'problem' | 'proposed_decision' | 'state'> & {updated_at: string; meaning?: string; recommendation?: string})[];
  counts: Record<string, number>;
  total: number;
};
export type RunSummary = {
  run_id: string; case_id: string; version: number; status: string; cause?: string;
  started_at: string; finished_at?: string; verdict_id?: string;
};
export type HumanDecision = {
  action: string; notes: string; override_reason?: string; meaning: string;
  reviewer_id: string; reviewed_at: string; run_id: string;
};
export type Trial = RunSummary & {
  input: DecisionCaseData; human_review?: HumanDecision; record?: string;
  snapshot: {
    events?: CourtEvent[]; graph_data?: GraphData; verdict?: VerdictData; review?: ReviewState;
    arguments?: ArgumentItem[]; cross_examinations?: CrossExamTurnItem[];
  };
};
export type AuditEntry = {id: number; event_type: string; timestamp: string; actor: string;
  details: Record<string, string | number | string[]>};
