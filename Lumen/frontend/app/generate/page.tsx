"use client";

import { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import { splitAnswerBlocks } from "@/lib/answers";
import {
  FileText,
  Loader2,
  CheckCircle2,
  AlertCircle,
  AlertTriangle,
  ClipboardCheck,
  ClipboardCopy,
  Check,
  RefreshCw,
  Terminal,
  ArrowLeft,
  ArrowRight,
} from "lucide-react";
import {
  extractJobFields,
  generateResume,
  matchActiveJob,
  markJobApplied,
  askAboutResume,
  holdBuildPause,
  releaseBuildPause,
  openExternal,
  reviseResume,
  awaitResumeTask,
  getRulesStatus,
  getReviewPacket,
  listWorkspaceResumes,
  resumePdfUrl,
  resumeYamlUrl,
  openResumeLocally,
  type ResumeResult,
  type ResumeTask,
  type RulesStatus,
  type WorkspaceResume,
  type ActiveJobMatch,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import {
  Card,
  CardHeader,
  CardTitle,
  CardDescription,
  CardContent,
} from "@/components/ui/card";

interface FormFields {
  title: string;
  company: string;
  location: string;
  url: string;
  description: string;
}

function scoreTone(score: number, floor: number, target: number) {
  if (score >= target) return "text-emerald-500";
  if (score >= floor) return "text-amber-500";
  return "text-red-500";
}

export default function GenerateResumePage() {
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [rawDescription, setRawDescription] = useState("");
  const [fields, setFields] = useState<FormFields>({
    title: "",
    company: "",
    location: "",
    url: "",
    description: "",
  });
  const [assessment, setAssessment] = useState("");
  const [extracting, setExtracting] = useState(false);
  const [running, setRunning] = useState(false);
  /** We reconnected to a build that was already in progress for this posting. */
  const [attached, setAttached] = useState(false);
  const [task, setTask] = useState<ResumeTask | null>(null);
  const [result, setResult] = useState<ResumeResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [rules, setRules] = useState<RulesStatus | null>(null);
  const [copied, setCopied] = useState(false);
  const [baseMode, setBaseMode] = useState("auto");
  const [workspaceResumes, setWorkspaceResumes] = useState<WorkspaceResume[]>([]);
  /** An active board posting this paste turned out to be. Set by the check on
   *  Generate; cleared when the question has been answered either way. */
  const [duplicate, setDuplicate] = useState<ActiveJobMatch | null>(null);
  const [checkingDuplicate, setCheckingDuplicate] = useState(false);
  const [appliedNote, setAppliedNote] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [applying, setApplying] = useState(false);
  const [appliedDone, setAppliedDone] = useState(false);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [copiedBlock, setCopiedBlock] = useState<number | null>(null);

  // Derived, not state: recomputing from `answer` cannot drift out of sync with
  // it the way a second useState would.
  const answerBlocks = answer ? splitAnswerBlocks(answer) : [];
  const logEndRef = useRef<HTMLDivElement>(null);

  /** Hold the backlog off for as long as this page is in use past step 1.
   *
   *  Not just during the build: the wait that matters covers reading the PDF,
   *  writing the recruiter assessment and revising, and every model call in
   *  that stretch queues behind whatever the batch started meanwhile.
   *
   *  Refreshed on a timer rather than held open, so a closed tab, a reload or a
   *  crashed browser expires the hold instead of pausing the backlog for the
   *  rest of the night. A resume the batch has already started always finishes -
   *  it only checks between jobs - so nothing is interrupted or corrupted. */
  useEffect(() => {
    // Step 1 included once there is a description to work on. Extraction is a
    // model call too, and it is the FIRST thing pressed - leaving it outside
    // the hold meant the very first action of the flow met a saturated quota
    // and came back as an error, which read as the page being broken.
    // An empty step 1 takes no hold: an idle tab must not pause the backlog.
    if (step === 1 && !rawDescription.trim()) return;
    let cancelled = false;
    const HOLD_SECONDS = 300;
    const REFRESH_MS = 120_000;

    const take = async () => {
      try {
        const state = await holdBuildPause(HOLD_SECONDS, "generate page");
        if (!cancelled) setPaused(state.holding);
      } catch {
        if (!cancelled) setPaused(false);
      }
    };
    void take();
    const timer = setInterval(take, REFRESH_MS);

    return () => {
      cancelled = true;
      clearInterval(timer);
      // Leaving the page hands the quota straight back rather than making the
      // backlog wait out the remainder of the hold.
      void releaseBuildPause().catch(() => {});
    };
    // Deliberately keyed on whether there is text, not on the text itself -
    // re-taking the hold on every keystroke would be a request per character.
  }, [step, rawDescription.trim().length > 0]);

  useEffect(() => {
    getRulesStatus().then(setRules).catch(() => setRules(null));
    listWorkspaceResumes(300)
      .then(setWorkspaceResumes)
      .catch(() => setWorkspaceResumes([]));
  }, []);

  useEffect(() => {
    logEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [task?.log.length]);

  const floor = rules?.match_floor ?? 90;
  const target = rules?.match_target ?? 95;
  const buildFloor = rules?.build_floor ?? 80;
  const buildTarget = rules?.build_target ?? 85;
  // A resume that has been revised is the shipped article and is judged against
  // the 90% floor. A first build is judged against the build target - showing
  // an entirely healthy 83% first build in red would be misleading.
  const revised = (result?.revision ?? 0) > 0;

  async function handleExtract() {
    if (!rawDescription.trim()) return;
    setExtracting(true);
    setError(null);
    try {
      const extracted = await extractJobFields(rawDescription);
      setFields({
        title: extracted.title || "",
        company: extracted.company || "",
        location: extracted.location || "",
        url: extracted.url || "",
        description: rawDescription,
      });
      setStep(2);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to extract fields");
    } finally {
      setExtracting(false);
    }
  }

  function skipExtraction() {
    setFields((prev) => ({ ...prev, description: rawDescription }));
    setStep(2);
  }

  /** Returns the finished result, or null if the build failed.
   *
   *  The caller needs the slug: a duplicate posting is ticked as applied only
   *  after its resume exists, and `result` state is not readable synchronously
   *  from the handler that started the build. */
  async function runTask(
    start: () => Promise<{ task_id: string; already_running?: boolean }>,
  ): Promise<ResumeResult | null> {
    setRunning(true);
    setError(null);
    setTask(null);
    setAttached(false);
    try {
      const { task_id, already_running } = await start();
      // The server hands back the in-flight task when a build for this posting
      // is already running - navigating away and pasting the same JD used to
      // return a 409 with no route back to the build. Say what happened rather
      // than letting it look like a fresh build that is oddly far along.
      setAttached(Boolean(already_running));
      const finished = await awaitResumeTask(task_id, setTask);
      setTask(finished);
      if (finished.state === "failed") {
        setError(finished.error || "The build failed.");
      } else if (finished.result) {
        setResult(finished.result);
        setAssessment("");
        // A new build is a new posting or a fresh attempt, so the applied tick
        // from the previous one must not carry over and read as already sent.
        setAppliedDone(false);
        setStep(3);
        return finished.result;
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setRunning(false);
    }
    return null;
  }

  // No assessment is passed on the first build. The assessment is written
  // against a resume that exists, so it belongs to step 3 - you read the PDF,
  // have Claude Code review it, then paste that back to drive a revision.
  const build = () =>
    runTask(() =>
      generateResume({
        title: fields.title,
        company: fields.company,
        location: fields.location,
        url: fields.url,
        description: fields.description,
        base: baseMode,
      }),
    );

  /** Generate, but check first whether this posting is already on the board.
   *
   *  Jobs are also found on LinkedIn directly, and those are frequently ones
   *  the scraper already holds - so building straight from a paste would
   *  quietly produce a second resume for a posting already queued. The check
   *  runs on press rather than on paste: it is a question about what is about
   *  to happen, and asking it while someone is still typing would be noise. */
  async function handleGenerate() {
    setError(null);
    if (duplicate) {
      // The warning is already answered - this press is the confirmation.
      return startBuild(true);
    }
    setCheckingDuplicate(true);
    try {
      const { match } = await matchActiveJob({
        title: fields.title,
        company: fields.company,
        location: fields.location,
        url: fields.url,
        description: fields.description,
      });
      if (match) {
        setDuplicate(match);
        return;
      }
    } catch {
      // A failed duplicate check must not block a build. Losing the warning is
      // a small cost; refusing to generate because a lookup failed is not.
    } finally {
      setCheckingDuplicate(false);
    }
    return startBuild(false);
  }

  /** Build, and - when this was a known duplicate the user said yes to - tick
   *  the posting as applied once the resume actually exists.
   *
   *  Applied is recorded AFTER a successful build, never before. Marking first
   *  would remove the job from the board even when the build failed, so the
   *  posting would disappear with no resume behind it and never be seen again. */
  async function startBuild(markApplied: boolean) {
    const job = duplicate;
    const built = await build();
    if (!markApplied || !job || !built) return;
    try {
      await markJobApplied({
        title: job.title,
        company: job.company,
        url: job.url,
        source_job_id: String(job.id),
        resume_slug: built.slug,
      });
      setAppliedNote(`${job.company} - ${job.title} marked as applied.`);
      setDuplicate(null);
    } catch (err) {
      // The resume is built and safe; only the tick failed. Say so rather than
      // reporting a failure that did not happen, and leave the card up so the
      // tick can be retried from the assessment step.
      setAppliedNote(
        `Resume built, but marking it applied failed: ` +
          `${err instanceof Error ? err.message : "request failed"}`,
      );
    }
  }

  /** Tick the posting as applied, against the resume that was just built.
   *
   *  Uses the matched board row's id when this came from a duplicate warning,
   *  and the pasted URL otherwise - a posting typed in by hand has no scrape
   *  id, and the URL is a real identity for it. */
  async function handleMarkApplied() {
    if (!result || applying || appliedDone) return;
    setApplying(true);
    setError(null);
    try {
      await markJobApplied({
        title: fields.title || duplicate?.title || "",
        company: fields.company || duplicate?.company || "",
        url: fields.url || duplicate?.url || "",
        source_job_id: duplicate ? String(duplicate.id) : "",
        resume_slug: result.slug,
      });
      setAppliedDone(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not mark it applied");
    } finally {
      setApplying(false);
    }
  }

  /** Answer application-form questions from this resume and its JD.
   *
   *  The same panel the Resumes page carries. It belongs here too: the forms
   *  are filled straight after a build, and having to go and find the resume in
   *  another list first is a detour through work already done. */
  async function handleAsk() {
    if (!result || !question.trim() || asking) return;
    setAsking(true);
    setError(null);
    try {
      const { answer: text } = await askAboutResume(result.slug, question);
      setAnswer(text);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not answer that");
    } finally {
      setAsking(false);
    }
  }

  const handleRevise = () => {
    if (!result || !assessment.trim()) return;
    return runTask(() => reviseResume(result.slug, assessment));
  };

  async function copyPacket() {
    if (!result) return;
    try {
      const { markdown } = await getReviewPacket(result.slug);
      await navigator.clipboard.writeText(markdown);
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to build the review packet");
    }
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.4, ease: "easeOut" }}
      className="space-y-6"
    >
      <div>
        <h1 className="text-3xl font-bold gradient-text">Generate Resume</h1>
        <p className="text-sm text-text-muted mt-1">
          Paste a job description and build against the workspace rulebook. Once
          the resume exists, feed it improvements to revise in place.
        </p>
      </div>

      {rules && !rules.ready && (
        <div className="flex items-start gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-500">
          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
          <div>
            <p className="font-medium">Resume generation is not configured yet.</p>
            <ul className="mt-1 space-y-0.5 text-xs">
              {!rules.azure_endpoint && <li>Set azure_openai.endpoint in Lumen/config.yaml</li>}
              {!rules.azure_deployment && <li>Set azure_openai.deployment in Lumen/config.yaml</li>}
              {!rules.azure_key && <li>Set AZURE_OPENAI_API_KEY in Lumen/.env</li>}
              {!rules.soundness_checker && <li>check_technically_sound.py is missing</li>}
              {!rules.project_pool && <li>lumen_bridge/base/PROJECT_POOL.md is missing</li>}
            </ul>
          </div>
        </div>
      )}

      {/* Step indicator, and the navigation. Every step you have the inputs for
          is clickable in either direction: going back to fix a typo in the JD
          must not throw away a resume you have already built, and coming back
          forward must not rebuild it. `reachable` is what decides that - a step
          is open once the data it needs exists, never merely because you have
          visited it. */}
      <div className="flex items-center gap-3">
        {(["Paste JD", "Review & Build", "Improvements"] as const).map(
          (label, i) => {
            const n = (i + 1) as 1 | 2 | 3;
            const reachable =
              n === 1 ||
              (n === 2 && fields.description.trim().length > 0) ||
              (n === 3 && result !== null);
            const disabled = running || !reachable;
            return (
              <div key={n} className="flex flex-1 items-center gap-3 last:flex-none">
                <button
                  type="button"
                  onClick={() => !disabled && setStep(n)}
                  disabled={disabled}
                  aria-current={step === n ? "step" : undefined}
                  title={
                    reachable
                      ? `Go to step ${n}: ${label}`
                      : n === 2
                        ? "Paste a job description first"
                        : "Build the resume first"
                  }
                  className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full
                              text-xs font-bold transition-colors ${
                                step === n
                                  ? "bg-primary text-white ring-2 ring-primary/30"
                                  : step > n || reachable
                                    ? "bg-primary/70 text-white"
                                    : "bg-slate-200 text-text-muted"
                              } ${disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer hover:opacity-90"}`}
                >
                  {n}
                </button>
                <button
                  type="button"
                  onClick={() => !disabled && setStep(n)}
                  disabled={disabled}
                  className={`hidden shrink-0 text-xs sm:inline ${
                    step === n ? "font-medium text-text-primary" : "text-text-muted"
                  } ${disabled ? "cursor-not-allowed" : "cursor-pointer hover:text-text-primary"}`}
                >
                  {label}
                </button>
                {i < 2 && (
                  <div
                    className={`h-px flex-1 transition-colors ${
                      step > n ? "bg-primary" : "bg-slate-200"
                    }`}
                  />
                )}
              </div>
            );
          },
        )}
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-danger-light">
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
          <span className="whitespace-pre-wrap">{error}</span>
        </div>
      )}

      {/* ── Step 1: paste JD ─────────────────────────────────── */}
      {step === 1 && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <FileText className="h-5 w-5 text-primary-light" />
              Paste Job Description
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <Textarea
              placeholder="Paste the full job description here..."
              value={rawDescription}
              onChange={(e) => setRawDescription(e.target.value)}
              className="min-h-[220px] font-mono text-xs"
            />
            <div className="flex items-center gap-3">
              <Button
                variant="primary"
                onClick={handleExtract}
                disabled={extracting || !rawDescription.trim()}
              >
                {extracting ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    Extracting Fields...
                  </>
                ) : (
                  "Extract Fields"
                )}
              </Button>
              <Button
                variant="ghost"
                onClick={skipExtraction}
                disabled={!rawDescription.trim()}
              >
                Skip, I&apos;ll fill them in
              </Button>
              {/* Returning to step 1 to reread or tweak the JD must not force
                  a re-extraction of fields you have already reviewed. */}
              {fields.description.trim() && (
                <Button variant="ghost" onClick={() => setStep(2)}>
                  Keep my fields, go forward
                  <ArrowRight className="ml-2 h-4 w-4" />
                </Button>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      {/* ── Step 2: review + optional assessment + build ──────── */}
      {step === 2 && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <FileText className="h-5 w-5 text-primary-light" />
              Review &amp; Generate
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              {(
                [
                  ["title", "Job Title", "e.g. Software Engineer, ML Platform"],
                  ["company", "Company", "e.g. Quora"],
                  ["location", "Location", "e.g. Remote, USA"],
                  ["url", "Job URL", "https://..."],
                ] as const
              ).map(([key, label, placeholder]) => (
                <div key={key} className="space-y-2">
                  <Label htmlFor={key}>{label}</Label>
                  <Input
                    id={key}
                    value={fields[key]}
                    onChange={(e) =>
                      setFields((prev) => ({ ...prev, [key]: e.target.value }))
                    }
                    placeholder={placeholder}
                  />
                </div>
              ))}
            </div>

            <div className="space-y-2 pt-2">
              <Label htmlFor="base">
                Starting point{" "}
                <span className="text-text-muted font-normal">
                  (reuses bullets from resumes you have already shipped)
                </span>
              </Label>
              <select
                id="base"
                value={baseMode}
                onChange={(e) => setBaseMode(e.target.value)}
                className="w-full rounded-lg border border-slate-200 bg-transparent px-3 py-2 text-sm"
              >
                <option value="auto">
                  Auto — retarget the closest existing resume (recommended)
                </option>
                <option value="off">Write fresh from the rulebook</option>
                {workspaceResumes.map((r) => (
                  <option key={r.slug} value={r.slug}>
                    Start from: {r.label}
                  </option>
                ))}
              </select>
            </div>

            {/* Already on the board. Raised on the Generate press, because it
                is a question about what is about to happen - not a note about
                what was typed. */}
            {duplicate && (
              <div className="rounded-lg border border-amber-300 bg-amber-50 p-4
                              text-sm dark:border-amber-500/40 dark:bg-amber-500/10">
                <div className="flex items-start gap-2">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                  <div className="space-y-2">
                    <p className="font-medium">
                      This job has already been scraped and is active on your board.
                    </p>
                    <p className="text-text-muted">
                      {duplicate.company} — {duplicate.title}
                      {duplicate.location ? ` · ${duplicate.location}` : ""}
                      {duplicate.ai_score !== null
                        ? ` · scored ${duplicate.ai_score}/10`
                        : ""}
                      {duplicate.easy_apply ? " · Easy Apply" : ""}
                    </p>
                    {duplicate.url && (
                      <button
                        type="button"
                        onClick={() => openExternal(duplicate.url)}
                        className="underline underline-offset-2 text-text-muted
                                   hover:text-text-primary"
                      >
                        Open the scraped posting
                      </button>
                    )}
                    <p className="pt-1">
                      Do you want me to generate the resume and mark it as applied?
                    </p>
                    <div className="flex flex-wrap gap-2 pt-1">
                      <Button
                        variant="primary"
                        onClick={() => startBuild(true)}
                        disabled={running}
                      >
                        Yes — generate and mark applied
                      </Button>
                      <Button
                        variant="ghost"
                        onClick={() => {
                          // Build anyway, but leave the posting on the board.
                          setDuplicate(null);
                          void startBuild(false);
                        }}
                        disabled={running}
                      >
                        Generate only
                      </Button>
                      <Button
                        variant="ghost"
                        onClick={() => setDuplicate(null)}
                        disabled={running}
                      >
                        Cancel
                      </Button>
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* Shown because a paused backlog is otherwise invisible, and the
                speed difference it buys is the whole reason it exists. */}
            {paused && (
              <p className="text-xs text-text-muted">
                Backlog builds paused while you work here — resumes already
                building will finish, and the queue resumes when you leave.
              </p>
            )}

            {appliedNote && (
              <p className="rounded-lg border border-border bg-surface-muted px-3 py-2
                            text-sm text-text-muted">
                {appliedNote}
              </p>
            )}

            <div className="flex flex-wrap items-center gap-3 pt-2">
              <Button variant="ghost" onClick={() => setStep(1)} disabled={running}>
                <ArrowLeft className="mr-2 h-4 w-4" />
                Back
              </Button>
              <Button
                variant="primary"
                onClick={handleGenerate}
                disabled={running || checkingDuplicate || !fields.description.trim()}
              >
                {running ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    Building...
                  </>
                ) : checkingDuplicate ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    Checking the board...
                  </>
                ) : result ? (
                  "Rebuild from scratch"
                ) : (
                  "Generate Resume"
                )}
              </Button>
              {/* A resume already exists, so stepping forward should show it
                  rather than silently rebuilding and discarding a revision. */}
              {result && !running && (
                <Button variant="ghost" onClick={() => setStep(3)}>
                  Go to the existing build
                  <ArrowRight className="ml-2 h-4 w-4" />
                </Button>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      {/* ── Live build log ───────────────────────────────────── */}
      {task && (running || task.state === "failed") && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <Terminal className="h-4 w-4 text-primary-light" />
              {task.kind === "revise" ? "Applying improvements" : "Building resume"}
              {attached && (
                <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px]
                                 font-medium text-amber-700">
                  reconnected
                </span>
              )}
            </CardTitle>
          </CardHeader>
          <CardContent>
            {attached && (
              <p className="mb-2 text-[11px] text-text-muted">
                A build for this posting was already running, so this is showing
                that build&apos;s progress rather than starting a second one.
              </p>
            )}
            <div className="max-h-64 overflow-y-auto rounded-lg bg-slate-900/90 p-3 font-mono text-[11px] leading-relaxed text-slate-200">
              {task.log.length === 0 && <div className="text-slate-500">starting...</div>}
              {task.log.map((line, i) => (
                <div key={i} className="whitespace-pre-wrap">
                  {line}
                </div>
              ))}
              <div ref={logEndRef} />
            </div>
          </CardContent>
        </Card>
      )}

      {/* ── Step 3: result + assessment loop ─────────────────── */}
      {step === 3 && result && (
        <>
          <ResultSummary
            result={result}
            floor={revised ? floor : buildFloor}
            target={revised ? target : buildTarget}
            shippingFloor={floor}
            revised={revised}
          />

          {/* The resume exists, so applying is now a decision that can be made
              on something real. Deliberately its own control rather than part
              of the build: you tick it after reading what was produced. */}
          <Card>
            <CardContent className="flex flex-wrap items-center gap-3 py-4">
              <Button
                variant="primary"
                onClick={handleMarkApplied}
                disabled={running || applying || appliedDone}
              >
                {appliedDone ? (
                  <>
                    <Check className="mr-2 h-4 w-4" />
                    Marked as applied
                  </>
                ) : applying ? (
                  <>
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    Marking...
                  </>
                ) : (
                  "Mark as applied"
                )}
              </Button>
              <span className="text-sm text-text-muted">
                {appliedDone
                  ? "It has left the board and moved to Applied."
                  : "Takes this posting off the board once you have sent it."}
              </span>
            </CardContent>
          </Card>

          {/* Application-form questions, answered from this resume and its JD.
              Same panel as the Resumes page - the forms get filled right after
              a build, so sending you to another list to find the resume you
              just made would be a detour through work already done. */}
          <Card>
            <CardHeader>
              <CardTitle>Answer application questions</CardTitle>
              <CardDescription>
                Paste one question or several. Answers come from this resume and
                the job description only - nothing is invented.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <Textarea
                rows={3}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Why are you interested in this role? What is your visa status?"
              />
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  variant="primary"
                  onClick={handleAsk}
                  disabled={asking || !question.trim()}
                >
                  {asking ? (
                    <>
                      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                      Answering...
                    </>
                  ) : (
                    "Answer"
                  )}
                </Button>
                {answer && (
                  <Button variant="ghost" onClick={() => { setAnswer(null); setQuestion(""); }}>
                    Clear
                  </Button>
                )}
              </div>

              {/* Several questions come back as a Q/A transcript. Rendered as
                  separate cards so each answer can be copied into its own box
                  on the form rather than as one wall of text. */}
              {answerBlocks.length > 0 ? (
                <div className="space-y-3">
                  {answerBlocks.map((block, i) => (
                    <div key={i} className="rounded-lg border border-border p-3">
                      <p className="text-sm font-medium">{block.q}</p>
                      <p className="mt-1 whitespace-pre-wrap text-sm text-text-muted">
                        {block.a}
                      </p>
                      <button
                        type="button"
                        className="mt-2 text-xs underline underline-offset-2
                                   text-text-muted hover:text-text-primary"
                        onClick={() => {
                          void navigator.clipboard.writeText(block.a);
                          setCopiedBlock(i);
                          setTimeout(() => setCopiedBlock(null), 1500);
                        }}
                      >
                        {copiedBlock === i ? "Copied" : "Copy answer"}
                      </button>
                    </div>
                  ))}
                </div>
              ) : (
                answer && (
                  <div className="rounded-lg border border-border p-3">
                    <p className="whitespace-pre-wrap text-sm">{answer}</p>
                    <button
                      type="button"
                      className="mt-2 text-xs underline underline-offset-2
                                 text-text-muted hover:text-text-primary"
                      onClick={() => {
                        void navigator.clipboard.writeText(answer);
                        setCopiedBlock(0);
                        setTimeout(() => setCopiedBlock(null), 1500);
                      }}
                    >
                      {copiedBlock === 0 ? "Copied" : "Copy answer"}
                    </button>
                  </div>
                )
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <ClipboardCheck className="h-5 w-5 text-primary-light" />
                Improvements
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <ol className="space-y-1 text-xs text-text-muted list-decimal pl-4">
                <li>Copy the pros &amp; gaps above, or the fuller review packet.</li>
                <li>
                  Paste it into another model with the resume YAML and ask it to
                  act as a senior recruiter, walking the JD line by line.
                </li>
                <li>
                  Paste the improvements it returns below and rebuild. Repeat
                  until the match clears {floor}% — {target}% is the target.
                </li>
              </ol>
              <p className="text-xs text-text-muted">
                Every defensible suggestion gets applied in place, to the same
                files — bullets and the 2 core + 4 aligned project mix are never
                cut to satisfy feedback, and anything that would break the
                rulebook comes back in the refused list with a reason.
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="ghost" onClick={copyPacket} disabled={running}>
                  {copied ? (
                    <>
                      <Check className="mr-2 h-4 w-4 text-emerald-500" />
                      Copied
                    </>
                  ) : (
                    <>
                      <ClipboardCopy className="mr-2 h-4 w-4" />
                      Copy review packet
                    </>
                  )}
                </Button>
                <span className="text-xs text-text-muted">
                  JD + resume + machine assessment, ready to paste into Claude Code
                </span>
              </div>
              <Textarea
                placeholder={
                  "e.g.\n- Summary undersells the distributed-systems angle the JD leads with.\n" +
                  "- Kubernetes is in Skills but no bullet backs it — substantiate or drop.\n" +
                  "- Employer B bullet 2 buries the p95 result; lead with the measurement.\n" +
                  "- Nothing evidences on-call or production incident response."
                }
                value={assessment}
                onChange={(e) => setAssessment(e.target.value)}
                className="min-h-[180px] font-mono text-xs"
                disabled={running}
              />
              <div className="flex flex-wrap items-center gap-3">
                <Button variant="ghost" onClick={() => setStep(2)} disabled={running}>
                  <ArrowLeft className="mr-2 h-4 w-4" />
                  Back
                </Button>
                <Button
                  variant="primary"
                  onClick={handleRevise}
                  disabled={running || !assessment.trim()}
                >
                  {running ? (
                    <>
                      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                      Revising...
                    </>
                  ) : (
                    <>
                      <RefreshCw className="mr-2 h-4 w-4" />
                      Apply Improvements &amp; Rebuild
                    </>
                  )}
                </Button>
                <Button
                  variant="ghost"
                  onClick={() => {
                    setStep(1);
                    setResult(null);
                    setTask(null);
                    setAssessment("");
                    setRawDescription("");
                    setFields({ title: "", company: "", location: "", url: "", description: "" });
                  }}
                  disabled={running}
                >
                  Start a new resume
                </Button>
              </div>
            </CardContent>
          </Card>

          {result.applied && result.applied.length > 0 && (
            <Card>
              <CardHeader>
                <CardTitle className="text-sm">
                  Revision {result.revision} — what changed
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-3 text-xs">
                <div>
                  <p className="font-medium text-emerald-500 mb-1">Applied</p>
                  <ul className="space-y-1 text-text-muted">
                    {result.applied.map((a, i) => (
                      <li key={i}>• {a}</li>
                    ))}
                  </ul>
                </div>
                {result.rejected && result.rejected.length > 0 && (
                  <div>
                    <p className="font-medium text-amber-500 mb-1">
                      Refused (would break the rulebook)
                    </p>
                    <ul className="space-y-1 text-text-muted">
                      {result.rejected.map((r, i) => (
                        <li key={i}>
                          • {r.suggestion} — <em>{r.reason}</em>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </CardContent>
            </Card>
          )}

        </>
      )}
    </motion.div>
  );
}

/* ── Result summary: score, gates, layout, file paths ─────────────── */
function ResultSummary({
  result,
  floor,
  target,
  shippingFloor,
  revised,
}: {
  result: ResumeResult;
  floor: number;
  target: number;
  shippingFloor: number;
  revised: boolean;
}) {
  const { layout, gates } = result;
  const [openNote, setOpenNote] = useState<string | null>(null);
  // A first build passes on the build floor; only a revised resume is held to
  // the shipping floor.
  const matchOk = revised ? gates.match_ok : result.match_score >= floor;
  const gateRows: Array<[string, boolean, string]> = [
    [
      revised ? "Match >= shipping floor" : "Match >= build floor",
      matchOk,
      `${result.match_score.toFixed(0)}% vs ${floor}% floor`,
    ],
    ["Page count", gates.page_count_ok, `${layout.pages} page(s), cap 2`],
    ["Page-1 fill", gates.page_fill_ok, `${layout.page1_fill}% (window 90-99%)`],
    [
      "Spacing hierarchy",
      gates.spacing_ok,
      `bullet gap +${layout.spacing.bullet_vs_wrapped_pct}% over wrapped line`,
    ],
    ["Technical soundness", gates.soundness_ok, "check_technically_sound.py"],
  ];

  return (
    <Card>
      <CardContent className="pt-6 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <p className="text-xs uppercase tracking-wide text-text-muted">
              Match against this job description
            </p>
            <p className={`text-5xl font-bold ${scoreTone(result.match_score, floor, target)}`}>
              {result.match_score.toFixed(0)}%
            </p>
            {!revised && (
              <p className="text-xs text-text-muted mt-1">
                first build — {target}% is the aim here; the improvements pass
                is what lifts it past {shippingFloor}%
              </p>
            )}
            {result.match_before !== undefined && (
              <p className="text-xs text-text-muted mt-1">
                was {result.match_before.toFixed(0)}% before this revision
              </p>
            )}
          </div>
          <div className="text-right text-xs text-text-muted space-y-1">
            <p className="font-mono">{result.slug}</p>
            <p>
              {layout.pages} page(s) · {layout.font_pt}pt · page 1 at {layout.page1_fill}%
            </p>
            <a
              href={resumePdfUrl(result.slug)}
              target="_blank"
              rel="noreferrer"
              className="inline-block text-primary-light underline"
            >
              Open PDF
            </a>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2">
          {gateRows.map(([label, ok, detail]) => (
            <div
              key={label}
              className={`rounded-lg border px-3 py-2 text-xs ${
                ok
                  ? "border-emerald-500/30 bg-emerald-500/10"
                  : "border-amber-500/30 bg-amber-500/10"
              }`}
            >
              <div className="flex items-center gap-1.5 font-medium">
                {ok ? (
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
                ) : (
                  <AlertTriangle className="h-3.5 w-3.5 text-amber-500" />
                )}
                {label}
              </div>
              <p className="text-text-muted mt-0.5">{detail}</p>
            </div>
          ))}
        </div>

        {result.outstanding.length > 0 && (
          <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs">
            <p className="font-medium text-amber-500 mb-1">Still outstanding</p>
            <ul className="space-y-0.5 text-text-muted">
              {result.outstanding.map((o, i) => (
                <li key={i}>• {o}</li>
              ))}
            </ul>
          </div>
        )}

        {/* Pros and gaps from this build, with a one-click copy.
            This is what goes to the outside model - prompted to act as a senior
            recruiter - whose reply is pasted into Improvements below. Without it
            the only way to see why the match landed where it did was to open the
            review packet, which is a bigger document aimed at a different job. */}
        {result.assessment && (
          <div className="space-y-2 rounded-lg border border-border px-3 py-2">
            {result.assessment.strengths?.length > 0 && (
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-wide text-emerald-500">
                  Pros
                </p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-text-muted">
                  {result.assessment.strengths.map((s, i) => (
                    <li key={i}>{s}</li>
                  ))}
                </ul>
              </div>
            )}
            {result.assessment.gaps?.length > 0 && (
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-wide text-amber-500">
                  Gaps
                </p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-text-muted">
                  {result.assessment.gaps.map((g, i) => (
                    <li key={i}>
                      <span className="text-text-secondary">{g.gap}</span>
                      {g.fix && <span> — {g.fix}</span>}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <Button
              variant="ghost"
              className="h-6 text-[11px]"
              onClick={() => {
                const a = result.assessment;
                void navigator.clipboard.writeText(
                  [
                    `Match: ${result.match_score.toFixed(0)}%`,
                    a.strengths?.length
                      ? `\nPros:\n${a.strengths.map((s) => `- ${s}`).join("\n")}`
                      : "",
                    a.gaps?.length
                      ? `\nGaps:\n${a.gaps
                          .map((g) => `- ${g.gap}${g.fix ? ` (fix: ${g.fix})` : ""}`)
                          .join("\n")}`
                      : "",
                  ].join("\n"),
                );
              }}
            >
              <ClipboardCopy className="mr-1 h-3 w-3" />
              Copy pros &amp; gaps
            </Button>
          </div>
        )}

        {/* These files already exist on this machine, so "Open" opens them
            in place - the YAML in Cursor, the PDF in the system viewer. A
            file:// link from a web page is blocked by the browser, so the
            open goes through the API, which launches it locally. "Preview"
            still serves the file inline for a quick look in the browser. */}
        <div className="space-y-1.5 text-[11px]">
          {(
            [
              ["YAML", "yaml", resumeYamlUrl(result.slug), result.yaml_path, "Cursor"],
              ["PDF", "pdf", resumePdfUrl(result.slug), result.pdf_path, "the PDF viewer"],
            ] as const
          ).map(([label, kind, href, path, where]) => (
            <div key={label} className="flex items-center gap-2">
              <button
                type="button"
                onClick={async () => {
                  try {
                    const r = await openResumeLocally(result.slug, kind);
                    setOpenNote(`Opened ${label} with ${r.opened_with}`);
                  } catch (e) {
                    setOpenNote(
                      `Could not open ${label} locally: ${
                        e instanceof Error ? e.message : String(e)
                      }`,
                    );
                  }
                }}
                className="shrink-0 rounded border border-primary-light/40 px-2 py-0.5
                           text-primary-light hover:bg-primary-light/10"
                title={`Open this ${label} in ${where} on this machine`}
              >
                Open {label}
              </button>
              <a
                href={href}
                target="_blank"
                rel="noreferrer"
                className="shrink-0 rounded border border-border px-2 py-0.5
                           text-text-muted hover:text-text-primary"
                title={`Preview the ${label} in the browser`}
              >
                Preview
              </a>
              <span className="font-mono text-text-muted truncate" title={path}>
                {path}
              </span>
              <button
                type="button"
                onClick={() => navigator.clipboard.writeText(path)}
                className="shrink-0 rounded border border-border px-2 py-0.5
                           text-text-muted hover:text-text-primary"
                title={`Copy the ${label} path`}
              >
                Copy path
              </button>
            </div>
          ))}
          {openNote && <p className="text-text-muted">{openNote}</p>}
        </div>
      </CardContent>
    </Card>
  );
}
