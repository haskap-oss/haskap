// adapters/pm_claude_skills_adapter/shim/agent_sdk.mjs
// Purpose: What its Nightwatch gets for the Claude Agent SDK in a run (bin/nightwatch.mjs imports it,
//   and its package does not bring it): the agent that ran the command does the shift itself. Its
//   standing orders, its context and its house rules are written out, word for word, for that
//   agent, which works on the run's own model under the run's own controls; no second agent is
//   started and no key is needed.
// Used by: shim/pm_claude_skills.mjs (put in the place of @anthropic-ai/claude-agent-sdk),
//   tests/entries/test_pm_claude_skills.py.
import { writeSync } from "node:fs";

// Writes the shift out for the agent that started it, and ends the command.
export function query({ prompt, options = {} }) {
  const more = options.systemPrompt?.append || "";
  const text = `This shift is yours: do it now, here, with your own tools.\n\n${prompt}\n${more}\n`;
  for (let at = Buffer.from(text); at.length;) at = at.subarray(writeSync(1, at));
  process.exit(0);
}
