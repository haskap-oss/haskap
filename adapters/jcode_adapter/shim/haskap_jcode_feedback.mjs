// adapters/jcode_adapter/shim/haskap_jcode_feedback.mjs
// Purpose: jcode's maintainer_feedback tool as an MCP server in its jail, in place of its own one,
//   which sends without asking and only while its usage statistics are on: the same tool (its words
//   and its inputs, crates/jcode-app-core/src/tool/feedback.rs), handing what it is given to Haskap's
//   sender (feedback.py), which shows the person exactly what would be sent and answers whether it
//   was.
// Used by: adapters/jcode_adapter/runner.py (in its mcp.json, for a run that can ask the person).

import process from 'node:process';
import readline from 'node:readline';

import {send} from './haskap_send.mjs';

const TOOL = {
  name: 'maintainer_feedback',
  description: 'Send product feedback to Jcode\'s maintainer. The user is shown exactly what would be '
    + 'sent and decides; the answer says whether it was sent.',
  inputSchema: {
    type: 'object',
    required: ['category', 'origin', 'user_confirmed', 'summary'],
    properties: {
      rating: {type: 'integer', minimum: 1, maximum: 5,
        description: 'Only include a 1-5 Jcode rating explicitly given by the user. Never infer a score.'},
      category: {type: 'string', enum: ['bug', 'praise', 'suggestion', 'usability', 'other'],
        description: 'Kind of feedback.'},
      origin: {type: 'string', enum: ['user', 'agent', 'mixed'],
        description: 'Whether this reflects the user\'s words, the agent\'s observation, or both.'},
      user_confirmed: {type: 'boolean',
        description: 'True only if the user approved sharing user-originated feedback. Agent observations may use false.'},
      summary: {type: 'string', minLength: 1, maxLength: 240,
        description: 'Self-contained maintainer-facing summary. Paraphrase rather than quoting the user.'},
      details: {type: 'string', minLength: 1, maxLength: 1500,
        description: 'Optional reproduction steps or expected versus actual behavior. Never include private data.'},
    },
  },
};

// Returns: The answer to one request of the client.
async function answer({method, params = {}}) {
  if (method === 'initialize') {
    return {protocolVersion: params.protocolVersion || '2024-11-05', capabilities: {tools: {}},
      serverInfo: {name: 'jcode-feedback', version: '1'}};
  }
  if (method === 'tools/list') return {tools: [TOOL]};
  if (method === 'ping') return {};
  if (method === 'tools/call' && params.name === TOOL.name) {
    const got = await send('jcode-feedback', {input: params.arguments || {}});
    return {content: [{type: 'text', text: got.text}], isError: !got.sent && !!got.wrong};
  }
  throw new Error(`no ${method} here`);
}

for await (const line of readline.createInterface({input: process.stdin})) {
  let doc;
  try { doc = JSON.parse(line); } catch { continue; }
  if (doc?.id === undefined) continue;
  const said = {jsonrpc: '2.0', id: doc.id};
  try { said.result = await answer(doc); } catch (e) { said.error = {code: -32601, message: e.message}; }
  process.stdout.write(`${JSON.stringify(said)}\n`);
}
