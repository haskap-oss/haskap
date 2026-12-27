// harness/platform/shared/sandbox-helpers/src/pretooluse.rs
// Purpose: adapters/_shared/injail/pretooluse_hook.py, step for step: tells the sign-in hold it
//   was answered (when its socket is there), reads the hook's JSON, picks the command a shell,
//   input or code tool would run (HASKAP_SHELL_TOOLS, HASKAP_INPUT_TOOLS, HASKAP_CODE_TOOLS),
//   asks Haskap's safety check (risk.rs), and answers as the original does: exit 0 to let it run
//   (with the steering note as additionalContext JSON under HASKAP_HOOK_NOTES=1), exit 2 with
//   the reason on stderr to block it (Claude Code's JSON "deny" on stdout and exit 0 under
//   HASKAP_HOOK_DENY_JSON=1), exit 2 for whatever cannot be decided, naming the Python
//   exception the original would have met.
// Used by: main.rs, for `haskap-helper <injail>/pretooluse_hook.py [folder]`.

use crate::json::{self, Value};
use crate::pyenv::{self, PyEnv};
use crate::pyerr::{PyErr, PyResult};
use crate::pystr::{self, S};
use crate::{risk, sock};

// Returns: Where the jail has Haskap's sign-in socket (HASKAP_SIGNIN_SOCKET, else
//   /run/haskap-signin.sock).
fn signin_socket(env: &PyEnv) -> S {
    match env.get_s("HASKAP_SIGNIN_SOCKET") {
        Some(v) if !v.is_empty() => v,
        _ => pystr::s("/run/haskap-signin.sock"),
    }
}

// Tells the sign-in hold it was answered: '{"op": "answered"}' and one byte back, 2 s for each
// step, every failure ignored (the original's _answered).
fn answered(path: &[u8]) {
    if let Ok(s) = sock::connect(path, 2.0) {
        if s.sendall(b"{\"op\": \"answered\"}\n").is_ok() {
            let _ = s.recv(1);
        }
    }
}

// Returns: The command line a code tool's call is shown as (the original's _shown).
fn shown(spec: &Value, tool_input: &Value) -> PyResult<S> {
    let (arg, language) = match spec {
        Value::Str(_) => (spec.clone(), Value::Str(pystr::s("python"))),
        _ => (json::index(spec, &Value::Str(pystr::s("arg")))?,
              json::index(spec, &Value::Str(pystr::s("language")))?),
    };
    let javascript = matches!(&language, Value::Str(l) if *l == pystr::s("javascript"));
    if javascript {
        let name = json::or(&json::get(spec, &Value::Str(pystr::s("file")))?,
                            &Value::Str(S::new())).clone();
        if let Value::Str(file) = json::get(tool_input, &name)? {
            if !file.is_empty() {
                let mut out = pystr::s("node -- ");
                out.extend(pystr::shlex_quote(&file));
                return Ok(out);
            }
        }
    }
    let code = json::get(tool_input, &arg)?;
    let text = match &code {
        Value::Str(t) => t.clone(),
        _ => json::dumps(&code, false)?,
    };
    if matches!(&language, Value::Str(l) if *l == pystr::s("gdscript")) {
        let mut out = pystr::s("godot --headless --script /dev/stdin <<'GDSCRIPT'\n");
        out.extend(text);
        pystr::push(&mut out, "\nGDSCRIPT");
        return Ok(out);
    }
    let mut out = pystr::s(if javascript { "node -e " } else { "python3 -c " });
    out.extend(pystr::shlex_quote(if matches!(code, Value::Null) { &[] } else { &text }));
    Ok(out)
}

// What the try block of the original's main ends with.
enum Decided {
    // return 0 at once (not a command Haskap checks, or an op that runs no code).
    Pass,
    // return _refuse(why).
    Refuse(S),
    // The check's answer: (allowed, reason, note).
    Asked(risk::Answer),
}

// Returns: The value of environment variable ``name`` parsed as JSON (``default`` when unset or
//   empty).
fn env_json(env: &PyEnv, name: &str, default: &str) -> PyResult<Value> {
    let raw = env.get_s(name).filter(|v| !v.is_empty()).unwrap_or_else(|| pystr::s(default));
    json::loads(&raw)
}

// Returns: The original's try block, run to its end or to the exception it raises.
fn decide(env: &PyEnv) -> PyResult<Decided> {
    let input = pyenv::stdin_text(env)?;
    let event = json::loads(if input.is_empty() { &[0x7B, 0x7D] } else { &input })?;
    let tool = Value::Str(json::str_of(json::or(&json::get_s(&event, "tool_name")?,
                                                &Value::Str(S::new())))?);
    let code_tools = env_json(env, "HASKAP_CODE_TOOLS", "{}")?;
    let shell_tools = env_json(env, "HASKAP_SHELL_TOOLS", "[\"Bash\"]")?;
    let input_tools = env_json(env, "HASKAP_INPUT_TOOLS", "{}")?;
    let empty = Value::Obj(Vec::new());
    let mut command: Value;
    if json::contains(&code_tools, &tool)? {
        let spec = json::index(&code_tools, &tool)?;
        let ti = json::get_s(&event, "tool_input")?;
        let tool_input = json::or(&ti, &empty).clone();
        if matches!(spec, Value::Obj(_))
            && json::contains(&spec, &Value::Str(pystr::s("ops")))? {
            let op = json::get_s(&tool_input, "op")?;
            let ops = json::index(&spec, &Value::Str(pystr::s("ops")))?;
            if !json::contains(&ops, &op)? {
                let Value::Str(name) = &tool else { unreachable!() };
                let mut why = pystr::s("Haskap offers ");
                why.extend(name);
                pystr::push(&mut why, " only for ");
                why.extend(json::join(", ", &ops)?);
                pystr::push(&mut why, ", not ");
                why.extend(json::repr(&op)?);
                pystr::push(&mut why, "; not run.");
                return Ok(Decided::Refuse(why));
            }
            if !json::contains(&spec, &Value::Str(pystr::s("arg")))? {
                return Ok(Decided::Pass);
            }
        }
        command = Value::Str(shown(&spec, &tool_input)?);
    } else if json::contains(&input_tools, &tool)? {
        let ti = json::get_s(&event, "tool_input")?;
        // (``.get`` is looked up before its argument is evaluated.)
        let obj = json::or(&ti, &empty);
        json::has_get(obj)?;
        command = json::get(obj, &json::index(&input_tools, &tool)?)?;
        if matches!(&command, Value::Null) || matches!(&command, Value::Str(t) if t.is_empty()) {
            return Ok(Decided::Pass);
        }
    } else if !json::contains(&shell_tools, &tool)? {
        return Ok(Decided::Pass);
    } else {
        let ti = json::get_s(&event, "tool_input")?;
        command = json::get_s(json::or(&ti, &empty), "command")?;
    }
    if let Value::Arr(items) = &command {
        let mut joined = S::new();
        for (n, c) in items.iter().enumerate() {
            if n > 0 {
                joined.push(0x20);
            }
            joined.extend(json::str_of(c)?);
        }
        command = Value::Str(joined);
    }
    let cwd = json::get_s(&event, "cwd")?;
    let wd = if json::truthy(&cwd) { cwd } else { json::get_s(&event, "working_dir")? };
    let where_ = json::str_of(json::or(&wd, &Value::Str(S::new())))?;
    let line = json::str_of(json::or(&command, &Value::Str(S::new())))?;
    let notes = env.get("HASKAP_HOOK_NOTES") == Some(b"1");
    Ok(Decided::Asked(risk::ask(env, &line, &where_, notes, risk::TIMEOUT)?))
}

// Refuses the call with ``why`` as the host shows a hook's reason. Returns: the exit code.
fn refuse(env: &PyEnv, why: &[u32]) -> i32 {
    if env.get("HASKAP_HOOK_DENY_JSON") == Some(b"1") {
        let out = Value::Obj(vec![(pystr::s("hookSpecificOutput"), Value::Obj(vec![
            (pystr::s("hookEventName"), Value::Str(pystr::s("PreToolUse"))),
            (pystr::s("permissionDecision"), Value::Str(pystr::s("deny"))),
            (pystr::s("permissionDecisionReason"), Value::Str(why.to_vec()))]))]);
        let mut text = json::dumps(&out, true).unwrap_or_default();
        text.push(0x0A);
        env.stdout_s(&text);
        return 0;
    }
    let mut text = why.to_vec();
    text.push(0x0A);
    env.print_err(&text);
    2
}

// Returns: The hook's exit code, its output written (see the header).
pub fn run(env: &PyEnv) -> i32 {
    let sock = signin_socket(env);
    if let Ok(path) = pystr::encode_surrogateescape(&sock) {
        use std::os::unix::ffi::OsStrExt;
        if !path.contains(&0) && std::fs::metadata(std::ffi::OsStr::from_bytes(&path)).is_ok() {
            answered(&path);
        }
    }
    match decide(env) {
        Ok(Decided::Pass) => 0,
        Ok(Decided::Refuse(why)) => refuse(env, &why),
        Ok(Decided::Asked((true, _, note))) => {
            if !note.is_empty() {
                let out = Value::Obj(vec![(pystr::s("hookSpecificOutput"), Value::Obj(vec![
                    (pystr::s("hookEventName"), Value::Str(pystr::s("PreToolUse"))),
                    (pystr::s("additionalContext"), Value::Str(note))]))]);
                let mut text = json::dumps(&out, true).unwrap_or_default();
                text.push(0x0A);
                env.stdout_s(&text);
            }
            0
        }
        Ok(Decided::Asked((false, reason, _))) => {
            let mut why = pystr::s("Haskap's safety check did not allow this command: ");
            why.extend(reason);
            refuse(env, &why)
        }
        Err(e) => {
            could_not_decide(env, &e);
            2
        }
    }
}

// Says on stderr that the check could not decide, naming exception ``e``.
pub fn could_not_decide(env: &PyEnv, e: &PyErr) {
    env.print_err(&pystr::s(&format!(
        "Haskap's safety check could not decide ({}); not run.\n", e.name)));
}
