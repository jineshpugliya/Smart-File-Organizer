from core.selftest import run_self_test


def test_builtin_self_test_passes():
    ok, lines = run_self_test()
    assert ok, "\n".join(lines)
    assert lines[-1] == "RESULT: OK"
