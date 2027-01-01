// adapters/pm_claude_skills_adapter/shim/schedules.mjs
// Purpose: What its CLI schedules with in a run (`nightwatch install`, `subscribe`), in the place of
//   its bin/lib/scheduler.mjs, which writes this computer's crontab (a LaunchAgent on a Mac): the
//   same three functions, on a table in a folder that the project's runs keep, which Haskap reads and
//   whose commands it starts at their times (../schedules.py).
// Used by: shim/pm_claude_skills.mjs (put in the place of ./lib/scheduler.mjs), ../schedules.py
//   (the table), tests/entries/test_pm_claude_skills.py.
import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const HOME = process.env.PM_SKILLS_SCHEDULES || "";
const TABLE = join(HOME, "schedules.json");

// Returns: The table, {name: {cron, cwd, args}}: a cron line's five fields, where it was set, and
//   its CLI's arguments.
function read() {
  try { return JSON.parse(readFileSync(TABLE, "utf8")); } catch { return {}; }
}

function write(table) {
  mkdirSync(HOME, { recursive: true });
  writeFileSync(`${TABLE}.${process.pid}`, JSON.stringify(table, null, 1) + "\n");
  renameSync(`${TABLE}.${process.pid}`, TABLE);
}

// Sets schedule ``name``: ``argv`` is Node, its CLI's file and that CLI's arguments.
// Returns: What its CLI says of it.
export function install(name, argv, { hour = 5, minute = 30, cron = null } = {}) {
  if (!HOME) {
    console.error("Its schedules are kept on the person's own computer: set them in a run there.");
    process.exit(1);
  }
  const line = cron || `${minute} ${hour} * * *`;
  write({ ...read(), [name]: { cron: line, cwd: process.cwd(), args: argv.slice(2).map(String) } });
  console.error("Haskap starts it at its time, on this project, and what it changes waits for the "
    + "person's decision. They see it, and can turn it off, on PM Claude Skills' Setup.");
  return { kind: "Haskap", path: TABLE,
    when: cron || `daily ${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}` };
}

// Takes schedule ``name`` away. Returns: Whether there was one.
export function uninstall(name) {
  const { [name]: was, ...rest } = read();
  if (was) write(rest);
  return Boolean(was);
}

// Returns: The names of what is scheduled.
export function list() {
  return Object.keys(read());
}
