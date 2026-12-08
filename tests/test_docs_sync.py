"""Files of a Helm in its folder on the Lighthouse: what each round does."""
import pytest

from app.services import docs_sync as D


def f(sha, mtime=1.0):
    return {"sha": sha, "size": 1, "mtime": mtime}


@pytest.mark.parametrize("local,remote,base,expect", [
    ({"a": f("1")}, {"a": f("1")}, {}, []),
    ({"a": f("1")}, {}, {}, [("upload", "a")]),                       # new here
    ({}, {"a": f("1")}, {}, [("download", "a")]),                     # new there
    ({"a": f("1")}, {}, {"a": "1"}, [("delete_local", "a")]),        # deleted there
    ({}, {"a": f("1")}, {"a": "1"}, [("delete_remote", "a")]),       # deleted here
    ({"a": f("2")}, {"a": f("1")}, {"a": "1"}, [("upload", "a")]),   # changed here
    ({"a": f("1")}, {"a": f("2")}, {"a": "1"}, [("download", "a")]), # changed there
    ({"a": f("2", 5)}, {"a": f("3", 9)}, {"a": "1"}, [("download", "a")]),   # both: newer wins
])
def test_both_directions(local, remote, base, expect):
    assert D.plan(local, remote, base, send=True, receive=True) == expect


def test_send_only_keeps_the_lighthouse_a_copy():
    assert D.plan({}, {"a": f("1")}, {}, send=True, receive=False) == []              # nothing comes in
    assert D.plan({"a": f("1")}, {}, {"a": "1"}, send=True, receive=False) == [("upload", "a")]
    assert D.plan({"a": f("1")}, {"a": f("2")}, {"a": "1"}, send=True, receive=False) == []


def test_receive_only_keeps_the_helm_a_copy():
    assert D.plan({"a": f("1")}, {}, {}, send=False, receive=True) == []              # nothing goes out
    assert D.plan({}, {"a": f("1")}, {"a": "1"}, send=False, receive=True) == [("download", "a")]
    assert D.plan({"a": f("2")}, {"a": f("1")}, {"a": "1"}, send=False, receive=True) == []


def test_paths_are_checked():
    assert D.safe_rel("Manuals/pump.pdf") == "Manuals/pump.pdf"
    assert D.safe_rel("Manuals\\pump.pdf") == "Manuals/pump.pdf"
    for bad in ("../x", "/etc/passwd", "a/../../b", ".hidden", ""):
        with pytest.raises(ValueError):
            D.safe_rel(bad)


def test_manifest_and_trash(tmp_path):
    root = tmp_path / "docs"
    (root / "a").mkdir(parents=True)
    (root / "a" / "x.txt").write_text("x")
    (root / ".part").write_text("hidden")
    m = D.manifest(root)
    assert list(m) == ["a/x.txt"] and len(m["a/x.txt"]["sha"]) == 64
    D.trash(root, "a/x.txt", tmp_path / "deleted")
    assert not (root / "a").exists() and list((tmp_path / "deleted").rglob("x.txt"))
    assert D.helm_folder_name('Plant: "North"', "id") == "Plant_ _North_"
