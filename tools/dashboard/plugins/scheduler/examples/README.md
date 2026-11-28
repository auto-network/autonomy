# Example tasks

`release-manager-weekly.json` is the weekly release manager (auto-ndvx0).
Land it in three steps:

1. The operator signs the job it runs, from the host terminal:
   `graph set add autonomy.job.definition#1 --key autonomy-developer:release-run --from release-run.job-definition.json --org autonomy`
2. Any session saves the task:
   `graph scheduler put release-manager-weekly release-manager-weekly.json`
3. The operator opens `/scheduler#task=release-manager-weekly`, checks the
   host, and presses Enable.

Mondays 16:00 UTC is the release planner's declared default
(graph://e16796cf-d15); the operator changes it by asking any session to
edit the task, then enabling the new version.
