"""
Статическая проверка имён во всём приложении (app/): мини-аналог pyflakes, потому что в среде, где
backend разрабатывался, нет ни fastapi, ни pyflakes, и приложение нельзя даже импортировать.

ЗАЧЕМ. Роутеры правились скриптом, и один из них (`routing.py`) остался без импорта
`require_dispatcher`: `py_compile` его пропускает (синтаксис верный), `test_auth_policy.py` его тоже
пропускает (он читает декораторы как текст), а в работе это `NameError` при загрузке модуля — backend не
запустился бы вообще. Ошибку нашёл именно этот анализатор.

ЧТО ПРОВЕРЯЕТСЯ:
  1. каждое имя из относительного `from ..x import a, b` существует в модуле приложения (или это подмодуль);
  2. каждое используемое имя определено: глобально, как параметр/локальная переменная своей функции или
     объемлющих (замыкания), либо это builtin. Имена в декораторах и значениях по умолчанию — глобально.
ЧЕГО НЕ ЛОВИТ: неверные атрибуты, типы, вызовы с неправильными аргументами, имена, определённые условно или
через `globals()`. Это не замена настоящего запуска — только страховка от самого глупого класса ошибок.

Запуск: cd backend && python3 tests/test_static_names.py
"""
import ast
import builtins
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _toplevel_names(tree):
    names = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                names.update(x.id for x in ast.walk(t) if isinstance(x, ast.Name))
        elif isinstance(n, (ast.AnnAssign, ast.AugAssign)) and isinstance(n.target, ast.Name):
            names.add(n.target.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in n.names)
        elif isinstance(n, (ast.Try, ast.If)):
            for b in ast.walk(n):
                if isinstance(b, (ast.Import, ast.ImportFrom)):
                    names.update((a.asname or a.name).split(".")[0] for a in b.names)
                elif isinstance(b, ast.Name) and isinstance(b.ctx, ast.Store):
                    names.add(b.id)
    return names


def _own_nodes(scope):
    """Узлы функции БЕЗ тел вложенных функций/лямбд (они — отдельные области видимости)."""
    stack = list(scope.body) if not isinstance(scope, ast.Lambda) else [scope.body]
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, _SCOPES):
            continue
        stack.extend(ast.iter_child_nodes(n))


def _params(fn):
    a = fn.args
    names = {x.arg for x in a.args + a.kwonlyargs + a.posonlyargs}
    names.update(x.arg for x in (a.vararg, a.kwarg) if x)
    return names


def _bound_in(fn):
    local = _params(fn)
    for n in _own_nodes(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            local.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            local.add(n.name)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            local.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            local.update((a.asname or a.name).split(".")[0] for a in n.names)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            local.update(n.names)
    return local


def _check_scope(fn, visible, glob, report):
    local = visible | _bound_in(fn)
    for n in _own_nodes(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            if n.id not in local and n.id not in glob and not hasattr(builtins, n.id):
                report(n.lineno, f"имя «{n.id}» не определено")
        elif isinstance(n, _SCOPES):
            # значения по умолчанию и декораторы вложенной функции вычисляются в ЭТОЙ области
            outer_exprs = list(n.args.defaults) + [d for d in n.args.kw_defaults if d is not None]
            outer_exprs += list(getattr(n, "decorator_list", []))
            for e in outer_exprs:
                for x in ast.walk(e):
                    if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id not in local \
                            and x.id not in glob and not hasattr(builtins, x.id):
                        report(x.lineno, f"имя «{x.id}» не определено")
            _check_scope(n, local, glob, report)


def _check_class(cls, glob, report):
    """
    Тело класса: базовые классы, декораторы, аннотации и значения полей (именно здесь живут поля
    pydantic-моделей — `access_code_issued_at: Optional[datetime] = None`), затем методы.
    Имя, определённое в теле класса ВЫШЕ по тексту, доступно ниже (как в Python).
    """
    seen = set()
    exprs = list(cls.bases) + [k.value for k in cls.keywords] + list(cls.decorator_list)
    for e in exprs:
        for x in ast.walk(e):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id not in glob and not hasattr(builtins, x.id):
                report(x.lineno, f"в объявлении класса {cls.name} имя «{x.id}» не определено")
    for stmt in cls.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for e in list(stmt.decorator_list) + list(stmt.args.defaults) + [d for d in stmt.args.kw_defaults if d]:
                for x in ast.walk(e):
                    if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id not in glob \
                            and x.id not in seen and not hasattr(builtins, x.id):
                        report(x.lineno, f"в {cls.name} имя «{x.id}» не определено")
            _check_scope(stmt, set(), glob, report)
            seen.add(stmt.name)
            continue
        if isinstance(stmt, ast.ClassDef):
            _check_class(stmt, glob | seen, report)
            seen.add(stmt.name)
            continue
        for x in ast.walk(stmt):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id not in glob \
                    and x.id not in seen and not hasattr(builtins, x.id):
                report(x.lineno, f"в теле класса {cls.name} имя «{x.id}» не определено")
        for x in ast.walk(stmt):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
                seen.add(x.id)


def _module_of(importer, level, module):
    base = importer.parent
    for _ in range(level - 1):
        base = base.parent
    p = base.joinpath(*(module.split(".") if module else []))
    if p.with_suffix(".py").exists():
        return p.with_suffix(".py")
    if (p / "__init__.py").exists():
        return p / "__init__.py"
    return None


def analyze():
    problems = []
    files = sorted(APP.rglob("*.py"))
    trees = {f: ast.parse(f.read_text(encoding="utf-8")) for f in files}
    for f, tree in trees.items():
        rel = f.relative_to(ROOT)
        glob = _toplevel_names(tree)

        def report(lineno, msg, rel=rel):
            problems.append(f"{rel}:{lineno}: {msg}")

        # 1. относительные импорты
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.level > 0:
                target = _module_of(f, n.level, n.module)
                if target is None and n.module:
                    report(n.lineno, f"модуль {'.' * n.level}{n.module} не найден")
                    continue
                for a in n.names:
                    if a.name == "*":
                        continue
                    if target is None:  # `from .. import x` — x должен быть подмодулем
                        if _module_of(f, n.level, a.name) is None:
                            report(n.lineno, f"подмодуль {a.name} не найден")
                        continue
                    if a.name not in _toplevel_names(trees[target]) and _module_of(target, 1, a.name) is None:
                        report(n.lineno, f"из {target.relative_to(ROOT)} нельзя импортировать «{a.name}»")
        # 2. имена
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for e in list(n.decorator_list) + list(n.args.defaults) + [d for d in n.args.kw_defaults if d]:
                    for x in ast.walk(e):
                        if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id not in glob \
                                and not hasattr(builtins, x.id):
                            report(x.lineno, f"в декораторе/умолчании имя «{x.id}» не определено")
                _check_scope(n, set(), glob, report)
            elif isinstance(n, ast.ClassDef):
                _check_class(n, glob, report)
    return files, problems


def test_no_undefined_names_or_broken_imports_in_app():
    files, problems = analyze()
    assert len(files) >= 25, f"проверено подозрительно мало файлов: {len(files)}"
    assert not problems, "\n" + "\n".join(problems)


def test_analyzer_really_catches_the_bug_it_was_written_for():
    # Сам анализатор должен уметь находить то, ради чего написан: функция использует имя, которого нет.
    tree = ast.parse("from fastapi import Depends\n\n@router.get('/x', dependencies=[Depends(require_dispatcher)])\ndef f():\n    return missing_name\n")
    found = []
    glob = _toplevel_names(tree)
    fn = tree.body[1]
    for e in fn.decorator_list:
        for x in ast.walk(e):
            if isinstance(x, ast.Name) and x.id not in glob and not hasattr(builtins, x.id):
                found.append(x.id)
    _check_scope(fn, set(), glob, lambda ln, msg: found.append(msg))
    assert "router" in found and "require_dispatcher" in found and any("missing_name" in str(x) for x in found), found


def test_analyzer_checks_class_bodies_pydantic_style_fields():
    # Поля моделей — в теле класса: забытый импорт Optional/datetime проявился бы только при запуске.
    tree = ast.parse("from pydantic import BaseModel\n\nclass M(BaseModel):\n    a: Optional[datetime] = None\n    b: int = 3\n    c: int = b\n")
    problems = []
    _check_class(tree.body[1], _toplevel_names(tree), lambda ln, msg: problems.append(msg))
    assert len(problems) == 2 and all(("Optional" in p or "datetime" in p) for p in problems), problems
    ok = ast.parse("from typing import Optional\nfrom datetime import datetime\nfrom pydantic import BaseModel\n\nclass M(BaseModel):\n    a: Optional[datetime] = None\n")
    clean = []
    _check_class(ok.body[3], _toplevel_names(ok), lambda ln, msg: clean.append(msg))
    assert not clean, clean


def test_analyzer_understands_closures_and_comprehensions():
    src = ("def outer(a):\n    b = 1\n    def inner():\n        return a + b + c\n    c = 2\n"
           "    return [x * a for x in range(3)], inner, (lambda y: y + a)\n")
    tree = ast.parse(src)
    problems = []
    _check_scope(tree.body[0], set(), _toplevel_names(tree), lambda ln, msg: problems.append(msg))
    assert not problems, problems


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
