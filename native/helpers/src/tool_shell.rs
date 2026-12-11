// native/helpers/src/tool_shell.rs
// Purpose: adapters/_shared/injail/tool_shell.py, step for step: from os.environ, the variables
//   HASKAP_CLIENT_ONLY names left out (and that list itself), each HASKAP_TOOL__<name> given as
//   <name>, the command put in a Landlock domain of its own (confine.rs: HASKAP_CONFINED its
//   ABI, 0 where the kernel cannot, a refused ruleset said on stderr), then become: one
//   argument a bash -c line, several starting with an option bash's own, none bash itself,
//   otherwise a program found on the (new) PATH as the original's _which finds it.
// Used by: main.rs, for `haskap-helper <injail>/tool_shell.py ARGS...` (Claude Code's
//   CLAUDE_CODE_SHELL_PREFIX, goose's GOOSE_SHELL, the tool shell wrappers).

use crate::confine;
use crate::pyenv::PyEnv;
use crate::process;
use crate::pystr::{self, S};

// An ordered dict of str to str, as dict(os.environ) is.
pub struct Env(pub Vec<(S, S)>);

impl Env {
    // Returns: os.environ as a dict of Python str.
    pub fn of(env: &PyEnv) -> Env {
        Env(env.environ.iter().map(|(k, v)| (pystr::decode_surrogateescape(k),
                                              pystr::decode_surrogateescape(v))).collect())
    }

    // Returns: d.pop(``k``, None).
    pub fn pop(&mut self, k: &[u32]) -> Option<S> {
        let i = self.0.iter().position(|(x, _)| x == k)?;
        Some(self.0.remove(i).1)
    }

    // d[``k``] = ``v`` (in place when there, else last).
    pub fn set(&mut self, k: S, v: S) {
        match self.0.iter_mut().find(|(x, _)| *x == k) {
            Some(e) => e.1 = v,
            None => self.0.push((k, v)),
        }
    }

    // Returns: d.get(``k``).
    pub fn get(&self, k: &[u32]) -> Option<&S> {
        self.0.iter().find(|(x, _)| x == k).map(|(_, v)| v)
    }
}

// Returns: ``name`` found on ``env``'s PATH (the original's _which: ``name`` itself when not
//   found, so exec says why).
fn which(name: &[u32], env: &Env) -> S {
    let path = env.get(&pystr::s("PATH")).cloned().unwrap_or_else(|| pystr::s("/usr/bin:/bin"));
    for d in path.split(|&c| c == 0x3A) {
        let mut p = d.to_vec();
        if !p.is_empty() && p.last() != Some(&0x2F) {
            p.push(0x2F);
        }
        if name.first() == Some(&0x2F) {
            p = name.to_vec();
        } else {
            p.extend_from_slice(name);
        }
        if process::isfile(&p) && process::executable(&p) {
            return p;
        }
    }
    name.to_vec()
}

// Returns: The exit status when it cannot become the command (the uncaught exception's 1).
pub fn run(env: &PyEnv, argv: &[S]) -> i32 {
    let mut e = Env::of(env);
    let hidden = e.pop(&pystr::s("HASKAP_CLIENT_ONLY")).unwrap_or_default();
    for name in hidden.split(|&c| c == 0x2C) {
        let name = pystr::strip(name);
        if !name.is_empty() {
            e.pop(&name);
        }
    }
    let prefix = pystr::s("HASKAP_TOOL__");
    let routes: Vec<S> = e.0.iter().filter(|(k, _)| k.starts_with(&prefix)).map(|(k, _)| k.clone())
        .collect();
    for k in routes {
        let name = k[prefix.len()..].to_vec();
        // (A key an earlier route's name already replaced is popped as Python pops it.)
        let value = match e.pop(&k) {
            Some(v) => v,
            None => {
                process::die(env, &crate::pyerr::PyErr::new("KeyError", &{
                    let mut r = S::new();
                    pystr::repr(&k, &mut r);
                    String::from_utf8_lossy(&pystr::encode_stream(&r, "backslashreplace"))
                        .into_owned()
                }));
            }
        };
        if !name.is_empty() {
            e.set(name, value);
        }
    }
    let cmd: Vec<S> = if argv.is_empty() {
        vec![pystr::s("/bin/bash")]
    } else if argv.len() == 1 {
        vec![pystr::s("/bin/bash"), pystr::s("-c"), argv[0].clone()]
    } else if argv[0].first() == Some(&0x2D) {
        let mut c = vec![pystr::s("/bin/bash")];
        c.extend(argv.iter().cloned());
        c
    } else {
        argv.to_vec()
    };
    let abi = match confine::restrict() {
        Ok(v) => v,
        Err(err) => {
            env.write_stderr(&pystr::s(&format!("tool_shell: not confined ({})\n", err.message)));
            0
        }
    };
    e.set(pystr::s("HASKAP_CONFINED"), pystr::s(&abi.to_string()));
    let target = if cmd[0].first() == Some(&0x2F) { cmd[0].clone() } else { which(&cmd[0], &e) };
    let err = process::execve(&target, &cmd, &e.0);
    process::die(env, &err)
}
