import io
import unittest
from contextlib import redirect_stdout

from scripts.check_comments import main, violations


class CommentPolicyTests(unittest.TestCase):
    def test_rejects_comments_with_file_line_and_remediation(self):
        files = [
            ("backend/tests/test_case.py", "x = 1\nassert x  # explain"),
            ("frontend/src/chat.tsx", "const x = <div>\n{/* note */}</div>"),
            ("legacy/sample.ts", "const a = 1;\n// note"),
            ("script.mjs", "\n/** note */"),
            ("example.jsonc", "{\n// note\n}"),
            ("site.css", "a {\ncolor: red; /* note */ }"),
            ("page.html", "<p>Hi</p>\n<!-- note -->"),
            ("embedded.html", "<script>\n// note\n</script>"),
            ("theme.html", "<style>\n/* note */</style>"),
            ("ci.yml", "name: Validate\non: push # note"),
            ("app.toml", "[app]\nkey = 1 # note"),
            (".env.example", "HOST=local\n# note"),
            ("Dockerfile", "FROM python\n# note"),
        ]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(files), 1)
        for name, _ in files:
            self.assertIn(f"{name}:2: Remove the comment and check AGENTS.md", output.getvalue())

    def test_allows_directives_docstrings_and_literal_text(self):
        files = [
            ("helper.py", '#!/usr/bin/env python3\n# coding: utf-8\n"""CLI help."""\nx = "# text"'),
            ("env.d.ts", '/// <reference types="vite/client" />'),
            ("Dockerfile", "# syntax=docker/dockerfile:1\nFROM python"),
            ("chat.tsx", 'const x = <div>https://site.test</div>'),
            ("main.js", r'const path = /https?:\/\//; const s = "/* data */";'),
            ("theme.css", 'a { color: #abc; content: "/* data */"; }'),
            ("config.yml", 'url: "a # b"\ntext: |\n  # payload\n'),
            ("pyproject.toml", 'value = "#fff"'),
            ("settings.json", '{"url":"https://site.test"}'),
            ("index.html", '<script>const html = "<!-- text -->";</script>'),
        ]
        self.assertEqual(main(files), 0)

    def test_reports_each_comment_line_without_printing_its_contents(self):
        output = io.StringIO()
        with redirect_stdout(output):
            status = main([("a.py", "# private\nx = '# data'\n# private")])
        self.assertEqual(status, 1)
        self.assertEqual(len(output.getvalue().splitlines()), 2)
        self.assertNotIn("private", output.getvalue())
