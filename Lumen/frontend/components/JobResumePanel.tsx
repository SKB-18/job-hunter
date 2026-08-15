"use client";

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { splitAnswerBlocks } from "@/lib/answers";
import {
  askAboutResume,
  awaitResumeTask,
  getResumeDetail,
  getReviewPacket,
  resumeYamlUrl,
  reviseResume,
  type MatchAssessment,
  type ResumeTask,
} from "@/lib/api";
import { Copy, Check, Loader2, RefreshCw, ClipboardCopy, FileCode2 } from "lucide-react";

/** The resume behind a job card: its match, the recruiter-assessment box that
 *  revises it, and the application-question panel.
 *
 *  All three already existed on the Resumes page; this shows the same things
 *  where the jobs are listed, so a posting can be worked without leaving the
 *  board. It calls the same endpoints and imports the same answer parser rather
 *  than reimplementing any of it - two copies of the Q:/A: parser would drift
 *  the moment the prompt's formatting changed.
 *
 *  Loads on FIRST EXPAND, never on render: the board draws up to 3,000 cards,
 *  and fetching a resume detail for each one would be thousands of requests for
 *  panels nobody opened.
 */
export default function JobResumePanel({ slug }: { slug: string }) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [matchScore, setMatchScore] = useState<number | null>(null);
  // Read-only: the pros and gaps the last build recorded. Shown so they can be
  // carried out to another model along with the YAML - that model plays the
  // senior recruiter and returns the improvements pasted back in below.
  const [stored, setStored] = useState<MatchAssessment | null>(null);
  const [proseCopied, setProseCopied] = useState(false);

  // What gets PASTED IN to revise the resume. Called "Improvements" in the UI:
  // the user does not write the recruiter assessment, an external model does.
  const [assessment, setAssessment] = useState("");
  const [running, setRunning] = useState(false);
  const [task, setTask] = useState<ResumeTask | null>(null);
  const [packetCopied, setPacketCopied] = useState(false);

  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [copied, setCopied] = useState<number | null>(null);

  // Derived, not state: recomputing from `answer` cannot drift out of sync with
  // it the way a second useState would. Same reasoning as the Resumes page.
  const answerBlocks = answer ? splitAnswerBlocks(answer) : [];

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      try {
        const detail = await getResumeDetail(slug);
        if (cancelled) return;
        setMatchScore(detail.match_score ?? null);
        setStored(detail.assessment ?? null);
        setError(null);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load the resume");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [slug]);

  const ask = useCallback(async () => {
    if (!question.trim()) return;
    setAsking(true);
    try {
      const res = await askAboutResume(slug, question);
      setAnswer(res.answer);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to answer");
    } finally {
      setAsking(false);
    }
  }, [slug, question]);

  async function copy(text: string, index: number) {
    await navigator.clipboard.writeText(text);
    setCopied(index);
    setTimeout(() => setCopied(null), 1500);
  }

  /** The markdown to hand to Claude Code when writing the assessment. */
  async function copyPacket() {
    try {
      const { markdown } = await getReviewPacket(slug);
      await navigator.clipboard.writeText(markdown);
      setPacketCopied(true);
      setTimeout(() => setPacketCopied(false), 1500);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to build the review packet");
    }
  }

  /** Revise the resume against a pasted assessment, then show the new match. */
  async function applyAssessment() {
    if (!assessment.trim()) return;
    setRunning(true);
    setError(null);
    setTask(null);
    try {
      const { task_id } = await reviseResume(slug, assessment);
      const finished = await awaitResumeTask(task_id, setTask);
      setTask(finished);
      if (finished.state === "failed") {
        setError(finished.error || "The revision failed.");
      } else {
        setAssessment("");
        const detail = await getResumeDetail(slug);
        setMatchScore(detail.match_score ?? null);
        setStored(detail.assessment ?? null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setRunning(false);
    }
  }

  return (
    <div className="mt-4 border-t border-border pt-4">
      {loading && (
        <p className="flex items-center gap-2 text-xs text-text-muted">
          <Loader2 className="h-3 w-3 animate-spin" /> Loading resume…
        </p>
      )}

      {error && <p className="text-xs text-red-500">{error}</p>}

      {!loading && matchScore != null && (
        <div className="flex flex-wrap items-baseline gap-2">
          <span className="text-lg font-semibold text-text-primary">
            {Math.round(matchScore)}%
          </span>
          <span className="text-xs text-text-muted">match to this posting</span>

          {/* The resume source, beside the PDF button on the card above. An
              external model reasoning about this resume needs the YAML, not a
              rendered page. */}
          <a
            href={resumeYamlUrl(slug)}
            target="_blank"
            rel="noreferrer"
            className="ml-auto"
            title="Open the resume YAML source"
          >
            <Button variant="ghost" className="h-6 text-[11px]">
              <FileCode2 className="mr-1 h-3 w-3" /> YAML
            </Button>
          </a>
        </div>
      )}

      {/* Pros and gaps from the last build, and a one-click copy of both.
          This is the material handed to another model - prompted to act as a
          senior recruiter - whose reply comes back into Improvements below. */}
      {!loading && stored && (
        <div className="mt-3 space-y-2">
          {stored.strengths?.length > 0 && (
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-wide text-emerald-600 dark:text-emerald-400">
                Pros
              </p>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {stored.strengths.map((s, i) => (
                  <li key={i} className="text-xs text-text-secondary">{s}</li>
                ))}
              </ul>
            </div>
          )}

          {stored.gaps?.length > 0 && (
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-wide text-amber-600 dark:text-amber-400">
                Gaps
              </p>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {stored.gaps.map((g, i) => (
                  <li key={i} className="text-xs text-text-secondary">
                    <span className="text-text-primary">{g.gap}</span>
                    {g.fix && <span className="text-text-muted"> — {g.fix}</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {(stored.strengths?.length > 0 || stored.gaps?.length > 0) && (
            <Button
              variant="ghost"
              className="h-6 text-[11px]"
              onClick={() => {
                const text = [
                  `Match: ${Math.round(matchScore ?? stored.overall_match)}%`,
                  stored.strengths?.length
                    ? `\nPros:\n${stored.strengths.map((s) => `- ${s}`).join("\n")}`
                    : "",
                  stored.gaps?.length
                    ? `\nGaps:\n${stored.gaps
                        .map((g) => `- ${g.gap}${g.fix ? ` (fix: ${g.fix})` : ""}`)
                        .join("\n")}`
                    : "",
                ].join("\n");
                void navigator.clipboard.writeText(text).then(() => {
                  setProseCopied(true);
                  setTimeout(() => setProseCopied(false), 1500);
                });
              }}
            >
              {proseCopied ? (
                <><Check className="mr-1 h-3 w-3 text-emerald-500" /> Copied</>
              ) : (
                <><Copy className="mr-1 h-3 w-3" /> Copy pros &amp; gaps</>
              )}
            </Button>
          )}
        </div>
      )}

      {/* "Improvements", not "recruiter assessment" - the user does not write
          this, an external model does. Same endpoint and task polling as the
          Resumes page. */}
      {!loading && (
        <div className="mt-3 space-y-2 rounded-xl bg-slate-50/70 p-3 dark:bg-slate-800/30">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-semibold text-text-secondary">
              Improvements
            </span>
            <Button variant="ghost" className="h-6 text-[11px]" onClick={() => void copyPacket()}>
              {packetCopied ? (
                <><Check className="mr-1 h-3 w-3 text-emerald-500" /> Copied</>
              ) : (
                <><ClipboardCopy className="mr-1 h-3 w-3" /> Copy review packet</>
              )}
            </Button>
          </div>

          <Textarea
            placeholder="Paste the improvements here — what to fix, what is missing…"
            value={assessment}
            onChange={(e) => setAssessment(e.target.value)}
            className="min-h-[120px] font-mono text-xs"
            disabled={running}
          />
          <Button
            variant="primary"
            className="text-xs"
            onClick={() => void applyAssessment()}
            disabled={running || !assessment.trim()}
          >
            {running ? (
              <><Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> Revising…</>
            ) : (
              <><RefreshCw className="mr-1.5 h-3.5 w-3.5" /> Apply Improvements &amp; Rebuild</>
            )}
          </Button>
          {/* The task carries a log, not a single message - show its last line
              so a multi-minute rebuild reports what it is doing. */}
          {task?.log?.length ? (
            <p className="text-[11px] text-text-muted">
              {task.log[task.log.length - 1]}
            </p>
          ) : null}
        </div>
      )}

      {/* Application questions - same endpoint and parser as the Resumes page. */}
      <div className="mt-4">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-text-muted">
          Application questions
        </p>
        {/* A TEXTAREA, not a single-line input.
            Forms ask several questions at once and the answers come back as a
            Q:/A: transcript that splitAnswerBlocks separates into one card per
            question. A single-line input cannot hold a multi-question paste
            with newlines, so the whole split path was unreachable. */}
        <Textarea
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Paste one or more questions, one per line…"
          className="mt-1.5 min-h-[70px] text-xs"
          disabled={asking}
        />
        <Button
          onClick={() => void ask()}
          disabled={asking || !question.trim()}
          className="mt-1.5 text-xs"
        >
          {asking ? (
            <><Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> Answering…</>
          ) : (
            "Ask"
          )}
        </Button>

        {answerBlocks.length > 0 ? (
          <div className="mt-2 space-y-2">
            {answerBlocks.map((b, i) => (
              <div key={i} className="rounded-md border border-border p-2">
                <p className="text-xs font-medium text-text-primary">{b.q}</p>
                <p className="mt-1 whitespace-pre-wrap text-xs text-text-secondary">{b.a}</p>
                <Button
                  variant="ghost"
                  size="sm"
                  className="mt-1 h-6 text-[11px]"
                  onClick={() => void copy(b.a, i)}
                >
                  {copied === i ? (
                    <><Check className="mr-1 h-3 w-3" /> Copied</>
                  ) : (
                    <><Copy className="mr-1 h-3 w-3" /> Copy</>
                  )}
                </Button>
              </div>
            ))}
          </div>
        ) : (
          answer && (
            <div className="mt-2 rounded-md border border-border p-2">
              <p className="whitespace-pre-wrap text-xs text-text-secondary">{answer}</p>
              <Button
                variant="ghost"
                size="sm"
                className="mt-1 h-6 text-[11px]"
                onClick={() => void copy(answer, -1)}
              >
                {copied === -1 ? (
                  <><Check className="mr-1 h-3 w-3" /> Copied</>
                ) : (
                  <><Copy className="mr-1 h-3 w-3" /> Copy</>
                )}
              </Button>
            </div>
          )
        )}
      </div>
    </div>
  );
}
