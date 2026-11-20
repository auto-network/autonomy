"""The one upload naming rule (tools/dashboard/upload_names), used by the
dashboard's upload route and a VM session's upload on its host."""

from tools.dashboard.upload_names import unique_name, upload_name


def test_the_name_is_the_base_name_made_safe_and_bounded():
    assert upload_name("dir/my shot (1).png") == "my_shot__1_.png"
    assert upload_name(None) == upload_name("") == "upload"
    assert upload_name("x" * 300) == "x" * 200
    assert upload_name("../../etc/passwd") == "passwd"


def test_a_taken_name_gets_the_next_free_counter():
    taken = {"a.tar.gz", "a.tar_1.gz", "notes", "notes_1"}
    assert unique_name("a.tar.gz", taken.__contains__) == "a.tar_2.gz"
    assert unique_name("notes", taken.__contains__) == "notes_2"
    assert unique_name("free.txt", taken.__contains__) == "free.txt"
