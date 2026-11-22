# harness/local_llm/route.py
# Purpose: Answers Settings' requests about local models Haskap runs (GET /api/local-models/status, POST /api/local-models): what the card shows (opted in or not and what local models cost, the runtimes with whether each suits this computer, the chosen runtime's models with whether each fits, the downloads, the server's state in words) and the person's actions (opt in or out, which way, Install, Download, Cancel, Use this runtime, pick a model, Remove, Delete).
# Used by: harness.ui.server (after the Host check, the same-site rule and the owner's session,
#   like every other write), tests/local_llm/.
#
# POST bodies: {"op": "opt_in"} ("Yes, I want to use local models"), {"op": "opt_out"} (local
# models off: the server stops; nothing is deleted), {"op": "way", "way": "haskap" | "own"},
# {"op": "install", "runtime"}, {"op": "download", "runtime", "model"}, {"op": "cancel"},
# {"op": "dismiss"}, {"op": "use_runtime", "runtime"} (only an installed one), {"op": "pick",
# "model"} (only a downloaded model of the runtime in use), {"op": "remove_runtime", "runtime"}
# (its models go with it), {"op": "delete", "runtime", "model"} (not the one picked). There is
# no Start: Haskap starts the server when a request needs it (harness.local_llm.server).

from __future__ import annotations

from harness.local_llm import catalogue, hardware, install, server, settings

# What the card says before the person opts in: what local models are, and what they cost.
ABOUT = ("A local model runs on this computer instead of a provider's servers: nothing you send "
         "it leaves this computer, and nothing is billed.")
COSTS = ("It costs disk space (from about 1 GB to over 20 GB for each model), memory while it "
         "runs (from about 2 GB to over 20 GB), and it is slower than a cloud model, "
         "especially without a strong graphics card.")
SERVER_WORDS = ("Haskap starts the model when a request needs it, on this computer only, and "
                "stops it after {idle} minutes without use.")


# Returns: One runtime's line for Settings.
def _runtime_row(r, chosen: str, job: dict, machine) -> dict:
    mine = job if job.get("kind") == "runtime" and job.get("runtime") == r.id else {}
    have = catalogue.runtime_installed(r)
    state = ("installed" if have else "installing" if mine.get("state") == "installing"
             else "failed" if mine.get("state") == "failed" else "not_installed")
    total = int(mine.get("total") or r.download_bytes or 0)
    ok, words = hardware.suits(r, machine)
    return {"id": r.id, "label": r.label, "summary": r.summary, "best_at": r.best_at,
            "version": r.version, "licence": r.licence, "area": r.area,
            "area_words": r.area_words, "source": r.source, "size": r.download_bytes,
            "state": state, "installed": have,
            "percent": (min(100, int(100 * int(mine.get("done") or 0) / total))
                        if total and state == "installing" else 0),
            "cancelling": bool(mine.get("cancelling")),
            "error": str(mine.get("error") or "") if state == "failed" else "",
            "suits": ok, "suits_words": words, "chosen": r.id == chosen and have,
            "goes_with": install.goes_with(r.id) if have else []}


# Returns: One model's line for Settings.
def _model_row(m, picked: str, job: dict, machine, running: dict) -> dict:
    mine = job if job.get("kind") == "model" and job.get("runtime") == m.runtime \
        and job.get("model") == m.id else {}
    have = catalogue.model_installed(m)
    state = ("downloaded" if have else "downloading" if mine.get("state") == "installing"
             else "failed" if mine.get("state") == "failed" else "not_downloaded")
    total = int(mine.get("total") or m.size or 0)
    ok, words = hardware.fits(m, machine)
    is_picked = m.id == picked and have
    return {"id": m.id, "label": m.label, "summary": m.summary, "good_at": m.good_at,
            "licence": m.licence, "family": m.family, "source": m.source, "size": m.size,
            "memory_mb": m.memory_mb, "gpu_mb": m.gpu_mb, "context": m.context,
            "native_context": m.native_context, "served": m.served,
            "state": state, "installed": have,
            "percent": (min(100, int(100 * int(mine.get("done") or 0) / total))
                        if total and state == "downloading" else 0),
            "cancelling": bool(mine.get("cancelling")),
            "error": str(mine.get("error") or "") if state == "failed" else "",
            "fits": ok, "fits_words": words, "picked": is_picked,
            "server": running if is_picked else None}


# Returns: (200, what the card shows).
def status() -> tuple[int, dict]:
    doc = settings.load()
    machine = hardware.probe()
    job = install.job()
    runtimes = catalogue.runtimes()
    rt = next((r for r in runtimes if r.id == doc.get("runtime")
               and catalogue.runtime_installed(r)), None)
    running = server.state()
    picked = str(doc.get("model") or "") if rt is not None else ""
    return 200, {
        "pinned": bool(runtimes), "opted_in": settings.opted_in(), "way": settings.way(),
        "about": ABOUT, "costs": COSTS,
        "server_words": SERVER_WORDS.format(idle=int(catalogue.idle_minutes())),
        "machine": {"memory_mb": machine.memory_mb, "memory": hardware.gb(machine.memory_mb),
                    "nvidia": machine.nvidia, "gpu": machine.gpu_name,
                    "gpu_mb": machine.gpu_mb},
        "runtimes": [_runtime_row(r, rt.id if rt else "", job, machine) for r in runtimes],
        "runtime": rt.id if rt else "",
        "models": [_model_row(m, picked, job, machine, running) for m in (rt.models if rt else ())],
        "model": picked if rt is not None and rt.model(picked) is not None
        and catalogue.model_installed(rt.model(picked)) else "",
        "server": running, "job": job}


# Returns: (200, {"ok": True, "said": words, ...status}) after doing op, or (400 or 409,
#   {"error": words}) when it cannot be done.
def answer(body: dict) -> tuple[int, dict]:
    op = str((body or {}).get("op") or "")
    rid = str(body.get("runtime") or "")
    mid = str(body.get("model") or "")
    try:
        said = _act(op, rid, mid, body)
    except ValueError as exc:
        return 409, {"error": str(exc)}
    except KeyError:
        return 400, {"error": f"unknown request {op!r}"}
    code, out = status()
    return code, {"ok": True, "said": said, **out}


# Does op. Returns: What to say. Errors: ValueError (409) or KeyError (400).
def _act(op: str, rid: str, mid: str, body: dict) -> str:
    if op == "opt_in":
        settings.save(opted_in=True, way=settings.load().get("way") or "haskap")
        return "Local models are on. Pick a runtime for Haskap to install."
    if op == "opt_out":
        server.stop()
        settings.save(opted_in=False)
        return "Local models are off. What was downloaded stays until you remove it."
    if not settings.opted_in() and op not in ("way",):
        raise ValueError("Say yes to local models first.")
    if op == "way":
        way = str(body.get("way") or "")
        if way not in settings.WAYS:
            raise ValueError("Choose Haskap runs it for you, or Your own server.")
        if way == "haskap" and not settings.opted_in():
            raise ValueError("Say yes to local models first.")
        settings.save(way=way)
        if way == "own":
            server.stop()
        return ("Haskap runs the local model for you." if way == "haskap"
                else "The Local model connection uses your own server.")
    if op == "install":
        st = install.start(rid)
        return f"{st.get('label')} is downloading."
    if op == "download":
        st = install.start(rid, mid)
        return f"{st.get('label')} is downloading."
    if op == "cancel":
        st = install.cancel()
        return f"Cancelling {st.get('label')}."
    if op == "dismiss":
        install.dismiss()
        return ""
    if op == "use_runtime":
        r = catalogue.runtime(rid)
        if r is None or not catalogue.runtime_installed(r):
            raise ValueError("Install that runtime first, then use it.")
        doc = settings.load()
        keep = doc.get("model") if doc.get("runtime") == rid else None
        if keep is None:
            keep = next((m.id for m in r.models if catalogue.model_installed(m)), None)
        if doc.get("runtime") != rid:
            server.stop()
        settings.save(runtime=rid, model=keep)
        return f"Haskap uses {r.label}."
    if op == "pick":
        doc = settings.load()
        r = catalogue.runtime(str(doc.get("runtime") or ""))
        m = r.model(mid) if r is not None else None
        if m is None:
            raise ValueError("That model is not one of the runtime in use.")
        if not catalogue.model_installed(m):
            if install.job().get("model") == mid and install.job().get("state") == "installing":
                raise ValueError(f"{m.label} is still downloading; pick it once it is downloaded.")
            raise ValueError(f"{m.label} is not downloaded. Download it first, then pick it.")
        if doc.get("model") != mid:
            server.stop()
        settings.save(model=mid)
        return f"{m.label} is the local model now."
    if op == "remove_runtime":
        r = catalogue.runtime(rid)
        label = r.label if r is not None else rid
        gone = install.goes_with(rid)
        install.remove_runtime(rid)
        return (f"{label} is removed" + (f", with {len(gone)} model{'s' if len(gone) != 1 else ''}"
                                         if gone else "") + ".")
    if op == "delete":
        m = catalogue.model(rid, mid)
        install.remove_model(rid, mid)
        return f"{m.label if m else mid} is deleted."
    raise KeyError(op)
