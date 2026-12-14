from pathlib import Path

import paths


def test_data_folder_per_kind_of_install(tmp_path):
    source, exe, home = tmp_path / "src", tmp_path / "app", tmp_path / "home"
    for folder in (source, exe, home):
        folder.mkdir()
    pick = paths.pick_data_dir

    # From source: the project folder, as before.
    assert pick({}, False, source, exe, home) == source
    # Installed (Program Files, /Applications, ...): the user's own folder.
    assert pick({}, True, source, exe, home) == home / "Mojidori"
    # Portable: next to the program, so it can live on a USB stick.
    (exe / paths.PORTABLE_MARKER).write_text("", encoding="utf-8")
    assert pick({}, True, source, exe, home) == exe
    # An explicit choice always wins.
    other = tmp_path / "elsewhere"
    assert pick({"MOJIDORI_HOME": str(other)}, True, source, exe, home) == other.resolve()


def test_portable_marker_is_ignored_from_source(tmp_path):
    (tmp_path / paths.PORTABLE_MARKER).write_text("", encoding="utf-8")
    assert paths.pick_data_dir({}, False, tmp_path / "src", tmp_path, tmp_path) == tmp_path / "src"


def test_support_folder_follows_each_system(tmp_path):
    pick = paths.pick_support_dir
    home = Path("/home/u")
    assert pick({"LOCALAPPDATA": r"C:\Users\u\AppData\Local"}, "win32", home) \
        == Path(r"C:\Users\u\AppData\Local") / "Mojidori"
    assert pick({}, "win32", home) == home / "AppData" / "Local" / "Mojidori"
    assert pick({}, "darwin", home) == home / "Library" / "Application Support" / "Mojidori"
    assert pick({}, "linux", home) == home / ".local" / "share" / "mojidori"
    assert pick({"XDG_DATA_HOME": "/data"}, "linux", home) == Path("/data") / "mojidori"
    assert pick({"MOJIDORI_SUPPORT": str(tmp_path)}, "win32", home) == tmp_path.resolve()


def test_version_is_read_from_the_version_file():
    assert paths.APP_VERSION == (paths.RESOURCE_DIR / "VERSION").read_text().strip()
    assert paths.APP_VERSION[0].isdigit()
