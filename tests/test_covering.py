"""`codegraph tests`: which tests reach a symbol or a branch, and the command that runs them."""
import contextlib
import io
import subprocess
import sys
import unittest

from codegraph import covering
from codegraph.graph import Graph, Node
from codegraph.query import Q
from tests.test_added import Case, git

CORE = """def price(n):
    return n * 2


def total(items):
    return sum(price(i) for i in items)


def lonely(n):
    return n
"""
TESTS = """import unittest

from app.core import price, total


class Totals(unittest.TestCase):
    def test_total(self):
        self.assertEqual(total([1]), 2)

    def test_price(self):
        self.assertEqual(price(1), 2)

    def test_nothing(self):
        pass


if __name__ == "__main__":
    unittest.main()
"""
APP = {"app/__init__.py": "", "app/core.py": CORE, "tests/__init__.py": "", "tests/test_core.py": TESTS}


class Ask(Case):
    def ask(self, g, target=None, branch=None, depth=None, limit=15):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            q = Q(g, str(self.repo), self.repo, limit)
            q.tests_of_branch(branch, depth) if branch else q.tests(target, depth)
        return out.getvalue()

    def command(self, text):
        lines = text.splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith("run "))
        return [line.strip() for line in lines[at + 1:]]


class OfASymbol(Ask):
    def test_through_a_helper_nearest_first_and_the_command_runs_them(self):
        text = self.ask(self.base(APP), "price")
        lines = [line.strip() for line in text.splitlines()]
        near = lines.index("tests/test_core.py:10  Totals.test_price()  1 step")
        far = lines.index("tests/test_core.py:7  Totals.test_total()  2 steps")
        self.assertLess(near, far)
        self.assertNotIn("test_nothing", text)
        [command] = self.command(text)
        self.assertEqual(command, "python3 -m unittest tests.test_core.Totals.test_price tests.test_core.Totals.test_total")
        ran = subprocess.run([sys.executable, *command.split()[1:]], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn("Ran 2 tests", ran.stderr)

    def test_no_test_reaches_it(self):
        text = self.ask(self.base(APP), "lonely")
        self.assertIn("no test reaches lonely()", text)
        self.assertNotIn("run ", text)

    def test_depth_narrows(self):
        g = self.base(APP)
        self.assertNotIn("test_total", self.ask(g, "price", depth=1))
        self.assertIn("within 1 step", self.ask(g, "lonely", depth=1))

    def test_the_list_is_capped_but_not_the_command(self):
        text = self.ask(self.base(APP), "price", limit=1)
        self.assertIn("1 more", text)
        self.assertIn("Totals.test_total", self.command(text)[0])

    def test_set_up_counts_for_every_test_of_the_class_and_its_subclasses(self):
        g = self.base({**APP, "tests/test_more.py": (
            "import unittest\nfrom app.core import lonely\n\n\nclass Base(unittest.TestCase):\n    def setUp(self):\n"
            "        self.n = lonely(1)\n\n\nclass One(Base):\n    def test_one(self):\n        pass\n")})
        text = self.ask(g, "lonely")
        self.assertIn("One.test_one()", text)
        self.assertNotIn("test_core", text)
        self.assertEqual(self.command(text), ["python3 -m unittest tests.test_more"])

    def test_a_constructor_is_reached_through_its_class(self):
        g = self.base({"box.py": "class Box:\n    def __init__(self):\n        self.n = 1\n",
                       "test_box.py": "import unittest\nfrom box import Box\n\n\nclass T(unittest.TestCase):\n"
                                      "    def test_box(self):\n        Box()\n"})
        self.assertIn("T.test_box()", self.ask(g, "Box.__init__"))

    def test_a_link_by_name_is_marked(self):
        g = self.base({"box.py": "class Box:\n    def weigh(self):\n        return 1\n",
                       "test_box.py": "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                      "    def test_box(self):\n        make().weigh()\n"})
        self.assertIn("1 step [by name]", self.ask(g, "Box.weigh"))

    def test_pytest_functions_and_fixtures(self):
        g = self.base({"app/__init__.py": "", "app/core.py": CORE, "tests/conftest.py": (
            "import pytest\nfrom app.core import lonely\n\n\n@pytest.fixture\ndef one():\n    return lonely(1)\n"),
            "tests/test_core.py": "def test_one(one):\n    assert one\n\n\ndef test_two():\n    pass\n"})
        text = self.ask(g, "lonely")
        self.assertIn("test_one()", text)
        self.assertNotIn("test_two", text)
        self.assertEqual(self.command(text), ["python3 -m pytest tests/test_core.py::test_one"])

    def test_not_sure_then_no_command(self):
        g = self.base({"app/__init__.py": "", "app/core.py": CORE,
                       "test_core.py": "from app.core import price\n\n\ndef test_one():\n    price(1)\n"})
        text = self.ask(g, "price")
        self.assertIn("test_one()", text)
        self.assertNotIn("run ", text)


class OfABranch(Ask):
    def test_one_covered_and_one_not(self):
        g = self.base(APP)
        self.branch({"app/core.py": CORE.replace("n * 2", "2 * n").replace("return n\n", "return n + 0\n")})
        text = self.ask(g, branch="feat")
        self.assertTrue(text.startswith("1 of 2 changed symbols are reached by a test"), text)
        self.assertIn("no test reaches lonely() (app/core.py:9)", text)
        self.assertIn("Totals.test_price()", text)
        self.assertIn("Totals.test_total()", text)
        self.assertNotIn("test_nothing", text)
        self.assertNotIn("covered", text)

    def test_what_it_adds_tests_included(self):
        g = self.base(APP)
        self.branch({"app/core.py": CORE + "\n\ndef discount(n):\n    return n - 1\n\n\ndef unused(n):\n    return n\n",
                     "tests/test_new.py": "import unittest\nfrom app.core import discount\n\n\nclass New(unittest.TestCase):\n"
                                          "    def test_discount(self):\n        discount(3)\n"})
        text = self.ask(g, branch="feat")
        self.assertTrue(text.startswith("1 of 2 changed symbols"), text)
        self.assertIn("no test reaches unused()", text)
        self.assertIn("tests/test_new.py:6  New.test_discount()", text)
        self.assertEqual(self.command(text), ["python3 -m unittest tests.test_new"])

    def test_a_test_that_the_branch_deletes_is_left_out_and_lines_are_the_branches(self):
        g = self.base(APP)
        gone = TESTS.replace("    def test_total(self):\n        self.assertEqual(total([1]), 2)\n\n", "")
        self.branch({"app/core.py": CORE.replace("n * 2", "2 * n"), "tests/test_core.py": gone})
        text = self.ask(g, branch="feat")
        self.assertNotIn("test_total", text)
        self.assertIn("tests/test_core.py:7  Totals.test_price()", text)

    def test_a_renamed_test_file_runs_under_its_new_name(self):
        g = self.base(APP)
        self.branch({"app/core.py": CORE.replace("n * 2", "2 * n")}, rename=[("tests/test_core.py", "tests/test_prices.py")])
        text = self.ask(g, branch="feat")
        self.assertIn("tests/test_prices.py:10", text)
        self.assertIn("tests.test_prices.Totals.test_price", self.command(text)[0])

    def test_only_text_changed(self):
        g = self.base({**APP, "README.md": "hi\n"})
        self.branch({"README.md": "hello\n"})
        self.assertIn("no changed symbols", self.ask(g, branch="feat"))

    def test_unknown_branch(self):
        self.assertIn("branches ahead of main: none", self.ask(self.base(APP), branch="nope"))

    def test_an_existing_test_that_now_calls_something_else(self):
        g = self.base(APP)
        self.branch({"app/core.py": CORE.replace("return n\n", "return n + 0\n"),
                     "tests/test_core.py": TESTS.replace("import price, total", "import lonely, total").replace("price(1), 2", "lonely(1), 1")})
        text = self.ask(g, branch="feat")
        self.assertTrue(text.startswith("1 of 1 changed symbols are"), text)
        self.assertNotIn("no test reaches", text)

    def test_existing_code_that_now_calls_something_else(self):
        g = self.base(APP)
        self.branch({"app/core.py": CORE.replace("return n\n", "return n + 0\n").replace("sum(price(i) for i in items)", "lonely(2)")})
        text = self.ask(g, branch="feat")
        self.assertTrue(text.startswith("2 of 2"), text)

    def test_a_call_that_the_branch_takes_out_reaches_nothing(self):
        g = self.base(APP)
        tests = TESTS.replace("    def test_price(self):\n        self.assertEqual(price(1), 2)\n\n", "")
        self.branch({"app/core.py": CORE.replace("sum(price(i) for i in items)", "2").replace("n * 2", "2 * n"),
                     "tests/test_core.py": tests})
        text = self.ask(g, branch="feat")
        self.assertTrue(text.startswith("1 of 2"), text)
        self.assertIn("no test reaches price()", text)

    def test_a_function_put_above_another_does_not_change_it(self):
        g = self.base(APP)
        self.branch({"app/core.py": CORE.replace("def lonely", "def fresh(n):\n    return n\n\n\ndef lonely")})
        text = self.ask(g, branch="feat")
        self.assertTrue(text.startswith("0 of 1"), text)
        self.assertNotIn("lonely", text)

    def test_the_base_went_on_in_the_same_file(self):
        self.commit(APP, "fork")
        self.branch({"app/core.py": CORE.replace("return n\n", "return n + 0\n")})
        g = self.base({"app/core.py": "A = 1\nB = 2\nC = 3\nD = 4\nE = 5\nF = 6\n" + CORE})
        self.assertIn("no test reaches lonely()", self.ask(g, branch="feat"))

    def test_a_new_function_that_is_only_passed_on(self):
        code = "class Box:\n    def all(self):\n        return 1\n"
        g = self.base({"box.py": code, "test_box.py": "import unittest\nfrom box import Box\n\n\nclass T(unittest.TestCase):\n"
                                                      "    def test_box(self):\n        Box.all(Box())\n"})
        self.branch({"box.py": code.replace("1", "[self.one]") + "\n    def one(self):\n        return 1\n"})
        self.assertTrue(self.ask(g, branch="feat").startswith("2 of 2"))

    CART = ("class Cart:\n    def add(self, n):\n        return n\n\n    def total(self):\n        return 1\n\n\n"
            "class Order:\n    def total(self):\n        return 2\n")
    CART_TEST = "import unittest\nfrom app.cart import Cart\n\n\nclass T(unittest.TestCase):\n    def test_old(self):\n        Cart().weigh()\n"

    def test_a_method_on_an_object_whose_class_is_known(self):
        g = self.base({"app/__init__.py": "", "app/cart.py": self.CART, "test_cart.py": self.CART_TEST})
        self.branch({"app/cart.py": self.CART.replace("return n", "return n + 0").replace("return 1", "return 3"),
                     "test_cart.py": self.CART_TEST + "\n    def test_add(self):\n        c = Cart()\n        c.add(1)\n"
                                                      "\n    def test_total(self):\n        c = Cart()\n        c.total()\n"})
        text = self.ask(g, branch="feat")
        self.assertTrue(text.startswith("2 of 2"), text)

    def test_only_the_indentation_changed(self):
        code = "def price(n):\n    for i in range(n):\n        n += 1\n        n += 2\n    return n\n"
        g = self.base({"core.py": code})
        self.branch({"core.py": code.replace("        n += 2", "    n += 2")})
        self.assertIn("no test reaches price()", self.ask(g, branch="feat"))

    def test_code_that_moves_to_another_file_and_is_imported_there(self):
        g = self.base(APP)
        rest = CORE.replace("def price(n):\n    return n * 2\n", "from app.money import price\n")
        self.branch({"app/core.py": rest, "app/money.py": "def price(n):\n    return n * 2\n"})
        text = self.ask(g, branch="feat")
        self.assertTrue(text.startswith("1 of 1"), text)

    def test_a_method_that_moves_to_a_base_class(self):
        weigh = "    def weigh(self):\n        return 1\n"
        g = self.base({"app/__init__.py": "", "app/cart.py": "class Cart:\n" + weigh, "test_cart.py": self.CART_TEST})
        self.branch({"app/cart.py": "class Heavy:\n" + weigh + "\n\nclass Cart(Heavy):\n    pass\n"})
        self.assertNotIn("no test reaches", self.ask(g, branch="feat"))


class PythonRunners(Ask):
    def test_django_has_a_runner_of_its_own(self):
        g = self.base({**APP, "tests/test_core.py": TESTS.replace("import unittest\n", "import unittest\nfrom django.test import TestCase\n", 1)
                       .replace("(unittest.TestCase)", "(TestCase)")})
        text = self.ask(g, "price")
        self.assertIn("Totals.test_price()", text)
        self.assertNotIn("run only", text)

    def test_every_file_that_unittest_finds(self):
        g = self.base({"app/__init__.py": "", "app/core.py": CORE, "testcore.py": TESTS})
        self.assertIn("testcore.py:10", self.ask(g, "price"))

    def test_a_base_class_in_a_file_of_its_own(self):
        g = self.base({**APP, "tests/base.py": (
            "import unittest\nfrom app.core import lonely, price\n\n\nclass Base(unittest.TestCase):\n    def setUp(self):\n"
            "        lonely(1)\n\n    def test_shared(self):\n        price(1)\n\n    def ready(self):\n        return lonely(2)\n"),
            "tests/test_a.py": "from tests.base import Base as B\n\n\nclass A(B):\n    def test_own(self):\n        self.ready()\n"})
        text = self.ask(g, "lonely")
        self.assertIn("tests/test_a.py:4  A.test_shared()", text)
        self.assertIn("tests/test_a.py:5  A.test_own()", text)
        self.assertNotIn("tests/base.py", text)
        text = self.ask(g, "price")
        self.assertIn("tests.test_a.A.test_shared", self.command(text)[0])
        ran = subprocess.run([sys.executable, *self.command(text)[0].split()[1:]], cwd=self.repo, capture_output=True, text=True)
        self.assertIn("Ran 3 tests", ran.stderr)
        self.assertEqual(ran.returncode, 0, ran.stderr)

    def test_a_mixin_is_no_test_of_its_own(self):
        g = self.base({**APP, "tests/test_core.py": (
            "import unittest\nfrom app.core import price\n\n\nclass Shared(object):\n    def test_price(self):\n        price(1)\n\n\n"
            "class T(Shared, unittest.TestCase):\n    def test_other(self):\n        pass\n")})
        self.assertEqual(self.command(self.ask(g, "price")), ["python3 -m unittest tests.test_core.T.test_price"])

    def test_module_level_code(self):
        g = self.base({"app/__init__.py": "", "app/core.py": "def table():\n    return {}\n\n\ndef make():\n    return 1\n\n\n"
                       "TABLE = table()\n\n\ndef look():\n    return TABLE\n",
                       "test_core.py": "import unittest\nfrom app.core import look, make\n\nAPP = make()\n\n\nclass T(unittest.TestCase):\n"
                                       "    def test_app(self):\n        self.assertTrue(APP)\n\n    def test_look(self):\n        look()\n"})
        self.assertIn("T.test_app()", self.ask(g, "make"))
        self.assertNotIn("T.test_look()", self.ask(g, "make"))
        self.assertIn("T.test_look()", self.ask(g, "table"))

    def test_use_fixtures_and_classes_under_an_if(self):
        g = self.base({**APP, "tests/conftest.py": "import pytest\nfrom app.core import lonely\n\n\n@pytest.fixture\ndef one():\n    return lonely(1)\n",
                       "tests/test_marks.py": "import pytest\nfrom app.core import price\n\n\n@pytest.mark.usefixtures('one')\ndef test_mark():\n    pass\n\n\n"
                                              "if True:\n    class TestIt:\n        def setup_method(self):\n            price(1)\n\n"
                                              "        def test_it(self):\n            pass\n"})
        self.assertIn("test_mark()", self.ask(g, "lonely"))
        self.assertIn("TestIt.test_it()", self.ask(g, "price"))

    def test_a_file_called_testing_is_no_test(self):
        g = self.base({"testing.py": "def helper():\n    return 1\n"})
        self.branch({"testing.py": "def helper():\n    return 2\n"})
        self.assertIn("no test reaches helper()", self.ask(g, branch="feat"))


RUST = """pub fn price(n: i32) -> i32 { n * 2 }
pub fn total(n: i32) -> i32 { price(n) }

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[should_panic]
    fn adds_up() { total(1); }

    fn helper() { total(1); }
}
"""


class OtherLanguages(Ask):
    def graph(self, files, nodes, edges):
        self.commit(files, "base")
        g = Graph(repo="shop", base="main")
        for lang, path, name, line, end in nodes:
            g.file_node(path, lang, "shop")
            g.add(Node(name, name, "function", lang, path, line, end, group="shop"))
        for s, d in edges:
            g.link(s, d, "calls")
        return g

    def rust(self):
        return self.graph({"Cargo.toml": '[workspace]\nmembers = ["shop"]\n', "shop/Cargo.toml": '[package]\nname = "shop"\n', "shop/src/cart.rs": RUST},
                          [("rust", "shop/src/cart.rs", *n) for n in (
                              ("price()", 1, 1), ("total()", 2, 2), ("adds_up()", 10, 10), ("helper()", 12, 12))],
                          [("total()", "price()"), ("adds_up()", "total()"), ("helper()", "total()")])

    def test_rust(self):
        text = self.ask(self.rust(), "price")
        self.assertIn("shop/src/cart.rs:10  adds_up()  2 steps", text)
        self.assertNotIn("helper", text)
        self.assertEqual(self.command(text), ["cargo test -p shop -- --exact cart::tests::adds_up"])

    def test_a_rust_test_that_a_branch_adds(self):
        g = self.rust()
        self.branch({"shop/src/cart.rs": RUST.replace("    fn helper", "    #[test]\n    fn doubles() { price(1); }\n\n    fn helper")})
        text = self.ask(g, branch="feat")
        self.assertIn("doubles()", text)
        self.assertIn("cart::tests::doubles", self.command(text)[0])

    def test_rust_tests_in_a_file_with_another_module_name(self):
        tests = "use super::*;\n\n#[test]\nfn adds_up() { price(1); }\n"
        g = self.graph({"Cargo.toml": '[package]\nname = "shop"\n', "src/cart_tests.rs": tests,
                        "src/cart.rs": 'pub fn price(n: i32) -> i32 { n }\n#[cfg(test)]\n#[path = "cart_tests.rs"]\nmod tests;\n'},
                       [("rust", "src/cart.rs", "price()", 1, 1)], [])
        known = "rs:shop:cart/tests/adds_up()."  # as rust-analyzer names it
        g.add(Node(known, "adds_up()", "function", "rust", "src/cart_tests.rs", 4, 4, group="shop"))
        g.link(known, "price()", "calls")
        self.assertEqual(self.command(self.ask(g, "price")), ["cargo test -p shop -- --exact cart::tests::adds_up"])
        self.branch({"src/cart_tests.rs": tests + "\n#[test]\nfn doubles() { price(2); }\n"})
        self.assertEqual(self.command(self.ask(g, branch="feat")), ["cargo test -p shop -- --exact cart::tests::doubles"])

    def test_a_raw_rust_name(self):
        g = self.graph({"Cargo.toml": '[package]\nname = "shop"\n', "src/lib.rs": "pub fn price() {}\n#[test]\nfn r#match() { price(); }\n"},
                       [("rust", "src/lib.rs", "price()", 1, 1), ("rust", "src/lib.rs", "match()", 3, 3)], [("match()", "price()")])
        self.assertEqual(self.command(self.ask(g, "price")), ["cargo test -p shop -- --exact 'r#match'"])

    def test_csharp(self):
        code = ("namespace Shop.Tests;\n\npublic class CartTests\n{\n    [Fact]\n    public void Adds()\n    {\n"
                "        Cart.Total();\n    }\n\n    public void Helper() { Cart.Total(); }\n}\n")
        g = self.graph({"Tests/Tests.csproj": "<Project/>\n", "Tests/CartTests.cs": code, "Cart.cs": "class Cart { }\n"},
                       [("csharp", "Cart.cs", "Cart.Total()", 1, 1), ("csharp", "Tests/CartTests.cs", "CartTests.Adds()", 5, 9),
                        ("csharp", "Tests/CartTests.cs", "CartTests.Helper()", 11, 11)],
                       [("CartTests.Adds()", "Cart.Total()"), ("CartTests.Helper()", "Cart.Total()")])
        text = self.ask(g, "Cart.Total")
        self.assertNotIn("Helper", text)
        self.assertEqual(self.command(text), [
            'dotnet test Tests/Tests.csproj --filter "FullyQualifiedName=Shop.Tests.CartTests.Adds"'])

    def test_a_javascript_test_file_is_listed_without_a_command(self):
        g = self.base({"price.js": "export function price(n) { return n * 2; }\n",
                       "price.test.js": "import { price } from './price.js';\ntest('doubles', () => { price(1); });\n"})
        text = self.ask(g, "price.js:1")
        self.assertIn("price.test.js  ", text)
        self.assertNotIn("run ", text)

    def test_a_javascript_test_in_a_test_folder(self):
        g = self.base({"price.js": "export function price(n) { return n * 2; }\n",
                       "test/price.js": "import test from 'node:test';\nimport { price } from '../price.js';\ntest('doubles', () => { price(1); });\n",
                       "test/helper.js": "import { price } from '../price.js';\nprice(3);\n"})
        text = self.ask(g, "price.js:1")
        self.assertIn("test/price.js  ", text)
        self.assertNotIn("helper", text)


if __name__ == "__main__":
    unittest.main()
