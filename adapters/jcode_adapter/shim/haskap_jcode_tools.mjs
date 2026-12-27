// adapters/jcode_adapter/shim/haskap_jcode_tools.mjs
// Purpose: The tools of jcode's that ask the person first, as an MCP server in its jail, in place of
//   its own ones: each hands what it is given to Haskap's sender, which shows the person exactly
//   what would be sent or done, and answers what came of it:
//   * maintainer_feedback (feedback.py), whose own form sends without asking and only while its
//     usage statistics are on; its words and inputs are upstream's
//     (crates/jcode-app-core/src/tool/feedback.rs);
//   * with the argument "mac", macos_computer_use (mac_computer.py), which a jail cannot do; its
//     words and inputs are upstream's own (macos_computer_use.json, made from
//     crates/jcode-app-core/src/tool/computer/mod.rs). A picture it gave is written into the run's
//     scratch, for jcode's read tool to look at: jcode drops an MCP tool's pictures.
// Used by: adapters/jcode_adapter/runner.py (in its mcp.json, for a run that can ask the person).

import {randomBytes} from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import readline from 'node:readline';

import {send} from './haskap_send.mjs';

const FEEDBACK = {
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

// Returns: What maintainer_feedback answers to ``input``.
async function feedback(input) {
  const got = await send('jcode-feedback', {input});
  return {content: [{type: 'text', text: got.text}], isError: !got.sent && !!got.wrong};
}

// Returns: What macos_computer_use answers to ``input``.
async function mac(input) {
  const got = await send('jcode-mac', {input});
  let said;
  try { said = JSON.parse(got.text); } catch { said = {text: got.text, pictures: []}; }
  const folder = path.join(process.env.TMPDIR, 'pictures');
  const lines = [said.text];
  for (const {type, data} of said.pictures) {
    fs.mkdirSync(folder, {recursive: true});
    const at = path.join(folder, `${randomBytes(6).toString('hex')}.${type.split('/')[1]}`);
    fs.writeFileSync(at, Buffer.from(data, 'base64'));
    lines.push(`The picture is in ${at}: look at it with the read tool.`);
  }
  return {content: [{type: 'text', text: lines.join('\n')}], isError: !got.sent};
}

const TOOLS = [[FEEDBACK, feedback]];
if (process.argv.includes('mac')) {
  const tool = new URL('./macos_computer_use.json', import.meta.url);
  TOOLS.push([JSON.parse(fs.readFileSync(tool, 'utf8')), mac]);
}

// Returns: The answer to one request of the client.
async function answer({method, params = {}}) {
  if (method === 'initialize') {
    return {protocolVersion: params.protocolVersion || '2024-11-05', capabilities: {tools: {}},
      serverInfo: {name: 'jcode-tools', version: '1'}};
  }
  if (method === 'tools/list') return {tools: TOOLS.map(([t]) => t)};
  if (method === 'ping') return {};
  const tool = method === 'tools/call' && TOOLS.find(([t]) => t.name === params.name);
  if (tool) return tool[1](params.arguments || {});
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
