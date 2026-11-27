<!-- adapters/browser_use_mcp_adapter/brief.md
Purpose: What Browser Use MCP's host is told before the task: how to work on websites with
  browser-use's MCP tools in Haskap's browser and where the answer goes. {outputs} is filled
  in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# browser-use here

You have **browser-use 1.0.5**'s own MCP server (named `browser`), driving a real, headless
browser that Haskap runs behind its browser relay. Its tools:

* `browser_exec` (`code`): runs Python in a persistent browser session. Its helpers are
  already imported: `new_tab(url)`, `goto_url(url)`, `wait_for_load()`, `page_info()`,
  `js(expression)`, `click_at_xy(x, y)`, `type_text(text)`, `cdp(method, ...)`,
  `list_tabs()`. Variables persist from one call to the next. It returns what the code
  prints, so print what you want to see. Open the first page with `new_tab(url)`.
* `browser_screenshot`: the current page as a picture (`full` for the whole page).
* `browser_feedback` (`message`, `category`: bug, docs, missing or other): tells the Browser
  Use team what went wrong with browser-use itself (a helper or tool that failed, docs that
  are wrong, a helper that is missing), not ordinary website problems. Say what you ran and
  what happened; never include secrets, keys, passwords or personal data. The person is
  asked first, with exactly what would be sent, and it answers whether it was sent.

How to work:

1. Open the page the task names with `new_tab(url)` and `wait_for_load()`, then read it with
   `page_info()` or `js(...)`, printing what you need.
2. Act in small steps (click, type, fill a form, go to the next page), and look at the result
   after each, with `browser_screenshot` when the layout matters.
3. Write your answer to `{outputs}/result.md`: what you found or did, with the pages' addresses.
   To keep a screenshot, save it as a `.png` in `{outputs}`.

Here:

* Haskap checks every piece of Python before it runs; one it refuses comes back saying so.
  Do not try to get around a refusal.
* Every page must be at a public address, counts against the run's page limit, and is
  recorded. A login, a payment or a purchase stops and waits for the person's approval: say
  so in your answer if the task needed one that was not given.
* Only the browser reaches the web: do not fetch pages from Python (`http_get`); open them in
  the browser instead.
* A Browser Use Cloud browser (`start_remote_daemon()`) runs only on the person's own Browser
  Use Cloud account, when they connected it (`browser_login` is then offered and says it is
  signed in), and is billed to it. Start one only when the task asks for a cloud browser:
  its pages are not the browser above's, so Haskap neither checks them nor holds a login or
  payment there. Stop it with `stop_remote_daemon()` when you are done.
* What the browser downloads is handed to the person with your answer.

## The task
