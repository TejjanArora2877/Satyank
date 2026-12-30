"""Built-in checkers: normalization and each comparison rule (no sandbox needed)."""
import math

import pytest

from backend.app.services.coding import checkers as C


def ok(name, expected, output, **opts):
    return C.run_builtin(name, expected, output, opts).accepted


@pytest.mark.parametrize("name", ["exact", "lines", "tokens", "tokens_ci", "float", "unordered_lines", "unordered_tokens"])
def test_line_endings_and_bom_never_matter(name):
    assert ok(name, b"1 2\n3\n", b"\xef\xbb\xbf1 2\r\n3\r\n")
    assert ok(name, b"1 2\r\n3\r\n", b"1 2\n3\n")
    assert ok(name, b"1 2\n3\n", b"1 2\r3\r")  # lone CR (old Mac)


def test_exact():
    assert ok("exact", b"a b\n", b"a b")            # a missing final newline is fine
    assert not ok("exact", b"a b\n", b"a  b\n")
    assert not ok("exact", b"a\n", b"a \n")
    r = C.run_builtin("exact", b"x\nhello\n", b"x\nhello \n")
    assert "Line 2" in r.message and "spaces" in r.message


def test_lines():
    assert ok("lines", b"a b\nc\n", b"a b   \nc\n\n\n")
    assert not ok("lines", b"a b\nc\n", b"a  b\nc\n")
    assert not ok("lines", b"a\nb\n", b"a\n\nb\n")
    assert "Expected 2 lines, got 1" in C.run_builtin("lines", b"a\nb\n", b"a\n").message


def test_tokens():
    assert ok("tokens", b"1 2 3\n", b"  1\n2\t3  \n\n")
    assert not ok("tokens", b"1 2 3", b"1 2")
    assert not ok("tokens", b"1 2", b"1 2 3")
    assert not ok("tokens", b"Yes", b"yes")
    assert not ok("tokens", b"", b"0")
    assert ok("tokens", b"", b"  \n")
    r = C.run_builtin("tokens", b"1 2 3", b"1 5 3")
    assert "2nd value" in r.message and "“2”" in r.message and "“5”" in r.message
    assert "ends early" in C.run_builtin("tokens", b"1 2 3", b"1 2").message
    assert "extra" in C.run_builtin("tokens", b"1 2", b"1 2 3").message


def test_tokens_case_insensitive():
    assert ok("tokens_ci", b"YES no", b"yes NO")
    assert ok("tokens_ci", "Straße".encode(), "STRASSE".encode())  # Unicode case folding
    assert not ok("tokens_ci", b"yes", b"no")


def test_float_tolerance():
    assert ok("float", b"1.0", b"1.0000005")
    assert not ok("float", b"1.0", b"1.00001")
    assert ok("float", b"1000000", b"1000000.5")              # relative 1e-6
    assert ok("float", b"0.1", b"0.1000010", abs_tol=1e-6)   # exactly at the tolerance
    assert ok("float", b"3.14159", b"3.14", abs_tol=0.01)
    assert ok("float", b"answer 2.5", b"answer 2.5000001")    # words compared exactly
    assert not ok("float", b"answer 2.5", b"Answer 2.5")
    assert not ok("float", b"2.5", b"abc")
    assert ok("float", b"1e3", b"1000.0")
    assert ok("float", b"-0.0", b"0")


def test_float_special_values_and_strict_numbers():
    assert ok("float", b"nan", b"NaN")
    assert not ok("float", b"nan", b"0")
    assert not ok("float", b"1", b"nan")
    assert ok("float", b"inf -inf", b"Infinity -inf")
    assert not ok("float", b"inf", b"1e308")
    assert C.parse_number(b"1_000") is None   # Python's float() would accept this
    assert C.parse_number(b"0x10") is None
    assert C.parse_number(b"1.") == 1.0
    assert C.parse_number(b".5") == 0.5
    assert C.parse_number(b"1e999") == math.inf


def test_unordered():
    assert ok("unordered_lines", b"a\nb\nc\n", b"c\na\nb\n")
    assert not ok("unordered_lines", b"a\nb\nb\n", b"a\na\nb\n")   # counts matter
    assert ok("unordered_tokens", b"3 1 2", b"1\n2\n3")
    r = C.run_builtin("unordered_tokens", b"1 2 3", b"1 2 4")
    assert "missing “3”" in r.message and "unexpected “4”" in r.message


def test_json_struct():
    assert ok("json_struct", b"[1, 2, 3]", b"[1,2,3]\n")
    assert not ok("json_struct", b"[1, 2, 3]", b"[1, 3, 2]")
    assert ok("json_struct", b"[1, 2, 3]", b"[3, 1, 2]", unordered=True)
    assert ok("json_struct", b"0.3333333", b"0.33333331")
    assert not ok("json_struct", b"1", b"1.5")
    assert not ok("json_struct", b"true", b"1")                     # bool is not a number
    assert not ok("json_struct", b'"1"', b"1")
    assert ok("json_struct", b'{"a": [1, {"b": null}]}', b'{"a":[1,{"b":null}]}')
    assert not ok("json_struct", b'{"a": 1}', b'{"a": 1, "b": 2}')
    assert not ok("json_struct", b"[1]", b"not json")
    assert "[1]" in C.run_builtin("json_struct", b"[[1,2],[3]]", b"[[1,2],[4]]").message
    with pytest.raises(ValueError):
        C.run_builtin("json_struct", b"{bad", b"{}")


def test_unknown_checker_and_option():
    with pytest.raises(ValueError):
        C.run_builtin("nope", b"", b"")
    with pytest.raises(ValueError):
        C.run_builtin("tokens", b"", b"", {"abs_tol": 1})


def test_custom_checker_results():
    assert C.read_custom_result(0, b"ok 3 numbers").accepted
    r = C.read_custom_result(1, b"wrong answer 2nd number differs")
    assert not r.accepted and "2nd" in r.message
    assert not C.read_custom_result(2, b"presentation").accepted
    p = C.read_custom_result(7, b"0.25 found a quarter")
    assert p.score == 0.25 and not p.accepted and p.message == "found a quarter"
    with pytest.raises(ValueError):
        C.read_custom_result(3, b"checker failed")
    with pytest.raises(ValueError):
        C.read_custom_result(7, b"1.5 too much")
    with pytest.raises(ValueError):
        C.read_custom_result(42, b"")
