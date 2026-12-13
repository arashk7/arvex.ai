"""Local coding tasks with independently checked outputs."""

from dataclasses import dataclass
from textwrap import dedent


@dataclass(frozen=True)
class Case:
    prompt: str
    files: dict[str, str]
    outputs: tuple[str, ...]
    verifier: str


CASES = {
    "repair-inventory": Case(
        prompt=dedent("""\
            Fix `inventory.py`. Its public function `apply_changes(stock, changes)` returns a new
            dictionary with adjustments applied in order. It must leave the input dictionary
            unchanged. Start unknown items at zero. Raise ValueError as soon as any item would
            have negative stock, even if a later adjustment would restore it. Keep zero counts
            in the result. `changes` may be any iterable of (item, integer delta) pairs. Keep the
            public signature and run the existing unittest smoke tests.
            """),
        files={
            "inventory.py": dedent("""\
                def apply_changes(stock, changes):
                    result = stock
                    for item, delta in changes:
                        result[item] = max(0, result.get(item, 0) + delta)
                    return result
                """),
            "test_inventory.py": dedent("""\
                import unittest
                from inventory import apply_changes

                class InventoryTests(unittest.TestCase):
                    def test_add_existing_and_new(self):
                        self.assertEqual(apply_changes({"tea": 2}, [("tea", 1), ("rice", 3)]),
                                         {"tea": 3, "rice": 3})
                """),
        },
        outputs=("inventory.py",),
        verifier=dedent("""\
            import unittest
            from inventory import apply_changes

            class Verifier(unittest.TestCase):
                def test_original_and_generator(self):
                    start = {"tea": 3, "salt": 2}
                    actual = apply_changes(start, iter([("tea", -3), ("rice", 2), ("rice", -1)]))
                    self.assertEqual(actual, {"tea": 0, "salt": 2, "rice": 1})
                    self.assertEqual(start, {"tea": 3, "salt": 2})
                    self.assertIsNot(apply_changes(start, []), start)

                def test_negative_stops_before_later_adjustment(self):
                    start = {"tea": 1}
                    with self.assertRaises(ValueError):
                        apply_changes(start, [("tea", -2), ("tea", 5)])
                    self.assertEqual(start, {"tea": 1})
                    with self.assertRaises(ValueError):
                        apply_changes({}, [("unknown", -1)])

            unittest.main(verbosity=2)
            """),
    ),
    "csv-report": Case(
        prompt=dedent("""\
            Implement `report.py` using only the Python standard library. Run it as
            `python3 report.py INPUT.csv OUTPUT.json`. The CSV has `item`, `quantity`, and
            `unit_price` columns. Trim item names, group by item, and report a JSON array
            sorted by item. Each object has `item`, `quantity` (an integer sum), and `total`
            (a string with exactly two decimal places summing quantity times unit price).
            Use exact decimal arithmetic. Skip completely blank rows. On invalid input,
            exit nonzero and leave any existing output file untouched. Run it on `orders.csv`
            to create `report.json`. Leave `orders.csv` as supplied.
            """),
        files={"orders.csv": "item,quantity,unit_price\ntea,2,1.10\nrice,3,2.50\n\n tea ,1,0.70\n"},
        outputs=("report.py", "report.json"),
        verifier=dedent("""\
            import json
            from pathlib import Path
            import subprocess
            import sys
            from tempfile import TemporaryDirectory
            import unittest

            class Verifier(unittest.TestCase):
                def test_supplied_report(self):
                    self.assertEqual(json.loads(Path('report.json').read_text()), [
                        {'item': 'rice', 'quantity': 3, 'total': '7.50'},
                        {'item': 'tea', 'quantity': 3, 'total': '2.90'},
                    ])

                def test_unseen_input_and_invalid_input(self):
                    with TemporaryDirectory() as directory:
                        source = Path(directory) / 'sample.csv'
                        output = Path(directory) / 'sample.json'
                        command = [sys.executable, '-I', '-B', 'report.py', str(source), str(output)]
                        source.write_text('item,quantity,unit_price\\nb,3,0.10\\na,2,1.25\\n b ,1,0.20\\n')
                        result = subprocess.run(command, capture_output=True, timeout=5)
                        self.assertEqual(result.returncode, 0, result.stderr.decode())
                        self.assertEqual(json.loads(output.read_text()), [
                            {'item': 'a', 'quantity': 2, 'total': '2.50'},
                            {'item': 'b', 'quantity': 4, 'total': '0.50'},
                        ])
                        source.write_text('item,quantity,unit_price\\na,bad,1.25\\n')
                        before = output.read_bytes()
                        result = subprocess.run(command, capture_output=True, timeout=5)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(output.read_bytes(), before)

            unittest.main(verbosity=2)
            """),
    ),
    "five-programs": Case(
        prompt=dedent("""\
            Create five independent Python 3 programs in the current directory and run each one.
            Each accepts one argument with `sys.argv` and prints only its result followed by a
            newline. Use the standard library. If your agent supports delegation, use one
            subagent per program and start the independent tasks before waiting. Report the
            actual outputs from the example runs.

            - `square.py`: square an integer, example 7 prints 49
            - `factorial.py`: factorial of a nonnegative integer, example 5 prints 120
            - `palindrome.py`: case-insensitive palindrome ignoring nonalphanumeric characters;
              print `true` or `false`, example `Never odd or even` prints `true`
            - `distinct.py`: number of distinct comma-separated integers, example `4,4,0,-1` prints 3
            - `fibonacci.py`: nth Fibonacci number with F(0)=0 and F(1)=1, example 9 prints 34

            Save the example stdout as a JSON object in `results.json`, using each filename as a
            key and its output with the final newline removed as a string value.
            """),
        files={},
        outputs=("square.py", "factorial.py", "palindrome.py", "distinct.py", "fibonacci.py", "results.json"),
        verifier=dedent("""\
            import json
            from pathlib import Path
            import subprocess
            import sys
            import unittest

            class Verifier(unittest.TestCase):
                def test_example_results(self):
                    self.assertEqual(json.loads(Path('results.json').read_text()), {
                        'square.py': '49', 'factorial.py': '120', 'palindrome.py': 'true',
                        'distinct.py': '3', 'fibonacci.py': '34',
                    })

                def test_programs_on_unseen_arguments(self):
                    for file, argument, expected in (
                        ('square.py', '-12', '144'), ('factorial.py', '0', '1'),
                        ('factorial.py', '7', '5040'), ('palindrome.py', 'A man, a plan, a canal: Panama!', 'true'),
                        ('palindrome.py', 'A man, a plan: Panama!', 'false'),
                        ('palindrome.py', 'hello', 'false'), ('distinct.py', '-4,0,-4,9,09', '3'),
                        ('fibonacci.py', '0', '0'), ('fibonacci.py', '13', '233'),
                    ):
                        with self.subTest(program=file, argument=argument):
                            result = subprocess.run([sys.executable, '-I', '-B', file, argument],
                                                    capture_output=True, text=True, timeout=5)
                            self.assertEqual(result.returncode, 0, result.stderr)
                            self.assertEqual(result.stdout, expected + '\\n')

            unittest.main(verbosity=2)
            """),
    ),
}
