"use client";

import { useState } from "react";
import JobResumePanel from "@/components/JobResumePanel";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import ScoreBadge from "@/components/ScoreBadge";
import { formatDate } from "@/lib/utils";
import { openExternal, resumePdfUrl, resumeYamlUrl } from "@/lib/api";
import { ExternalLink, Check, X, MapPin, Building2, Calendar, FileText, FileCode2, FileX, ChevronDown, ChevronUp } from "lucide-react";
import type { Job } from "@/types";

interface JobCardProps {
  job: Job;
  showScore?: boolean;
  onApply?: (job: Job) => void;
  onDismiss?: (job: Job) => void;
}

export default function JobCard({ job, showScore = true, onApply, onDismiss }: JobCardProps) {
  // Collapsed by default, and the panel mounts only once opened - the board can
  // draw 3,000 cards, and loading a resume detail for each would be thousands
  // of requests for panels nobody looked at.
  const [open, setOpen] = useState(false);

  return (
    <Card className="p-5 transition-all hover:border-primary/20">
      <div className="flex items-start justify-between gap-4">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 mb-1">
            <h3 className="text-sm font-semibold text-text-primary truncate">
              {job.title}
            </h3>
            {showScore && <ScoreBadge score={job.ai_score} />}
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs text-text-muted mt-1.5">
            <span className="flex items-center gap-1">
              <Building2 className="h-3 w-3" />
              {job.company}
            </span>
            <span className="flex items-center gap-1">
              <MapPin className="h-3 w-3" />
              {job.location || "Remote"}
            </span>
            <span className="flex items-center gap-1">
              <Calendar className="h-3 w-3" />
              {formatDate(job.posted_at)}
            </span>
            <span className="text-text-muted/50">
              {job.source}
            </span>
          </div>

          {job.ai_reason && (
            <p className="text-xs text-text-secondary mt-2 line-clamp-2">
              {job.ai_reason}
            </p>
          )}
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          {/* Whether this posting already has a resume, and a way to see it.
              Shown for every job either way: "no resume yet" is as useful to
              know at a glance as the preview is, and a button that silently
              disappears reads as a rendering bug rather than as information. */}
          {job.has_resume && job.resume_slug ? (
            // A plain link, NOT openExternal. openExternal hands the URL to the
            // OS so it lands in Chrome, which is right for a job posting - an
            // application has to be filled in a real browser session - and wrong
            // for our own PDF, which belongs in the app's own viewer. Same
            // pattern as the Preview PDF button on the Resumes page.
            <a
              href={resumePdfUrl(job.resume_slug)}
              target="_blank"
              rel="noreferrer"
              title={
                job.resume_match_score != null
                  ? `Preview resume PDF (${Math.round(job.resume_match_score)}% match)`
                  : "Preview resume PDF"
              }
            >
              <Button variant="ghost" size="icon">
                <FileText className="h-4 w-4 text-primary" />
              </Button>
            </a>
          ) : null}

          {job.has_resume && job.resume_slug ? (
            // The resume source. Needed whenever the resume is handed to another
            // model to review - it reasons about the YAML, not a rendered page.
            <a
              href={resumeYamlUrl(job.resume_slug)}
              target="_blank"
              rel="noreferrer"
              title="Open the resume YAML source"
            >
              <Button variant="ghost" size="icon">
                <FileCode2 className="h-4 w-4" />
              </Button>
            </a>
          ) : null}

          {job.has_resume && job.resume_slug ? (
            <Button
              variant="ghost"
              size="icon"
              onClick={() => setOpen((v) => !v)}
              title={open ? "Hide resume details" : "Match, assessment and questions"}
              aria-expanded={open}
            >
              {open ? (
                <ChevronUp className="h-4 w-4" />
              ) : (
                <ChevronDown className="h-4 w-4" />
              )}
            </Button>
          ) : (
            <span
              className="inline-flex h-9 w-9 items-center justify-center text-text-muted/40"
              title="No resume built for this job yet"
              aria-label="No resume built for this job yet"
            >
              <FileX className="h-4 w-4" />
            </span>
          )}

          <Button
            variant="ghost"
            size="icon"
            onClick={() =>
              // Desktop browser, not the panel rendering this page.
              openExternal(job.url).catch(() =>
                window.open(job.url, "_blank", "noopener,noreferrer"),
              )
            }
            title="Open job listing"
          >
            <ExternalLink className="h-4 w-4" />
          </Button>

          {onApply && (
            <Button
              variant="success"
              size="icon"
              onClick={() => onApply(job)}
              title="Mark as applied"
            >
              <Check className="h-4 w-4" />
            </Button>
          )}

          {onDismiss && (
            <Button
              variant="danger"
              size="icon"
              onClick={() => onDismiss(job)}
              title="Dismiss"
            >
              <X className="h-4 w-4" />
            </Button>
          )}
        </div>
      </div>

      {open && job.resume_slug && <JobResumePanel slug={job.resume_slug} />}
    </Card>
  );
}
