<!-- adapters/burp_suite_adapter/brief.md
Purpose: What Burp Suite's host is told before the task: the Burp Suite and Java this sandbox
  gives it, the person's licence, and how the burpsuite-project-parser skill runs here.
  {install} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Burp Suite here

The burpsuite-project-parser skill is offered to you. **Burp Suite 2026.11.2** is installed with
its own Java 25; the skill's wrapper finds them by `BURP_JAVA` and `BURP_JAR`, which are set.
Burp runs on the person's own licence and the parser extension they added; the person was asked
before this run whether their plan covers the work.

1. **Use the skill's wrapper** on each project file the task names, with the flags it needs.
2. **Check its exit code**: empty output is not a clean result. If Burp reports no licence, or
   the extension is missing (Burp starts and drops the query), stop and say so in your report:
   the person adds them in Burp Suite from this entry's page. Do not try to activate it yourself.
3. **Write what you found** to `{outputs}/burp-findings.md`: each finding with the request or
   issue it came from.

Do not send requests to any target, and do not change the project files.

## The task
