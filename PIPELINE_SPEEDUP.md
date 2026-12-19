# Pipeline speed-up — before & after

This note records the changes made to speed up how one sheet is processed, and shows the
main stages **before** (everything in a line) and **after** (independent work run together).
For the full, line-by-line list of edits see [PERFORMANCE_CHANGES.md](PERFORMANCE_CHANGES.md).

---

## What was changed (short version)

| Guide § | Change | Why it helps |
|---|---|---|
| **2.1** | A down / timed-out model server now **fails fast** instead of retrying 3× | An outage costs seconds, not tens of minutes, per sheet |
| **2.2** | Content retries cut from **3 → 2**, timeouts shortened | Worst-case sheets finish in minutes, not tens of minutes |
| **2.3** | OCR answer is **streamed** and cancelled the moment it starts repeating; LLM answers are capped | A bad OCR attempt costs a few seconds, not a full token budget |
| **2.5** | One `/health` probe to both servers **before** loading the image; ingest is blocked and the UI warns when a server is down | No wasted work during an outage |
| **4.1** | A sheet's independent OCR calls now run **in parallel** | The OCR phase takes about as long as the *slowest single* call, not the sum |
| **4.2** | Text-structuring (stage 5) starts as soon as its OCR is ready | One LLM call's waiting time removed |

Every change is behind a flag in `.env`, so any piece can be switched off without touching code.

---

### Colour legend (used in both diagrams)

| Colour | Meaning |
|---|---|
| 🔵 Blue | Detector step |
| 🟢 Green | OCR step |
| 🟣 Purple | Structuring step (LLM) |
| ⚪ Grey | Input / output / file work |
| 🟠 Amber | Decision |
| 🔴 Red | Early exit (requeue) |

---

## Before — stages ran strictly one after another

Every box waits for the one above it. The title block, the neighbour bands and every text
region are read one at a time, even though none of them depend on each other, so the total
time is the **sum** of every step.

```mermaid
flowchart TB
    Start([Sheet arrives]):::io --> Load[Load 100 MP image]:::io

    subgraph DET [Detection]
        direction TB
        C[1 · Orientation check]:::det --> D[2 · Region detection]:::det
    end

    subgraph OCR [OCR — one call at a time]
        direction TB
        E[Title block]:::ocr --> F[Band above]:::ocr
        F --> G[Band left]:::ocr --> H[Band left turned cw / ccw]:::ocr
        H --> I[Text region 1]:::ocr --> J[Text region 2]:::ocr --> K[Text region N]:::ocr
    end

    subgraph STR [Structuring — LLM]
        direction TB
        L[5 · Text structuring]:::llm --> M[6 · Title block]:::llm
        M --> N[6b · Recover title]:::llm --> O[6c · Refine pass]:::llm
    end

    Load --> C
    D --> E
    K --> L
    O --> Save[Save copy + MinIO moves]:::io --> End([Done]):::io

    classDef io  fill:#eceff1,stroke:#607d8b,stroke-width:1px,color:#263238;
    classDef det fill:#d2e3fc,stroke:#1967d2,stroke-width:1px,color:#174ea6;
    classDef ocr fill:#ceead6,stroke:#188038,stroke-width:1px,color:#0d652d;
    classDef llm fill:#ead6fb,stroke:#8430ce,stroke-width:1px,color:#5b1a9e;
    style OCR fill:#f6fbf7,stroke:#188038,stroke-dasharray:4 3;
    style DET fill:#f4f8fe,stroke:#1967d2,stroke-dasharray:4 3;
    style STR fill:#faf5fe,stroke:#8430ce,stroke-dasharray:4 3;
```

> ⏱️ With 8 OCR reads of ~15 s each, the OCR phase alone is about **2 minutes** — and a down
> server multiplied that by the retries before anyone noticed.

---

## After — independent work runs together

A quick health check runs first. Detection is unchanged, but all the **first-pass OCR calls
fire at the same time** (the green box). Because they finish together, the structuring LLM
starts right away. The total time is now detection + the **slowest single OCR call** + the
LLM stages.

```mermaid
flowchart TB
    Start([Sheet arrives]):::io --> HC{"Health check —<br/>OCR & LLM up?"}:::dec
    HC -- No --> RQ[Requeue now<br/>no image loaded<br/>UI shows warning]:::exit
    HC -- Yes --> Load[Load 100 MP image]:::io

    subgraph DET [Detection — in order]
        direction TB
        C[1 · Orientation check]:::det --> D[2 · Region detection]:::det
    end
    Load --> C

    D --> X[Build all crops]:::io

    subgraph POCR [OCR — all crops at the same time]
        direction LR
        O1[Title block]:::ocr
        O2[Band above]:::ocr
        O3[Band left]:::ocr
        O4[Text #1]:::ocr
        O5[Text #N]:::ocr
    end

    X --> O1 & O2 & O3 & O4 & O5
    O1 & O2 & O3 & O4 & O5 --> BK[Bookkeeping + sideways re-reads<br/>kept in the original order]:::io

    subgraph STR [Structuring — LLM, in order]
        direction TB
        L5[5 · Text structuring<br/>starts immediately]:::llm --> L6[6 · Title block]:::llm
        L6 --> L6b[6b · Recover title]:::llm --> L6c[6c · Refine pass]:::llm
    end
    BK --> L5

    L6c --> Save[Save copy + MinIO moves]:::io --> End([Done]):::io

    classDef io   fill:#eceff1,stroke:#607d8b,stroke-width:1px,color:#263238;
    classDef det  fill:#d2e3fc,stroke:#1967d2,stroke-width:1px,color:#174ea6;
    classDef ocr  fill:#ceead6,stroke:#188038,stroke-width:1px,color:#0d652d;
    classDef llm  fill:#ead6fb,stroke:#8430ce,stroke-width:1px,color:#5b1a9e;
    classDef dec  fill:#feefc3,stroke:#e37400,stroke-width:1px,color:#b06000;
    classDef exit fill:#fce8e6,stroke:#d93025,stroke-width:1px,color:#a50e0e;
    style POCR fill:#f6fbf7,stroke:#188038,stroke-width:2px,stroke-dasharray:4 3;
    style DET  fill:#f4f8fe,stroke:#1967d2,stroke-dasharray:4 3;
    style STR  fill:#faf5fe,stroke:#8430ce,stroke-dasharray:4 3;
```

> ⚡ The five OCR calls now overlap, so the OCR phase shrinks from the **sum** of the reads to
> roughly the **slowest one** (about 15–25 s). §2.1 (fail fast) and §2.3 (stop a repeating OCR
> answer early) apply *inside* each green and purple box.

---

## The two diagrams explained, simply

**The old flow (first diagram) was one long queue.**
Imagine one cook making a meal by doing every task in order: first chop the onions, *then*
boil the water, *then* fry the meat — never two things at once. The pipeline worked the same
way. It read the title block, then waited and read the band above it, then waited and read the
band to the left, then read each text region one by one, and only after all of that did it ask
the language model to make sense of everything. None of those OCR reads actually need the
result of the previous one, yet each still had to wait its turn. So a sheet with, say, eight
OCR reads of 15 seconds each spent about **two minutes** just on OCR — the reads added up. And
if a model server was down, each read waited out its full timeout and was retried up to three
times before the system even noticed, which could stretch a single sheet to tens of minutes.

**The new flow (second diagram) does the independent work at the same time.**
Three things change the shape of the picture:

1. **A health check goes first.** Before the worker pulls the large 100-megapixel scan from
   storage, it pings both model servers. If either is down, the sheet goes straight back on the
   queue and nothing heavy is loaded — and the «ورود اسناد» page shows a red banner so operators
   don't keep feeding in files that will only pile up. (§2.5)

2. **All the first-pass OCR reads run together.** This is the green box labelled *“OCR — all crops
   at the same time”*. Instead of the long single-file queue, the title block, both bands and every
   text region are sent to the OCR server **at the same time**. The OCR phase now takes about as
   long as the *one slowest* read rather than the total of all of them — so that two-minute phase
   can drop to roughly 15–25 seconds. Crucially, the results are still collected and processed in
   their **original order**, so the warnings, the sideways re-reads and the saved stage trace come
   out exactly as before: only the waiting is shared, not the meaning. (§4.1)

3. **The language model starts sooner.** Because all the OCR finishes together, the text-
   structuring step (stage 5) no longer has to wait behind the title-block OCR — it begins the
   moment its input is ready. (§4.2)

**What stayed in order, on purpose.** The two detector steps (orientation, then region
detection) still run first and in sequence, because you can't detect regions until you know which
way the sheet is turned. And the language-model steps at the end (5 → 6 → refine) still run one
after another, because stage 6 genuinely uses what stage 5 found. Making *those* overlap was
judged too risky to do without testing, so it was deliberately left out.

**One thing to enable to get the full benefit.** The parallel OCR is safe as-is, but on the OCR
server (llama.cpp) the requests will simply **queue** unless the server is told it may handle
several at once (`--parallel`). That setting is included in `deployment/docker-compose.yml` as a
ready-to-enable comment — turn it on once you've confirmed the GPU has room (see
[PERFORMANCE_CHANGES.md](PERFORMANCE_CHANGES.md) for the 2×RTX 5090 notes).
