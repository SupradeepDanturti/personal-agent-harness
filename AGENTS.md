# Coding convention

- Keep source code, tests, scripts, and configuration free of explanatory comments. Use clear names and control flow. Put rationale and setup guidance in the relevant documentation.
- Preserve required interpreter, compiler, and build directives.
- Use Python docstrings only for text consumed at runtime (such as CLI help or tool descriptions) or for a non-obvious contract callers must rely on, such as ownership, side effects, units or data boundaries.
- Omit docstrings that repeat names, describe implementation history or assume a particular model. Keep architecture, setup instructions and test procedures in documentation. Check runtime consumers before removing or changing a docstring.
- Before pushing, run the [comment check](CONTRIBUTING.md#check-a-change). If CI flags a comment, remove it and move any necessary guidance into documentation.
