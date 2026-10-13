---
name: company
description: Full lifecycle workflow for the AI Software Company (Tech Lead, Architect, Engineer, Reviewer/QA, Knowledge Curator). Executes tasks through the 9-step team engineering process with strict proof of completion and memory updates.
version: 1.0.0
requires_agents: tech-lead, architect, engineer, reviewer-qa, knowledge-curator
requires_skills: coordinator-mode, clean-code, code-review-checklist, memory-system, verify-changes
artifact_outputs: task plan, verification evidence, updated project memory
---

# /company — AI Software Company Engineering Workflow

This workflow executes software development requests through the 5 specialized company roles.

## Process Pipeline (9 Steps)

```text
[1. Yêu cầu (Request)]
        │
        ▼
[2. Tiêu chí nghiệm thu (Acceptance Criteria)]  ◄─── (Tech Lead)
        │
        ▼
[3. Chia task & Bản đồ Module]                 ◄─── (Tech Lead + Architect)
        │
        ▼
[4. Triển khai (Implementation)]                ◄─── (Engineer)
        │
        ▼
[5. Đánh giá mã nguồn (Code Review)]           ◄─── (Reviewer/QA)
        │
        ▼
[6. Kiểm thử thực thi (Executable Tests)]       ◄─── (Reviewer/QA)
        │
        ├── [Defects found?] ──► [7. Sửa lỗi (Fix loop - max 2 rounds)]
        │                                  │
        │◄─────────────────────────────────┘
        ▼
[8. Bàn giao & Bằng chứng hoàn thành]          ◄─── (Tech Lead)
        │
        ▼
[9. Cập nhật Bộ nhớ (Memory & Lessons)]        ◄─── (Knowledge Curator)
```

## Mandatory Task Contract

Every subtask created during Step 3 must adhere to this contract:
1. **Task ID & Name**: Human-readable identifier.
2. **Owner**: One of `tech-lead`, `architect`, `engineer`, `reviewer-qa`, `knowledge-curator`.
3. **File Scope**: Explicit list of target file paths (NO modifications allowed outside scope).
4. **Dependencies**: Prerequisite task IDs that must complete first.
5. **Acceptance Criteria**: Verifiable assertions defining success.
6. **Proof of Completion**: Executable command output, test assertion, or clean diff.

## Operating Rules

1. **Selective Activation**: Activate ONLY the roles required for the task. (e.g. documentation tasks do not require QA test runs; architectural inquiries do not require code edits).
2. **Concurrency Safety**: Independent read tasks may run in parallel. Never edit the same file concurrently across tasks.
3. **Evidence-Based Resolution**: When disagreements arise, resolve them using actual source code, official documentation, and test outputs.
4. **Max 2 Fix Loops**: If a task fails QA review twice, stop the loop and re-analyze the root cause or break the task into smaller subtasks.
5. **Memory-First**: Before touching any module, consult `.agents/memory/module-map.md` and `.agents/memory/lessons-learned.md`.
