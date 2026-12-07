export type ScanMode = "mock" | "live";
export type ScanStatus =
  | "queued"
  | "running"
  | "completed"
  | "partial"
  | "interrupted"
  | "cancelled"
  | "failed";
export type SourceOutcomeStatus = "succeeded" | "empty" | "skipped" | "failed";

export interface SourceResult {
  status: SourceOutcomeStatus;
  items_collected: number;
  warnings: string[];
  error?: string | null;
}
export type SignalSource =
  | "linkedin"
  | "jobs"
  | "news_blogs"
  | "sec_edgar"
  | "talks"
  | "github";
export type SignalScope = "person" | "account";
export type ActivityType =
  | "post"
  | "comment"
  | "job_posting"
  | "news"
  | "blog"
  | "sec_filing"
  | "earnings_call"
  | "talk"
  | "github_repo";
export type SignalStatus = "new" | "queued" | "reviewed" | "actioned" | "dismissed";
export type DismissReason =
  | "Off-target company"
  | "Generic fluff"
  | "Wrong persona"
  | "Bad outreach angle"
  | "Other";
export type AuthorRoleFit =
  | "Decision Maker"
  | "Champion"
  | "Practitioner"
  | "Vendor/Agency"
  | "Unknown";

export interface HealthStatus {
  status: string;
  has_gemini_key: boolean;
  has_apify_token: boolean;
  has_serper_key: boolean;
  has_sec_user_agent: boolean;
  has_github_token: boolean;
  available_sources: Record<string, boolean>;
  live_ready: boolean;
  live_scans_today: number;
  max_daily_live_scans: number;
  remaining_live_scans_today: number;
  interrupted_scans_count?: number;
  daily_estimated_spend_usd?: number;
  max_daily_spend_usd?: number;
  remaining_daily_spend_usd?: number;
}

export interface Contact {
  id: number;
  scan_id: number;
  name: string;
  title: string;
  company?: string | null;
  location?: string | null;
  persona_fit?: AuthorRoleFit | string | null;
  linkedin_url: string;
  snippet?: string | null;
  enriched?: boolean;
  last_checked_at?: string | null;
}

export interface ScanStats {
  search_queries_run?: number;
  posts_scraped?: number;
  comments_scraped?: number;
  activities_scraped?: number;
  duplicates_dropped?: number;
  stale_dropped?: number;
  noise_dropped?: number;
  vendors_dropped?: number;
  off_target_dropped?: number;
  persona_dropped?: number;
  activities_passed_filter?: number;
  signals_scored?: number;
  high_intent_signals?: number;
  profiles_discovered?: number;
  winners_enriched?: number;
  apify_actor_runs?: number;
  serper_requests?: number;
  sec_requests?: number;
  github_requests?: number;
  gemini_requests?: number;
  retry_attempts?: number;
  estimated_cost_usd?: number;
  source_counts?: Record<string, number>;
  source_errors?: Record<string, string>;
  source_warnings?: Record<string, string[]>;
  source_results?: Record<string, SourceResult>;
}

export interface ScanSummary {
  id: number;
  account_name: string;
  account_domain?: string | null;
  target_accounts: string[];
  territory_or_focus?: string | null;
  enabled_sources: SignalSource[];
  pitch_or_pain: string;
  search_queries: string[];
  target_titles: string[];
  pain_indicators: string[];
  enrich_winners: boolean;
  mode: ScanMode;
  status: ScanStatus;
  current_step: string;
  step_detail?: string | null;
  stats: ScanStats;
  error_message?: string | null;
  scoring_version?: string;
  started_at?: string | null;
  updated_at?: string | null;
  heartbeat_at?: string | null;
  completed_at?: string | null;
  cancel_requested?: boolean;
  retry_count?: number;
  max_retries?: number;
  cost_estimate_usd?: number;
  created_at: string;
  reused_existing?: boolean;
}

export interface ScanDetail extends ScanSummary {
  contacts: Contact[];
  top_signals: SignalItem[];
}

export interface SignalItem {
  id: number;
  scan_id: number;
  account_name: string;
  account_domain?: string | null;
  source: SignalSource;
  scope: SignalScope;
  item_title?: string | null;
  contact_id: number;
  contact_name: string;
  contact_title: string;
  contact_company?: string | null;
  contact_location?: string | null;
  contact_linkedin_url: string;
  author_role_fit: AuthorRoleFit;
  persona_rationale: string;
  activity_urn: string;
  activity_type: ActivityType;
  activity_text: string;
  parent_post_text?: string | null;
  post_url: string;
  published_at?: string | null;
  is_relevant: boolean;
  confidence: number;
  signal_type: string;
  reasoning: string;
  evidence_quote: string;
  quote_verified: boolean;
  suggested_angle: string;
  linkedin_note: string;
  agent_notes?: string | null;
  dismiss_reason?: DismissReason | null;
  status: SignalStatus;
  created_at: string;
}

export interface SignalPageResponse {
  items: SignalItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  status_counts: Record<string, number>;
  source_counts: Record<string, number>;
}

export interface ScanCreatePayload {
  pitch_or_pain: string;
  target_accounts?: string[];
  account_ids?: number[];
  product_profile_id?: number;
  territory_or_focus?: string;
  sources: SignalSource[];
  max_posts_per_query: number;
  max_age_days: number;
  include_comments: boolean;
  enrich_winners: boolean;
  mock: boolean;
}

export type AccountMatchStatus = "resolved" | "ambiguous" | "unverified";
export type CoverageStatus =
  | "pending"
  | "running"
  | "succeeded"
  | "empty"
  | "failed"
  | "skipped"
  | "unavailable";

export interface KnownTechnology {
  name: string;
  category?: string | null;
  source?: string;
  verified_at?: string | null;
}

export interface SourceCoverageItem {
  source: string;
  status: CoverageStatus;
  last_scan_id?: number | null;
  last_researched_at?: string | null;
  last_signal_at?: string | null;
  items_found: number;
  last_error?: string | null;
  warnings: string[];
}

export interface AccountItem {
  id: number;
  account_uid: string;
  crm_id?: string | null;
  original_name: string;
  canonical_name: string;
  domain?: string | null;
  source_identifiers: Record<string, string>;
  parent_account_id?: number | null;
  parent_account_name?: string | null;
  subsidiary_count: number;
  industry?: string | null;
  company_size?: string | null;
  geography?: string | null;
  business_context?: string | null;
  known_technologies: KnownTechnology[];
  owner?: string | null;
  territory?: string | null;
  notes?: string | null;
  existing_relationships?: string | null;
  opportunity_context?: string | null;
  match_status: AccountMatchStatus;
  ambiguity_notes?: string | null;
  coverage: Record<string, SourceCoverageItem>;
  last_researched_at?: string | null;
  latest_signal_at?: string | null;
  signal_count: number;
  evidence_count: number;
  people_count: number;
  created_at: string;
  updated_at: string;
}

export interface AccountListResponse {
  items: AccountItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface AccountCreatePayload {
  canonical_name: string;
  original_name?: string;
  crm_id?: string;
  domain?: string;
  industry?: string;
  company_size?: string;
  geography?: string;
  owner?: string;
  territory?: string;
  notes?: string;
  business_context?: string;
  existing_relationships?: string;
  opportunity_context?: string;
  known_technologies?: string[];
  source_identifiers?: Record<string, string>;
}

export interface CsvAmbiguousCandidate {
  id: number;
  canonical_name: string;
  domain?: string | null;
  crm_id?: string | null;
  reason: string;
  similarity: number;
}

export interface CsvImportRowPreview {
  row_number: number;
  action: "create" | "update" | "ambiguous" | "error";
  errors: string[];
  warnings: string[];
  matched_account?: {
    id: number;
    canonical_name: string;
    domain?: string | null;
    crm_id?: string | null;
  } | null;
  match_reason?: string | null;
  ambiguous_candidates: CsvAmbiguousCandidate[];
  parsed: {
    canonical_name: string;
    crm_id?: string | null;
    domain?: string | null;
    industry?: string | null;
    territory?: string | null;
    owner?: string | null;
  };
}

export interface CsvImportPreviewResponse {
  headers: string[];
  column_mapping: Record<string, string>;
  summary: {
    total_rows: number;
    to_create: number;
    to_update: number;
    ambiguous: number;
    errors: number;
  };
  rows: CsvImportRowPreview[];
}

export interface CsvImportResolution {
  action: "create_new" | "update_existing" | "skip";
  target_account_id?: number | null;
}

export interface CsvImportCommitResponse {
  created_count: number;
  updated_count: number;
  skipped_count: number;
  unresolved_ambiguous_count: number;
  error_count: number;
  created_ids: number[];
  updated_ids: number[];
  unresolved_ambiguous: Array<{
    row_number: number;
    canonical_name: string;
    reason?: string;
    candidates: CsvAmbiguousCandidate[];
  }>;
  row_errors: Array<{ row_number: number; errors: string[] }>;
}

// ---------------------------------------------------------------------------
// Phase 3: Product Profiles, Explainable Priorities & Sourced Account Briefs
// ---------------------------------------------------------------------------

export interface ProductProfile {
  id: number;
  name: string;
  pitch_or_pain: string;
  target_problems: string[];
  target_personas: string[];
  customer_examples: string[];
  approved_proof_points: string[];
  differentiators: string[];
  implementation_constraints: string[];
  disqualifiers: string[];
  created_at: string;
  updated_at: string;
}

export interface ProductProfileCreatePayload {
  name: string;
  pitch_or_pain: string;
  target_problems?: string[];
  target_personas?: string[];
  customer_examples?: string[];
  approved_proof_points?: string[];
  differentiators?: string[];
  implementation_constraints?: string[];
  disqualifiers?: string[];
}

export interface PriorityDimension {
  score: number;
  weight: number;
  reasons: string[];
}

export interface PriorityWeights {
  fit: number;
  timing: number;
  evidence: number;
  access: number;
  disqualifiers: number;
}

export interface AccountPriorityItem {
  account_id: number;
  account_uid: string;
  canonical_name: string;
  domain?: string | null;
  industry?: string | null;
  territory?: string | null;
  owner?: string | null;
  priority_score: number;
  score_label: string;
  recommended: boolean;
  insufficiency_reasons: string[];
  dimensions: {
    fit: PriorityDimension;
    timing: PriorityDimension;
    evidence: PriorityDimension;
    access: PriorityDimension;
    disqualifiers: PriorityDimension;
  };
  independent_evidence_count: number;
  distinct_sources: string[];
  syndicated_duplicates_collapsed: number;
  explicit_evaluation_count: number;
  contextual_activity_count: number;
  research_uncertainty: {
    level: "low" | "medium" | "high";
    researched_sources: string[];
    failed_sources: string[];
    pending_sources: string[];
    coverage_ratio: number;
  };
  top_reasons: string[];
  previous_priority_score?: number | null;
  delta_priority_score?: number | null;
  change_reasons: string[];
  last_researched_at?: string | null;
  product_profile_id?: number | null;
}

export interface AccountPrioritiesResponse {
  score_disclaimer: string;
  weights: PriorityWeights;
  product_profile?: ProductProfile | null;
  total_accounts_evaluated: number;
  recommended_count: number;
  recommended: AccountPriorityItem[];
  insufficient_evidence_count: number;
  insufficient_evidence: AccountPriorityItem[];
}

export interface AccountBriefResponse {
  account: {
    id: number;
    account_uid: string;
    canonical_name: string;
    domain?: string | null;
    industry?: string | null;
    company_size?: string | null;
    geography?: string | null;
    owner?: string | null;
    territory?: string | null;
  };
  product_profile?: ProductProfile | null;
  priority: AccountPriorityItem;
  company_overview_and_fit: Array<{
    statement: string;
    source_type: string;
    evidence_ids: number[];
  }>;
  initiative_hypotheses: Array<{
    label: "HYPOTHESIS";
    title: string;
    hypothesis: string;
    signal_class: string;
    supporting_evidence_ids: number[];
    sources: string[];
  }>;
  why_now: Array<{
    evidence_id: number;
    source: string;
    signal_class: string;
    signal_type: string;
    published_at?: string | null;
    age_days?: number | null;
    recency_weight: number;
    statement: string;
    source_url: string;
  }>;
  supporting_evidence: Array<{
    evidence_id: number;
    source: string;
    scope: string;
    activity_type: string;
    signal_class: string;
    title?: string | null;
    quote: string;
    quote_verified: boolean;
    published_at?: string | null;
    retrieved_at: string;
    source_url: string;
    confidence: number;
    syndicated_copies_collapsed: number;
    collapsed_evidence_ids: number[];
  }>;
  syndicated_duplicates_collapsed: number;
  contrary_evidence: Array<{
    type: string;
    statement: string;
    evidence_ids: number[];
    source_url?: string | null;
  }>;
  unknowns: Array<{
    topic: string;
    status: string;
    detail: string;
  }>;
  stakeholders: BuyingCommitteeStakeholder[];
  buying_committee?: BuyingCommitteeResponse;
  suggested_discovery_questions: string[];
  recommended_next_action: string;
  generated_at: string;
}

// ---------------------------------------------------------------------------
// Phase 4: Buying Committee Discovery & Stakeholder Coverage
// ---------------------------------------------------------------------------

export type BuyingCommitteeRole =
  | "functional_owner"
  | "potential_champion"
  | "economic_buyer"
  | "technical_evaluator"
  | "other_stakeholder";

export type EvidenceRelationship =
  | "expressed_pain"
  | "likely_owner"
  | "relationship_route"
  | "unknown";

export type ContactVerificationStatus =
  | "verified"
  | "sourced_unverified"
  | "inferred"
  | "unverified";

export interface ContactDetailItem {
  type: string;
  value: string;
  source: string;
  verification_status: ContactVerificationStatus;
  verified_at?: string | null;
}

export interface BuyingCommitteeStakeholder {
  person_id: number;
  person_uid: string;
  affiliation_id: number;
  full_name: string;
  title: string;
  company_name: string;
  buying_role: BuyingCommitteeRole;
  buying_role_label: string;
  evidence_relationship: EvidenceRelationship;
  evidence_relationship_label: string;
  supporting_evidence_ids: number[];
  linkedin_url?: string | null;
  email?: string | null;
  email_verification_status: ContactVerificationStatus;
  location?: string | null;
  identity_sources: string[];
  contact_details: ContactDetailItem[];
  affiliation_verification_status: ContactVerificationStatus;
  verified_at?: string | null;
  source: string;
  intro_route_notes?: string | null;
  uncertainty_notes?: string | null;
}

export interface MissingRoleGap {
  role: BuyingCommitteeRole;
  label: string;
  reason: string;
}

export interface StakeholderResearchRun {
  id: number;
  account_id: number;
  product_profile_id?: number | null;
  mode: "mock" | "live";
  depth: string;
  adapters_used: string[];
  roles_requested: string[];
  stakeholders_found: number;
  missing_roles: string[];
  provider_requests: number;
  estimated_cost_usd: number;
  warnings: string[];
  created_at: string;
}

export interface BuyingCommitteeResponse {
  account_id: number;
  account_name: string;
  stakeholders: BuyingCommitteeStakeholder[];
  missing_roles: MissingRoleGap[];
  covered_roles: string[];
  expressed_pain_count: number;
  likely_owner_count: number;
  relationship_route_count: number;
  verified_affiliation_count: number;
  coverage_summary: string;
  last_research_run?: StakeholderResearchRun | null;
}

export interface BuyingCommitteeDiscoverPayload {
  product_profile_id?: number | null;
  roles?: BuyingCommitteeRole[];
  mock: boolean;
  verify_affiliation?: boolean;
  max_stakeholders?: number;
  max_budget_usd?: number;
  depth?: "light" | "standard" | "deep";
}

export interface BuyingCommitteeDiscoverResponse {
  run_id: number;
  mode: "mock" | "live";
  newly_persisted_count: number;
  provider_requests: number;
  estimated_cost_usd: number;
  warnings: string[];
  buying_committee: BuyingCommitteeResponse;
}

export interface ManualStakeholderCreatePayload {
  full_name: string;
  title: string;
  buying_role?: BuyingCommitteeRole;
  evidence_relationship?: EvidenceRelationship;
  linkedin_url?: string;
  email?: string;
  email_verification_status?: ContactVerificationStatus;
  affiliation_verification_status?: ContactVerificationStatus;
  location?: string;
  identity_source?: string;
  intro_route_notes?: string;
  uncertainty_notes?: string;
}
