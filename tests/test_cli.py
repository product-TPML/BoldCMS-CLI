import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import requests

from qt import cli
from qt.client import CmsError


def run(argv, func=None, cms=object()):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        if func is not None:
            with mock.patch.object(cli, "build_parser") as bp:
                ns = mock.Mock(func=func, env=None, json=False)
                bp.return_value.parse_args.return_value = ns
                rc = cli.main(argv, cms=cms)
        else:
            rc = cli.main(argv, cms=cms)
    return rc, out.getvalue(), err.getvalue()


def raiser(exc):
    def f(cms, a):
        raise exc
    return f


class MainErrors(unittest.TestCase):
    def test_exceptions_become_error_lines(self):
        for exc in (CmsError("boom"), FileNotFoundError(2, "No such file", "x.csv"), ValueError("bad int"),
                    KeyError("menu-items"), requests.ConnectionError("down"), PermissionError("denied")):
            rc, out, err = run([], raiser(exc))
            self.assertEqual(rc, 1, repr(exc))
            self.assertTrue(err.startswith("error: "), err)
            self.assertNotIn("Traceback", err)

    def test_cmserror_message_is_plain(self):
        self.assertEqual(run([], raiser(CmsError("boom")))[2], "error: boom\n")

    def test_keyboard_interrupt_is_quiet_130(self):
        rc, out, err = run([], raiser(KeyboardInterrupt()))
        self.assertEqual((rc, out, err), (130, "", ""))

    def test_login_network_error_end_to_end(self):
        cms = mock.Mock()
        cms.login.side_effect = CmsError("login failed: ConnectionError: x")
        rc, _, err = run(["login"], cms=cms)
        self.assertEqual(rc, 1)

    def test_missing_menu_csv_and_pages_file_no_traceback(self):
        cms = mock.Mock()
        cms.get.return_value = []
        rc, _, err = run(["menu", "sync", "does-not-exist.csv", "--group", "g"], cms=cms)
        self.assertEqual(rc, 1)
        self.assertTrue(err.startswith("error:"))
        self.assertNotIn("Traceback", err)
        rc, _, err = run(["pages", "push", "7", "--file", "does-not-exist.html"], cms=cms)
        self.assertEqual(rc, 1)
        self.assertTrue(err.startswith("error:"))


class JsonFlag(unittest.TestCase):
    def test_default_is_indented_and_json_flag_is_compact(self):
        f = lambda cms, a: {"a": [1, 2], "b": "é"}
        _, out, _ = run([], f)
        self.assertIn("\n  ", out)
        out2, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out2), redirect_stderr(err):
            with mock.patch.object(cli, "build_parser") as bp:
                bp.return_value.parse_args.return_value = mock.Mock(func=f, env=None, json=True)
                cli.main([], cms=object())
        self.assertEqual(out2.getvalue(), '{"a":[1,2],"b":"é"}\n')

    def test_flag_is_parsed(self):
        self.assertTrue(cli.build_parser().parse_args(["--json", "login"]).json)

    def test_text_result_as_json_string_when_flag(self):
        out = io.StringIO()
        with redirect_stdout(out):
            cli.emit("hello", compact=True)
            cli.emit("hello")
        self.assertEqual(out.getvalue(), '"hello"\nhello\n')


if __name__ == "__main__":
    unittest.main()
