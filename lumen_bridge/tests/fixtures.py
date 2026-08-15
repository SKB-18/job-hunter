"""A known-good content object, plus helpers to break it one rule at a time."""
from __future__ import annotations

import copy

JOB = {
    "title": "Software Engineer, Machine Learning Platform, New Grad",
    "company": "Testcorp",
    "location": "United States (Remote)",
    "url": "https://example.com/job/1",
    # Long enough to clear cfg.MIN_SCOREABLE_DESCRIPTION. The old fixture was
    # 194 characters, which the scoreable-description guard now rejects outright
    # - correctly, since a posting that short carries no requirements to hold a
    # resume against. A fixture below the floor tests a path production refuses
    # to take, so it is written at a realistic length instead.
    # First line kept SHORT on purpose: test_revise_reuses_the_original_job_
    # description asserts that splitlines()[0] survives into the YAML header,
    # and a header comment cannot carry a full wrapped paragraph.
    "description": (
        "Build and maintain core infrastructure powering the ML platform.\n\n"
        "You will work alongside research and product teams to turn "
        "prototypes into systems that run reliably at scale, owning the "
        "reliability and performance of the pipelines you build.\n\n"
        "Responsibilities:\n"
        "- Design and operate distributed training and inference pipelines.\n"
        "- Improve throughput and tail latency of model serving endpoints.\n"
        "- Build tooling and observability for dataset and model versioning.\n"
        "- Partner with researchers to productionise experimental models.\n\n"
        "Required qualifications:\n"
        "- Graduating in 2026 with a degree in Computer Science or related.\n"
        "- Strong programming ability in Python, Go or C++.\n"
        "- Solid grounding in distributed systems and data structures.\n\n"
        "Preferred qualifications:\n"
        "- Experience with PyTorch, Kubernetes, Docker or AWS.\n"
        "- Performance profiling and GPU optimisation experience.\n"
        "- Exposure to CI/CD and infrastructure-as-code practices."
    ),
}


def _exp(company, position, bullets):
    return {"company": company, "position": position, "highlights": bullets}


VALID_CONTENT = {
    "summary": (
        "Engineer focused on **ML infrastructure** and **GPU model serving**, with "
        "hands-on **PyTorch** and **Triton** kernel work, **LLM inference-serving** "
        "systems, and distributed-systems fundamentals in **Go**, **Python**, and "
        "**C++**. Profiles compute-bound and bandwidth-bound regions, with M.S. "
        "Computer Science coursework in distributed systems and algorithms "
        "(**GPA 4.0**, graduating December 2026)."
    ),
    "education_highlights": {},
    "skills": [
        {"label": "ML Infrastructure and GPU Serving",
         "details": "**PyTorch**, **Triton**, **CUDA**, GPU kernel optimization, quantization"},
        {"label": "Distributed Systems and Backend",
         "details": "**Go**, **Python**, **C++**, **FastAPI**, **Celery**, **Redis**, **PostgreSQL**, **JWT**, **OpenAPI**, RESTful/gRPC patterns, request scheduling, continuous batching"},
        {"label": "Cloud and Infrastructure",
         "details": "**AWS** (**S3**), **Terraform**, **Docker**, **Prometheus**, **Grafana**, infrastructure-as-code"},
        {"label": "Performance Engineering",
         "details": "Kernel profiling with **Nsight**, benchmarking, latency and throughput tuning"},
        {"label": "Testing and Tooling",
         "details": "**Git**, **GitHub Actions CI/CD**, **pytest**, **JUnit**, **PySpark**, **Apache Airflow**, regression gates"},
        {"label": "AI Tooling",
         "details": "**Claude Code**, **Cursor**, structured code review and debugging"},
        {"label": "Certifications",
         "details": "AWS Certified Cloud Practitioner; Microsoft Certified: Azure "
                    "Fundamentals (AZ-900); Anthropic Claude certifications; "
                    "Java Masterclass (REST APIs)"},
    ],
    "experience": [
        _exp("Example University", "Research Assistant", [
            "Building a **Python**/**SQL** automated data-profiling and EDA framework for clinical datasets, covering schema inference, missingness, duplicate, and outlier detection across columns in **AWS S3**.",
            "Implementing a configurable data-quality rule engine over typed **schema** constraints (required-field thresholds, identifier uniqueness) that catches seeded issues at about **90%** detection recall.",
            "Adding dataset-version comparison and drift detection against prior approved **partition**s, cutting repetitive manual EDA time by about **50-60%** on 100k-row datasets processed in under **5 minutes**.",
            "Prototyping an **LLM**-assisted **RAG** summary layer over profiling reports with cached **embedding** indexes, cutting analyst review time on weekly governance reports by about **40%**.",
        ]),
        _exp("Pennsylvania State University", "Research Assistant - Applied ML", [
            "Developed **Python** data pipelines with **pandas**, **NumPy**, and typed **schema** validation that converted raw experimental records into reproducible feature tables.",
            "Trained models with stratified cross-validation; held-out **ROC-AUC improved from 0.76 to 0.81** after leakage fixes and feature cleanup across the corpus.",
            "Parallelized feature transforms with an **8-worker** process pool, cutting full-corpus reprocessing from about **2.5 hours to 40 minutes** on the same hardware.",
            "Pinned seeds, dataset hashes, and **pytest** fixtures, reproducing **30/30** sampled runs while reducing failed overnight jobs from about **8 per week to 1-2**.",
        ]),
        _exp("DISH Network Technologies", "Software Engineer - Backend and Performance", [
            "Developed **Java/Spring Boot REST APIs** with **MySQL** and **DynamoDB** persistence for payment and eligibility workflows serving **7M+ users** at **99.9% uptime**.",
            "Profiled APM histograms and **SQL EXPLAIN** plans, reducing targeted p95 latency from about **210ms to 170ms** and raising sustained throughput by **14%** through index tuning.",
            "Isolated thread-pool saturation, **timeout** cascades, and downstream **throttle** regressions with structured logs and correlation IDs, cutting median restore time from **25 to 10 minutes**.",
            "Added **JUnit** integration tests and **OpenAPI** contract gates for duplicate requests and partial failures, catching **6 breaking changes** before they reached production.",
        ]),
        _exp("Perspect AI", "Software Engineering Intern - Performance Instrumentation", [
            "Instrumented **SQL**-backed funnel events and compared p50/p95 step timings, keeping staging and production KPI parity within **1% relative error** across releases.",
            "Profiled browser traces, removed duplicate requests, and memoized derived state, improving median workflow responsiveness by about **20%** in the assessment UI.",
            "Added **Jest** unit tests and **idempotent**-retry API contract fixtures for session and double-submit races, catching **14 regressions** before acceptance testing.",
            "Translated nine ambiguous product cases into REST **schemas**, event states, and **SQL** telemetry checks before any implementation work started.",
        ]),
    ],
    "projects": [
        {"name": "Healthonyx",
         "start_date": "2026-01", "end_date": "2026-04", "kind": "core",
         "location": "Graduate project | Go, PostgreSQL, Python, Docker, JWT, OpenAPI",
         "highlights": [
             "**Healthonyx** is a **PostgreSQL**-backed healthcare application where patients and care teams manage appointments, documents, prescriptions, messages, and ML-assisted search.",
             "Implemented Go REST APIs, **JWT**/RBAC authorization, WebSocket notifications, and transactional scheduling with **migration**-checked PostgreSQL **schemas**.",
             "Added Python **embedding** and retrieval jobs with versioned **indexes** and authorization-aware filters, reaching **0.86 F1** on held-out provider queries.",
             "Reduced p95 search latency from about **180ms to 95ms** through batched retrieval, **indexed** metadata filters, and bounded result hydration.",
             "Gated **Docker** releases with **health check** probes, request validation, **OpenAPI** contract fixtures, and concurrency tests for duplicate booking attempts.",
             "Instrumented request-level **APM** histograms and structured audit logs across the appointment and prescription paths, cutting mean incident triage time by about **40%**.",
         ]},
        {"name": "Causica",
         "start_date": "2025-12", "end_date": "2026-06", "kind": "core",
         "location": "Graduate capstone | Python, FastAPI, PostgreSQL, Celery, Redis, pytest",
         "highlights": [
             "**Causica** is a Python/FastAPI experiment platform where users upload data, enqueue **estimator** runs, inspect diagnostics, and compare versioned analyses.",
             "Implemented **11 estimators**, **Celery**/**Redis** workers, PostgreSQL run history, and cached artifacts, reducing repeat-analysis runtime by about **28%**.",
             "Added **schema** validation, **bootstrap** intervals, sensitivity analysis, and failed-job summaries so invalid inputs failed before worker execution.",
             "Maintained **pytest** coverage across API, **queue**, **estimator**, **timeout**, poison-message, and worker-failure paths in **Docker** CI.",
             "Optimized async task orchestration; after a connection-**pool** fix the API held **1,050 req/s** at **200 concurrent users** with **p95 332ms** and zero errors.",
             "Versioned every analysis against an immutable dataset **hash** and **estimator** config, making runs reproducible and cutting duplicate **queue** submissions by about **22%**.",
         ]},
        {"name": "TritonKernels",
         "start_date": "2025-11", "end_date": "2026-01", "kind": "aligned",
         "location": "Graduate systems project | Triton, CUDA, PyTorch, Python, C++, Nsight, pytest",
         "highlights": [
             "**TritonKernels** implements fused **GEMM**, **attention**, and quantized elementwise **kernels** in **Triton** with **PyTorch** custom-operator bindings, benchmarked against naive baselines.",
             "Wrote block-tiled **Triton** **kernels** with configurable tile size, warp count, and **shared memory** staging; swept **240** configurations, reducing **kernel** latency by **34%**.",
             "Implemented **INT8** and **FP16** **quantized** **GEMM** **kernels** with per-channel scaling; inference matched FP32 accuracy within **0.4%** while cutting **kernel** time by **41%**.",
             "Profiled **kernels** with **Nsight** **occupancy** and memory-throughput counters, tuning **shared memory** bank conflicts and coalesced access patterns.",
             "Added **pytest** numerical-correctness tests against **PyTorch** reference ops for edge shapes and misaligned **tensors** so unsafe **kernel** variants failed **CI** before merge.",
             "Mapped compute-bound versus memory-bound **kernel** regimes across sequence lengths into a reusable performance-modeling reference on the **GPU**.",
         ]},
        {"name": "InferSim",
         "start_date": "2025-06", "end_date": "2025-10", "kind": "aligned",
         "location": "Graduate research project | Python, PyTorch, C++, continuous batching, pytest, benchmarking",
         "highlights": [
             "**InferSim** simulates an **LLM** inference serving loop with continuous batching, paged **KV-cache** allocation, and request scheduling to study throughput and latency tradeoffs.",
             "Implemented paged **KV-cache** memory blocks with reference counting and eviction so concurrent requests shared prefix caches without fragmentation.",
             "Modeled continuous batching with dynamic request admission; swept batch sizes from **1 to 64**, reducing **p95** time-to-first-token by **29%** at a fixed **GPU**-memory budget.",
             "Benchmarked scheduling policies against **240** synthetic request traces, tracking throughput, **queue** delay, and memory-pressure eviction rate.",
             "Localized a **KV-cache** fragmentation defect with per-block allocation traces, reducing median simulated memory waste from about **18% to 6%**.",
             "Gated changes on throughput regression, **p95** latency, and memory-budget violations through **pytest**-driven **CI** automation.",
         ]},
        {"name": "PipelineForge",
         "start_date": "2025-03", "end_date": "2025-07", "kind": "aligned",
         "location": "Graduate systems project | Python, PySpark, Apache Airflow, Terraform, AWS, Docker",
         "highlights": [
             "**PipelineForge** is an end-to-end batch data pipeline with **schema**-enforced ingestion that transforms feeds with **PySpark** and loads curated tables into a warehouse.",
             "Provisioned **AWS** **S3** buckets, warehouse clusters, and IAM roles with **Terraform** modules, versioning infrastructure changes alongside application code.",
             "Orchestrated ingestion, transform, and load stages with **Airflow** DAGs, adding retry and **backoff** policies plus freshness checks so stale feeds failed loudly.",
             "Wrote **PySpark** transformations with **partition**ed reads, **schema** enforcement, and star-schema modeling; processed a **2M-row** dataset in under **4 minutes**.",
             "Added **schema**-drift detection and null-rate thresholds on load, catching **23** malformed batches during a seeded fault-injection test run.",
             "Tuned Spark shuffle **partition**ing and broadcast-join thresholds, cutting end-to-end batch runtime by **35%** on the same load-test corpus.",
         ]},
        {"name": "ClusterWatch",
         "start_date": "2024-09", "end_date": "2024-12", "kind": "aligned",
         "location": "Graduate systems project | Go, Python, Prometheus, Grafana, Docker",
         "highlights": [
             "**ClusterWatch** is a Go/Python observability platform that ingests **schema**-validated metrics from a simulated cluster, detects anomalies, and automates fault-response actions.",
             "Built a Go metrics-collection agent exporting **Prometheus**-compatible time series from **20 simulated nodes**, aggregating **CPU**, memory, and request-latency percentiles.",
             "Implemented anomaly-detection rules in Python using rolling z-score and sustained **p99** breach detection that flagged **14 injected failure scenarios** at **93%** accuracy.",
             "Implemented Python remediation scripts triggered via **idempotent** **retry** logic, cutting simulated incident resolution time from **12 minutes to 3 minutes**.",
             "Wrote **pytest** fixtures simulating **clock skew**, metric-ingestion gaps, and duplicate alerts, catching **7** alert-storm regressions before deployment.",
             "Deployed agents and remediation scripts behind **Docker** **health check** probes so a crashed detection node failed over without losing in-flight ingestion.",
         ]},
    ],
    "achievements": [
        "GPU Kernel Optimization: Wrote Triton and CUDA kernels for GEMM and attention, reducing latency by 34% and quantized kernel time by 41% while matching FP32 accuracy within 0.4%.",
        "LLM Serving Systems: Built an LLM inference simulator with paged KV-cache allocation and continuous batching, reducing p95 time-to-first-token by 29%.",
        "Production Reliability: Applied structured profiling, deterministic tests, and CI controls while developing REST APIs on paths serving 7M+ users at 99.9% uptime.",
    ],
}


def content(**overrides) -> dict:
    """A deep copy of the valid content, with top-level keys overridden."""
    c = copy.deepcopy(VALID_CONTENT)
    c.update(overrides)
    return c


def mutate(fn) -> dict:
    """A deep copy of the valid content, mutated in place by `fn`."""
    c = copy.deepcopy(VALID_CONTENT)
    fn(c)
    return c
