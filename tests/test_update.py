import hashlib
import json
import zipfile

import pytest

from kong import models, update


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("KONG_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def test_versions():
    assert update.is_newer("0.1.2", "0.1.1")
    assert update.is_newer("v0.2.0", "0.1.9")
    assert update.is_newer("0.1.10", "0.1.9")  # numbers, not text
    assert not update.is_newer("0.1.1", "0.1.1")
    assert not update.is_newer("0.1.0", "0.1.1")
    assert not update.is_newer("nightly", "0.1.1")


def _release(tag="v0.1.2", digest="sha256:" + "a" * 64, **kw):
    asset = {"name": update.ASSET, "size": 10, "digest": digest,
             "browser_download_url": f"https://example.invalid/{tag}/{update.ASSET}"}
    return {"tag_name": tag, "draft": False, "prerelease": False, "assets": [asset], **kw}


def test_pick_reads_the_zip_and_its_checksum():
    rel = update.pick(_release())
    assert rel == update.Release("0.1.2", "https://example.invalid/v0.1.2/" + update.ASSET, 10, "a" * 64)


def test_pick_refuses_what_it_cannot_check():
    assert update.pick(_release(digest=None)) is None
    assert update.pick(_release(digest="md5:abc")) is None
    assert update.pick(_release(prerelease=True)) is None
    assert update.pick({"tag_name": "v1", "assets": [{"name": "other.zip"}]}) is None


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path.read_bytes()


def _rel_for(path, data, version="0.1.2"):
    return update.Release(version, path.as_uri(), len(data), hashlib.sha256(data).hexdigest())


def test_prepare_downloads_checks_and_unpacks(tmp_path):
    data = _zip(tmp_path / "k.zip", {"Kong/Kong.exe": b"new exe", "Kong/_internal/lib.dll": b"lib"})
    exe = update.prepare(_rel_for(tmp_path / "k.zip", data))
    assert exe.read_bytes() == b"new exe"
    assert update.staged_exe("0.1.2") == exe
    assert not list(exe.parents[1].parent.glob("*.zip"))  # the zip is removed once unpacked
    assert update.prepare(_rel_for(tmp_path / "k.zip", data)) == exe  # already there: no second download


def test_prepare_rejects_a_bad_checksum(tmp_path):
    data = _zip(tmp_path / "k.zip", {"Kong/Kong.exe": b"x"})
    rel = update.Release("0.1.2", (tmp_path / "k.zip").as_uri(), len(data), "0" * 64)
    with pytest.raises(models.DownloadError):
        update.prepare(rel)
    assert update.staged_exe("0.1.2") is None


def test_prepare_rejects_paths_outside_the_folder(tmp_path):
    data = _zip(tmp_path / "k.zip", {"Kong/Kong.exe": b"x", "../../evil.txt": b"x"})
    with pytest.raises(models.DownloadError):
        update.prepare(_rel_for(tmp_path / "k.zip", data))
    assert not (tmp_path / "evil.txt").exists()


def _install(root, exe=b"old exe", lib=b"old lib"):
    (root / "_internal").mkdir(parents=True)
    (root / "Kong.exe").write_bytes(exe)
    (root / "_internal" / "lib.dll").write_bytes(lib)
    (root / "我的筆記.txt").write_text("留著", encoding="utf-8")  # not ours: left alone
    return root


def test_swap_replaces_the_files(tmp_path):
    target = _install(tmp_path / "Kong")
    new = _install(tmp_path / "new" / "Kong", b"new exe", b"new lib")
    (new / "我的筆記.txt").unlink()
    update.swap(new, target)
    assert (target / "Kong.exe").read_bytes() == b"new exe"
    assert (target / "_internal" / "lib.dll").read_bytes() == b"new lib"
    assert (target / "我的筆記.txt").read_text(encoding="utf-8") == "留著"
    assert sorted(p.name for p in target.iterdir()) == ["Kong.exe", "_internal", "我的筆記.txt"]


def test_swap_puts_the_old_files_back_when_copying_fails(tmp_path, monkeypatch):
    target = _install(tmp_path / "Kong")
    new = _install(tmp_path / "new" / "Kong", b"new exe", b"new lib")

    def broken_copy(src, dst, *a, **kw):
        (tmp_path / "Kong" / "_internal").mkdir()
        (tmp_path / "Kong" / "_internal" / "half.dll").write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(update.shutil, "copytree", broken_copy)
    with pytest.raises(OSError):
        update.swap(new, target)
    assert (target / "Kong.exe").read_bytes() == b"old exe"
    assert (target / "_internal" / "lib.dll").read_bytes() == b"old lib"
    assert not (target / "_internal" / "half.dll").exists()
    assert not list(target.glob("*.old"))


def test_a_version_that_keeps_failing_is_given_up(home):
    for _ in range(2):
        update._note_failure("0.1.2")
    assert not update.gave_up_on("0.1.2")
    update._note_failure("0.1.2")
    assert update.gave_up_on("0.1.2")
    assert json.loads((home / "update" / "failed.json").read_text(encoding="utf-8")) == {"0.1.2": 3}


def test_clean_keeps_the_waiting_version(tmp_path):
    data = _zip(tmp_path / "k.zip", {"Kong/Kong.exe": b"x"})
    update.prepare(_rel_for(tmp_path / "k.zip", data))
    update.clean(keep="0.1.2")
    assert update.staged_exe("0.1.2") is not None
    update.clean()
    assert update.staged_exe("0.1.2") is None


def test_only_the_packaged_app_updates_itself():
    assert update.install_dir() is None  # tests run from source
