# tests/entries/test_pack_checkout.py
# Purpose: Checks a skill pack's checkout kept across its runs (manifest pack.checkout,
#   harness.entries.packs.prepare_checkout, broker _checkout_mounts) on godogen's own manifest
#   (godogen_assets' tools, an optional data set the person says yes to before it is fetched,
#   since it has no licence) with a stand-in installation and set: no checkout while the set is
#   not here; the copy of the set's folder in Haskap's data, writable, what a tool wrote there
#   kept until the set changes, an empty folder at each part's .venv; the sets laid out in it
#   where its setup.sh downloads them (pack.checkout data: Blender at deps/blender,
#   Make-It-Animatable's weights in its folder), over the copy's own file, removed when the set
#   is gone; its Hub cache of the optional sets that are Hub
#   snapshots and are here (refs/main, or the tag a tool loads it by: SOMA-X's v0.3.3;
#   snapshots/<commit>/<file> linked to the set's file), none for a set not fetched; the broker binding the copy read-write and an installed part's
#   environment read-only at its .venv, naming the copy (GODOGEN_ASSETS), its bin/ first on
#   PATH and the Hub cache offline, and naming nothing when no part is installed (a computer
#   without an NVIDIA GPU), and no part bound through a link. The manifest refuses a checkout variable of Haskap's own and a hub
#   that is not <org>/<repo>@<commit>. Its parts' builds: kimodo-viser's web client built before
#   its wheel (--npm), and mesh's Eigen submodules from GitHub's archives of their commits. On
#   Windows (harness.runtime.anchored's Windows form): the same copy kept until its set changes,
#   a set's folder laid out as a junction and a set's file (and a Hub snapshot's) as a copy, and
#   the junctions, hard links and symbolic links a jail plants in it never followed, each
#   removed itself.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, packs, registry

ADAPTER = Path(__file__).resolve().parents[2] / "adapters" / "godogen_adapter"
REV = "d26bb61231c349cf6b7896fa83353113880e1ba3"


@pytest.fixture
def godogen(tmp_path, monkeypatch):
    if sys.platform == "win32":
        # (Its links are symbolic links in these; Windows' own cases, with junctions and
        # copies, use godogen_anywhere below.)
        pytest.skip("these check the checkout's symbolic links and the Linux broker's binds")
    return _stand_in(tmp_path, monkeypatch)


# Godogen with a stand-in installation and godogen_assets here, on any system.
@pytest.fixture
def godogen_anywhere(tmp_path, monkeypatch):
    return _stand_in(tmp_path, monkeypatch)


# Returns: (godogen's entry, its stand-in installation, {set: its stand-in folder}), godogen_assets
#   laid out as its optional data set is once fetched, Haskap's data in ``tmp_path``.
def _stand_in(tmp_path, monkeypatch):
    from harness import paths

    root = tmp_path / "install"
    root.mkdir()
    # godogen_assets, as its optional data set lays it out once fetched.
    ga = tmp_path / "store" / "godogen-assets"
    (ga / "godogen_assets" / "bin").mkdir(parents=True)
    (ga / "godogen_assets" / "bin" / "qwen-image").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    (ga / "godogen_assets" / "image").mkdir()
    (ga / "godogen_assets" / "image" / "cli.py").write_text("print('cli')\n", encoding="utf-8")
    (ga / "godogen_assets" / "image" / "cli.py").chmod(0o444)
    (ga / "godogen_assets" / "rig" / "Make-It-Animatable" / "data").mkdir(parents=True)
    (ga / "godogen_assets" / "rig" / "Make-It-Animatable" / "data" / ".gitkeep").write_text("", encoding="utf-8")
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(install, "installed", lambda e: root)
    here = {"godogen-assets": ga}
    monkeypatch.setattr(install, "optional_ready", lambda e, name: here.get(name))
    return registry.load_one("godogen"), root, here


def test_the_checkout_is_a_writable_copy_kept_until_its_set_changes(godogen):
    e, _root, _here = godogen
    where = packs.prepare_checkout(e)
    assert where == packs.checkout_dir(e) and where.name == "godogen_assets"
    assert (where / "image" / "cli.py").read_text(encoding="utf-8") == "print('cli')\n"
    (where / "image" / "cli.py").write_text("tuned by the host\n", encoding="utf-8")
    # Each part's .venv is an empty folder, where the broker binds its environment.
    assert (where / "image" / ".venv").is_dir() and not any((where / "image" / ".venv").iterdir())
    assert (where / "voice" / ".venv").is_dir()
    (where / "image" / "models" / "qwen-image-2.1-int8").mkdir(parents=True)
    packs.prepare_checkout(e)
    assert (where / "image" / "cli.py").read_text(encoding="utf-8") == "tuned by the host\n"
    # The set changed (a new pin): its files are copied again, the cache kept.
    moved = _here["godogen-assets"].rename(_here["godogen-assets"].with_name("ga2"))
    _here["godogen-assets"] = moved
    packs.prepare_checkout(e)
    assert (where / "image" / "cli.py").read_text(encoding="utf-8") == "print('cli')\n"
    assert (where / "image" / "models" / "qwen-image-2.1-int8").is_dir()


def test_its_hub_cache_holds_the_sets_that_are_here(godogen, tmp_path, monkeypatch):
    e, _root, _here = godogen
    ready = tmp_path / "store" / "qwen-image"
    for f in e.manifest.install.optional_data["qwen-image"].files:
        (ready / f.to).parent.mkdir(parents=True, exist_ok=True)
        (ready / f.to).write_text(f.to, encoding="utf-8")
    _here["qwen-image"] = ready
    where = packs.prepare_checkout(e)
    top = where / "hf-hub" / "models--Qwen--Qwen-Image-2.1"
    assert (top / "refs" / "main").read_text(encoding="utf-8") == REV
    link = top / "snapshots" / REV / "transformer" / "config.json"
    assert link.is_symlink() and link.read_text(encoding="utf-8") == "transformer/config.json"
    # Qwen3-TTS was not fetched: nothing of it.
    assert sorted(p.name for p in (where / "hf-hub").iterdir()) == ["models--Qwen--Qwen-Image-2.1"]


# SOMA-X's assets (kimodo.viz's SOMA skin: snapshot_download("nvidia/soma-x",
# revision="v0.3.3")) are laid out under the name SOMA-X loads them by, its refs/v0.3.3 naming
# the tag's commit (hub_ref), as the Hub's download of that revision leaves it; no refs/main.
def test_soma_x_is_in_the_hub_cache_under_its_release_tag(godogen, tmp_path):
    e, _root, here = godogen
    d = e.manifest.install.optional_data["soma-x"]
    ready = tmp_path / "store" / "soma-x"
    for f in d.files:
        (ready / f.to).parent.mkdir(parents=True, exist_ok=True)
        (ready / f.to).write_text(f.to, encoding="utf-8")
    here["soma-x"] = ready
    where = packs.prepare_checkout(e)
    top = where / "hf-hub" / "models--nvidia--soma-x"
    commit = "d281db2d01553f7230c56e764cec00fe27ef23f7"
    assert [p.name for p in (top / "refs").iterdir()] == ["v0.3.3"]
    assert (top / "refs" / "v0.3.3").read_text(encoding="utf-8") == commit
    core = top / "snapshots" / commit / "SOMA_neutral.npz"
    assert core.is_symlink() and core.read_text(encoding="utf-8") == "SOMA_neutral.npz"
    assert (top / "snapshots" / commit / "MHR" / "mhr_model_lod1.pt").is_symlink()
    # A hub_ref is a name of the set's own hub's revision.
    for bad in ({"hub_ref": "../main", "hub": f"a/b@{commit}"}, {"hub_ref": "v1"}):
        with pytest.raises(ValueError):
            manifest.OptionalData(why="w", files=(), **bad)


def test_the_broker_binds_it_with_an_installed_part(godogen):
    e, root, _here = godogen
    where = packs.prepare_checkout(e).resolve()
    (root / "envs" / "assets-image" / "bin").mkdir(parents=True)
    env = {"PATH": "/usr/bin:/bin"}
    mounts = broker._checkout_mounts(e, env)
    assert mounts[0] == ("--bind", str(where), str(where))
    assert ("--ro-bind", str((root / "envs" / "assets-image").resolve()),
            str(where / "image" / ".venv")) in mounts
    # The voice part is not installed: its .venv stays empty.
    assert not any(m[-1] == str(where / "voice" / ".venv") for m in mounts)
    assert env["GODOGEN_ASSETS"] == str(where)
    assert env["PATH"].split(":")[0] == str(where / "bin")
    assert env["HF_HUB_CACHE"] == str(where / "hf-hub") and env["HF_HUB_OFFLINE"] == "1"


def test_without_an_installed_part_the_host_is_told_nothing(godogen):
    e, _root, _here = godogen
    where = packs.prepare_checkout(e).resolve()
    env = {"PATH": "/usr/bin:/bin"}
    assert broker._checkout_mounts(e, env) == [("--bind", str(where), str(where))]
    assert env == {"PATH": "/usr/bin:/bin"}


# A program of another run, at work in the same checkout, puts a link on the way to a part as this run
# starts: it is refused, so bubblewrap makes no folder where the link leads; and once it is made ready
# again the part is bound.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="bubblewrap's mount points")
def test_a_part_reached_through_a_link_is_not_bound(godogen, tmp_path):
    e, root, _here = godogen
    where = packs.prepare_checkout(e).resolve()
    (root / "envs" / "assets-image").mkdir(parents=True)
    (tmp_path / "mine").mkdir()
    (where / "image").rename(where / "aside")
    (where / "image").symlink_to(tmp_path / "mine")
    with pytest.raises(broker.Refused, match=r"changed image/\.venv .*start it again"):
        broker._checkout_mounts(e, {"PATH": "/usr/bin"})
    packs.prepare_checkout(e)
    assert ("--ro-bind", str((root / "envs/assets-image").resolve()), str(where / "image/.venv")) in \
        broker._checkout_mounts(e, {"PATH": "/usr/bin"})
    assert not list((tmp_path / "mine").iterdir())


def test_without_godogen_assets_there_is_no_checkout(godogen):
    e, _root, here = godogen
    del here["godogen-assets"]
    assert packs.checkout_source(e) is None and packs.prepare_checkout(e) is None
    env = {"PATH": "/usr/bin"}
    assert broker._checkout_mounts(e, env) == [] and env == {"PATH": "/usr/bin"}


def test_a_checkout_made_before_its_set_was_removed_gives_nothing(godogen):
    e, root, here = godogen
    packs.prepare_checkout(e)
    (root / "envs" / "assets-rig" / "bin").mkdir(parents=True)
    del here["godogen-assets"]
    env = {"PATH": "/usr/bin"}
    assert broker._checkout_mounts(e, env) == [] and env == {"PATH": "/usr/bin"}


def test_its_sets_are_laid_out_where_its_setup_downloads_them(godogen, tmp_path):
    e, root, here = godogen
    sets = e.manifest.install.optional_data
    for name in ("blender", "make-it-animatable"):
        ready = tmp_path / "store" / name
        for f in sets[name].files:
            p = ready / f.to
            p.parent.mkdir(parents=True, exist_ok=True)
            if f.unpack == "file":
                p.write_text(f.to, encoding="utf-8")
            else:
                p.mkdir()
        here[name] = ready
    where = packs.prepare_checkout(e)
    blender = where / "deps" / "blender"
    assert blender.is_symlink() and blender.resolve() == (tmp_path / "store" / "blender" /
                                                          "blender").resolve()
    mia = where / "rig" / "Make-It-Animatable"
    weights = mia / "output" / "best" / "new" / "bw.pth"
    assert weights.is_symlink() and weights.read_text(encoding="utf-8") == "output/best/new/bw.pth"
    # The set's file replaces the copy's own there, as `hf download --local-dir` does.
    assert (mia / "data" / ".gitkeep").is_symlink()
    (mia / "data" / "Mixamo").mkdir()
    # Lipsync's set is not here: nothing of it. Then Make-It-Animatable's goes: its links too,
    # and what a tool wrote beside them stays.
    assert not (where / "lipsync" / "rhubarb").exists()
    del here["make-it-animatable"]
    packs.prepare_checkout(e)
    assert not weights.is_symlink() and not weights.exists()
    assert (mia / "data" / "Mixamo").is_dir() and blender.is_symlink()
    # The rig part's environment, where bin/mia-rig looks (rig/.conda).
    (root / "envs" / "assets-rig" / "bin").mkdir(parents=True)
    env = {"PATH": "/usr/bin"}
    mounts = broker._checkout_mounts(e, env)
    assert ("--ro-bind", str((root / "envs" / "assets-rig").resolve()),
            str(where.resolve() / "rig" / ".conda")) in mounts
    assert env["GODOGEN_ASSETS"] == str(where.resolve())


# The checkout is bound read-write into the jail and kept across runs: what a tool plants in it
# (a link at the marker, at a pinned file, at a part's .venv, at a data link's folder, a hard
# link) never sends the unjailed host's next prepare_checkout out of it; each planted link is
# removed itself and the layout made again inside the checkout.
def test_links_a_jail_plants_in_the_checkout_are_never_followed(godogen, tmp_path):
    import os

    e, _root, here = godogen
    sets = e.manifest.install.optional_data
    for name in ("blender", "make-it-animatable"):
        ready = tmp_path / "store" / name
        for f in sets[name].files:
            p = ready / f.to
            p.parent.mkdir(parents=True, exist_ok=True)
            if f.unpack == "file":
                p.write_text(f.to, encoding="utf-8")
            else:
                p.mkdir()
        here[name] = ready
    where = packs.prepare_checkout(e)
    home = tmp_path / "home"
    (home / "deps").mkdir(parents=True)
    victims = {n: home / n for n in (".bashrc", ".profile", "venv-file", "deps/blender")}
    for n, p in victims.items():
        p.write_text(f"the person's own {n}\n", encoding="utf-8")
    (home / "elsewhere").mkdir()
    (home / "elsewhere" / ".gitkeep").write_text("keep\n", encoding="utf-8")
    # Inside the jail: links (and a hard link) planted for the host's next run.
    (where / packs.CHECKOUT_MARK).unlink()
    os.symlink(victims[".bashrc"], where / packs.CHECKOUT_MARK)
    (where / "image" / "cli.py").unlink()
    os.symlink(victims[".profile"], where / "image" / "cli.py")
    (where / "bin" / "qwen-image").unlink()
    os.link(victims["venv-file"], where / "bin" / "qwen-image")
    (where / "image" / ".venv").rmdir()
    os.symlink(home / "elsewhere", where / "image" / ".venv")
    # A data link's folder replaced by a link to a folder of the person's.
    os.unlink(where / "deps" / "blender")
    (where / "deps").rmdir()
    os.symlink(home, where / "deps")
    import shutil

    shutil.rmtree(where / "rig" / "Make-It-Animatable" / "data")
    os.symlink(home / "elsewhere", where / "rig" / "Make-It-Animatable" / "data")
    packs.prepare_checkout(e)
    for n, p in victims.items():
        assert not p.is_symlink() and p.read_text(encoding="utf-8") == f"the person's own {n}\n", n
    assert (home / "elsewhere" / ".gitkeep").read_text(encoding="utf-8") == "keep\n"
    assert sorted(x.name for x in (home / "elsewhere").iterdir()) == [".gitkeep"]
    # The checkout is whole again, inside itself.
    assert (where / packs.CHECKOUT_MARK).read_text(encoding="utf-8").strip().endswith("godogen_assets")
    assert not (where / packs.CHECKOUT_MARK).is_symlink()
    assert (where / "image" / "cli.py").read_text(encoding="utf-8") == "print('cli')\n"
    assert (where / "bin" / "qwen-image").stat().st_nlink == 1
    venv = where / "image" / ".venv"
    assert venv.is_dir() and not venv.is_symlink() and not any(venv.iterdir())
    assert not (where / "deps").is_symlink() and (where / "deps" / "blender").is_symlink()
    data = where / "rig" / "Make-It-Animatable" / "data"
    assert not data.is_symlink() and (data / ".gitkeep").is_symlink()
    # The marker alone a link (the copy otherwise current): copied again, nothing written out.
    (where / packs.CHECKOUT_MARK).unlink()
    os.symlink(victims[".bashrc"], where / packs.CHECKOUT_MARK)
    packs.prepare_checkout(e)
    assert victims[".bashrc"].read_text(encoding="utf-8") == "the person's own .bashrc\n"
    # The hub's folder replaced by a link: removed itself, the cache made inside.
    hub = where / "hf-hub"
    shutil.rmtree(hub)
    os.symlink(home / "elsewhere", hub)
    packs.prepare_checkout(e)
    assert hub.is_dir() and not hub.is_symlink()
    assert (home / "elsewhere" / ".gitkeep").read_text(encoding="utf-8") == "keep\n"


def test_a_checkout_not_made_gives_nothing(godogen):
    e, _root, _here = godogen
    env = {"PATH": "/usr/bin"}
    assert broker._checkout_mounts(e, env) == [] and env == {"PATH": "/usr/bin"}


def test_the_manifest_checks_a_checkout_and_a_hub():
    with pytest.raises(ValueError):
        manifest.PackCheckout(name="x", source="x", env="HASKAP_ASSETS")
    with pytest.raises(ValueError):
        manifest.PackCheckout(name="x", source="x", env="PATH")
    with pytest.raises(ValueError):
        manifest.PackCheckout(name="x", source="../x", env="ASSETS")
    with pytest.raises(ValueError):
        manifest.OptionalData(why="w", files=(), hub="Qwen/Qwen-Image-2.1@main")
    assert manifest.OptionalData(why="w", files=(), hub=f"Qwen/Qwen-Image-2.1@{REV}").hub


def test_godogens_parts_wait_for_godogen_assets_with_first_use_weights():
    m = registry.load_one("godogen").manifest
    c = m.pack.checkout
    assert (c.env, c.path, c.hub, c.optional) == ("GODOGEN_ASSETS", ("bin",), "hf-hub",
                                                  "godogen-assets")
    gpu = {"image/.venv": "nvidia", "voice/.venv": "nvidia", "rig/.conda": "",
           "lipsync/.venv": "", "mesh/.conda": "nvidia", "motion/kimenv": "", "sfx/.venv": ""}
    assert set(c.links) == set(gpu)
    for at, env in c.links.items():
        e = m.install.environments[env.removeprefix("envs/")]
        assert e.gpu == gpu[at] and e.with_data == "godogen-assets"
        assert e.platforms == ("linux-x64",)
    # The rig part's PyTorch is the CPU build: bin/mia-rig runs it on the CPU.
    rig = (ADAPTER / "envs" / "assets-rig.lock").read_text(encoding="utf-8")
    assert "torch-2.1.2%2Bcpu" in rig and "pytorch3d-0.7.7%2Bpt2.1.2cpu" in rig
    assert "cu121" not in rig and "nvidia-" not in rig
    for name in ("qwen-image", "qwen-tts-design", "qwen-tts-base"):
        d = m.install.optional_data[name]
        assert d.first_use and d.gpu == "nvidia" and d.hub
    for name in ("blender", "lipsync", "make-it-animatable"):
        d = m.install.optional_data[name]
        assert d.first_use and not d.gpu and name in c.data.values()
    # mesh: TRELLIS.2-4B laid out at mesh/models/TRELLIS.2-4B (gen3d writes its
    # pipeline_local.json beside it), its extras the Hub's cache; its CUDA extensions built on
    # the pinned CUDA 12.4 toolchain; motion's text encoder and Kimodo's weights, GPU sets.
    assert c.data["mesh/models/TRELLIS.2-4B"] == "trellis2"
    from harness.entries import cuda_toolchain

    assert m.install.environments["assets-mesh"].cuda == "12.4" in cuda_toolchain.declared()
    for name in ("trellis2", "dinov3", "birefnet", "trellis-image-large", "llama-3-8b-instruct",
                 "llm2vec-mntp", "llm2vec-supervised", "kimodo-soma-rp"):
        d = m.install.optional_data[name]
        assert d.first_use and d.gpu == "nvidia", name
        assert d.hub or name == "trellis2", name
    for name, licence in (("dinov3", "DINOv3 License"), ("kimodo-soma-rp", "NVIDIA Open Model"),
                          ("llama-3-8b-instruct", "Meta Llama 3 Community License")):
        assert licence in m.install.optional_data[name].terms
    assert "700 million" in m.install.optional_data["llama-3-8b-instruct"].terms
    # godogen_assets' set holds the checkouts its parts' setup.sh make.
    tos = {f.to for f in m.install.optional_data["godogen-assets"].files}
    assert {"godogen_assets/mesh/TRELLIS.2", "godogen_assets/motion/kimodo",
            "godogen_assets/motion/kimodo-practical"} <= tos
    assert "Qwen Research License" in m.install.optional_data["qwen-image"].terms
    # SOMA-X's assets for kimodo.viz (Apache-2.0, 0.87 GB): any computer, the tag its
    # get_assets_dir loads, every file of the tag's commit by its sha256 and size.
    soma = m.install.optional_data["soma-x"]
    assert soma.first_use and not soma.gpu and not soma.terms and not soma.account
    assert soma.hub == "nvidia/soma-x@d281db2d01553f7230c56e764cec00fe27ef23f7"
    assert soma.hub_ref == "v0.3.3" and len(soma.files) == 33
    assert all(f.url.startswith("https://huggingface.co/nvidia/SOMA-X/resolve/d281db2d0155")
               and f.unpack == "file" and f.size for f in soma.files)
    by = {f.to: f for f in soma.files}
    assert by["SOMA_neutral.npz"].sha256 == \
        "5829af4a5333abdba5ad449360b868faacee99d395971e62f35c0e7169432b63"
    assert by["MHR/mhr_model_lod1.pt"].size == 696110248
    from harness.entries import run

    assert sum(f.size for f in soma.files) < run.FIRST_USE_ASK_BYTES


# motion's kimodo-viser has no built web client in its git tree: it is built before its wheel
# (--npm: its own lock's packages by npm ci, `vite build --base ./ --outDir build` offline, as
# viser's _client_autobuild runs it), so kimodo.viz never fetches a Node at run time. mesh's two
# Eigen submodules come from GitHub's archive of the same commit in Eigen's official mirror,
# which was byte for byte GitLab's generated one (the same sha256).
def test_kimodo_visers_web_client_is_built_and_eigen_is_a_stable_archive():
    from harness.entries import py_source_build

    motion = {a.filename: a for a in py_source_build.read_builds(
        ADAPTER / "envs" / "assets-motion.builds")}
    viser = motion["viser-1.0.16.tar.gz"]
    assert viser.url.startswith("https://codeload.github.com/nv-tlabs/kimodo-viser/tar.gz/7c82ad8f")
    assert viser.npm == "src/viser/client" and viser.npm_legacy_peer_deps
    assert viser.npx == ("vite", "build", "--base", "./", "--outDir", "build")
    assert not any(a.npm for n, a in motion.items() if n != "viser-1.0.16.tar.gz")
    assert py_source_build.uses_node(ADAPTER / "envs" / "assets-motion.builds")
    e = registry.load_one("godogen")
    from harness.entries import install as inst

    pin = inst._environments_pin(e)
    assert "node" in pin["assets-motion"]["build_tools"]
    assert "node" not in pin["assets-mesh"]["build_tools"]
    mesh = py_source_build.read_builds(ADAPTER / "envs" / "assets-mesh.builds")
    eigen = {x.to: x for a in mesh for x in a.extras if "eigen" in x.filename}
    assert {to: (x.url.split("#")[0], x.sha256) for to, x in eigen.items()} == {
        "third_party/cubvh/third_party/eigen": (
            ("https://codeload.github.com/eigen-mirror/eigen/tar.gz/"
             "e63d9f6ccb7f6f29f31241b87c542f3f0ab3112b"),
            "4474797c3b711dc23d010c25f6fb448715920ddf2fb6b3d8fff89f2cf4ab4911"),
        "o-voxel/third_party/eigen": (
            ("https://codeload.github.com/eigen-mirror/eigen/tar.gz/"
             "21e4582d1739107337a03460c81412981130373e"),
            "399bbf2c2239b286f21edfebfe1430a689c0995acd32e8017701346f6d35be7a")}
    assert "gitlab.com" not in (ADAPTER / "envs" / "assets-mesh.builds").read_text(encoding="utf-8").split(
        "# Used by:")[1]


# godogen_assets has no licence: nothing of it is in godogen's installation, which installs and
# runs without it; it is an optional data set fetched only once the person says yes to its
# having no licence (its terms, asked with the download on a run's page), with the code its
# rig part's setup fetches, FBX2glTF kept a program.
def test_godogen_assets_is_fetched_only_once_its_having_no_licence_is_accepted():
    m = registry.load_one("godogen").manifest
    pinned = [d.url for ds in m.install.extra.values() for d in ds] + \
        [d.url for d in (*m.install.data, *m.install.release.values())]
    assert not any("godogen_assets" in u for u in pinned)
    d = m.install.optional_data["godogen-assets"]
    assert d.first_use and not d.gpu and d.terms.startswith("no licence")
    assert "permission" in d.terms and "choosealicense.com" in d.terms
    assert d.files[0].url.startswith("https://github.com/htdt/godogen_assets/archive/d637eba8")
    assert d.files[0].to == m.pack.checkout.source
    assert d.programs == ("godogen_assets/rig/Make-It-Animatable/util/FBX2glTF",)
    # Asked whatever its size: it is under terms of its own.
    from harness.entries import run

    assert sum(f.size for f in d.files) < run.FIRST_USE_ASK_BYTES


def test_the_manifest_refuses_a_checkout_or_environment_naming_a_set_it_lacks():
    raw = registry.load_one("godogen").manifest.model_dump()
    bad = {**raw, "pack": {**raw["pack"], "checkout": {**raw["pack"]["checkout"],
                                                       "optional": "nope"}}}
    with pytest.raises(ValueError):
        manifest.EntryManifest.model_validate(bad)
    envs = {**raw["install"]["environments"]}
    envs["assets-rig"] = {**envs["assets-rig"], "with_data": "nope"}
    with pytest.raises(ValueError):
        manifest.EntryManifest.model_validate({**raw, "install": {**raw["install"],
                                                             "environments": envs}})


# Its parts' environments wait for godogen_assets (with_data): none is installed while it is
# not here, on any computer or GPU; once it is, the CPU parts' are installed by the next run.
def test_its_parts_environments_are_installed_once_godogen_assets_is_here(godogen,
                                                                          monkeypatch):
    e, root, here = godogen
    made: list[str] = []
    monkeypatch.setattr(install, "install_gpu_environment",
                        lambda entry, where, name, *_a: made.append(name) or where / name)
    monkeypatch.setattr(install, "nvidia_here", lambda: True)
    assert install.later_environments(e) == ["assets-lipsync", "assets-motion", "assets-rig",
                                             "assets-sfx"]
    del here["godogen-assets"]
    assert install.later_environment(e, root, "assets-rig") is None
    assert install.gpu_environment(e, root, "assets-image") is None and made == []
    here["godogen-assets"] = root
    assert install.later_environment(e, root, "assets-rig") == root / "assets-rig"
    install.gpu_environment(e, root, "assets-image")
    assert made == ["assets-rig", "assets-image"]
    # A run installs the ones not here yet, each an event.
    made.clear()
    events: list[dict] = []
    from harness.entries import run

    run._pack_later_environments(e, events.append)
    assert made == ["assets-lipsync", "assets-motion", "assets-rig", "assets-sfx"]
    assert all(ev["installed"] for ev in events) and len(events) == 4
    made.clear()
    run._pack_later_environments(e, events.append, machine="m1")
    assert made == []


# A run asks about godogen_assets first (its having no licence: whatever its size), at most once
# and without waiting; the sets laid out in its checkout are fetched only once it is here.
# Turned on (in its Setup, or by a yes on a run), the next run fetches it, then Blender and
# lipsync's tools and SOMA-X's assets (under 1 GB: no question); Make-It-Animatable's weights
# (2.4 GB) are asked about in turn; the GPU ones are not for this run.
@pytest.mark.parametrize("on", [True, False])
def test_godogen_assets_is_asked_about_once_before_the_sets_laid_out_in_it(godogen, monkeypatch,
                                                                         tmp_path, on):
    e, _root, here = godogen
    del here["godogen-assets"]
    from harness import paths
    from harness.entries import ask_person, needs, optional_terms, run

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(ask_person, "question_max_s", lambda: 0)
    monkeypatch.setattr(install, "nvidia_here", lambda: False)
    monkeypatch.setattr(needs, "gpu_mode", lambda m: "none")
    fetched: list[str] = []

    def fetch(entry, name, *_a):
        fetched.append(name)
        here[name] = tmp_path / name
        return here[name]

    monkeypatch.setattr(install, "fetch_optional", fetch)
    events: list[dict] = []
    first = tmp_path / "run1"
    run._pack_first_use(e, type("C", (), {"run_dir": str(first)})(), events.append)
    assert fetched == []
    (q,) = {q["id"]: q for q in (*ask_person.pending(first), *ask_person.ended(first))}.values()
    assert "no licence" in q["question"] and "This run goes on without it" in q["question"]
    left = {ev["set"]: ev["reason"] for ev in events}
    assert "asked about on this run's page" in left["godogen-assets"]
    for name in ("blender", "lipsync", "make-it-animatable", "soma-x"):
        assert left[name] == "not fetched: it is for godogen-assets, which is not here"
    if on:
        optional_terms.decide(e, "godogen-assets", "on")
    second = tmp_path / "run2"
    run._pack_first_use(e, type("C", (), {"run_dir": str(second)})(), events.append)
    if on:
        assert fetched == ["godogen-assets", "blender", "lipsync", "soma-x"]
        # (Each question once: its waiting thread, given no time to wait, may move it from
        # pending to ended between the two reads.)
        (q2,) = {q["id"]: q for q in (*ask_person.pending(second),
                                      *ask_person.ended(second))}.values()
        assert "Make-It-Animatable" in q2["question"]
    else:
        # Asked once and not answered: never asked about on a run again.
        assert fetched == [] and not ask_person.pending(second) and not ask_person.ended(second)


# Lays out godogen's Blender and Make-It-Animatable sets (and Qwen-Image's Hub snapshot) in
#   ``tmp_path``'s stand-in store, each file holding its own name, and names them here.
def _sets_here(e, here, tmp_path, names=("blender", "make-it-animatable", "qwen-image")):
    sets = e.manifest.install.optional_data
    for name in names:
        ready = tmp_path / "store" / name
        for f in sets[name].files:
            p = ready / f.to
            p.parent.mkdir(parents=True, exist_ok=True)
            if f.unpack == "file" or sets[name].hub:
                p.write_text(f.to, encoding="utf-8")
            else:
                p.mkdir()
        here[name] = ready


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows' junctions and copies")


# On Windows the checkout is the same writable copy kept until its set changes; a set's folder
# is laid out as a junction to it (made through the held folder), a set's file and a Hub
# snapshot's file as a copy (an ordinary user may make no symbolic link), each removed again
# with its set.
@windows_only
def test_on_windows_a_sets_folder_is_a_junction_and_its_file_a_copy(godogen_anywhere, tmp_path):
    e, _root, here = godogen_anywhere
    _sets_here(e, here, tmp_path)
    where = packs.prepare_checkout(e)
    assert (where / "image" / "cli.py").read_text(encoding="utf-8") == "print('cli')\n"
    (where / "image" / "cli.py").write_text("tuned by the host\n", encoding="utf-8")
    assert (where / "image" / ".venv").is_dir() and not (where / "image" / ".venv").is_junction()
    blender = where / "deps" / "blender"
    assert blender.is_junction() and blender.resolve() == (tmp_path / "store" / "blender" /
                                                           "blender").resolve()
    weights = where / "rig" / "Make-It-Animatable" / "output" / "best" / "new" / "bw.pth"
    assert not weights.is_symlink() and weights.read_text(encoding="utf-8") == "output/best/new/bw.pth"
    snap = where / "hf-hub" / "models--Qwen--Qwen-Image-2.1" / "snapshots" / REV
    assert (snap / "transformer" / "config.json").read_text(encoding="utf-8") == \
        "transformer/config.json"
    packs.prepare_checkout(e)
    assert (where / "image" / "cli.py").read_text(encoding="utf-8") == "tuned by the host\n"
    del here["make-it-animatable"]
    packs.prepare_checkout(e)
    assert not weights.exists() and blender.is_junction()
    assert (tmp_path / "store" / "make-it-animatable" / "output" / "best" / "new" /
            "bw.pth").read_text(encoding="utf-8") == "output/best/new/bw.pth"


# On Windows, what a jail plants in the checkout (a junction at the marker, at a part's .venv,
# at a data link's folder and at the hub, a hard link at a pinned file, a symbolic link at a
# pinned file where this user may make one) never sends the next prepare_checkout out of it:
# each is removed itself, the person's folders and files untouched, the layout made again.
@windows_only
def test_on_windows_junctions_a_jail_plants_in_the_checkout_are_never_followed(godogen_anywhere,
                                                                              tmp_path):
    import _winapi
    import shutil

    e, _root, here = godogen_anywhere
    _sets_here(e, here, tmp_path, ("blender", "make-it-animatable"))
    where = packs.prepare_checkout(e)
    home = tmp_path / "home"
    (home / "elsewhere").mkdir(parents=True)
    (home / "elsewhere" / ".gitkeep").write_text("keep\n", encoding="utf-8")
    (home / "venv-file").write_text("the person's own venv-file\n", encoding="utf-8")
    (home / ".profile").write_text("the person's own .profile\n", encoding="utf-8")
    (where / packs.CHECKOUT_MARK).unlink()
    _winapi.CreateJunction(str(home / "elsewhere"), str(where / packs.CHECKOUT_MARK))
    (where / "image" / ".venv").rmdir()
    _winapi.CreateJunction(str(home / "elsewhere"), str(where / "image" / ".venv"))
    (where / "bin" / "qwen-image").unlink()
    os.link(home / "venv-file", where / "bin" / "qwen-image")
    data = where / "rig" / "Make-It-Animatable" / "data"
    shutil.rmtree(data)
    _winapi.CreateJunction(str(home / "elsewhere"), str(data))
    os.rmdir(where / "deps" / "blender")
    (where / "deps").rmdir()
    _winapi.CreateJunction(str(home), str(where / "deps"))
    symlinked = True
    (where / "image" / "cli.py").unlink()
    try:
        os.symlink(home / ".profile", where / "image" / "cli.py")
    except OSError:
        symlinked = False
        (where / "image" / "cli.py").write_text("print('cli')\n", encoding="utf-8")
    packs.prepare_checkout(e)
    assert sorted(x.name for x in (home / "elsewhere").iterdir()) == [".gitkeep"]
    assert (home / "elsewhere" / ".gitkeep").read_text(encoding="utf-8") == "keep\n"
    assert (home / "venv-file").read_text(encoding="utf-8") == "the person's own venv-file\n"
    assert (home / ".profile").read_text(encoding="utf-8") == "the person's own .profile\n"
    assert sorted(x.name for x in home.iterdir()) == [".profile", "elsewhere", "venv-file"]
    mark = where / packs.CHECKOUT_MARK
    assert not mark.is_junction() and mark.read_text(encoding="utf-8").strip().endswith(
        "godogen_assets")
    venv = where / "image" / ".venv"
    assert venv.is_dir() and not venv.is_junction() and not any(venv.iterdir())
    assert (where / "bin" / "qwen-image").stat().st_nlink == 1
    assert not data.is_junction() and (data / ".gitkeep").read_text(encoding="utf-8") == \
        "data/.gitkeep"
    assert not (where / "deps").is_junction() and (where / "deps" / "blender").is_junction()
    if symlinked:
        assert not (where / "image" / "cli.py").is_symlink()
        assert (where / "image" / "cli.py").read_text(encoding="utf-8") == "print('cli')\n"
    hub = where / "hf-hub"
    shutil.rmtree(hub)
    _winapi.CreateJunction(str(home / "elsewhere"), str(hub))
    packs.prepare_checkout(e)
    assert hub.is_dir() and not hub.is_junction()
    assert sorted(x.name for x in (home / "elsewhere").iterdir()) == [".gitkeep"]


# A data set whose file resolves outside its own folder (a link in the set to elsewhere) is
# never laid out in the checkout.
def test_a_sets_file_outside_its_folder_is_refused(tmp_path):
    ready = tmp_path / "set"
    (ready / "sub").mkdir(parents=True)
    (ready / "sub" / "f.bin").write_bytes(b"x")
    assert packs._in_set(ready, "sub/f.bin") == (ready / "sub" / "f.bin").resolve()
    with pytest.raises(ValueError):
        packs._in_set(ready, "../elsewhere")
