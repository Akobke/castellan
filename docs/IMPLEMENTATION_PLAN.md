# Implementation plan

| Phase | Content | State |
|---|---|---|
| 1 | Research: Claude terms and CLI, providers, Hermes | done |
| 2 | Database, configuration, logging, provider adapters | done |
| 3 | Orchestrator, delegation, routing, memory, skills, browser, schedule, heartbeat | done |
| 4 | Dashboard | done |
| 5 | Configuration files with validation, versions, hot reload and precedence | done |
| 6 | Access levels, memory and conversation scopes, approvals, provider switching | done |
| 7 | Queue, checkpoints, resume after usage limits | done |
| 8 | Discord workspace: records, projects, threads, status messages, notifications, commands | done with simulated Discord |
| 9 | Installers, updates with rollback, tests on fresh machines | see [PROJECT_STATUS.md](../PROJECT_STATUS.md) |
| 10 | Run with a real Discord server for some weeks and adjust | open, see [NEXT_STEPS.md](../NEXT_STEPS.md) |

After each phase: run the tests, fix what broke, update the documents, commit.
