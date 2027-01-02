"""Where the script language allows something, it does what Python 3.12 does (PAI-ORCH-043, L5)."""

from __future__ import annotations

import pytest

from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.models import ScriptFailure
from tests.planning.script.kit import output, python_says, said

STATEMENTS = [
    "a = b = [1]\na.append(2)\nprint(a, b, a is None)",
    "x: int = 3\ny: str\nx += 2\nx *= 3\nx -= 1\nx //= 2\nx **= 2\nx %= 10\nprint(x)",
    "x = 7\nx /= 2\nprint(x)",
    "a, b = 1, 2\na, b = b, a\nprint(a, b)",
    "first, *rest = [1, 2, 3]\nprint(first, rest)",
    "*rest, last = 'abc'\nprint(rest, last)",
    "a, *b, c = (1, 2)\nprint(a, b, c)",
    "(a, [b, c]), d = (1, (2, 3)), 4\nprint(a, b, c, d)",
    "[a, b] = {'x': 1, 'y': 2}\nprint(a, b)",
    "d = {}\nd['a'] = 1\nd['a'] += 5\nd['b'] = [1]\nd['b'] += [2]\nprint(d)",
    "a = [1, 2]\nb = a\nb += [3]\nprint(a)",
    "a = [1, 2]\nb = a\nb = b + [3]\nprint(a, b)",
    "a = [1]\nb = a\na *= 3\nprint(b)",
    "a = [1]\na += 'xy'\nprint(a)",
    "a = {1, 2}\nb = a\na |= {3}\na -= {1}\na &= {2, 3, 4}\nprint(sorted(b))",
    "a = {'x': 1}\nb = a\na |= {'y': 2}\nprint(b)",
    "x = 5\nif x > 3:\n    print('big')\nelif x > 1:\n    print('mid')\nelse:\n    print('small')",
    "for x in [1, 2, 3, 4]:\n    if x == 2:\n        continue\n    if x == 4:\n        break\n    print(x)\nelse:\n    print('no')",
    "for x in []:\n    print(x)\nelse:\n    print('empty')",
    "for i, (a, b) in enumerate([(1, 2), (3, 4)], 1):\n    print(i, a + b)",
    "items = [1]\nfor item in items:\n    if item < 4:\n        items.append(item + 1)\nprint(items)",
    "for a in 'ab':\n    for b in range(2):\n        if b:\n            break\n        print(a, b)",
    "for key in {'a': 1, 'b': 2}:\n    print(key)",
    "x = 1\nfor x in range(3):\n    pass\nprint(x)",
    "def f(a, b=2, *, c=3):\n    return a + b + c\nprint(f(1), f(1, 1), f(a=1, c=0), f(1, b=5))",
    "def f(a, /, b):\n    return a - b\nprint(f(5, b=3))",
    "def f(x, seen=[]):\n    seen.append(x)\n    return seen\nf(1)\nprint(f(2))",
    "def f():\n    pass\nprint(f())",
    "def outer(n):\n    def inner(m):\n        return n * m\n    return inner\nprint(outer(3)(4))",
    "x = 1\ndef f():\n    x = 2\n    return x\nprint(f(), x)",
    "x = 1\ndef f():\n    return x\nx = 5\nprint(f())",
    "def f(n):\n    for i in range(n):\n        for j in range(n):\n            if i * j == 6:\n                return i, j\nprint(f(4), f(2))",
    "fs = [lambda: i for i in range(3)]\nprint([f() for f in fs])",
    "f = lambda a, b=2: a * b\nprint(f(3), f(3, 4))",
    "try:\n    print('a')\nexcept ValueError:\n    pass\nelse:\n    print('b')\nfinally:\n    print('c')".replace(
        "except ValueError:\n    pass\nelse:\n    print('b')\n", ""
    ),
    "def f():\n    try:\n        return 'r'\n    finally:\n        print('f')\nprint(f())",
    "def f():\n    for x in range(3):\n        try:\n            continue\n        finally:\n            print(x)\nf()",
    "'just a text'\n1 + 1\nprint('x')",
    "import json\nfrom math import floor as down\nprint(down(2.5), json.dumps([1]))",
    "def add(rows, x):\n    rows.append(x)\nrows = []\nadd(rows, 1)\nadd(rows, 2)\nprint(rows)",
]
EXPRESSIONS = [
    "1 + 2 * 3 - 4 / 2, 7 // 2, -7 // 2, -7 % 3, 2 ** 10, 2 ** -1, 7 % 2.5",
    "True + True, True and 3, 0 or 'x', not [], None or 0",
    "1 < 2 < 3, 1 < 2 > 5, 1 == 1.0, 'a' < 'b', (1, 2) < (1, 3), [1] == [1]",
    "1 in [1], 'b' in 'abc', 3 not in (1, 2), 'k' in {'k': 1}, 2 in {2}, 5 in range(10)",
    "None is None, 3 is not None",
    "'a' if 1 > 2 else 'b'",
    "6 & 3, 6 | 3, 6 ^ 3, True | False",
    "0.1 + 0.2, 1e100, 1e-7, 3.0, 10 ** 20",
    "'ab' + 'cd', 'ab' * 3, 3 * 'x', [0] * 3, (1,) * 2, 'x' * 0, 'x' * -1",
    "[1] + [2], (1,) + (2,)",
    "'hello'[1], 'hello'[-1], 'hello'[1:3], 'hello'[::-1], [1, 2, 3][1:], (1, 2, 3)[:2], range(10)[2:5]",
    "[1, 2, 3][-2:], [1, 2, 3][5:], 'abc'[:-1]",
    "{'a': 1}['a'], {1: 2}[True], {(1, 2): 3}[(1, 2)]",
    "{'a': 1} | {'b': 2, 'a': 3}",
    "[], (), {}, (1,), {1}, [None, True, 1.5, 'x', (1, [2])]",
    "{'a': [1, {'b': None}]}",
    "{1, 2} | {3}, {1, 2} & {2}, {1, 2} - {2}, {1, 2} ^ {1}, {1} <= {1, 2}, {1} < {1}, {1, 2} == {2, 1}",
    "[x * 2 for x in range(5) if x % 2]",
    "[(a, b) for a in range(3) for b in 'xy' if a]",
    "[[c for c in row] for row in ['ab', 'c']]",
    "{k: v for k, v in [('a', 1), ('b', 2)]}, sorted({x % 3 for x in range(9)})",
    "sum(x for x in range(5)), any(x > 3 for x in range(5)), all(x > 3 for x in range(5))",
    "next(x for x in [1, 2, 3] if x > 1), next((x for x in []), 'none')",
    "[x for x in 'abc' if x != 'b' if x != 'c']",
]
FORMATS = [
    'f\'{1}{2!r}{"a"!r}{3.14159:.2f}|{5:>4}|{5:04d}|{"x":^5}|{1234567:,}|{0.256:.1%}\'',
    "f'{1e6:.3g} {255:x} {255:#b} {-3:+d} {3:+d} {\"ab\":*<5}'",
    "f'{2:{3}}|{\"a\":>{2 + 2}}'",
    'f\'{{x}} {[1, "a"]} { {"k": 1} }\'',
    "f'{True} {None} {1.0} {(1,)}'",
    "f'{3=}'",
    'f\'{"é"!a} {"\\n"!r}\'',
]
FUNCTIONS = [
    "len('abc'), len([1]), len({1: 2}), len(range(4)), len(())",
    "max(1, 3, 2), min([3, 1]), max('abc'), max([1, 2], key=lambda x: -x), max([], default=0), min('b', 'a')",
    "max([{'n': 1}, {'n': 5}], key=lambda d: d['n'])",
    "max({'a': 1, 'b': 5}, key={'a': 1, 'b': 5}.get), sorted(['bb', 'a'], key='abb'.count)",
    "sum([1, 2.5]), sum([]), sum([1], 10), sum([0.1] * 10), sum([[1], [2]], [])",
    "sorted([3, 1, 2]), sorted('bca', reverse=True), sorted(['b', 'A'], key=str.lower), sorted({2: 0, 1: 0})",
    "sorted([(1, 'b'), (1, 'a'), (0, 'c')], key=lambda p: p[0]), sorted([1, 2, 3], key=lambda x: x % 2, reverse=True)",
    "round(2.5), round(3.14159, 2), round(1234, -2), round(-0.5), abs(-3), abs(-2.5)",
    "int('42'), int(3.9), int(-3.9), int('ff', 16), int(' 7 '), int(True), float('1.5'), float(2), int()",
    "str(1), str(1.5), str(None), str([1, 'a']), str(), bool(''), bool('a'), bool([]), bool(0.0)",
    "any([]), all([]), any([0, 1]), all([1, 0])",
    "list(range(3)), list(range(5, 0, -2)), list(range(0)), list('ab'), list({'a': 1}), range(3)",
    "list(enumerate('ab')), list(enumerate('ab', 1)), list(zip([1, 2], 'ab', (3, 4, 5)))",
    "list(reversed([1, 2, 3])), list(reversed('abc')), tuple([1, 2]), list((1, 2)), list()",
    "dict(a=1), dict([('x', 1)]), dict({'a': 1}, b=2), dict(), dict(zip('ab', [1, 2]))",
    "sorted(set([1, 1, 2])), set(), len(set('hello'))",
    "list(map(lambda x: x + 1, [1, 2])), list(map(str, [1, 2])), list(map(lambda a, b: a * b, [1, 2], [3, 4]))",
    "list(filter(None, [0, 1, '', 'a'])), list(filter(lambda x: x > 1, [1, 2, 3]))",
    "divmod(7, 2), divmod(-7, 2), divmod(7.5, 2)",
    "isinstance(1, int), isinstance(True, int), isinstance('a', (int, str)), isinstance([], list), isinstance({}, dict)",
    "isinstance(1.0, float), isinstance((1,), tuple), isinstance({1}, set), isinstance(None, str)",
]
METHODS = [
    "'a b  c'.split(), 'a,b,c'.split(','), 'a,b,c'.split(',', 1), 'a,b,c'.rsplit(',', maxsplit=1), 'a\\nb\\n'.splitlines()",
    "'  x '.strip(), 'xxaxx'.strip('x'), ' x '.lstrip(), ' x '.rstrip()",
    "'aB'.lower(), 'aB'.upper(), 'ab cd'.title(), 'ab CD'.capitalize(), 'ß'.casefold()",
    "'abc'.startswith('a'), 'abc'.endswith(('x', 'c')), 'abc'.removeprefix('a'), 'abc'.removesuffix('bc')",
    "'aXbX'.replace('X', '-'), 'aXbX'.replace('X', '-', 1), 'ab'.replace('', '.'), 'ab'.replace('b', '')",
    "'hello'.find('l'), 'hello'.rfind('l'), 'hello'.find('z'), 'hello'.index('e'), 'hello'.count('l')",
    "'-'.join(['a', 'b']), ''.join('abc'), ', '.join(str(x) for x in range(3)), 'x'.join([])",
    "'k=v=w'.partition('='), 'k=v=w'.rpartition('='), 'abc'.partition('-')",
    "'12'.isdigit(), 'a1'.isalnum(), 'ab'.isalpha(), ' '.isspace(), 'ab'.islower(), 'AB'.isupper()",
    "'7'.zfill(3), '-7'.zfill(4), 'a'.ljust(3) + '|', 'a'.rjust(3, '.'), 'a'.center(4, '*')",
    "(1, 2, 1).count(1), (1, 2).index(2), [1, 2, 1].count(1), [1, 2].index(2)",
    "{'a': 1}.get('a'), {'a': 1}.get('b'), {'a': 1}.get('b', 0)",
    "list({'a': 1}.keys()), list({'a': 1}.values()), list({'a': 1}.items())",
    "{1}.union([2], {3}) == {1, 2, 3}, {1, 2}.intersection([2]), {1, 2}.difference({1})",
]
CHANGES = [
    "a = [3, 1]\na.append(2)\na.extend([5, 4])\na.insert(1, 9)\nprint(a, a.pop(), a.pop(0))\na.remove(9)\na.sort()\nprint(a)\n"
    "a.reverse()\nprint(a)\nb = a.copy()\na.clear()\nprint(a, b)",
    "a = ['b', 'A', 'c']\na.sort(key=str.lower, reverse=True)\nprint(a)",
    "d = {'a': 1, 'b': 2}\nprint(d.pop('a'), d.pop('x', None))\nd.setdefault('l', []).append(1)\nd.setdefault('l', []).append(2)\n"
    "d.update({'z': 0})\nd.update(y=5)\nprint(d)\ne = d.copy()\nd.clear()\nprint(d, e)",
    "s = {1}\ns.add(2)\ns.discard(7)\ns.remove(1)\ns.update([3, 4], {5})\nprint(sorted(s))",
    "counts = {}\nfor word in 'a b a'.split():\n    counts[word] = counts.get(word, 0) + 1\nprint(counts)",
    "a = [[0] * 2] * 2\na[0][0] = 1\nprint(a)",
    "a = [1, 2, 3]\na[0] = 9\na[-1] = 7\nprint(a)",
]
DATES = [
    "(datetime(2026, 1, 31) + timedelta(days=1)).day, datetime(2026, 3, 1, 12) - datetime(2026, 2, 1, 6)",
    "datetime.now().strftime('%Y-%m-%d %H:%M'), datetime.now().isoformat(), datetime.now().weekday()",
    "(datetime.now() - timedelta(hours=10)).date().isoformat(), datetime.now().replace(hour=1, minute=0).hour",
    "timedelta(days=1, hours=2).total_seconds(), timedelta(hours=49).days, timedelta(hours=1) * 2, timedelta(hours=1) / 2",
    "timedelta(hours=3) / timedelta(hours=2), timedelta(hours=3) > timedelta(hours=2), -timedelta(hours=1)",
    "date(2026, 2, 28) + timedelta(days=1), date(2026, 5, 1) - date(2026, 4, 1), date(2026, 5, 1).strftime('%d %B %Y')",
    "date.fromisoformat('2026-01-02').year, f'{date(2026, 1, 2):%d/%m/%y}', f'{datetime.now():%H:%M}'",
    "datetime.now(ZoneInfo('Asia/Tokyo')).isoformat(), datetime.now().astimezone(timezone.utc).hour",
    "datetime.fromisoformat('2026-01-02T03:04:05+00:00').astimezone(ZoneInfo('Asia/Tokyo')).isoformat()",
    "datetime.strptime('02.01.2026 +0200', '%d.%m.%Y %z').isoformat(), datetime.now(timezone.utc).hour",
    "sorted([date(2026, 2, 1), date(2025, 2, 1)])[0].year, max(timedelta(1), timedelta(2)).days",
    "datetime.now(timezone(timedelta(hours=9))).isoformat()",
]
MODULES = [
    "json.loads('{\"a\": [1, 2.5, null, true]}'), json.loads('\"x\"'), json.loads('[]')",
    "json.dumps({'a': [1, None, True], 'b': 'é'}), json.dumps({'b': 1, 'a': 2}, sort_keys=True), json.dumps((1, 2))",
    "json.dumps({'a': 1, 'b': [1]}, indent=2), json.dumps('é', ensure_ascii=False), json.dumps({1: 2})",
    "math.floor(2.7), math.ceil(2.1), math.sqrt(16), math.log(8, 2), math.log10(1000), math.log2(8), math.exp(0)",
    "math.fabs(-2), math.isclose(0.1 + 0.2, 0.3), math.hypot(3, 4), math.pi, math.e",
    "re.findall(r'\\d+', 'a1b22'), re.findall(r'(\\w)=(\\d)', 'a=1 b=2'), re.findall(r'(\\w)=', 'a=1 b=2')",
    "re.search(r'(\\d+)-(\\d+)', 'x 12-34 y').groups(), re.search(r'b', 'abc').start(), re.search('z', 'abc')",
    "re.search(r'(?P<h>\\d+):(?P<m>\\d+)', 'at 12:30').groupdict(), re.match(r'(a)(b)?', 'a').group(0, 1, 2)",
    "re.search(r'(\\d+)', 'x 12')[1], re.match('a', 'ba'), re.fullmatch(r'\\w+', 'abc').span(), re.match('a', 'ab').end()",
    "re.sub(r'\\s+', ' ', 'a  b   c'), re.sub(r'(\\w+) (\\w+)', r'\\2 \\1', 'a b'), re.sub('a', 'b', 'aaa', count=2)",
    "re.sub(r'(?P<x>\\d)', r'<\\g<x>>', 'a1b2'), re.sub('x*', '-', 'abxd'), re.sub('a', '\\\\n', 'a')",
    "re.split(r'[,;]\\s*', 'a, b;c'), re.split(r'(-)', 'a-b'), re.split(r'x*', 'axbc'), re.split(',', 'a,b,c', maxsplit=1)",
    "re.findall('A', 'aA', re.IGNORECASE), re.findall('^a', 'a\\na', re.M), re.findall('a.b', 'a\\nb', flags=re.S | re.I)",
    "[m.group() for m in re.finditer(r'[A-Z]{2,}', 'AB c DEF')], re.findall(r'a{x}|b{2}', 'a{x} bb')",
]
PRINTS = [
    "print('a', 1, [2], sep='-', end='!\\n')",
    "print()",
    "print('a', end='')\nprint('b')",
    "print('x', sep=None, end=None)",
]
SCRIPTS = [
    *STATEMENTS,
    *CHANGES,
    *PRINTS,
    *(
        f"for value in ({text},):\n    print(value)"
        for text in (*EXPRESSIONS, *FORMATS, *FUNCTIONS, *METHODS, *DATES, *MODULES)
    ),
]


@pytest.mark.parametrize("text", SCRIPTS)
def test_an_allowed_script_prints_what_python_prints(text: str) -> None:
    assert said(text) == python_says(text)


#: Mistakes Python reports as well. The text names the kind of error and never the value.
MISTAKES = {
    "{'a': 1}['secret']": "KeyError",
    "[1][5]": "IndexError",
    "1 / 0": "ZeroDivisionError",
    "int('secret')": "ValueError",
    "'a' + 1": "TypeError",
    "[1] + (2,)": "TypeError",
    "1 < 'a'": "TypeError",
    "len(5)": "TypeError",
    "{[1]: 2}": "TypeError",
    "min([])": "ValueError",
    "next(x for x in [])": "ValueError",
    "math.sqrt(-1)": "ValueError",
    "math.exp(10 ** 6)": "OverflowError",
    "json.loads('{secret')": "ValueError",
    "datetime(2026, 2, 30)": "ValueError",
    "date(2026, 1, 1) < datetime.now()": "TypeError",
    "(lambda a: a)()": "TypeError",
    "(lambda a: a)(1, 2)": "TypeError",
    "max(1, 2, default=3)": "TypeError",
    "sum(['a'], '')": "TypeError",
    "' '.join([1])": "TypeError",
    "-'a'": "TypeError",
    "'abc'.index('z')": "ValueError",
    "[1, 2].remove(3)": "ValueError",
}


@pytest.mark.parametrize(("text", "kind"), MISTAKES.items())
def test_a_mistake_is_told_without_the_value(text: str, kind: str) -> None:
    with pytest.raises(Exception):  # noqa: B017  # Python refuses it too, each with an error of its own
        python_says(f"print({text})")
    failure = output(f"x = 1\nprint({text})")
    assert isinstance(failure, ScriptFailure)
    assert failure.code is ScriptErrorCode.SCRIPT_ERROR
    assert failure.line == 2
    assert failure.text.startswith(kind)
    assert "secret" not in failure.text
