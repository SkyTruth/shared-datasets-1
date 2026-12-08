"""Collection cannot depend on wall clocks or random seeds in worker imports."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def nondeterministic_collection_calls(source):
    tree = ast.parse(source)
    aliases = {alias.asname or alias.name: (f'{node.module}.{alias.name}' if isinstance(node, ast.ImportFrom) else alias.name)
               for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
    problems = []

    class Collection(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            # Defaults and decorators execute at collection; test bodies do not.
            for expression in [*node.decorator_list, *node.args.defaults, *filter(None, node.args.kw_defaults)]:
                self.visit(expression)

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            name = ast.unparse(node.func)
            first, _, suffix = name.partition('.')
            name = aliases.get(first, first) + ('.' + suffix if suffix else '')
            if (name.startswith(('random.', 'secrets.', 'numpy.random.'))
                    or name in {'time.time', 'time.time_ns', 'uuid.uuid1', 'uuid.uuid4'}
                    or name.endswith(('.now', '.utcnow', '.today'))):
                problems.append(node.lineno)
            self.generic_visit(node)

    Collection().visit(tree)
    return problems


def test_collection_has_no_import_time_clock_or_random_calls():
    problems = {path.name: lines for path in (ROOT / 'tests').glob('*.py')
                if (lines := nondeterministic_collection_calls(path.read_text()))}
    assert problems == {}, problems
