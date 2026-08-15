export interface Job {
  id?: number;
  title: string;
  company: string;
  location: string;
  url: string;
  description: string;
  source: string;
  source_job_id: string;
  posted_at: string;
  run_date?: string;
  ai_score?: number | null;
  ai_reason?: string | null;
  /** Set when a resume already exists for this posting. Matched by URL first,
   *  then by slug - several postings of one role at one company share a slug
   *  and therefore share a resume. */
  has_resume?: boolean;
  resume_slug?: string | null;
  resume_match_score?: number | null;
}

export interface AppliedJob {
  id: number;
  source_job_id: string;
  title: string;
  company: string;
  url: string;
  applied_at: string;
  platform?: string;
  status?: string;
  error?: string;
}

export interface AppConfig {
  keywords: string[];
  filters: {
    max_results: number;
    location: string;
    posted_within_hours: number;
    /** Annual salary floor. Postings quoting less are dropped; postings
     *  quoting nothing are kept. 0 disables the filter. */
    min_salary?: number;
  };
  ai_ranking: {
    top_n: number;
    min_score: number;
  };
  greenhouse_companies: string[];
  azure_openai: {
    endpoint: string;
    deployment: string;
  };
}

export interface SetupStatus {
  profile_exists: boolean;
  yaml_exists: boolean;
  env_exists: boolean;
  azure_key_set: boolean;
  apify_token_set: boolean;
  adzuna_id_set: boolean;
  azure_endpoint_configured: boolean;
  azure_deployment_configured: boolean;
}

export interface DashboardStats {
  /** The whole funnel: open + applied + built-but-since-barred. Deliberately
   *  larger than the board, which shows open_count alone. */
  total_jobs: number;
  /** What the jobs board beneath the header can actually list. */
  open_count?: number;
  /** Ranked eligible, given a resume, then disqualified by a later re-judge. */
  built_but_barred?: number;
  /** Average over QUALIFIED jobs only - those at or above min_score. */
  avg_score: number;
  /** How many jobs avg_score covers. 7.2 over 1,895 and 7.2 over 12 are not
   *  the same claim, so the average is never shown without it. */
  qualified_count?: number;
  min_score?: number;
  top_score: number;
  applied_count: number;
  last_run: string;
  sources: Record<string, number>;
}
