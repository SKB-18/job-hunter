import type { Job, AppliedJob, AppConfig, SetupStatus, DashboardStats } from "@/types";

const BASE = "/api";

async function fetchJSON<T>(url: string, opts?: RequestInit): Promise<T> {
  // `cache: "no-store"` is what makes polling actually poll.
  //
  // These run in a client component, so this is the BROWSER's fetch, and the
  // browser applies ordinary HTTP caching to a GET. FastAPI sends no
  // Cache-Control header at all, which leaves the response heuristically
  // cacheable - so the dashboard's 30s timer fired on schedule, the request
  // never left the machine, and the header figures sat frozen on whatever they
  // were when the tab was opened. Adding the timer without this fixed nothing.
  //
  // Every one of these endpoints reports live state - job counts, the average
  // score, build progress - so there is no call here that WANTS a cached
  // answer.
  const res = await fetch(url, { cache: "no-store", ...opts });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`API error ${res.status}: ${text}`);
  }
  return res.json();
}

export async function getTopJobs(topN: number): Promise<Job[]> {
  return fetchJSON(`${BASE}/jobs?top_n=${topN}`);
}

export async function getAllJobs(): Promise<Job[]> {
  return fetchJSON(`${BASE}/jobs`);
}

export async function getAppliedJobs(): Promise<AppliedJob[]> {
  return fetchJSON(`${BASE}/applied`);
}

export async function getStats(topN?: number): Promise<DashboardStats> {
  const params = topN ? `?top_n=${topN}` : "";
  return fetchJSON(`${BASE}/stats${params}`);
}

export async function applyJob(job: Job): Promise<void> {
  await fetchJSON(`${BASE}/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(job),
  });
}

/** A posting already on the board that matches what is being pasted in. */
export type ActiveJobMatch = {
  id: number;
  source: string;
  company: string;
  title: string;
  location: string;
  url: string;
  description: string;
  ai_score: number | null;
  ai_reason: string | null;
  posted_at: string | null;
  easy_apply: number | null;
};

/** Has this posting already been scraped and left active on the board?
 *
 *  Jobs found on LinkedIn directly are often ones the scraper already holds;
 *  without this the Generate page would build a second resume for a posting
 *  already queued. Applied, dismissed and barred rows never match - the
 *  pipeline has already decided on those. */
export async function matchActiveJob(job: {
  title: string;
  company: string;
  location: string;
  url: string;
  description: string;
}): Promise<{ match: ActiveJobMatch | null; matched_on: string | null }> {
  return fetchJSON(`${BASE}/jobs/match-active`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(job),
  });
}

export async function markJobApplied(job: {
  title: string;
  company: string;
  url: string;
  source_job_id: string;
  resume_slug?: string;
}): Promise<void> {
  await fetchJSON(`${BASE}/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(job),
  });
}

export type BuildPause = {
  holding: boolean;
  seconds_left: number;
  reason: string;
};

/** Hold the backlog batch off while someone is working on a resume here.
 *
 *  The batch runs twelve builds at a time against one Azure quota, so an
 *  interactive build - six to eight SEQUENTIAL model calls - queues behind all
 *  of them and takes five to ten minutes instead of one to two. A resume the
 *  batch has already started always finishes; only new ones are held. */
export async function holdBuildPause(
  seconds = 300,
  reason = "generate page",
): Promise<BuildPause> {
  return fetchJSON(`${BASE}/build-pause/hold`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ seconds, reason }),
  });
}

export async function releaseBuildPause(): Promise<BuildPause> {
  return fetchJSON(`${BASE}/build-pause/release`, { method: "POST" });
}

export async function dismissJob(job: Job): Promise<void> {
  await fetchJSON(`${BASE}/dismiss`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(job),
  });
}

export async function applyAll(jobs: Job[]): Promise<void> {
  await fetchJSON(`${BASE}/apply-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(jobs),
  });
}

export async function runPipeline(): Promise<{ message: string }> {
  return fetchJSON(`${BASE}/pipeline/run`, { method: "POST" });
}

export async function autoApply(dryRun: boolean = false, source?: string): Promise<{ message: string }> {
  const params = new URLSearchParams();
  if (dryRun) params.set("dry_run", "true");
  if (source) params.set("source", source);
  const qs = params.toString();
  return fetchJSON(`${BASE}/auto-apply${qs ? `?${qs}` : ""}`, { method: "POST" });
}

export interface AutoApplyResult {
  source_job_id: string;
  title: string;
  company: string;
  url: string;
  applied_at: string;
  platform?: string;
  status?: string;
  error?: string;
  /** Slug of the resume that was sent, when one was built for this posting. */
  resume_slug?: string | null;
}

export async function getAutoApplyResults(status?: string): Promise<AutoApplyResult[]> {
  const params = status ? `?status=${status}` : "";
  return fetchJSON(`${BASE}/auto-apply/results${params}`);
}

export interface AutoApplyStatus {
  total: number;
  by_status: Record<string, number>;
  by_platform: Record<string, number>;
}

export async function getAutoApplyStatus(): Promise<AutoApplyStatus> {
  return fetchJSON(`${BASE}/auto-apply/status`);
}

export interface AutoApplyProgress {
  running: boolean;
  started_at?: string;
  finished_at?: string;
  dry_run?: boolean;
  current: number;
  total: number;
  current_job: { title: string; company: string; source: string } | null;
  applied: number;
  skipped: number;
  failed: number;
  results: Array<{
    title: string;
    company: string;
    source: string;
    status: string;
    error: string;
  }>;
}

export async function getAutoApplyProgress(): Promise<AutoApplyProgress> {
  return fetchJSON(`${BASE}/auto-apply/progress`);
}

export async function listResumes(): Promise<string[]> {
  return fetchJSON(`${BASE}/resumes/list`);
}

export async function singleApply(url: string, resumeName: string, coverLetterPath?: string, dryRun?: boolean): Promise<{
  ok: boolean;
  platform: string;
  message: string;
}> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5 * 60 * 1000);
  try {
    return await fetchJSON(`${BASE}/auto-apply/single`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        resume_name: resumeName,
        cover_letter_path: coverLetterPath || "",
        dry_run: dryRun || false,
      }),
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timeout);
  }
}

export async function buildAllResumes(): Promise<{ message: string }> {
  return fetchJSON(`${BASE}/resumes/build-all`, { method: "POST" });
}

// ── Resume generation (lumen_bridge, candidate rules) ──────────────────
// Builds run for minutes, so the API hands back a task id the UI polls.

export interface MatchLineItem {
  item: string;
  verdict: "met" | "partial" | "unsupported" | "missing";
  evidence: string;
}

export interface MatchAssessment {
  overall_match: number;
  required: MatchLineItem[];
  preferred: MatchLineItem[];
  strengths: string[];
  gaps: Array<{ gap: string; fixable: boolean; fix: string }>;
  unsubstantiated_claims: string[];
  hedge_phrases: string[];
}

export interface ResumeLayout {
  font_pt: number;
  entry_ratio: number;
  pages: number;
  page1_fill: number;
  fills: number[];
  usable_height_pt: number;
  spacing: Record<string, number>;
  fill_compliant: boolean;
  render_attempts: number;
}

export interface ResumeResult {
  slug: string;
  yaml_path: string;
  pdf_path: string;
  match_score: number;
  assessment: MatchAssessment;
  layout: ResumeLayout;
  gates: {
    page_fill_ok: boolean;
    page_count_ok: boolean;
    spacing_ok: boolean;
    soundness_ok: boolean;
    match_ok: boolean;
    spacing_problems: string[];
    soundness_issues: string[];
  };
  outstanding: string[];
  // present on revisions only
  revision?: number;
  applied?: string[];
  rejected?: Array<{ suggestion: string; reason: string }>;
  match_before?: number;
}

export interface ResumeTask {
  id: string;
  kind: "generate" | "revise";
  state: "running" | "done" | "failed";
  log: string[];
  result: ResumeResult | null;
  error: string | null;
  started_at: string;
  finished_at?: string;
}

export async function generateResume(job: {
  title: string;
  company: string;
  location: string;
  url: string;
  description: string;
  assessment?: string;
  /** "auto" retargets the closest existing resume, "off" writes fresh, or a slug. */
  base?: string;
  /** true when the server attached us to a build that was already running for
   *  this posting, rather than starting a new one. */
}): Promise<{ task_id: string; state: string; slug?: string; already_running?: boolean }> {
  return fetchJSON(`${BASE}/resumes/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(job),
  });
}

export async function reviseResume(
  slug: string,
  assessment: string,
): Promise<{ task_id: string; state: string }> {
  return fetchJSON(`${BASE}/resumes/revise`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ slug, assessment }),
  });
}

export async function getResumeTask(taskId: string): Promise<ResumeTask> {
  return fetchJSON(`${BASE}/resumes/task/${taskId}`);
}

/** Poll a resume task to completion, streaming log lines to `onLog`. */
export async function awaitResumeTask(
  taskId: string,
  onProgress?: (task: ResumeTask) => void,
  intervalMs = 2000,
): Promise<ResumeTask> {
  for (;;) {
    const task = await getResumeTask(taskId);
    onProgress?.(task);
    if (task.state !== "running") return task;
    await new Promise((r) => setTimeout(r, intervalMs));
  }
}

export interface GeneratedResume {
  slug: string;
  company: string;
  title: string;
  location: string;
  /** The posting this resume was built for. */
  url: string;
  /** Absent from the LIST response - the two absolute paths were a third of
   *  its size and nothing in the list renders them. Read them from the
   *  per-resume detail call instead. */
  pdf_path?: string;
  yaml_path?: string;
  match_score: number | null;
  revision: number;
  created_at?: string;
  updated_at: string;
  /** True once this posting has been ticked as applied, from either page. */
  applied?: boolean;
  applied_at?: string | null;
  /** Deliberately passed over - overqualified, wrong domain, not wanted.
   *  Kept distinct from `applied`: they mean opposite things, and folding a
   *  dismissal into the applied count would inflate the one number that has to
   *  stay true. */
  dismissed?: boolean;
  dismissed_reason?: string | null;
  dismissed_at?: string | null;
}

export interface DismissedResume {
  slug: string;
  url: string;
  title: string;
  company: string;
  reason: string;
  dismissed_at: string;
}

/** Every generated resume. Callers should not guess a ceiling - a hard-coded
 *  400 here made the list stop growing at 400 while builds kept completing. */
export async function listGeneratedResumes(limit = 100000): Promise<GeneratedResume[]> {
  return fetchJSON(`${BASE}/resumes/generated?limit=${limit}`);
}

export type ResumeListVersion = {
  count: number;
  newest: string;
  decided: number;
};

/** Cheap fingerprint of the resume list, for the background poll.
 *
 *  The full list is well over a megabyte; polling it every 30 seconds to learn
 *  that nothing changed is what made the page feel heavy. */
export async function getGeneratedResumesVersion(): Promise<ResumeListVersion> {
  return fetchJSON(`${BASE}/resumes/generated/version`);
}

/** Open a job posting in the desktop's default browser.
 *
 *  A target="_blank" link opens inside whatever is rendering the page, which in
 *  Cursor's embedded browser is a panel in the editor. Routing through the
 *  backend hands the URL to the OS, so it lands in Chrome. */
export async function openExternal(url: string): Promise<{ ok: boolean; opened_with: string }> {
  return fetchJSON(`${BASE}/open-external`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
  });
}

/** Tick a resume as applied. Records the same applied_jobs row the dashboard
 *  tick writes, so the posting leaves the board either way. */
export async function markResumeApplied(
  slug: string,
): Promise<{ ok: boolean; slug: string; url: string }> {
  return fetchJSON(`${BASE}/resumes/applied/${slug}`, { method: "POST" });
}

/** Pass over a resume without applying. Nothing on disk is touched - the YAML
 *  and PDF stay put, because this is a decision about the JOB and may be
 *  reversed. */
export async function dismissResume(
  slug: string,
  reason?: string,
): Promise<{ ok: boolean; slug: string; dismissed: boolean }> {
  return fetchJSON(`${BASE}/resumes/dismiss/${slug}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason: reason ?? null }),
  });
}

/** Put a dismissed resume back into the working list. */
export async function undismissResume(
  slug: string,
): Promise<{ ok: boolean; slug: string; dismissed: boolean }> {
  return fetchJSON(`${BASE}/resumes/dismiss/${slug}`, { method: "DELETE" });
}

export async function listDismissedResumes(): Promise<DismissedResume[]> {
  return fetchJSON(`${BASE}/resumes/dismissed`);
}

/** Answer an application-form question from this resume and its job
 *  description. Returns one plain paragraph, ready to paste. */
export async function askAboutResume(
  slug: string,
  question: string,
): Promise<{ ok: boolean; slug: string; question: string; answer: string }> {
  return fetchJSON(`${BASE}/resumes/ask/${slug}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
}

export async function getResumeDetail(slug: string): Promise<
  GeneratedResume & {
    // Optional on the list row, which omits them for size, but always present
    // here - the detail call is where the paths are meant to be read from.
    pdf_path: string;
    yaml_path: string;
    description: string;
    content: Record<string, unknown>;
    assessment: MatchAssessment;
    layout: ResumeLayout;
    revisions: Array<{
      revision: number;
      assessment: string;
      applied: string[];
      rejected: Array<{ suggestion: string; reason: string }>;
      match_before: number;
      match_after: number;
      created_at: string;
    }>;
  }
> {
  return fetchJSON(`${BASE}/resumes/detail/${slug}`);
}

// ── Job categories ───────────────────────────────────────────────────
// Selecting a category pulls every subcategory under it. The same taxonomy
// drives both the search queries and the title filter.

export interface Subcategory {
  key: string;
  label: string;
  search: string[];
  titles: string[];
}

export interface Category {
  key: string;
  label: string;
  subcategories: Subcategory[];
}

export interface CategoryResolution {
  selected_categories: string[];
  subcategories_expanded: Record<string, string[]>;
  subcategory_count: number;
  search_keyword_count: number;
  title_keyword_count: number;
}

export interface CategoriesResponse {
  catalog: Category[];
  selected_categories: string[];
  selected_subcategories: string[];
  extra_title_keywords: string[];
  resolved: CategoryResolution;
}

export async function getCategories(): Promise<CategoriesResponse> {
  return fetchJSON(`${BASE}/categories`);
}

export async function saveCategories(selection: {
  job_categories: string[];
  job_subcategories: string[];
  extra_title_keywords: string[];
}): Promise<{ ok: boolean; resolved: CategoryResolution }> {
  return fetchJSON(`${BASE}/categories`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(selection),
  });
}

export async function previewCategories(
  categories: string[],
  subcategories: string[],
): Promise<{
  resolved: CategoryResolution;
  search_keywords: string[];
  title_keywords: string[];
}> {
  const params = new URLSearchParams({
    job_categories: categories.join(","),
    job_subcategories: subcategories.join(","),
  });
  return fetchJSON(`${BASE}/categories/preview?${params}`);
}

// ── Base / reference resumes ─────────────────────────────────────────

export interface WorkspaceResume {
  slug: string;
  label: string;
  company: string;
  role: string;
  path: string;
  projects: number;
}

export async function listWorkspaceResumes(limit = 400): Promise<WorkspaceResume[]> {
  return fetchJSON(`${BASE}/resumes/workspace?limit=${limit}`);
}

export async function findSimilarResumes(job: {
  title?: string;
  company?: string;
  description: string;
  top_n?: number;
}): Promise<Array<{ slug: string; label: string; score: number; path: string }>> {
  return fetchJSON(`${BASE}/resumes/similar`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(job),
  });
}

/** Markdown packet to paste into Claude Code when writing the assessment. */
export async function getReviewPacket(slug: string): Promise<{ slug: string; markdown: string }> {
  return fetchJSON(`${BASE}/resumes/review-packet/${slug}`);
}

export interface RulesStatus {
  ready: boolean;
  error?: string;
  workspace: string;
  yaml_output_dir: string;
  pdf_output_dir: string;
  soundness_checker: boolean;
  project_sorter: boolean;
  project_pool: boolean;
  azure_endpoint: boolean;
  azure_deployment: boolean;
  azure_key: boolean;
  match_floor: number;
  match_target: number;
  /** A first build aims at these; the recruiter assessment lifts it to match_floor. */
  build_floor: number;
  build_target: number;
}

export async function getRulesStatus(): Promise<RulesStatus> {
  return fetchJSON(`${BASE}/resumes/rules-status`);
}

export function resumePdfUrl(slug: string): string {
  return `${BASE}/resumes/pdf/${slug}`;
}

export function resumeYamlUrl(slug: string): string {
  return `${BASE}/resumes/yaml/${slug}`;
}

/** Open the generated file on this machine — YAML in Cursor, PDF in the viewer.
 *
 * Lumen runs on localhost against files it just wrote, so "open" should open
 * the existing file rather than downloading a second copy of it. */
export async function openResumeLocally(
  slug: string,
  kind: "yaml" | "pdf",
): Promise<{ ok: boolean; opened_with: string; path: string }> {
  return fetchJSON(`${BASE}/resumes/open/${slug}?kind=${kind}`, { method: "POST" });
}

export async function extractJobFields(description: string): Promise<{
  title: string;
  company: string;
  location: string;
  url: string;
  error?: string;
}> {
  return fetchJSON(`${BASE}/extract`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ description }),
  });
}

export async function getConfig(): Promise<AppConfig> {
  return fetchJSON(`${BASE}/config`);
}

export async function updateConfig(config: Partial<AppConfig>): Promise<void> {
  await fetchJSON(`${BASE}/config`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  });
}

export async function getSetupStatus(): Promise<SetupStatus> {
  return fetchJSON(`${BASE}/setup/status`);
}

export async function getProfile(): Promise<{ content: string }> {
  return fetchJSON(`${BASE}/profile`);
}

export async function saveProfile(content: string): Promise<void> {
  await fetchJSON(`${BASE}/profile`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
}

export async function getBaseYaml(): Promise<{ content: string }> {
  return fetchJSON(`${BASE}/yaml`);
}

export async function saveBaseYaml(content: string): Promise<void> {
  await fetchJSON(`${BASE}/yaml`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
}

// Named explicitly rather than Record<string, string>: an untyped map let the
// UI's field names drift away from the ones the backend accepts, so saves
// returned 200 and wrote nothing.
export interface ApiKeys {
  azure_endpoint?: string;
  azure_deployment?: string;
  azure_api_key?: string;
  apify_token?: string;
  adzuna_id?: string;
  adzuna_key?: string;
}

export async function saveApiKeys(keys: ApiKeys): Promise<{ saved: string[] }> {
  return fetchJSON(`${BASE}/keys`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(keys),
  });
}
