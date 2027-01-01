// adapters/promptfoo_adapter/shim/haskap_your_files.mjs
// Purpose: The provider a judge's config names (haskap_promptfoo.py judged): it answers with the text of the file the
//   test names by its place in outputs.json, beside which it is put. So what is graded is the file as it is. Given as
//   a variable, as promptfoo's standalone assertions mode gives it, a file whose text is file://x.js or package:x would
//   have promptfoo run that program, and what stands between {{ and }} in one would be filled in or left out.
// Used by: promptfoo, in the entry's jail.

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const texts = JSON.parse(readFileSync(join(import.meta.dirname, 'outputs.json'), 'utf8'));

export default class YourFiles {
  id() {
    return 'your files';
  }

  async callApi(_prompt, context) {
    return { output: texts[Number(context.vars.file)] };
  }
}
