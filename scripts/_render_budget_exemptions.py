"""The render-budget scanner's AST helpers and its one timeout exemption.

Split out of verify_render_budget_static.py for the 400-line file gate. The
exemption is a fixed spelling: one file, one function, one module constant.
"""

import ast
import os

# The one call site allowed past the 2 s cap: the background pace-hourly refresh,
# which runs on the resident server's worker pool and which no render waits on.
# Fixed spelling: (file relative to the repo, enclosing function, the module
# constant passed as `timeout=`) -> ceiling in seconds.
BACKGROUND_TIMEOUT_EXEMPTIONS = {
    (
        "statusline_lib/pace.py",
        "_walk_pace_hourly",
        "_BACKGROUND_WALK_TIMEOUT_SECONDS",
    ): 30.0,
}
# The exempt function may be called only from its pool refresher, and the
# refresher only through server_jobs.REFRESHER_MODULES (a string, not a call).
POOL_ONLY_CALLERS = {"_walk_pace_hourly": "refresh_pace_hourly_cache"}


def numeric_value(node):
    """Return the numeric value of a Constant/negated-Constant node, else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    return None


def enclosing_function_name(tree, node):
    """The name of the innermost function `node` sits inside, or None when it
    sits at module level. Innermost wins, so a call inside a nested helper is
    attributed to the helper rather than to whatever encloses it."""
    innermost = None
    for candidate in ast.walk(tree):
        if not isinstance(candidate, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if any(descendant is node for descendant in ast.walk(candidate)) and (
            innermost is None or candidate.lineno > innermost.lineno
        ):
            innermost = candidate
    return None if innermost is None else innermost.name


def relative_key(path, repository):
    return os.path.relpath(path, repository).replace(os.sep, "/")


def module_constants(tree):
    """Module-level `NAME = <number>` assignments, so a named timeout is
    checked by its value instead of slipping past the scan."""
    constants = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target, value = statement.targets[0], statement.value
        elif isinstance(statement, ast.AnnAssign):
            target, value = statement.target, statement.value
        else:
            continue
        if isinstance(target, ast.Name) and value is not None:
            number = numeric_value(value)
            if number is not None:
                constants[target.id] = number
    return constants


def timeout_ceiling(relative, tree, node, keyword_value, default):
    """The cap for one call's `timeout=`: `default`, or the exemption's ceiling when
    the call is the exempt call site passing the exempt constant."""
    if not isinstance(keyword_value, ast.Name):
        return default
    enclosing = enclosing_function_name(tree, node)
    if enclosing is None:
        return default
    return BACKGROUND_TIMEOUT_EXEMPTIONS.get(
        (relative, enclosing, keyword_value.id), default
    )


def pool_only_call_violations(tree):
    """Yield (lineno, message) for a call that would run the exempt walk on a
    render: the walk outside its refresher, or the refresher called directly."""
    refreshers = set(POOL_ONLY_CALLERS.values())
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        name = function.id if isinstance(function, ast.Name) else None
        if isinstance(function, ast.Attribute):
            name = function.attr
        if (
            name in POOL_ONLY_CALLERS
            and enclosing_function_name(tree, node) != POOL_ONLY_CALLERS[name]
        ):
            yield (
                node.lineno,
                f"{name}() called outside {POOL_ONLY_CALLERS[name]}()",
            )
        elif name in refreshers:
            yield (
                node.lineno,
                f"{name}() called directly; only the worker pool may",
            )
