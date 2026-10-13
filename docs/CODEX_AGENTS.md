# Native Codex agents for crypto-scanner

Five existing `/company` responsibilities now have project-native Codex profiles.
They are development agents; they are not processes running inside the trading bot.

| Legacy profile | Native role | Responsibility | Default sandbox |
|---|---|---|---|
| `tech-lead` | `tech_lead` | Acceptance criteria, scoped work packages, integration plan | `read-only` |
| `architect` | `architect` | Dependencies, interfaces, data flow and tradeoffs | `read-only` |
| `engineer` | `engineer` | Implement assigned changes and targeted verification | `workspace-write` |
| `reviewer-qa` | `reviewer_qa` | Independent review and isolated test execution | `workspace-write` |
| `knowledge-curator` | `knowledge_curator` | Verified lessons, decisions and documentation | `workspace-write` |

`.codex/config.toml` enables subagents and limits open subagent threads to three;
the primary coordinator is separate. Models and reasoning settings inherit from
the active Codex configuration. No provider or model alias is copied from
`.agents/company_models.json`. Parent session permission overrides may supersede
the sandbox defaults. File scopes and the review-only/documentation-only duties
are workflow instructions, not operating-system file access controls.

## Activate in your local Codex workspace

1. Save or commit your local work, then fetch the repository updates. If your local
   branch has diverged, merge without discarding your commits:

   ```powershell
   git status
   git fetch origin
   git merge origin/main
   ```

   Resolve any reported conflicts before continuing; do not force-reset your work.
2. Open the repository root in a current Codex CLI or IDE workspace and trust the
   project when prompted. Project config is only loaded for trusted projects.
3. Restart Codex and start a new session so `.codex/agents/`, `AGENTS.md` and the
   skill inventory are refreshed. Use `/skills` or type `$` to select `crypto-company`
   if your interface provides the skill picker.

The files in GitHub register roles for a compatible Codex session in this project.
They do not install account-wide ChatGPT agents, enable capabilities in a host that
does not expose subagents, or alter global `~/.codex/` configuration. Existing
Antigravity role profiles, model settings and `/company` workflow remain available
in their original runtime.

## Invoke the team

Paste this into Codex at the repository root:

```text
$crypto-company Kiểm tra thay đổi mới nhất của bot và sửa các lỗi đã xác nhận.
Dùng tech_lead để lập phạm vi, architect để đọc luồng dữ liệu, engineer để sửa,
reviewer_qa để kiểm chứng độc lập, knowledge_curator để ghi bài học đã xác minh.
Chỉ chạy song song công việc độc lập, không sửa cùng file. Giữ single-entry,
không DCA. Báo những việc đã làm, chưa làm và kết quả kiểm tra; commit/push
trong phạm vi tôi đã cho phép.
```

The skill requests actual native role threads in dependency order. It does not
launch all five at once. A read-only audit normally skips Engineer and Curator;
implementation adds them when needed. Finished threads are closed to free slots.

For one independent role:

```text
Hãy dùng custom agent reviewer_qa kiểm tra diff hiện tại, chạy test liên quan
trên dữ liệu tạm và báo lỗi kèm cách tái hiện. Không sửa mã ứng dụng.
```

`$crypto-company` is a Codex skill invocation; `/company` remains an Antigravity
workflow rather than a newly registered Codex slash command. Imported domain
skills remain selectable individually from `.agents/skills/`.

## Validation and first-run smoke check

From the repository root with Python 3.11+:

```bash
python .agents/scripts/check_codex_agents.py
python -m unittest discover -s .agents/scripts/tests -v
python .agents/scripts/generate_manifest.py --check
python .agents/scripts/dependency_graph.py --check
python .agents/scripts/validate_kit.py
```

The offline checker parses TOML, detects missing/duplicate role identities,
invalid required fields and concurrency settings, and missing workflow files. CI runs it
on Python 3.13 alongside the toolkit checks. This validates the committed files;
it cannot prove that a particular installed Codex version has loaded them.

For the first native runtime check, request `tech_lead` to read the README and
return a short plan without edits. Confirm Codex opens a separate thread with the
requested role, then close it. Next invoke `$crypto-company` for a read-only audit.
If custom roles are unavailable, check the Codex version, project trust and fresh
session first. Report the host limitation rather than claiming the team ran.

Official references:

- [Codex subagents and custom role TOML](https://learn.chatgpt.com/docs/agent-configuration/subagents)
- [Project AGENTS.md instructions](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
- [Codex skill discovery and invocation](https://learn.chatgpt.com/docs/build-skills)
