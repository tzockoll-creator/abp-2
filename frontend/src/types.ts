export type ScanMode = "mock" | "live";
export type ScanStatus = "queued" | "running" | "completed" | "failed";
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
  source_counts?: Record<string, number>;
  source_errors?: Record<string, string>;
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

export interface ScanCreatePayload {
  pitch_or_pain: string;
  target_accounts?: string[];
  territory_or_focus?: string;
  sources: SignalSource[];
  max_posts_per_query: number;
  max_age_days: number;
  include_comments: boolean;
  enrich_winners: boolean;
  mock: boolean;
}
